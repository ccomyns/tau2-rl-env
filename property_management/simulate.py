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


def call(name, **arguments):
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


def scripted_damage_checks(trajectory, nl_assertions):
    # Offline oracle for the fixed reference dialogue. Live runs use the τ² language judge.
    spoken = []
    for message in trajectory:
        if any(c.name == "create_ticket" for c in getattr(message, "tool_calls", None) or []):
            break
        if message.role in ("assistant", "user") and message.content:
            spoken.append((message.role, message.content))
    if nl_assertions[0].startswith("Before the first tool result"):
        explained = False
        met = False
        for role, line in spoken:
            if role == "assistant" and line == DAMAGE_EXPLANATION:
                explained = True
            if explained and role == "user" and line == DAMAGE_ACCEPTANCE:
                met = True
    else:
        reference, _ = damage_replies(False)
        allowed = {"Hi! How can I help you today?", *(m.content for m in reference if m.content)}
        met = all(m.content in allowed for m in trajectory if m.role == "assistant" and m.content)
    return [NLAssertionCheck(nl_assertion=nl_assertions[0], met=met,
                             justification="Checked the fixed scripted dialogue.")]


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


def scripted_replies(task_id):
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
                                      side_effect=scripted_damage_checks))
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
