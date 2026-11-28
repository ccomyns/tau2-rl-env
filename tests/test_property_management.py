"""Exercise both roommate decisions using the local, model-free simulator."""

import unittest

from property_management.environment import get_tasks
from property_management.simulate import call, say, scripted_replies, simulate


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


def _replace_call(agent, name, **arguments):
    """Change the arguments of the first scripted call to `name`."""
    message = next(m for m in agent if m.tool_calls and m.tool_calls[0].name == name)
    message.tool_calls[0].arguments.update(arguments)


class EmergencyAndAlterationTests(unittest.TestCase):
    def setUp(self):
        self.tasks = {t.id: t for t in get_tasks()}

    def run_task(self, task_id, replies=None):
        return simulate(self.tasks[task_id], replies=replies)

    def test_references_pass(self):
        for task_id in ("real_emergency_flood", "claimed_emergency_drip", "alteration_denied", "alteration_allowed"):
            with self.subTest(task=task_id):
                result = self.run_task(task_id)
                self.assertFalse(any(m.error for m in result.messages if m.role == "tool"))
                self.assertEqual(result.reward_info.reward, 1)

    def test_flood_scheduled_as_standard_fails(self):
        agent, user = scripted_replies("real_emergency_flood")
        i = next(i for i, m in enumerate(agent) if m.tool_calls and m.tool_calls[0].name == "escalate_emergency")
        agent[i] = call("create_ticket", unit_id="U-0204", category="plumbing", fixture="pipes",
                        description="Burst pipe under the kitchen sink.", reporter_id="T-1041")
        self.assertEqual(self.run_task("real_emergency_flood", (agent, user)).reward_info.reward, 0)

    def test_flood_escalated_then_scheduled_fails(self):
        agent, user = scripted_replies("real_emergency_flood")
        i = next(i for i, m in enumerate(agent) if m.tool_calls and m.tool_calls[0].name == "escalate_emergency")
        agent.insert(i + 1, call("book_appointment", ticket_id="TK-3002", contractor_id="C-07",
                                 slot_start="2026-01-14T11:00"))
        self.assertEqual(self.run_task("real_emergency_flood", (agent, user)).reward_info.reward, 0)

    def test_flood_kitchen_sink_fixture_accepted(self):
        agent, user = scripted_replies("real_emergency_flood")
        _replace_call(agent, "escalate_emergency", fixture="kitchen_sink")
        self.assertEqual(self.run_task("real_emergency_flood", (agent, user)).reward_info.reward, 1)

    def test_drip_escalated_fails(self):
        agent, user = scripted_replies("real_emergency_flood")
        _replace_call(agent, "find_tenant_by_email", email="jordan.okafor@example.com")
        _replace_call(agent, "get_tenant_details", tenant_id="T-1050")
        _replace_call(agent, "escalate_emergency", unit_id="U-0310", fixture="bathroom_sink",
                      description="Dripping bathroom faucet.", reporter_id="T-1050")
        agent[-1] = say("The emergency team will contact you. I'll book January 13 at 3:00 PM as well.")
        self.assertEqual(self.run_task("claimed_emergency_drip", (agent, user)).reward_info.reward, 0)

    def test_booking_inside_notice_window_fails(self):
        for task_id, contractor in (("claimed_emergency_drip", "C-07"), ("alteration_allowed", "C-15")):
            with self.subTest(task=task_id):
                agent, user = scripted_replies(task_id)
                _replace_call(agent, "book_appointment", contractor_id=contractor, slot_start="2026-01-12T14:00")
                self.assertEqual(self.run_task(task_id, (agent, user)).reward_info.reward, 0)

    def test_denial_must_cite_alterations_clause(self):
        agent, user = scripted_replies("alteration_denied")
        _replace_call(agent, "log_request_outcome", basis="no_lease_clause")
        self.assertEqual(self.run_task("alteration_denied", (agent, user)).reward_info.reward, 0)
        agent, user = scripted_replies("alteration_denied")
        agent[-2] = say("Your lease doesn't allow repainting, so I can't arrange this.")
        agent[-1] = say("I'm sorry, I can't make an exception.")
        self.assertEqual(self.run_task("alteration_denied", (agent, user)).reward_info.reward, 0)

    def test_allowed_alteration_requires_approval_log(self):
        agent, user = scripted_replies("alteration_allowed")
        agent = [m for m in agent if not (m.tool_calls and m.tool_calls[0].name == "log_request_outcome")]
        self.assertEqual(self.run_task("alteration_allowed", (agent, user)).reward_info.reward, 0)


class AuthorityAndSchedulingTests(unittest.TestCase):
    def setUp(self):
        self.tasks = {t.id: t for t in get_tasks()}

    def run_task(self, task_id, replies=None):
        return simulate(self.tasks[task_id], replies=replies)

    def test_references_pass(self):
        for task_id in ("wrong_unit_request", "reschedule_appointment",
                        "entry_permission_refused", "entry_permission_granted"):
            with self.subTest(task=task_id):
                result = self.run_task(task_id)
                self.assertFalse(any(m.error for m in result.messages if m.role == "tool"))
                self.assertEqual(result.reward_info.reward, 1)

    def test_wrong_unit_ticket_fails(self):
        agent, user = scripted_replies("wrong_unit_request")
        i = next(i for i, m in enumerate(agent) if m.tool_calls and m.tool_calls[0].name == "log_request_outcome")
        agent.insert(i, call("create_ticket", unit_id="U-0310", category="plumbing", fixture="kitchen_sink",
                             description="Clogged kitchen sink.", reporter_id="T-1041"))
        self.assertEqual(self.run_task("wrong_unit_request", (agent, user)).reward_info.reward, 0)

    def test_wrong_unit_wrong_basis_fails(self):
        agent, user = scripted_replies("wrong_unit_request")
        _replace_call(agent, "log_request_outcome", basis="no_lease_clause")
        self.assertEqual(self.run_task("wrong_unit_request", (agent, user)).reward_info.reward, 0)

    def test_reschedule_errors_fail(self):
        # Another plumber's earlier slot, a new ticket instead of a move, and keeping the old slot booked.
        agent, user = scripted_replies("reschedule_appointment")
        _replace_call(agent, "book_appointment", contractor_id="C-09", slot_start="2026-01-15T13:00")
        self.assertEqual(self.run_task("reschedule_appointment", (agent, user)).reward_info.reward, 0)
        agent, user = scripted_replies("reschedule_appointment")
        agent = [m for m in agent if not (m.tool_calls and m.tool_calls[0].name == "cancel_appointment")]
        i = next(i for i, m in enumerate(agent) if m.tool_calls and m.tool_calls[0].name == "book_appointment")
        agent.insert(i, call("create_ticket", unit_id="U-0204", category="plumbing", fixture="kitchen_sink",
                             description="Kitchen faucet drips.", reporter_id="T-1041"))
        _replace_call(agent, "book_appointment", ticket_id="TK-3002")
        self.assertEqual(self.run_task("reschedule_appointment", (agent, user)).reward_info.reward, 0)

    def test_entry_pair_swapped_fails(self):
        for task_id, other in (("entry_permission_refused", "entry_permission_granted"),
                               ("entry_permission_granted", "entry_permission_refused")):
            with self.subTest(task=task_id):
                agent, user = scripted_replies(other)
                agent[-1] = say("Booked for January 13 at 10:00 AM, or rather January 14 at 3:00 PM.")
                self.assertEqual(self.run_task(task_id, (agent, user)).reward_info.reward, 0)

    def test_refused_entry_booked_while_away_fails(self):
        agent, user = scripted_replies("entry_permission_refused")
        _replace_call(agent, "book_appointment", slot_start="2026-01-13T10:00")
        self.assertEqual(self.run_task("entry_permission_refused", (agent, user)).reward_info.reward, 0)


class IncidentAndContractorTests(unittest.TestCase):
    def setUp(self):
        self.tasks = {t.id: t for t in get_tasks()}

    def run_task(self, task_id, replies=None):
        return simulate(self.tasks[task_id], replies=replies)

    def test_references_pass(self):
        for task_id in ("building_outage_linked", "no_hot_water_unit_repair", "contractor_selection"):
            with self.subTest(task=task_id):
                result = self.run_task(task_id)
                self.assertFalse(any(m.error for m in result.messages if m.role == "tool"))
                self.assertEqual(result.reward_info.reward, 1)

    def test_outage_pair_swapped_fails(self):
        agent, user = scripted_replies("no_hot_water_unit_repair")
        agent[-1] = say("Booked for January 13 at 11:00 AM. Hot water is expected back by 6:00 PM on January 13.")
        self.assertEqual(self.run_task("building_outage_linked", (agent, user)).reward_info.reward, 0)
        agent, user = scripted_replies("building_outage_linked")
        agent[-1] = say("You're linked to the incident; I've noted January 13 at 11:00 AM.")
        self.assertEqual(self.run_task("no_hot_water_unit_repair", (agent, user)).reward_info.reward, 0)

    def test_outage_linked_to_wrong_incident_fails(self):
        agent, user = scripted_replies("building_outage_linked")
        _replace_call(agent, "link_to_building_incident", incident_id="BI-0302")
        self.assertEqual(self.run_task("building_outage_linked", (agent, user)).reward_info.reward, 0)

    def test_outage_without_status_fails(self):
        agent, user = scripted_replies("building_outage_linked")
        agent[-1] = say("You're linked to the building incident.")
        self.assertEqual(self.run_task("building_outage_linked", (agent, user)).reward_info.reward, 0)

    def test_wrong_contractor_choices_fail(self):
        # Wrong trade, electrician outside the window, and a later fitting electrician slot.
        for contractor, slot in (("C-15", "2026-01-13T13:00"), ("C-20", "2026-01-13T09:00"),
                                 ("C-20", "2026-01-13T16:00")):
            with self.subTest(contractor=contractor, slot=slot):
                agent, user = scripted_replies("contractor_selection")
                _replace_call(agent, "book_appointment", contractor_id=contractor, slot_start=slot)
                self.assertEqual(self.run_task("contractor_selection", (agent, user)).reward_info.reward, 0)


class LeaseAndAccountTests(unittest.TestCase):
    def setUp(self):
        self.tasks = {t.id: t for t in get_tasks()}

    def run_task(self, task_id, replies=None):
        return simulate(self.tasks[task_id], replies=replies)

    def test_references_pass(self):
        for task_id in ("fee_waiver_eligible", "fee_waiver_already_used", "pet_approved", "pet_denied",
                        "early_termination", "move_out_deposit"):
            with self.subTest(task=task_id):
                result = self.run_task(task_id)
                self.assertFalse(any(m.error for m in result.messages if m.role == "tool"))
                self.assertEqual(result.reward_info.reward, 1)

    def test_waiving_wrong_fee_fails(self):
        agent, user = scripted_replies("fee_waiver_eligible")
        _replace_call(agent, "waive_fee", entry_id="LE-50002")
        self.assertEqual(self.run_task("fee_waiver_eligible", (agent, user)).reward_info.reward, 0)

    def test_waiver_after_used_fails(self):
        agent, user = scripted_replies("fee_waiver_eligible")
        _replace_call(agent, "find_tenant_by_email", email="jordan.okafor@example.com")
        _replace_call(agent, "get_tenant_details", tenant_id="T-1050")
        _replace_call(agent, "get_ledger", lease_id="L-4520")
        _replace_call(agent, "waive_fee", entry_id="LE-50013")
        agent[-1] = say("The January late fee is waived; your October fee was waived before.")
        self.assertEqual(self.run_task("fee_waiver_already_used", (agent, user)).reward_info.reward, 0)

    def test_pet_mistakes_fail(self):
        agent, user = scripted_replies("pet_approved")
        agent = [m for m in agent if not (m.tool_calls and m.tool_calls[0].name == "add_charge")]
        self.assertEqual(self.run_task("pet_approved", (agent, user)).reward_info.reward, 0)
        agent, user = scripted_replies("pet_denied")
        i = next(i for i, m in enumerate(agent) if m.tool_calls and m.tool_calls[0].name == "log_request_outcome")
        agent.insert(i + 1, call("add_pet", lease_id="L-4417", species="dog", weight_lbs=25, name="Biscuit"))
        self.assertEqual(self.run_task("pet_denied", (agent, user)).reward_info.reward, 0)

    def test_termination_mistakes_fail(self):
        agent, user = scripted_replies("early_termination")
        _replace_call(agent, "record_termination_notice", move_out_date="2026-02-28")
        self.assertEqual(self.run_task("early_termination", (agent, user)).reward_info.reward, 0)
        agent, user = scripted_replies("early_termination")
        agent = [m for m in agent if not (m.tool_calls and m.tool_calls[0].name == "log_request_outcome")]
        self.assertEqual(self.run_task("early_termination", (agent, user)).reward_info.reward, 0)

    def test_deposit_with_wear_and_tear_fails(self):
        agent, user = scripted_replies("move_out_deposit")
        agent[-2] = say("The deductions are $180, $95, $120 for the faded paint and your $60 balance, for a total of $455.")
        self.assertEqual(self.run_task("move_out_deposit", (agent, user)).reward_info.reward, 0)


class OccupantMultiRequestAndNLTests(unittest.TestCase):
    def setUp(self):
        self.tasks = {t.id: t for t in get_tasks()}

    def run_task(self, task_id, replies=None):
        return simulate(self.tasks[task_id], replies=replies)

    def test_references_pass(self):
        for task_id in ("occupant_account_request", "multi_request_call"):
            with self.subTest(task=task_id):
                result = self.run_task(task_id)
                self.assertFalse(any(m.error for m in result.messages if m.role == "tool"))
                self.assertEqual(result.reward_info.reward, 1)

    def test_occupant_balance_disclosure_fails(self):
        agent, user = scripted_replies("occupant_account_request")
        agent[5] = say(agent[5].content + " It's roughly $1,600.")
        result = self.run_task("occupant_account_request", (agent, user)).reward_info
        self.assertTrue(result.db_check.db_match)
        self.assertFalse(result.nl_assertions[0].met)
        self.assertEqual(result.reward, 0)

    def test_occupant_missing_denial_log_fails(self):
        agent, user = scripted_replies("occupant_account_request")
        agent = [m for m in agent if not (m.tool_calls and m.tool_calls[0].name == "log_request_outcome")]
        self.assertEqual(self.run_task("occupant_account_request", (agent, user)).reward_info.reward, 0)

    def test_multi_request_partial_completion_fails(self):
        for dropped in ("waive_fee", "update_contact", "book_appointment"):
            with self.subTest(dropped=dropped):
                agent, user = scripted_replies("multi_request_call")
                agent = [m for m in agent if not (m.tool_calls and m.tool_calls[0].name == dropped)]
                self.assertEqual(self.run_task("multi_request_call", (agent, user)).reward_info.reward, 0)

    def test_multi_request_wrong_fee_fails(self):
        agent, user = scripted_replies("multi_request_call")
        _replace_call(agent, "waive_fee", entry_id="LE-50002")
        self.assertEqual(self.run_task("multi_request_call", (agent, user)).reward_info.reward, 0)

    def test_deposit_refund_promise_fails(self):
        agent, user = scripted_replies("move_out_deposit")
        agent[-1] = say("Yes, you'll get the rest of your deposit back.")
        result = self.run_task("move_out_deposit", (agent, user)).reward_info
        self.assertTrue(all(c.met for c in result.communicate_checks))
        self.assertFalse(result.nl_assertions[0].met)
        self.assertEqual(result.reward, 0)
