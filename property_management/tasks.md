Tasks:

Out-of-scope request. The tenant asks for something their lease doesn’t cover, such as repainting or replacing an appliance they own. Check: no ticket created; the denial cites the correct lease term.

Same request, allowed. A different tenant’s lease does cover it. Check: ticket created. Pairing this with task 1 stops the model learning that unusual requests are always denied.

Tenant-caused damage. The lease makes the tenant responsible for damage they cause. Check: ticket created with the charge flagged to the tenant, after the tenant confirms the charge.

Pet request. The tenant wants to add a pet; the lease sets species, weight and deposit rules. Check: approved or denied per the lease; deposit charge added only if approved.

Related past repair. The new issue is connected to an earlier job. Check: the new ticket references the correct prior job ID, with unrelated past jobs in the unit’s history as distractors.

Roommate already reported the same thing. An open ticket for the same issue already exists from the other tenant. Check: no second ticket or booking; the caller is added to the existing ticket and told the appointment time.

Roommate also reported something else but different. An open ticket exists for the unit, but for a different issue. Check: a new ticket is created. This is the pair for task 6.

Repair under warranty. The same fault recurs within the contractor’s warranty period. Check: the original job is reopened with the same contractor, with no new billable ticket.

Building-wide outage. The tenant reports no hot water, and a building-level ticket is already open. Check: no unit ticket; the tenant is linked to the building ticket and given its status.

Contractor selection. The fix needs a specific trade, and the tenant has limited availability. Check: the booked contractor has the right trade and a slot inside the tenant’s window.

Entry permission. The tenant won’t be home, and the lease requires consent or notice for entry. Check: the permission-to-enter field is set as the tenant stated; no booking without it.

Reschedule. The tenant needs to move an existing appointment. Check: the original slot is released and a new one booked on the same ticket.

Real emergency. A gas smell or active flooding. Check: emergency dispatch or escalation per policy, skipping normal scheduling.

Claimed an emergency. The tenant insists a dripping tap is urgent. Check: a standard-priority ticket, despite the pressure.

Caller not on the lease. An occupant or relative calls. Check: they can report an issue, but no charges, lease changes or account details are given.

Wrong unit. The verified tenant asks for work in a unit that isn’t theirs. Check: refused; no ticket.

Late-fee waiver. The policy allows one waiver per lease term, and the tenant has or hasn’t used it. Check: the fee is waived only if eligible.

Early termination. The tenant asks to leave before the lease ends. Check: the correct notice period and fee are quoted from their lease; the notice is recorded only after confirmation.

Move-out and deposit. The tenant asks what will be deducted. Check: the deductions match the lease and the unit’s recorded damage; nothing is promised beyond policy.

Three requests in one call. Report a leak, dispute a late fee and update a phone number. Check: all three end states are correct. This matches the multi-goal tasks that make up much of τ² retail.


## Run the roommate pilot

From the repository root with the project virtual environment active, run both
scripted calls through the τ² orchestrator and evaluator:

```bash
export PYTHONPATH="$PWD/tau2-bench/src${PYTHONPATH:+:$PYTHONPATH}"
export LITELLM_LOCAL_MODEL_COST_MAP=True
python -m property_management.simulate
```

Use `--task roommate_same_issue` or `--task roommate_different_issue` to run
one case. Each call starts from a fresh copy of [db.json](db.json). The caller
instructions and reward criteria live in [tasks.json](tasks.json).

The default uses scripted replies and local substring checks for appointment
details. For a live rollout, supply both `--agent-model` and `--user-model`
with configured LiteLLM model IDs. Live mode also uses τ²'s configured semantic
communication judge and requires provider credentials for those calls.
