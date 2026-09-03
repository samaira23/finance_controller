"""Pydantic schemas: request/response contracts and internal data shapes.

Decimal is used everywhere for money so precision survives (de)serialization.
"""
from __future__ import annotations

from datetime import datetime, date
from decimal import Decimal
from enum import Enum
from typing import List, Optional

from pydantic import BaseModel, Field, ConfigDict


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class PaymentStatus(str, Enum):
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    PENDING = "PENDING"


class RefundStatus(str, Enum):
    COMPLETED = "COMPLETED"
    PENDING = "PENDING"
    FAILED = "FAILED"


class SettlementStatus(str, Enum):
    COMPLETED = "COMPLETED"
    PENDING = "PENDING"


class BankEntryType(str, Enum):
    CREDIT = "CREDIT"
    DEBIT = "DEBIT"


class MatchType(str, Enum):
    EXACT_REFERENCE = "EXACT_REFERENCE"
    EXACT_TRANSACTION_LINK = "EXACT_TRANSACTION_LINK"
    AMOUNT_DATE_WINDOW = "AMOUNT_DATE_WINDOW"
    NET_AMOUNT_RELATIONSHIP = "NET_AMOUNT_RELATIONSHIP"


class EvidenceStrength(str, Enum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class ExplanationType(str, Enum):
    REFUND = "REFUND"
    FEE = "FEE"
    PENDING_SETTLEMENT = "PENDING_SETTLEMENT"
    UNMATCHED_SETTLEMENT = "UNMATCHED_SETTLEMENT"
    TIMING_DIFFERENCE = "TIMING_DIFFERENCE"
    OTHER = "OTHER"


class VerificationStatus(str, Enum):
    VERIFIED = "VERIFIED"
    PARTIALLY_VERIFIED = "PARTIALLY_VERIFIED"
    REJECTED = "REJECTED"
    UNEXPLAINED = "UNEXPLAINED"
    NEEDS_REVIEW = "NEEDS_REVIEW"


class DiscrepancyDirection(str, Enum):
    """MATCHED: expected == actual, no investigation needed.
    UNDER_RECEIPT: expected > actual -- the normal case investigated via
        refunds/fees/pending settlements/etc.
    OVER_RECEIPT: actual > expected -- money arrived that isn't explained by
        the expected-cash formula. The MVP does not investigate this
        direction; it is always routed to human review."""
    MATCHED = "MATCHED"
    UNDER_RECEIPT = "UNDER_RECEIPT"
    OVER_RECEIPT = "OVER_RECEIPT"


class PriorityLevel(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class ReconciliationMode(str, Enum):
    SETTLEMENT = "SETTLEMENT"
    BANK_ENTRY = "BANK_ENTRY"


# ---------------------------------------------------------------------------
# Raw record schemas (mirror the financial data model)
# ---------------------------------------------------------------------------

class PaymentRecord(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    amount: Decimal
    status: PaymentStatus
    created_at: datetime
    reference_id: Optional[str] = None


class RefundRecord(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    payment_id: str
    amount: Decimal
    status: RefundStatus
    created_at: datetime


class FeeRecord(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    payment_id: str
    amount: Decimal
    created_at: datetime


class SettlementRecord(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    amount: Decimal
    status: SettlementStatus
    created_at: datetime
    reference_id: Optional[str] = None


class BankEntryRecord(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    amount: Decimal
    entry_type: BankEntryType
    created_at: datetime
    reference_id: Optional[str] = None


# ---------------------------------------------------------------------------
# Finance engine outputs
# ---------------------------------------------------------------------------

class CashBreakdown(BaseModel):
    gross_payments: Decimal
    refunds: Decimal
    fees: Decimal
    expected_cash: Decimal
    actual_cash: Decimal
    cash_gap: Decimal


# ---------------------------------------------------------------------------
# Reconciliation
# ---------------------------------------------------------------------------

class MatchResult(BaseModel):
    match_type: MatchType
    matched_record_ids: List[str]
    amount: Decimal
    evidence_strength: EvidenceStrength
    reason: str


# ---------------------------------------------------------------------------
# Evidence / explanations
# ---------------------------------------------------------------------------

class EvidenceItem(BaseModel):
    source_type: str
    source_id: str
    amount: Decimal
    reason: str


class Explanation(BaseModel):
    explanation_id: str
    type: ExplanationType
    claimed_amount: Decimal
    verified_amount: Decimal
    status: VerificationStatus
    evidence: List[EvidenceItem]
    remaining_gap_after: Decimal


# ---------------------------------------------------------------------------
# Priority
# ---------------------------------------------------------------------------

class PriorityResult(BaseModel):
    score: int
    level: PriorityLevel
    reasons: List[str]


# ---------------------------------------------------------------------------
# Case output
# ---------------------------------------------------------------------------

class Period(BaseModel):
    start: date
    end: date


class AuditEvent(BaseModel):
    timestamp: datetime
    actor: str
    action: str
    detail: str


class InvestigationCase(BaseModel):
    case_id: str
    period: Period
    expected_cash: Decimal
    actual_cash: Decimal
    cash_gap: Decimal
    discrepancy_direction: DiscrepancyDirection
    discrepancy_amount: Decimal
    explained_amount: Decimal
    unexplained_amount: Decimal
    explanations: List[Explanation]
    priority: PriorityResult
    audit_trail: List[AuditEvent]
    summary: str


# ---------------------------------------------------------------------------
# API request/response schemas
# ---------------------------------------------------------------------------

class RunInvestigationRequest(BaseModel):
    period_start: date
    period_end: date
    reconciliation_mode: ReconciliationMode = ReconciliationMode.SETTLEMENT
    date_window_days: int = Field(default=3, ge=0, le=30)
    case_label: Optional[str] = None


class LoadSampleResponse(BaseModel):
    message: str
    payments: int
    refunds: int
    fees: int
    settlements: int
    bank_entries: int


class HealthResponse(BaseModel):
    status: str = "ok"


# ---------------------------------------------------------------------------
# Evaluation / metrics / dashboard schemas
# ---------------------------------------------------------------------------

class EvaluationRequest(BaseModel):
    num_records: int = Field(default=50, ge=10, le=2000)
    seed: int = 42


class HonestException(BaseModel):
    """One unresolved item from an evaluation run -- a payment CASHGUARD
    could not match or fully explain, stated plainly with the reason a
    human would need to look at it. Never silently dropped or resolved."""
    record_id: str
    type: str
    amount: Decimal
    reason: str


class EvaluationReport(BaseModel):
    generated_at: datetime
    batch_size: int = 0
    num_payments: int
    num_records_total: int
    match_rate: float
    verification_rate: float
    unexplained_rate: float
    false_match_rate: float
    throughput_records_per_sec: float
    total_expected_cash: Decimal
    total_actual_cash: Decimal
    total_discrepancy: Decimal
    total_explained: Decimal
    total_unexplained: Decimal
    matches_found: int
    explanation_attempts: int
    # Ground-truth validation (requirement: correct/incorrect/missed matches).
    correct_matches: int = 0
    incorrect_matches: int = 0
    missed_matches: int = 0
    match_accuracy: float = 0.0
    honest_exceptions: List[HonestException] = Field(default_factory=list)
    honest_exceptions_total_count: int = 0
    notes: List[str] = Field(default_factory=list)


class BenchmarkRequest(BaseModel):
    batch_sizes: List[int] = Field(default_factory=lambda: [50, 100, 500, 1000])
    seed: int = 42


class BenchmarkReport(BaseModel):
    generated_at: datetime
    results: List[EvaluationReport]


class PriorityBreakdown(BaseModel):
    LOW: int = 0
    MEDIUM: int = 0
    HIGH: int = 0
    CRITICAL: int = 0


class MetricsSummary(BaseModel):
    total_cases: int
    priority_breakdown: PriorityBreakdown
    total_expected_cash: Decimal = Decimal("0.00")
    total_actual_cash: Decimal = Decimal("0.00")
    total_discrepancy_amount: Decimal
    total_explained_amount: Decimal
    total_unexplained_amount: Decimal
    overall_verification_rate: float
    resolution_rate: float = 0.0
    average_priority_score: float
    critical_or_high_count: int = 0
    human_review_amount: Decimal = Decimal("0.00")
    human_review_case_count: int = 0


class DashboardResponse(BaseModel):
    metrics_summary: MetricsSummary
    top_priority_cases: List[InvestigationCase]
    latest_evaluation: Optional[EvaluationReport] = None


class HumanReviewItem(BaseModel):
    """One entry in the Human Review Queue -- a case CASHGUARD did NOT
    auto-resolve. Read-only projection of an existing InvestigationCase;
    this schema never triggers or implies any resolution action."""
    case_id: str
    period: Period
    discrepancy_direction: DiscrepancyDirection
    unexplained_amount: Decimal
    priority: PriorityResult
    reason: str


# ---------------------------------------------------------------------------
# Case export / demo schemas
# ---------------------------------------------------------------------------

class CaseExportReport(InvestigationCase):
    """Everything in InvestigationCase plus the AI provider that drove its
    investigation, extracted from the case's own audit trail -- no new
    computation, just a demo-friendly bundle for a single download."""
    ai_provider: str


class DemoScenarioInfo(BaseModel):
    name: str
    description: str
    num_runs: int


class DemoRunResult(BaseModel):
    scenario: str
    description: str
    cases: List[InvestigationCase]
