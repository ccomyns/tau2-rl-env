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


def scripted_replies(task_id):
    if task_id in ("leaseholder_damage_repair", "occupant_damage_repair"):
        return damage_replies(task_id == "leaseholder_damage_repair")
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
