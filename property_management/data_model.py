"""Data models for the property management domain."""

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from tau2.environment.db import DB

# ---------------------------------------------------------------------------
# Fixed vocabularies. These become enums in the tool schemas, and the
# "same issue" / warranty / related-job rules in the policy match on them.
# ---------------------------------------------------------------------------

Category = Literal[
    "plumbing", "electrical", "hvac", "appliance", "pest", "locks_doors", "general"
]

Fixture = Literal[
    # plumbing
    "kitchen_sink", "bathroom_sink", "toilet", "shower_tub", "water_heater",
    "garbage_disposal", "pipes",
    # appliances
    "refrigerator", "stove_oven", "dishwasher", "microwave", "washer", "dryer",
    # hvac
    "furnace", "air_conditioner", "thermostat", "radiator",
    # electrical
    "outlet", "light_fixture", "circuit_breaker", "smoke_detector",
    # doors, windows, surfaces
    "entry_door", "interior_door", "window", "walls", "ceiling", "floor", "cabinets",
    # whole-unit issues such as pests
    "whole_unit",
]

Trade = Literal[
    "plumber", "electrician", "hvac", "appliance_repair", "pest_control",
    "locksmith", "handyman",
]

ClauseCategory = Literal[
    "repairs", "alterations", "damage", "pets", "entry", "termination", "deposit"
]

PetSpecies = Literal["dog", "cat", "rabbit", "bird", "fish", "reptile", "rodent"]

LedgerEntryType = Literal[
    "rent", "payment", "late_fee", "pet_deposit", "damage_charge",
    "early_termination_fee",
]

RequestType = Literal[
    "repair", "alteration", "pet", "fee_waiver", "early_termination",
    "account_info", "lease_change", "contact_update",
]


# ---------------------------------------------------------------------------
# People and places
# ---------------------------------------------------------------------------


class Building(BaseModel):
    building_id: str = Field(description="Unique building ID, such as 'B-01'")
    address: str = Field(description="Street address, such as '120 Maple Street'")
    unit_ids: List[str] = Field(description="Units in this building")


class Unit(BaseModel):
    unit_id: str = Field(description="Unique unit ID, such as 'U-0204'")
    building_id: str
    unit_number: str = Field(description="Unit number as tenants know it, such as '204'")
    lease_id: Optional[str] = Field(description="The current lease, if the unit is let")


class Tenant(BaseModel):
    tenant_id: str = Field(description="Unique tenant ID, such as 'T-1042'")
    first_name: str
    last_name: str
    email: str
    phone: str
    on_lease: bool = Field(description="True for a leaseholder, False for an occupant")
    building_id: str
    unit_id: str
    lease_id: Optional[str] = Field(
        description="The lease this tenant holds; None for occupants"
    )


# ---------------------------------------------------------------------------
# Leases
# ---------------------------------------------------------------------------


class Clause(BaseModel):
    """One lease clause.

    `terms` holds the structured values the grader and task generators use;
    `text` is rendered from `terms` and is what a human would read. Expected
    keys of `terms` by category:

    - repairs: landlord_maintains: list[Fixture], tenant_responsible: list[Fixture]
    - alterations: allowed_work: list[str]  (e.g. ["repaint", "appliance_replacement"])
    - damage: tenant_pays_for_caused_damage: bool
    - pets: allowed_species: list[PetSpecies], max_weight_lbs: float,
            max_pets: int, deposit_per_pet: float
    - entry: type: "consent" | "notice", notice_hours: int
    - termination: notice_days: int, fee: float
    - deposit: deductible: list[str]
    """

    clause_id: str = Field(description="Clause ID, such as 'L-4417-7.2'")
    category: ClauseCategory
    text: str
    terms: Dict[str, Any] = Field(default_factory=dict)


class Pet(BaseModel):
    species: PetSpecies
    weight_lbs: float
    name: Optional[str] = None


class TerminationNotice(BaseModel):
    notice_date: str = Field(description="Date the notice was recorded, YYYY-MM-DD")
    move_out_date: str = Field(description="Agreed move-out date, YYYY-MM-DD")
    fee: float


class Lease(BaseModel):
    lease_id: str = Field(description="Unique lease ID, such as 'L-4417'")
    unit_id: str
    leaseholder_ids: List[str]
    start_date: str = Field(description="YYYY-MM-DD")
    end_date: str = Field(description="YYYY-MM-DD")
    monthly_rent: float
    security_deposit: float
    pets: List[Pet] = Field(default_factory=list)
    clauses: List[Clause] = Field(default_factory=list)
    termination_notice: Optional[TerminationNotice] = None


# ---------------------------------------------------------------------------
# Maintenance
# ---------------------------------------------------------------------------


class Ticket(BaseModel):
    ticket_id: str = Field(description="Unique ticket ID, such as 'TK-3001'")
    unit_id: str
    category: Category
    fixture: Fixture
    description: str
    priority: Literal["standard", "emergency"]
    status: Literal["open", "closed"]
    reporter_ids: List[str]
    created_at: str = Field(description="YYYY-MM-DDTHH:MM")
    related_job_id: Optional[str] = None
    charge_to_tenant: bool = False
    permission_to_enter: Optional[bool] = Field(
        default=None, description="None until the tenant has been asked"
    )
    contractor_id: Optional[str] = None
    appointment_start: Optional[str] = Field(default=None, description="YYYY-MM-DDTHH:MM")
    appointment_end: Optional[str] = Field(default=None, description="YYYY-MM-DDTHH:MM")


class Job(BaseModel):
    """A completed piece of contractor work, kept in the unit's history."""

    job_id: str = Field(description="Unique job ID, such as 'J-2205'")
    ticket_id: str = Field(description="The ticket this job was done for")
    unit_id: str
    contractor_id: str
    category: Category
    fixture: Fixture
    description: str
    completed_on: str = Field(description="YYYY-MM-DD")
    warranty_days: int
    warranty_expires_on: str = Field(description="completed_on + warranty_days, YYYY-MM-DD")
    status: Literal["completed", "reopened"] = "completed"


class BuildingIncident(BaseModel):
    incident_id: str = Field(description="Unique incident ID, such as 'BI-0301'")
    building_id: str
    category: Category
    description: str = Field(description="What is affected, such as 'No hot water: boiler failure'")
    status: Literal["open", "resolved"]
    status_note: str = Field(description="Latest status update shared with tenants")
    linked_tenant_ids: List[str] = Field(default_factory=list)


class Slot(BaseModel):
    start: str = Field(description="YYYY-MM-DDTHH:MM")
    end: str = Field(description="YYYY-MM-DDTHH:MM")
    ticket_id: Optional[str] = Field(default=None, description="Set when booked")


class Contractor(BaseModel):
    contractor_id: str = Field(description="Unique contractor ID, such as 'C-07'")
    name: str
    trades: List[Trade]
    slots: List[Slot] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Money and records
# ---------------------------------------------------------------------------


class LedgerEntry(BaseModel):
    entry_id: str = Field(description="Unique ledger entry ID, such as 'LE-50012'")
    lease_id: str
    date: str = Field(description="YYYY-MM-DD")
    type: LedgerEntryType
    description: str
    amount: float = Field(description="Positive for charges, negative for payments")
    waived: bool = False


class DamageRecord(BaseModel):
    record_id: str = Field(description="Unique record ID, such as 'DR-0091'")
    unit_id: str
    description: str
    cost: float
    tenant_responsible: bool
    recorded_on: str = Field(description="YYYY-MM-DD")


class OutcomeLog(BaseModel):
    log_id: str
    tenant_id: str
    request_type: RequestType
    decision: Literal["approved", "denied"]
    basis: str = Field(description="Lease clause ID or policy reason code")


# ---------------------------------------------------------------------------
# Tool return shapes that are not stored entities
# ---------------------------------------------------------------------------


class ContractorSummary(BaseModel):
    contractor_id: str
    name: str
    trades: List[Trade]


class LedgerSummary(BaseModel):
    lease_id: str
    entries: List[LedgerEntry]
    balance: float = Field(description="Sum of all entries that are not waived")


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------


class PropertyDB(DB):
    """All property management data, keyed by ID."""

    buildings: Dict[str, Building] = Field(default_factory=dict)
    units: Dict[str, Unit] = Field(default_factory=dict)
    tenants: Dict[str, Tenant] = Field(default_factory=dict)
    leases: Dict[str, Lease] = Field(default_factory=dict)
    tickets: Dict[str, Ticket] = Field(default_factory=dict)
    jobs: Dict[str, Job] = Field(default_factory=dict)
    incidents: Dict[str, BuildingIncident] = Field(default_factory=dict)
    contractors: Dict[str, Contractor] = Field(default_factory=dict)
    ledger: Dict[str, LedgerEntry] = Field(default_factory=dict)
    damage_records: Dict[str, DamageRecord] = Field(default_factory=dict)
    outcome_logs: Dict[str, OutcomeLog] = Field(default_factory=dict)

    def get_statistics(self) -> dict[str, Any]:
        return {name: len(getattr(self, name)) for name in type(self).model_fields}
