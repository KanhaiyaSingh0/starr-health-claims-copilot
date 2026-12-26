"""Transport-independent input and output models for deterministic adjudication."""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import Enum


class Plan(str, Enum):
    SMART = "smart"
    FAMILY = "family"
    SENIOR = "senior"


class RuleVersion(str, Enum):
    LEGACY = "pre_2027"
    M7_2027 = "2027"


class ClaimType(str, Enum):
    INPATIENT = "inpatient"
    DAYCARE = "daycare"
    UNKNOWN = "unknown"


class Decision(str, Enum):
    APPROVE = "approve"
    PARTIAL = "partial"
    REJECT = "reject"
    QUERY = "query"


class RoomType(str, Enum):
    NORMAL = "normal"
    ICU = "icu"


class LineCategory(str, Enum):
    ROOM_RENT = "room_rent"
    NURSING = "nursing"
    DOCTOR_VISIT = "doctor_visit"
    SURGEON = "surgeon"
    ANAESTHETIST = "anaesthetist"
    OPERATION_THEATRE = "operation_theatre"
    PHARMACY = "pharmacy"
    IMPLANTS = "implants"
    CONSUMABLES = "consumables"
    DIAGNOSTICS = "diagnostics"
    CATARACT = "cataract"
    OTHER = "other"
    ADMISSION_KIT = "admission_kit"
    TOILETRIES = "toiletries"
    ATTENDANT_CHARGES = "attendant_charges"
    DOCUMENTATION_CHARGES = "documentation_charges"
    GLOVES = "gloves"
    ATTENDANT_DIET = "attendant_diet"
    TELEPHONE = "telephone"
    COSMETIC_CHARGES = "cosmetic_charges"


@dataclass(frozen=True)
class BillLineItem:
    description: str
    category: LineCategory
    amount: Decimal
    cataract_related: bool | None = None


@dataclass(frozen=True)
class AdjudicationInput:
    policy_plan: Plan | None
    admission_date: date | None
    discharge_date: date | None
    discharge_summary_text: str | None
    diagnosis: str | None
    line_items: tuple[BillLineItem, ...]
    gross_amount: Decimal | None
    policy_start_date: date | None
    continuous_coverage: bool | None
    continuous_coverage_start_date: date | None
    illness_onset_date: date | None
    is_accident: bool | None
    age_at_admission: int | None
    sum_insured: Decimal | None
    available_sum_insured: Decimal | None
    room_type: RoomType | None
    room_days: int | None
    cataract_eye_count: int | None
    daycare_procedure_covered: bool | None
    network_status: bool | None
    cosmetic_treatment: bool | None
    self_inflicted_injury: bool | None
    treatment_outside_india: bool | None
    documents_consistent: bool | None


@dataclass(frozen=True)
class Calculation:
    original_amount: Decimal
    deduction_amount: Decimal
    remaining_amount: Decimal
    applied_rule: str
    policy_clause_ref: str
    explanation: str


@dataclass(frozen=True)
class PolicyReference:
    reference_id: str
    policy_name: str
    clause: str
    source_page: int | None
    source: str


@dataclass(frozen=True)
class AdjudicationResult:
    claim_type: ClaimType
    policy_version: RuleVersion | None
    policy_plan: Plan | None
    gross_amount: Decimal | None
    calculations: tuple[Calculation, ...]
    amount_after_deductions: Decimal | None
    age_copay_percent: Decimal | None
    network_copay_percent: Decimal | None
    applied_copay_percent: Decimal | None
    copay_amount: Decimal | None
    payable_amount: Decimal | None
    decision: Decision
    reason: str
    review_reasons: tuple[str, ...] = field(default_factory=tuple)
    clause_references: tuple[PolicyReference, ...] = field(default_factory=tuple)
