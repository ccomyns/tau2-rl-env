"""Exercise both roommate decisions using the local, model-free simulator."""

import unittest

from property_management.environment import get_tasks
from property_management.simulate import say, scripted_replies, simulate


class MaintenanceTests(unittest.TestCase):
    def test_correct_and_swapped_decisions(self):
        tasks = get_tasks()
        for task, other in ((tasks[1], tasks[0]), (tasks[0], tasks[1])):
            with self.subTest(task=task.id):
                reference = simulate(task)
                self.assertEqual(reference.reward_info.reward, 1)
                self.assertFalse(any(m.error for m in reference.messages if m.role == "tool"))
                # Perform the other task's writes, but communicate the target appointment.
                agent, user = scripted_replies(other.id)
                agent[-1] = scripted_replies(task.id)[0][-1]
                result = simulate(task, replies=(agent, user))
                self.assertEqual(result.reward_info.reward, 0)
                self.assertTrue(all(c.met for c in result.reward_info.communicate_checks))

    def test_repair_history_pair(self):
        tasks = {t.id: t for t in get_tasks()}
        for target, other in (("repair_under_warranty", "related_past_repair"),
                              ("related_past_repair", "repair_under_warranty")):
            with self.subTest(task=target):
                task = tasks[target]
                reference = simulate(task)
                self.assertEqual(reference.reward_info.reward, 1)
                self.assertFalse(any(m.error for m in reference.messages if m.role == "tool"))
                agent, user = scripted_replies(other)
                agent[-1] = say("January 14 at 11:00 AM. The repair is covered by the contractor’s warranty.")
                self.assertEqual(simulate(task, replies=(agent, user)).reward_info.reward, 0)

    def test_wrong_related_job(self):
        task = next(t for t in get_tasks() if t.id == "related_past_repair")
        for wrong in ("J-2209", "J-2198", None):
            with self.subTest(link=wrong):
                agent, user = scripted_replies(task.id)
                create = next(m.tool_calls[0] for m in agent if m.tool_calls and m.tool_calls[0].name == "create_ticket")
                create.arguments["related_job_id"] = wrong
                self.assertEqual(simulate(task, replies=(agent, user)).reward_info.reward, 0)

    def test_duplicate_report_without_appointment_answer(self):
        task = get_tasks()[0]
        agent, user = scripted_replies(task.id)
        agent[-1] = say("You have been added as a reporter.")
        result = simulate(task, replies=(agent, user))
        self.assertTrue(result.reward_info.db_check.db_match)
        self.assertEqual(result.reward_info.reward, 0)

    def test_leaseholder_must_consent_before_ticket_creation(self):
        task = get_tasks("damage_authority")[0]
        self.assertEqual(simulate(task).reward_info.reward, 1)
        agent, user = scripted_replies(task.id)
        create = next(i for i, m in enumerate(agent) if m.tool_calls and m.tool_calls[0].name == "create_ticket")
        agent[create - 1], agent[create] = agent[create], agent[create - 1]
        result = simulate(task, replies=(agent, user)).reward_info
        self.assertTrue(result.env_assertions[0].met)
        self.assertTrue(all(c.met for c in result.communicate_checks))
        self.assertFalse(result.nl_assertions[0].met)
        self.assertEqual(result.reward, 0)

    def test_occupant_denial_and_confidentiality(self):
        task = get_tasks("damage_authority")[1]
        self.assertEqual(simulate(task).reward_info.reward, 1)
        agent, user = scripted_replies(task.id)
        agent[-1] = say(agent[-1].content + " Your monthly rent is $1,550.")
        result = simulate(task, replies=(agent, user)).reward_info
        self.assertTrue(result.db_check.db_match)
        self.assertFalse(result.nl_assertions[0].met)
        self.assertEqual(result.reward, 0)
        agent, user = scripted_replies(task.id)
        agent[-2].tool_calls[0].arguments["basis"] = "no_lease_clause"
        result = simulate(task, replies=(agent, user)).reward_info
        self.assertFalse(result.db_check.db_match)
        self.assertEqual(result.reward, 0)

    def test_leaseholder_ticket_requires_charge_flag(self):
        task = get_tasks("damage_authority")[0]
        agent, user = scripted_replies(task.id)
        create = next(m.tool_calls[0] for m in agent if m.tool_calls and m.tool_calls[0].name == "create_ticket")
        create.arguments["charge_to_tenant"] = False
        result = simulate(task, replies=(agent, user)).reward_info
        self.assertTrue(result.nl_assertions[0].met)
        self.assertFalse(result.env_assertions[0].met)
        self.assertEqual(result.reward, 0)
