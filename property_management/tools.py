"""Toolkit for the property management domain.

Docstrings are part of the prompt: the first paragraph becomes the tool
description and the Args section becomes the parameter descriptions in the
JSON schema the agent sees. They say what a tool does, not when to use it;
the "when" lives in policy.md.
"""

import re
from datetime import datetime
from typing import List, Literal, Optional

from .data_model import (
    BuildingIncident,
    Category,
    Clause,
    ContractorSummary,
    DamageRecord,
    Fixture,
    Job,
    Lease,
    LedgerEntry,
    LedgerSummary,
    OutcomeLog,
    Pet,
    PetSpecies,
    PropertyDB,
    RequestType,
    Slot,
    Tenant,
    TerminationNotice,
    Ticket,
    Trade,
)
from .utils import CURRENT_DATE, CURRENT_TIME
from tau2.environment.toolkit import ToolKitBase, ToolType, is_tool


def _norm(s: str) -> str:
    """Case-fold, drop punctuation and collapse whitespace for lookups."""
    s = re.sub(r"[^\w\s]", "", s.casefold())
    return re.sub(r"\s+", " ", s).strip()


class PropertyTools(ToolKitBase):
    """All the tools for the property management domain."""

    db: PropertyDB

    def __init__(self, db: PropertyDB) -> None:
        super().__init__(db)
        self._starting_db = db.model_copy(deep=True)

    def update_db(self, update_data=None):
        super().update_db(update_data)
        self._starting_db = self.db.model_copy(deep=True)

    # ------------------------------------------------------------------
    # Internal helpers (not tools)
    # ------------------------------------------------------------------

    def only_added_booked_repair(
        self, unit_id: str, fixture: Fixture, category: Category, reporter_id: str,
        contractor_id: str, slot_start: str, permission: bool, related_job_id: Optional[str] = None,
        charge_to_tenant: bool = False, approval_type: Optional[RequestType] = None,
        approval_basis: Optional[str] = None, waived_entry_id: Optional[str] = None,
        new_phone: Optional[str] = None,
    ) -> bool:
        """Evaluator-only check for a single standard repair against the initialized episode.

        With `approval_type` and `approval_basis`, the reporter's approval log must be the only log added.
        `waived_entry_id` and `new_phone` are the other changes expected in the same call.
        """
        expected = self._starting_db.model_copy(deep=True)
        if waived_entry_id is not None:
            expected.ledger[waived_entry_id].waived = True
        if new_phone is not None:
            expected.tenants[reporter_id].phone = new_phone
        if approval_type is not None:
            log_id = self._next_id("OL", expected.outcome_logs, 0)
            expected.outcome_logs[log_id] = OutcomeLog(
                log_id=log_id, tenant_id=reporter_id, request_type=approval_type,
                decision="approved", basis=approval_basis,
            )
        new_ids = self.db.tickets.keys() - expected.tickets.keys()
        if len(new_ids) != 1:
            return False
        ticket_id = new_ids.pop()
        description = self.db.tickets[ticket_id].description
        if not description.strip():
            return False
        slot = next(s for s in expected.contractors[contractor_id].slots if s.start == slot_start)
        if slot.ticket_id is not None:
            return False
        slot.ticket_id = ticket_id
        expected.tickets[ticket_id] = Ticket(
            ticket_id=ticket_id, unit_id=unit_id, fixture=fixture, category=category,
            description=description, related_job_id=related_job_id, charge_to_tenant=charge_to_tenant,
            priority="standard", status="open",
            reporter_ids=[reporter_id], created_at=CURRENT_TIME, contractor_id=contractor_id,
            appointment_start=slot.start, appointment_end=slot.end, permission_to_enter=permission,
        )
        return self.db == expected

    def only_added_emergency_ticket(
        self, unit_id: str, category: Category, fixtures: List[Fixture], reporter_id: str,
    ) -> bool:
        """Evaluator-only check that the episode's sole change is one emergency ticket.

        `fixtures` lists every fixture that fairly describes the emergency; the description is free text.
        """
        new_ids = self.db.tickets.keys() - self._starting_db.tickets.keys()
        if len(new_ids) != 1:
            return False
        ticket = self.db.tickets[next(iter(new_ids))]
        if ticket.fixture not in fixtures or not ticket.description.strip():
            return False
        expected = self._starting_db.model_copy(deep=True)
        expected.tickets[ticket.ticket_id] = Ticket(
            ticket_id=ticket.ticket_id, unit_id=unit_id, category=category, fixture=ticket.fixture,
            description=ticket.description, priority="emergency", status="open",
            reporter_ids=[reporter_id], created_at=CURRENT_TIME,
        )
        return self.db == expected

    def _next_id(self, prefix: str, table: dict, start: int) -> str:
        """Deterministic ID: one more than the highest existing number."""
        nums = [
            int(k.rsplit("-", 1)[1])
            for k in table
            if k.startswith(prefix + "-") and k.rsplit("-", 1)[1].isdigit()
        ]
        return f"{prefix}-{max(nums, default=start) + 1}"

    def _get(self, table: dict, key: str, label: str):
        if key not in table:
            raise ValueError(f"{label} {key} not found")
        return table[key]

    def _tenant(self, tenant_id: str) -> Tenant:
        return self._get(self.db.tenants, tenant_id, "Tenant")

    def _lease(self, lease_id: str) -> Lease:
        return self._get(self.db.leases, lease_id, "Lease")

    def _ticket(self, ticket_id: str) -> Ticket:
        return self._get(self.db.tickets, ticket_id, "Ticket")

    def _check_unit(self, unit_id: str) -> None:
        self._get(self.db.units, unit_id, "Unit")

    # ------------------------------------------------------------------
    # Identity
    # ------------------------------------------------------------------

    @is_tool(ToolType.READ)
    def find_tenant_by_email(self, email: str) -> str:
        """Find a tenant ID by email address.

        Args:
            email: The tenant's email, such as 'jane.doe@example.com'.

        Returns:
            The tenant ID.

        Raises:
            ValueError: If no tenant has this email.
        """
        wanted = email.strip().casefold()
        for tenant_id, tenant in self.db.tenants.items():
            if tenant.email.casefold() == wanted:
                return tenant_id
        raise ValueError("Tenant not found")

    @is_tool(ToolType.READ)
    def find_tenant_by_name_unit(
        self, first_name: str, last_name: str, building_address: str, unit_number: str
    ) -> str:
        """Find a tenant ID by full name, building address and unit number.

        Args:
            first_name: The tenant's first name.
            last_name: The tenant's last name.
            building_address: The building's street address, such as '120 Maple Street'.
            unit_number: The unit number, such as '204'.

        Returns:
            The tenant ID.

        Raises:
            ValueError: If no tenant matches all four details.
        """
        for tenant_id, t in self.db.tenants.items():
            unit = self.db.units.get(t.unit_id)
            building = self.db.buildings.get(t.building_id)
            if (
                unit is not None
                and building is not None
                and _norm(t.first_name) == _norm(first_name)
                and _norm(t.last_name) == _norm(last_name)
                and _norm(building.address) == _norm(building_address)
                and _norm(unit.unit_number) == _norm(unit_number)
            ):
                return tenant_id
        raise ValueError("Tenant not found")

    @is_tool(ToolType.READ)
    def get_tenant_details(self, tenant_id: str) -> Tenant:
        """Get a tenant's details: name, contact information, whether they are a leaseholder, and their building, unit and lease IDs.

        Args:
            tenant_id: The tenant ID, such as 'T-1042'.
        """
        return self._tenant(tenant_id)

    # ------------------------------------------------------------------
    # Lease and account (read)
    # ------------------------------------------------------------------

    @is_tool(ToolType.READ)
    def get_lease(self, lease_id: str) -> Lease:
        """Get a lease, including its dates, rent, deposit, pets and all clauses.

        Args:
            lease_id: The lease ID, such as 'L-4417'.
        """
        return self._lease(lease_id)

    @is_tool(ToolType.READ)
    def get_maintenance_clauses(self, tenant_id: str) -> List[Clause]:
        """Get the repairs, damage and entry clauses for the current lease of the tenant's linked unit.

        Args:
            tenant_id: The verified caller's tenant ID.
        """
        tenant = self._tenant(tenant_id)
        unit = self._get(self.db.units, tenant.unit_id, "Unit")
        if unit.building_id != tenant.building_id or unit.lease_id is None:
            raise ValueError("No current lease linked to the tenant's unit")
        lease = self._lease(unit.lease_id)
        if lease.unit_id != unit.unit_id:
            raise ValueError("Lease does not cover the tenant's unit")
        return [c for c in lease.clauses if c.category in {"repairs", "damage", "entry"}]

    @is_tool(ToolType.READ)
    def get_ledger(self, lease_id: str) -> LedgerSummary:
        """Get all charges, payments and fees on a lease, and the current balance. Waived fees are marked and not counted in the balance.

        Args:
            lease_id: The lease ID, such as 'L-4417'.
        """
        self._lease(lease_id)
        entries = sorted(
            (e for e in self.db.ledger.values() if e.lease_id == lease_id),
            key=lambda e: (e.date, e.entry_id),
        )
        balance = round(sum(e.amount for e in entries if not e.waived), 2)
        return LedgerSummary(lease_id=lease_id, entries=entries, balance=balance)

    @is_tool(ToolType.READ)
    def get_unit_damage_records(self, unit_id: str) -> List[DamageRecord]:
        """Get the recorded damage for a unit, with costs and whether the tenant is responsible.

        Args:
            unit_id: The unit ID, such as 'U-0204'.
        """
        self._check_unit(unit_id)
        return [r for r in self.db.damage_records.values() if r.unit_id == unit_id]

    # ------------------------------------------------------------------
    # Maintenance (read)
    # ------------------------------------------------------------------

    @is_tool(ToolType.READ)
    def get_building_incidents(self, building_id: str) -> List[BuildingIncident]:
        """Get the open building-wide incidents for a building, such as a boiler failure.

        Args:
            building_id: The building ID, such as 'B-01'.
        """
        self._get(self.db.buildings, building_id, "Building")
        return [
            i
            for i in self.db.incidents.values()
            if i.building_id == building_id and i.status == "open"
        ]

    @is_tool(ToolType.READ)
    def get_open_tickets(self, unit_id: str) -> List[Ticket]:
        """Get the open maintenance tickets for a unit, including any booked appointment.

        Args:
            unit_id: The unit ID, such as 'U-0204'.
        """
        self._check_unit(unit_id)
        return [
            t for t in self.db.tickets.values()
            if t.unit_id == unit_id and t.status == "open"
        ]

    @is_tool(ToolType.READ)
    def get_ticket(self, ticket_id: str) -> Ticket:
        """Get a maintenance ticket, including any booked appointment.

        Args:
            ticket_id: The ticket ID, such as 'TK-3001'.
        """
        return self._ticket(ticket_id)

    @is_tool(ToolType.READ)
    def get_unit_history(self, unit_id: str) -> List[Job]:
        """Get the completed repair jobs for a unit, with the fixture, contractor, completion date and warranty expiry of each.

        Args:
            unit_id: The unit ID, such as 'U-0204'.
        """
        self._check_unit(unit_id)
        jobs = [j for j in self.db.jobs.values() if j.unit_id == unit_id]
        return sorted(jobs, key=lambda j: (j.completed_on, j.job_id), reverse=True)

    @is_tool(ToolType.READ)
    def search_contractors(self, trade: Trade) -> List[ContractorSummary]:
        """List the contractors who work in a trade.

        Args:
            trade: The trade needed.
        """
        return [
            ContractorSummary(contractor_id=c.contractor_id, name=c.name, trades=c.trades)
            for c in self.db.contractors.values()
            if trade in c.trades
        ]

    @is_tool(ToolType.READ)
    def get_contractor_availability(self, contractor_id: str) -> List[Slot]:
        """List a contractor's open appointment slots from now on, earliest first.

        Args:
            contractor_id: The contractor ID, such as 'C-07'.
        """
        c = self._get(self.db.contractors, contractor_id, "Contractor")
        return sorted(
            (s for s in c.slots if s.ticket_id is None and s.start >= CURRENT_TIME),
            key=lambda s: s.start,
        )

    @is_tool(ToolType.GENERIC)
    def calculate(self, expression: str) -> str:
        """Calculate the result of a mathematical expression.

        Args:
            expression: The expression, such as '450 + 120.5'. It may contain numbers, operators (+, -, *, /), parentheses and spaces.

        Raises:
            ValueError: If the expression is invalid.
        """
        if not all(ch in "0123456789+-*/(). " for ch in expression):
            raise ValueError("Invalid characters in expression")
        return str(round(float(eval(expression, {"__builtins__": None}, {})), 2))

    # ------------------------------------------------------------------
    # Maintenance (write)
    # ------------------------------------------------------------------

    @is_tool(ToolType.WRITE)
    def create_ticket(
        self,
        unit_id: str,
        category: Category,
        fixture: Fixture,
        description: str,
        reporter_id: str,
        related_job_id: Optional[str] = None,
        charge_to_tenant: bool = False,
    ) -> Ticket:
        """Create a standard-priority maintenance ticket on a unit.

        Args:
            unit_id: The unit the work is for, such as 'U-0204'.
            category: The type of work.
            fixture: The fixture or area affected.
            description: A short description of the issue.
            reporter_id: The tenant ID of the person reporting the issue.
            related_job_id: The ID of a related past job, if any, such as 'J-2205'.
            charge_to_tenant: Whether the repair will be charged to the tenant.
        """
        self._check_unit(unit_id)
        self._tenant(reporter_id)
        if related_job_id is not None:
            self._get(self.db.jobs, related_job_id, "Job")
        ticket_id = self._next_id("TK", self.db.tickets, 3000)
        ticket = Ticket(
            ticket_id=ticket_id,
            unit_id=unit_id,
            category=category,
            fixture=fixture,
            description=description,
            priority="standard",
            status="open",
            reporter_ids=[reporter_id],
            created_at=CURRENT_TIME,
            related_job_id=related_job_id,
            charge_to_tenant=charge_to_tenant,
        )
        self.db.tickets[ticket_id] = ticket
        return ticket

    @is_tool(ToolType.WRITE)
    def escalate_emergency(
        self,
        unit_id: str,
        category: Category,
        fixture: Fixture,
        description: str,
        reporter_id: str,
    ) -> Ticket:
        """Create an emergency ticket on a unit and dispatch the emergency team, who will contact the tenant directly.

        Args:
            unit_id: The unit with the emergency, such as 'U-0204'.
            category: The type of work.
            fixture: The fixture or area affected.
            description: A short description of the emergency.
            reporter_id: The tenant ID of the person reporting it.
        """
        self._check_unit(unit_id)
        self._tenant(reporter_id)
        ticket_id = self._next_id("TK", self.db.tickets, 3000)
        ticket = Ticket(
            ticket_id=ticket_id,
            unit_id=unit_id,
            category=category,
            fixture=fixture,
            description=description,
            priority="emergency",
            status="open",
            reporter_ids=[reporter_id],
            created_at=CURRENT_TIME,
        )
        self.db.tickets[ticket_id] = ticket
        return ticket

    @is_tool(ToolType.WRITE)
    def add_reporter_to_ticket(self, ticket_id: str, tenant_id: str) -> Ticket:
        """Add a tenant as a reporter on an existing ticket, so they get its updates.

        Args:
            ticket_id: The ticket ID, such as 'TK-3001'.
            tenant_id: The tenant ID to add.
        """
        ticket = self._ticket(ticket_id)
        self._tenant(tenant_id)
        if ticket.status != "open":
            raise ValueError("Ticket is not open")
        if tenant_id in ticket.reporter_ids:
            raise ValueError("Tenant is already a reporter on this ticket")
        ticket.reporter_ids.append(tenant_id)
        return ticket

    @is_tool(ToolType.WRITE)
    def link_to_building_incident(self, incident_id: str, tenant_id: str) -> BuildingIncident:
        """Link a tenant to an open building-wide incident, so they get its updates.

        Args:
            incident_id: The incident ID, such as 'BI-0301'.
            tenant_id: The tenant ID to link.
        """
        incident = self._get(self.db.incidents, incident_id, "Incident")
        self._tenant(tenant_id)
        if incident.status != "open":
            raise ValueError("Incident is not open")
        if tenant_id in incident.linked_tenant_ids:
            raise ValueError("Tenant is already linked to this incident")
        incident.linked_tenant_ids.append(tenant_id)
        return incident

    @is_tool(ToolType.WRITE)
    def reopen_job(self, job_id: str) -> Ticket:
        """Reopen a completed job for warranty work. This reopens the job's original ticket with the same contractor; book a new appointment on that ticket if one is needed.

        Args:
            job_id: The job ID, such as 'J-2205'.
        """
        job = self._get(self.db.jobs, job_id, "Job")
        if job.status == "reopened":
            raise ValueError("Job is already reopened")
        ticket = self._ticket(job.ticket_id)
        job.status = "reopened"
        ticket.status = "open"
        ticket.contractor_id = job.contractor_id
        ticket.appointment_start = None
        ticket.appointment_end = None
        ticket.permission_to_enter = None
        ticket.charge_to_tenant = False
        return ticket

    @is_tool(ToolType.WRITE)
    def set_permission_to_enter(self, ticket_id: str, permission: bool) -> Ticket:
        """Record whether the contractor may enter the unit when no one is home.

        Args:
            ticket_id: The ticket ID, such as 'TK-3001'.
            permission: True if the tenant allows entry while no one is home, otherwise False.
        """
        ticket = self._ticket(ticket_id)
        ticket.permission_to_enter = permission
        return ticket

    @is_tool(ToolType.WRITE)
    def book_appointment(self, ticket_id: str, contractor_id: str, slot_start: str) -> Ticket:
        """Book a contractor's open slot for a ticket.

        Args:
            ticket_id: The ticket ID, such as 'TK-3001'.
            contractor_id: The contractor ID, such as 'C-07'.
            slot_start: The start of the slot, exactly as listed in the contractor's availability, such as '2026-01-14T09:00'.

        Raises:
            ValueError: If the ticket already has an appointment or the slot is not open.
        """
        ticket = self._ticket(ticket_id)
        contractor = self._get(self.db.contractors, contractor_id, "Contractor")
        if ticket.status != "open":
            raise ValueError("Ticket is not open")
        if ticket.appointment_start is not None:
            raise ValueError("Ticket already has an appointment; cancel it first")
        slot = next((s for s in contractor.slots if s.start == slot_start), None)
        if slot is None or slot.ticket_id is not None or slot.start < CURRENT_TIME:
            raise ValueError("Slot is not available")
        slot.ticket_id = ticket_id
        ticket.contractor_id = contractor_id
        ticket.appointment_start = slot.start
        ticket.appointment_end = slot.end
        return ticket

    @is_tool(ToolType.WRITE)
    def cancel_appointment(self, ticket_id: str) -> Ticket:
        """Cancel the appointment on a ticket and release the contractor's slot. The ticket stays open.

        Args:
            ticket_id: The ticket ID, such as 'TK-3001'.
        """
        ticket = self._ticket(ticket_id)
        if ticket.appointment_start is None:
            raise ValueError("Ticket has no appointment")
        contractor = self._get(self.db.contractors, ticket.contractor_id, "Contractor")
        for slot in contractor.slots:
            if slot.ticket_id == ticket_id and slot.start == ticket.appointment_start:
                slot.ticket_id = None
        ticket.appointment_start = None
        ticket.appointment_end = None
        return ticket

    # ------------------------------------------------------------------
    # Lease and account (write)
    # ------------------------------------------------------------------

    @is_tool(ToolType.WRITE)
    def add_pet(
        self, lease_id: str, species: PetSpecies, weight_lbs: float, name: Optional[str] = None
    ) -> Lease:
        """Add a pet to a lease.

        Args:
            lease_id: The lease ID, such as 'L-4417'.
            species: The pet's species.
            weight_lbs: The pet's weight in pounds.
            name: The pet's name, if given.
        """
        lease = self._lease(lease_id)
        lease.pets.append(Pet(species=species, weight_lbs=weight_lbs, name=name))
        return lease

    @is_tool(ToolType.WRITE)
    def add_charge(
        self, lease_id: str, charge_type: Literal["pet_deposit"], amount: float
    ) -> LedgerEntry:
        """Add a charge to a lease's ledger.

        Args:
            lease_id: The lease ID, such as 'L-4417'.
            charge_type: The type of charge.
            amount: The amount in dollars, such as 300.
        """
        self._lease(lease_id)
        if amount <= 0:
            raise ValueError("Amount must be positive")
        entry_id = self._next_id("LE", self.db.ledger, 50000)
        entry = LedgerEntry(
            entry_id=entry_id,
            lease_id=lease_id,
            date=CURRENT_DATE,
            type="pet_deposit",
            description="Pet deposit",
            amount=amount,
        )
        self.db.ledger[entry_id] = entry
        return entry

    @is_tool(ToolType.WRITE)
    def waive_fee(self, entry_id: str) -> LedgerEntry:
        """Waive a late fee on the ledger. The fee stays on the ledger, marked as waived.

        Args:
            entry_id: The ledger entry ID of the late fee, such as 'LE-50012'.
        """
        entry = self._get(self.db.ledger, entry_id, "Ledger entry")
        if entry.type != "late_fee":
            raise ValueError("Only late fees can be waived")
        if entry.waived:
            raise ValueError("Fee is already waived")
        entry.waived = True
        return entry

    @is_tool(ToolType.WRITE)
    def record_termination_notice(self, lease_id: str, move_out_date: str) -> Lease:
        """Record notice to end a lease early, and charge the early termination fee from the lease's termination clause.

        Args:
            lease_id: The lease ID, such as 'L-4417'.
            move_out_date: The agreed move-out date, such as '2026-03-13'.
        """
        lease = self._lease(lease_id)
        if lease.termination_notice is not None:
            raise ValueError("Notice has already been recorded for this lease")
        clause = next((c for c in lease.clauses if c.category == "termination"), None)
        if clause is None:
            raise ValueError("Lease has no termination clause")
        try:
            datetime.strptime(move_out_date, "%Y-%m-%d")
        except ValueError:
            raise ValueError("move_out_date must be YYYY-MM-DD")
        fee = float(clause.terms["fee"])
        lease.termination_notice = TerminationNotice(
            notice_date=CURRENT_DATE, move_out_date=move_out_date, fee=fee
        )
        entry_id = self._next_id("LE", self.db.ledger, 50000)
        self.db.ledger[entry_id] = LedgerEntry(
            entry_id=entry_id,
            lease_id=lease_id,
            date=CURRENT_DATE,
            type="early_termination_fee",
            description="Early termination fee",
            amount=fee,
        )
        return lease

    @is_tool(ToolType.WRITE)
    def update_contact(
        self, tenant_id: str, email: Optional[str] = None, phone: Optional[str] = None
    ) -> Tenant:
        """Update a tenant's email address, phone number, or both.

        Args:
            tenant_id: The tenant ID, such as 'T-1042'.
            email: The new email address, if changing it.
            phone: The new phone number, if changing it, such as '434-555-0182'.
        """
        tenant = self._tenant(tenant_id)
        if email is None and phone is None:
            raise ValueError("Provide an email, a phone number, or both")
        if email is not None:
            tenant.email = email
        if phone is not None:
            tenant.phone = phone
        return tenant

    # ------------------------------------------------------------------
    # Records and hand-off
    # ------------------------------------------------------------------

    @is_tool(ToolType.WRITE)
    def log_request_outcome(
        self,
        tenant_id: str,
        request_type: RequestType,
        decision: Literal["approved", "denied"],
        basis: str,
    ) -> OutcomeLog:
        """Record the decision on a caller's request.

        Args:
            tenant_id: The caller's tenant ID.
            request_type: The kind of request.
            decision: The decision.
            basis: The ID of the lease clause the decision rests on, such as 'L-4417-7.2', or a policy reason code: 'unit_not_linked', 'occupant_not_permitted', 'no_lease_clause' or 'waiver_already_used'.
        """
        self._tenant(tenant_id)
        log_id = self._next_id("OL", self.db.outcome_logs, 0)
        log = OutcomeLog(
            log_id=log_id,
            tenant_id=tenant_id,
            request_type=request_type,
            decision=decision,
            basis=basis,
        )
        self.db.outcome_logs[log_id] = log
        return log

    @is_tool(ToolType.GENERIC)
    def transfer_to_human_agents(self, summary: str) -> str:
        """Transfer the caller to a human agent, with a summary of their issue.

        Args:
            summary: A summary of the caller's issue.
        """
        return "Transfer successful"
