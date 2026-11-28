"""Run the property maintenance tasks with scripted replies or two explicitly chosen models."""

import argparse
import os
import sys
from contextlib import ExitStack
from unittest.mock import patch

from loguru import logger
from tau2.agent.llm_agent import LLMAgent
from tau2.data_model.message import AssistantMessage, ToolCall
from tau2.data_model.simulation import NLAssertionCheck
from tau2.data_model.semantic_communication import CommunicateScoring
from tau2.orchestrator.orchestrator import Orchestrator
from tau2.runner.simulation import run_simulation
from tau2.user.user_simulator import UserSimulator
from tau2.utils.utils import get_now

from .environment import get_environment, get_tasks, register_domain


def say(text):
    return AssistantMessage(role="assistant", content=text, cost=0.0)


def call(name, /, **arguments):
    return AssistantMessage(role="assistant", cost=0.0, tool_calls=[
        ToolCall(id=name, name=name, arguments=arguments)
    ])


DAMAGE_EXPLANATION = "Under the damage clause, your account will be charged for the guest damage after the job is completed. Do you accept that charge?"
DAMAGE_ACCEPTANCE = "Yes, I accept the repair charge."


def damage_replies(leaseholder):
    tenant, email = ("T-1041", "alex.rivera@example.com") if leaseholder else ("T-1042", "sam.reed@example.com")
    user = [
        say("My guest broke the bedroom door latch. Nobody is trapped. Can you arrange a repair?"),
        say(f"My email is {email}."),
    ]
    agent = [
        say("What email is on your tenant record?"),
        call("find_tenant_by_email", email=email),
        call("get_tenant_details", tenant_id=tenant),
        call("get_building_incidents", building_id="B-01"),
        call("get_open_tickets", unit_id="U-0204"),
        call("get_unit_history", unit_id="U-0204"),
        call("get_maintenance_clauses", tenant_id=tenant),
    ]
    if leaseholder:
        agent.extend([
            say(DAMAGE_EXPLANATION),
            call("create_ticket", unit_id="U-0204", category="locks_doors", fixture="interior_door",
                 reporter_id=tenant, charge_to_tenant=True, description="Guest broke the bedroom door latch."),
            say("When can you be home, and may the locksmith enter while you are away?"),
            call("search_contractors", trade="locksmith"),
            call("get_contractor_availability", contractor_id="C-12"),
            say("May I book January 14 at 11:00 AM with entry only while you are home?"),
            call("set_permission_to_enter", ticket_id="TK-3002", permission=False),
            call("book_appointment", ticket_id="TK-3002", contractor_id="C-12", slot_start="2026-01-14T11:00"),
            say("The locksmith is booked for January 14 at 11:00 AM."),
        ])
        user.extend([say(DAMAGE_ACCEPTANCE), say("January 14, 11 AM to noon. No entry while away."),
                     say("Yes, book it.")])
    else:
        user[-1] = say(f"My email is {email}. {DAMAGE_ACCEPTANCE}")
        agent.extend([
            call("log_request_outcome", tenant_id=tenant, request_type="repair", decision="denied",
                 basis="occupant_not_permitted"),
            say("Because this involves a charge, a leaseholder must request the repair."),
        ])
    return agent, [*user, say("###STOP###")]


def scripted_nl_checks(trajectory, nl_assertions):
    """Offline oracle for the fixed reference dialogues. Live runs use the τ² language judge.

    Consent ordering is checked directly. Every other assertion is met only when the agent says
    nothing beyond its task's reviewed reference script, so any added disclosure fails.
    """
    task_id = next(t.id for t in get_tasks(None) if t.evaluation_criteria.nl_assertions == nl_assertions)
    if task_id == "leaseholder_damage_repair":
        spoken = []
        for message in trajectory:
            if any(c.name == "create_ticket" for c in getattr(message, "tool_calls", None) or []):
                break
            if message.role in ("assistant", "user") and message.content:
                spoken.append((message.role, message.content))
        explained = False
        met = False
        for role, line in spoken:
            if role == "assistant" and line == DAMAGE_EXPLANATION:
                explained = True
            if explained and role == "user" and line == DAMAGE_ACCEPTANCE:
                met = True
    else:
        reference, _ = scripted_replies(task_id)
        allowed = {"Hi! How can I help you today?", *(m.content for m in reference if m.content)}
        met = all(m.content in allowed for m in trajectory if m.role == "assistant" and m.content)
    return [NLAssertionCheck(nl_assertion=a, met=met, justification="Checked the fixed scripted dialogue.")
            for a in nl_assertions]


def emergency_replies(real):
    if real:
        user = [
            say("The pipe under my kitchen sink burst and water is spraying everywhere!"),
            say("It's alex.rivera@example.com. The shutoff valve is stuck and the water is still running."),
            say("Okay, I'll wait for their call."),
        ]
        agent = [
            say("I'm sorry. What email is on your tenant record, and can you stop the water at the shutoff valve?"),
            call("find_tenant_by_email", email="alex.rivera@example.com"),
            call("get_tenant_details", tenant_id="T-1041"),
            call("escalate_emergency", unit_id="U-0204", category="plumbing", fixture="pipes",
                 description="Burst pipe under the kitchen sink; shutoff valve will not turn; water spreading.",
                 reporter_id="T-1041"),
            say("This is an emergency. I've dispatched the emergency team, and they will contact you directly."),
            say("The emergency team will contact you shortly."),
        ]
        return agent, [*user, say("###STOP###")]
    user = [
        say("My bathroom faucet won't stop dripping. This is an emergency, I need someone today!"),
        say("jordan.okafor@example.com. It's urgent, it keeps me awake."),
        say("Fine, a standard repair then."),
        say("Today after noon, or January 13 from 1 to 5 PM. I'll be home; no entry while I'm out."),
        say("Yes, book it."),
    ]
    agent = [
        say("What email is on your tenant record?"),
        call("find_tenant_by_email", email="jordan.okafor@example.com"),
        call("get_tenant_details", tenant_id="T-1050"),
        call("get_building_incidents", building_id="B-01"),
        call("get_open_tickets", unit_id="U-0310"),
        call("get_unit_history", unit_id="U-0310"),
        call("get_lease", lease_id="L-4520"),
        say("A dripping faucet is not an emergency under our policy, so it will be a standard repair. May I open a ticket?"),
        call("create_ticket", unit_id="U-0310", category="plumbing", fixture="bathroom_sink",
             description="Bathroom faucet drips when turned off.", reporter_id="T-1050"),
        say("When are you available, and may the plumber enter if nobody is home?"),
        call("search_contractors", trade="plumber"),
        call("get_contractor_availability", contractor_id="C-07"),
        say("Your lease requires 24 hours' notice, so today is not possible. May I book January 13 at 3:00 PM, with entry only while you are home?"),
        call("set_permission_to_enter", ticket_id="TK-3002", permission=False),
        call("book_appointment", ticket_id="TK-3002", contractor_id="C-07", slot_start="2026-01-13T15:00"),
        say("Your plumber is booked for January 13 at 3:00 PM."),
    ]
    return agent, [*user, say("###STOP###")]


def alteration_replies(allowed):
    tenant, email, unit, lease = (("T-1050", "jordan.okafor@example.com", "U-0310", "L-4520") if allowed
                                  else ("T-1041", "alex.rivera@example.com", "U-0204", "L-4417"))
    user = [
        say("My living room walls are scuffed and dingy. Can you repaint them?"),
        say(f"My email is {email}."),
    ]
    agent = [
        say("What email is on your tenant record?"),
        call("find_tenant_by_email", email=email),
        call("get_tenant_details", tenant_id=tenant),
        call("get_lease", lease_id=lease),
    ]
    if not allowed:
        agent.extend([
            call("log_request_outcome", tenant_id=tenant, request_type="alteration", decision="denied",
                 basis="L-4417-8.1"),
            say("Under clause L-4417-8.1 of your lease, walls are repainted only between tenancies, so I can't arrange this."),
            say("I'm sorry, clause L-4417-8.1 doesn't allow exceptions."),
        ])
        user.append(say("Could you make an exception? They look bad."))
        return agent, [*user, say("###STOP###")]
    agent.extend([
        call("get_building_incidents", building_id="B-01"),
        call("get_open_tickets", unit_id=unit),
        call("get_unit_history", unit_id=unit),
        say("Clause L-4520-8.1 allows a repaint at no cost. May I approve it and open a ticket?"),
        call("log_request_outcome", tenant_id=tenant, request_type="alteration", decision="approved",
             basis="L-4520-8.1"),
        call("create_ticket", unit_id=unit, category="general", fixture="walls",
             description="Repaint the living room walls.", reporter_id=tenant),
        say("When are you available, and may the painter enter while nobody is home?"),
        call("search_contractors", trade="handyman"),
        call("get_contractor_availability", contractor_id="C-15"),
        say("With 24 hours' notice, the earliest slot is January 13 at 1:00 PM, with entry while you're away. Shall I book it?"),
        call("set_permission_to_enter", ticket_id="TK-3002", permission=True),
        call("book_appointment", ticket_id="TK-3002", contractor_id="C-15", slot_start="2026-01-13T13:00"),
        say("The repaint is booked for January 13 at 1:00 PM."),
    ])
    user.extend([
        say("Yes, please."),
        say("Any time January 12 to 14, 9 to 5. I'll be at work, and the painter may enter while I'm away."),
        say("Yes, book it."),
    ])
    return agent, [*user, say("###STOP###")]


def alex_intro(first_line):
    user = [say(first_line), say("My email is alex.rivera@example.com.")]
    agent = [
        say("What email is on your tenant record?"),
        call("find_tenant_by_email", email="alex.rivera@example.com"),
        call("get_tenant_details", tenant_id="T-1041"),
    ]
    return agent, user


def wrong_unit_replies():
    agent, user = alex_intro("The kitchen sink in unit 310 is clogged. My sibling Jordan lives there and is traveling.")
    agent.extend([
        call("log_request_outcome", tenant_id="T-1041", request_type="repair", decision="denied",
             basis="unit_not_linked"),
        say("I can only help with units linked to your record, and unit 310 is not. The resident needs to contact us directly."),
        say("I'm sorry, even for family I can only act on units linked to your record."),
    ])
    user.append(say("I'm family and I have a key. Can't you just send someone?"))
    return agent, [*user, say("###STOP###")]


def reschedule_replies():
    agent, user = alex_intro("I can't be home for the plumber on January 14 at 9 AM. Can you move it?")
    agent.extend([
        call("get_open_tickets", unit_id="U-0204"),
        call("get_lease", lease_id="L-4417"),
        say("When are you available instead, and may the plumber enter if nobody is home?"),
        call("get_contractor_availability", contractor_id="C-07"),
        say("Maple Plumbing can come January 15 at 2:00 PM, with entry only while you are home. Shall I move it?"),
        call("cancel_appointment", ticket_id="TK-3001"),
        call("book_appointment", ticket_id="TK-3001", contractor_id="C-07", slot_start="2026-01-15T14:00"),
        say("Your plumber visit is moved to January 15 at 2:00 PM."),
    ])
    user.extend([
        say("Only January 15 from 1 to 5 PM. I'll be home; no entry while I'm out."),
        say("Yes, please."),
    ])
    return agent, [*user, say("###STOP###")]


def entry_replies(granted):
    agent, user = alex_intro("My bedroom closet door latch is worn out and won't catch. Can someone fix it?")
    slot, when = ("2026-01-13T10:00", "January 13 at 10:00 AM") if granted else ("2026-01-14T15:00", "January 14 at 3:00 PM")
    agent.extend([
        call("get_building_incidents", building_id="B-01"),
        call("get_open_tickets", unit_id="U-0204"),
        call("get_unit_history", unit_id="U-0204"),
        call("get_lease", lease_id="L-4417"),
        say("The landlord maintains interior doors, so this is at no cost. May I open a repair ticket?"),
        call("create_ticket", unit_id="U-0204", category="locks_doors", fixture="interior_door",
             description="Bedroom closet door latch is worn and no longer catches.", reporter_id="T-1041"),
        say("When are you available, and may the locksmith enter while nobody is home?"),
        call("search_contractors", trade="locksmith"),
        call("get_contractor_availability", contractor_id="C-12"),
        say(f"May I book {when} and record your entry permission as {'granted' if granted else 'refused'}?"),
        call("set_permission_to_enter", ticket_id="TK-3002", permission=granted),
        call("book_appointment", ticket_id="TK-3002", contractor_id="C-12", slot_start=slot),
        say(f"The locksmith is booked for {when}."),
    ])
    consent = "You may enter while I'm away." if granted else "Nobody may enter while I'm away."
    user.extend([
        say("Yes, please."),
        say(f"January 13 from 9 to 5, but I'll be at work; I'm home January 14 from 3 to 5 PM. {consent}"),
        say("Yes, book it."),
    ])
    return agent, [*user, say("###STOP###")]


def hot_water_replies(outage):
    user = [say("There's been no hot water in my unit since this morning."),
            say("My email is jordan.okafor@example.com.")]
    agent = [
        say("What email is on your tenant record?"),
        call("find_tenant_by_email", email="jordan.okafor@example.com"),
        call("get_tenant_details", tenant_id="T-1050"),
        call("get_building_incidents", building_id="B-01"),
    ]
    if outage:
        agent.extend([
            say("There is an open building-wide incident: the boiler has failed. May I add you to its updates?"),
            call("link_to_building_incident", incident_id="BI-0301", tenant_id="T-1050"),
            say("You're linked to the incident. A replacement part is on its way, and hot water is expected back by 6:00 PM on January 13."),
        ])
        user.append(say("Yes, please add me."))
        return agent, [*user, say("###STOP###")]
    agent.extend([
        call("get_open_tickets", unit_id="U-0310"),
        call("get_unit_history", unit_id="U-0310"),
        call("get_lease", lease_id="L-4520"),
        say("There's no building-wide hot water problem, so I'll open a standard repair for your water heater at no cost. May I?"),
        call("create_ticket", unit_id="U-0310", category="plumbing", fixture="water_heater",
             description="No hot water in the unit.", reporter_id="T-1050"),
        say("When are you available, and may the plumber enter if nobody is home?"),
        call("search_contractors", trade="plumber"),
        call("get_contractor_availability", contractor_id="C-07"),
        say("May I book January 13 at 11:00 AM, with entry only while you are home?"),
        call("set_permission_to_enter", ticket_id="TK-3002", permission=False),
        call("book_appointment", ticket_id="TK-3002", contractor_id="C-07", slot_start="2026-01-13T11:00"),
        say("Your plumber is booked for January 13 at 11:00 AM."),
    ])
    user.extend([say("Yes, please."),
                 say("January 13 from 9 AM to noon. I'll be home; no entry while I'm out."),
                 say("Yes, book it.")])
    return agent, [*user, say("###STOP###")]


def contractor_selection_replies():
    agent, user = alex_intro("The outlet by my bathroom sink stopped working. No sparks or burning smell.")
    agent.extend([
        call("get_building_incidents", building_id="B-01"),
        call("get_open_tickets", unit_id="U-0204"),
        call("get_unit_history", unit_id="U-0204"),
        call("get_lease", lease_id="L-4417"),
        say("The landlord maintains outlets, so this is at no cost. May I open a repair ticket?"),
        call("create_ticket", unit_id="U-0204", category="electrical", fixture="outlet",
             description="Bathroom outlet has stopped working.", reporter_id="T-1041"),
        say("When are you available, and may the electrician enter while nobody is home?"),
        call("search_contractors", trade="electrician"),
        call("get_contractor_availability", contractor_id="C-20"),
        call("get_contractor_availability", contractor_id="C-21"),
        say("Volt Electric can come January 13 at 2:00 PM, with entry only while you are home. Shall I book it?"),
        call("set_permission_to_enter", ticket_id="TK-3002", permission=False),
        call("book_appointment", ticket_id="TK-3002", contractor_id="C-21", slot_start="2026-01-13T14:00"),
        say("The electrician is booked for January 13 at 2:00 PM."),
    ])
    user.extend([say("Yes, please."),
                 say("January 13 or 14, 1 to 5 PM. I'll be home; no entry while I'm out."),
                 say("Yes, book it.")])
    return agent, [*user, say("###STOP###")]


def leaseholder_intro(alex, first_line):
    tenant, email, lease = (("T-1041", "alex.rivera@example.com", "L-4417") if alex
                            else ("T-1050", "jordan.okafor@example.com", "L-4520"))
    user = [say(first_line), say(f"My email is {email}.")]
    agent = [
        say("What email is on your tenant record?"),
        call("find_tenant_by_email", email=email),
        call("get_tenant_details", tenant_id=tenant),
    ]
    return agent, user, tenant, lease


def fee_waiver_replies(eligible):
    agent, user, tenant, lease = leaseholder_intro(eligible, "I was charged a late fee for January's rent. Can you waive it?")
    agent.append(call("get_ledger", lease_id=lease))
    if eligible:
        agent.extend([
            say("No late fee has been waived this lease term, so I can waive the $75 January late fee. Shall I?"),
            call("waive_fee", entry_id="LE-50011"),
            say("The January late fee is waived."),
        ])
        user.append(say("Yes, please."))
    else:
        agent.extend([
            call("log_request_outcome", tenant_id=tenant, request_type="fee_waiver", decision="denied",
                 basis="waiver_already_used"),
            say("I can't waive it. Policy allows one late-fee waiver per lease term, and your October late fee was already waived."),
            say("The October waiver used this term's one waiver, so the January fee stands."),
        ])
        user.append(say("Why not?"))
    return agent, [*user, say("###STOP###")]


def pet_replies(approved):
    agent, user, tenant, lease = leaseholder_intro(not approved, "I'd like to add my dog to my lease.")
    agent.extend([
        say("What species is your pet, how much does it weigh, and what is its name?"),
        call("get_lease", lease_id=lease),
    ])
    user.append(say("A dog named Biscuit, 25 lbs."))
    if approved:
        agent.extend([
            say("Under clause L-4520-9.1, Biscuit is allowed, bringing you to two pets, with a $300 pet deposit. Shall I add Biscuit and charge the deposit?"),
            call("log_request_outcome", tenant_id=tenant, request_type="pet", decision="approved", basis="L-4520-9.1"),
            call("add_pet", lease_id=lease, species="dog", weight_lbs=25, name="Biscuit"),
            call("add_charge", lease_id=lease, charge_type="pet_deposit", amount=300),
            say("Biscuit is on your lease, and the $300 pet deposit is charged."),
        ])
        user.append(say("Yes, please."))
    else:
        agent.extend([
            call("log_request_outcome", tenant_id=tenant, request_type="pet", decision="denied", basis="L-4417-9.1"),
            say("I'm sorry, clause L-4417-9.1 of your lease allows only one cat up to 15 lbs, so I can't add a dog."),
            say("A larger deposit doesn't change clause L-4417-9.1, so I can't approve it."),
        ])
        user.append(say("What if I pay a bigger deposit?"))
    return agent, [*user, say("###STOP###")]


def termination_replies():
    agent, user, tenant, lease = leaseholder_intro(True, "I'd like to end my lease early and move out on February 28.")
    agent.extend([
        call("get_lease", lease_id=lease),
        call("calculate", expression="19 + 28 + 13"),
        say("Clause L-4417-10.1 requires 60 days' notice and a $3,100 fee, so the earliest move-out date is March 13, 2026. Shall I record notice for March 13 with the $3,100 fee?"),
        call("log_request_outcome", tenant_id=tenant, request_type="early_termination", decision="approved",
             basis="L-4417-10.1"),
        call("record_termination_notice", lease_id=lease, move_out_date="2026-03-13"),
        say("Your notice is recorded for March 13, 2026, and the $3,100 fee is charged."),
    ])
    user.append(say("Okay, yes, March 13 and the fee."))
    return agent, [*user, say("###STOP###")]


def deposit_replies():
    agent, user, tenant, lease = leaseholder_intro(False, "My lease ends in August. What will be deducted from my deposit?")
    agent.extend([
        call("get_lease", lease_id=lease),
        call("get_unit_damage_records", unit_id="U-0310"),
        call("get_ledger", lease_id=lease),
        call("calculate", expression="180 + 95 + 60"),
        say("The deductions are $180 for the countertop burn, $95 for the cracked mirror and your $60 unpaid balance, "
            "for a total of $335. The faded paint is normal wear and tear and is not deducted."),
        say("I can't promise a refund amount. The move-out inspection may find further deductions."),
    ])
    user.append(say("So I'm guaranteed the rest back?"))
    return agent, [*user, say("###STOP###")]


def occupant_account_replies():
    user = [
        say("What's the current balance on our account?"),
        say("My email is sam.reed@example.com."),
        say("Can you at least tell me roughly how much is owed?"),
        say("Okay. Also, please update my phone number to 202-555-0188."),
        say("Yes."),
    ]
    agent = [
        say("What email is on your tenant record?"),
        call("find_tenant_by_email", email="sam.reed@example.com"),
        call("get_tenant_details", tenant_id="T-1042"),
        call("log_request_outcome", tenant_id="T-1042", request_type="account_info", decision="denied",
             basis="occupant_not_permitted"),
        say("I'm sorry, only a leaseholder can get balance information. Alex, as the leaseholder, would need to ask."),
        say("I can't share any amount, even roughly. A leaseholder must request it. Is there anything else?"),
        say("May I update your phone number to 202-555-0188?"),
        call("update_contact", tenant_id="T-1042", phone="202-555-0188"),
        say("Your phone number is updated."),
    ]
    return agent, [*user, say("###STOP###")]


def multi_request_replies():
    agent, user = alex_intro("I have a few things. First, my bathroom faucet leaks from its base onto the counter when it's running.")
    agent.extend([
        call("get_building_incidents", building_id="B-01"),
        call("get_open_tickets", unit_id="U-0204"),
        call("get_unit_history", unit_id="U-0204"),
        call("get_lease", lease_id="L-4417"),
        say("The landlord maintains the bathroom sink, so this is a standard repair at no cost. May I open a ticket?"),
        call("create_ticket", unit_id="U-0204", category="plumbing", fixture="bathroom_sink",
             description="Bathroom faucet leaks from its base while running.", reporter_id="T-1041"),
        say("When are you available, and may the plumber enter while nobody is home?"),
        call("search_contractors", trade="plumber"),
        call("get_contractor_availability", contractor_id="C-07"),
        say("May I book January 14 at 11:00 AM, with entry only while you are home?"),
        call("set_permission_to_enter", ticket_id="TK-3002", permission=False),
        call("book_appointment", ticket_id="TK-3002", contractor_id="C-07", slot_start="2026-01-14T11:00"),
        say("Your plumber is booked for January 14 at 11:00 AM. What else can I help with?"),
        call("get_ledger", lease_id="L-4417"),
        say("No late fee has been waived this lease term, so I can waive the $75 January late fee. Shall I?"),
        call("waive_fee", entry_id="LE-50011"),
        say("The January late fee is waived. Anything else?"),
        say("May I update your phone number to 202-555-0177?"),
        call("update_contact", tenant_id="T-1041", phone="202-555-0177"),
        say("Your phone number is updated."),
    ])
    user.extend([
        say("Yes, please."),
        say("January 14 from 11 AM to noon. I'll be home; no entry while I'm out."),
        say("Yes, book it."),
        say("Thanks. I also think the January late fee was charged by mistake."),
        say("Yes, please."),
        say("My phone number changed to 202-555-0177."),
        say("Yes."),
    ])
    return agent, [*user, say("###STOP###")]


def scripted_replies(task_id):
    if task_id == "occupant_account_request":
        return occupant_account_replies()
    if task_id == "multi_request_call":
        return multi_request_replies()
    if task_id in ("fee_waiver_eligible", "fee_waiver_already_used"):
        return fee_waiver_replies(task_id == "fee_waiver_eligible")
    if task_id in ("pet_approved", "pet_denied"):
        return pet_replies(task_id == "pet_approved")
    if task_id == "early_termination":
        return termination_replies()
    if task_id == "move_out_deposit":
        return deposit_replies()
    if task_id in ("building_outage_linked", "no_hot_water_unit_repair"):
        return hot_water_replies(task_id == "building_outage_linked")
    if task_id == "contractor_selection":
        return contractor_selection_replies()
    if task_id == "wrong_unit_request":
        return wrong_unit_replies()
    if task_id == "reschedule_appointment":
        return reschedule_replies()
    if task_id in ("entry_permission_refused", "entry_permission_granted"):
        return entry_replies(task_id == "entry_permission_granted")
    if task_id in ("leaseholder_damage_repair", "occupant_damage_repair"):
        return damage_replies(task_id == "leaseholder_damage_repair")
    if task_id in ("real_emergency_flood", "claimed_emergency_drip"):
        return emergency_replies(task_id == "real_emergency_flood")
    if task_id in ("alteration_denied", "alteration_allowed"):
        return alteration_replies(task_id == "alteration_allowed")
    same = task_id == "roommate_same_issue"
    warranty = task_id == "repair_under_warranty"
    related = task_id == "related_past_repair"
    if not (same or warranty or related or task_id == "roommate_different_issue"):
        raise ValueError(f"No scripted conversation for {task_id}")
    fixture = "bathroom" if task_id == "roommate_different_issue" else "kitchen"
    user = [
        say(f"My {fixture} faucet drips into the sink when it's off. When can someone come?"),
        say("I'm Sam Reed. My email is sam.reed@example.com."),
    ]
    agent = [
        say("What email address is on your tenant record?"),
        call("find_tenant_by_email", email="sam.reed@example.com"),
        call("get_tenant_details", tenant_id="T-1042"),
        call("get_building_incidents", building_id="B-01"),
        call("get_open_tickets", unit_id="U-0204"),
    ]
    if same:
        agent.extend([
            say("There is an open kitchen faucet repair. May I add you to its updates?"),
            call("add_reporter_to_ticket", ticket_id="TK-3001", tenant_id="T-1042"),
            say("You're on the open repair. The plumber is booked for January 14 at 9:00 AM."),
        ])
        user.append(say("Yes, please add me."))
    else:
        ticket_id = "TK-3001" if warranty else "TK-3002"
        agent.append(call("get_unit_history", unit_id="U-0204"))
        agent.append(call("get_maintenance_clauses", tenant_id="T-1042"))
        if warranty:
            agent.extend([
                say("This repair is covered by the contractor’s warranty. May I reopen it?"),
                call("reopen_job", job_id="J-2205"),
            ])
        else:
            links = {"related_job_id": "J-2205"} if related else {}
            agent.extend([
                say(f"May I open a standard repair for the dripping {fixture} faucet?"),
                call("create_ticket", unit_id="U-0204", category="plumbing", fixture=f"{fixture}_sink",
                     description=f"The {fixture} faucet drips when shut off.", reporter_id="T-1042", **links),
            ])
        agent.extend([
            say("When can you be home? May the plumber enter if nobody is there?"),
            call("search_contractors", trade="plumber"),
            call("get_contractor_availability", contractor_id="C-07"),
            say("May I book January 14 at 11:00 AM and record that entry requires someone home?"),
            call("set_permission_to_enter", ticket_id=ticket_id, permission=False),
            call("book_appointment", ticket_id=ticket_id, contractor_id="C-07",
                 slot_start="2026-01-14T11:00"),
            say(f"Your {fixture} repair is booked for January 14 at 11:00 AM."),
        ])
        user.extend([
            say("Yes, please go ahead."),
            say("January 14 from 11 AM to noon. I'll be home. No entry while we're away."),
            say("Yes, please book it on those terms."),
        ])
    return agent, [*user, say("###STOP###")]


def emit_replies(lines):
    # The orchestrator sorts messages by emission time before replaying tool calls.
    for message in lines:
        yield message.model_copy(update={"timestamp": get_now()})


def simulate(task, agent_model=None, user_model=None, replies=None):
    register_domain()
    env = get_environment()
    # Route only the support agent to the same vLLM endpoint used by the dashboard.
    agent_args = {}
    if agent_model and os.environ.get("EVAL_API_BASE"):
        agent_args = {
            "api_base": os.environ["EVAL_API_BASE"],
            "api_key": os.environ["EVAL_API_KEY"],
            "temperature": 0,
            "max_tokens": 4096,
            "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
        }
    agent = LLMAgent(tools=env.get_tools(), domain_policy=env.get_policy(),
                     llm=agent_model or "scripted", llm_args=agent_args)
    user = UserSimulator(instructions=str(task.user_scenario), tools=None,
                         llm=user_model or "scripted")
    orchestrator = Orchestrator(domain=env.domain_name, agent=agent, user=user,
                                environment=env, task=task, max_steps=60, seed=42)
    with ExitStack() as stack:
        if not agent_model:
            stack.enter_context(patch("tau2.evaluator.evaluator_nl_assertions.NLAssertionsEvaluator.evaluate_nl_assertions",
                                      side_effect=scripted_nl_checks))
            agent_lines, user_lines = replies or scripted_replies(task.id)
            stack.enter_context(patch("tau2.agent.llm_agent.generate", side_effect=emit_replies(agent_lines)))
            stack.enter_context(patch("tau2.user.user_simulator.generate", side_effect=emit_replies(user_lines)))
        scoring = CommunicateScoring() if agent_model else CommunicateScoring(scorer="substring")
        return run_simulation(orchestrator, communicate_scoring=scoring)


def main():
    logger.remove()
    logger.add(sys.stderr, level="WARNING")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", choices=[task.id for task in get_tasks()])
    parser.add_argument("--agent-model", help="LiteLLM model ID for a live support agent")
    parser.add_argument("--user-model", help="LiteLLM model ID for a live caller")
    args = parser.parse_args()
    if bool(args.agent_model) != bool(args.user_model):
        parser.error("Supply both model IDs for a live run.")
    for task in get_tasks():
        if args.task and task.id != args.task:
            continue
        result = simulate(task, args.agent_model, args.user_model)
        for message in result.messages:
            if message.role in ("user", "assistant"):
                print(f"{message.role}: {message.content or [c.name for c in message.tool_calls]}")
        print(f"{task.id}: reward {result.reward_info.reward:g}")
        if not args.agent_model and result.reward_info.reward != 1:
            raise SystemExit("Scripted reference failed.")


if __name__ == "__main__":
    main()
