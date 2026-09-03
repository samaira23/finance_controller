"""FastAPI routes. Thin wrappers only -- all financial logic lives in
app/services/*. Routes never compute money themselves."""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Dict, List, Optional

from fastapi import APIRouter, HTTPException, Response

from app.models.schemas import (
    RunInvestigationRequest, LoadSampleResponse, HealthResponse,
    InvestigationCase, Period, AuditEvent, ExplanationType, VerificationStatus,
    DiscrepancyDirection, EvaluationRequest, EvaluationReport, MetricsSummary,
    PriorityBreakdown, DashboardResponse, CaseExportReport, DemoScenarioInfo, DemoRunResult,
    PriorityLevel, HumanReviewItem, BenchmarkRequest, BenchmarkReport,
)
from app.repositories.financial_repository import get_session, FinancialRepository, init_db
from app.services import ingestion, finance_engine, reconciliation, investigation, priority_engine, explanation
from app.services import metrics as metrics_service
from app.services.demo_scenarios import DEMO_SCENARIOS
from app.services.evidence_verifier import AllocationLedger
from app.utils.money import add, subtract, zero

router = APIRouter()

# In-memory case store. This remains the live working set for the process
# (fast, simple, exactly what the original design used) -- but every
# successful investigation is now ALSO persisted to SQLite (see
# `_persist_case_state` and `load_persisted_state` below), so a server
# restart rehydrates these dicts instead of starting empty. Persistence is
# an additive durability layer; it does not change how requests are served
# while the process is running.
_CASE_STORE: Dict[str, InvestigationCase] = {}
_CASE_LABEL_COUNTS: Dict[str, int] = {}

# Idempotency index: case_key -> case_id. Re-running /investigations/run with
# the same (case_label, period_start, period_end, reconciliation_mode) tuple
# returns the previously computed case as-is instead of re-running the
# investigation and re-allocating evidence a second time.
_CASE_BY_KEY: Dict[str, str] = {}

# The allocation ledger is intentionally PERSISTENT across investigation runs
# (not reset per-request, and shared across all case keys). This is what
# makes double-counting protection meaningful across cases: a source record
# (e.g. a pending settlement) that has already been allocated to explain one
# case's gap cannot be reused by a later, different case beyond whatever
# amount remains. It is now also written through to SQLite after every run
# (see `_persist_case_state`), and reset when sample data is reloaded so
# demos start from a clean slate.
_ALLOCATION_LEDGER = AllocationLedger()

# Cache of the most recent synthetic-data evaluation report (see
# POST /evaluation/run). Independent of the case store / allocation ledger.
# Deliberately NOT persisted to SQLite: evaluations are reproducible from
# their (num_records, seed) inputs alone, so re-running is cheap and the
# extra durability isn't worth the complexity.
_LAST_EVALUATION: Optional[EvaluationReport] = None
_LAST_BENCHMARK: Optional[BenchmarkReport] = None

# Most recent evaluation reports, newest first, capped -- lightweight,
# in-memory "evaluation history" (requirement: keep it simple).
_EVALUATION_HISTORY: List[EvaluationReport] = []
_MAX_EVALUATION_HISTORY = 20


def _build_case_key(request: RunInvestigationRequest) -> str:
    label = request.case_label or "default"
    return f"{label}|{request.period_start.isoformat()}|{request.period_end.isoformat()}|{request.reconciliation_mode.value}"


def _record_evaluation(report: EvaluationReport) -> None:
    global _LAST_EVALUATION
    _LAST_EVALUATION = report
    _EVALUATION_HISTORY.insert(0, report)
    del _EVALUATION_HISTORY[_MAX_EVALUATION_HISTORY:]


def _persist_case_state(case: InvestigationCase, case_key: str, label: str) -> None:
    """Writes the case, the full allocation ledger, and the label's
    occurrence count to SQLite right after they're computed. Best-effort:
    if persistence fails for any reason, the in-memory result (already
    returned to the caller) is unaffected -- durability is a bonus on top
    of the working in-memory state, never a precondition for serving a
    request."""
    session = get_session()
    try:
        repo = FinancialRepository(session)
        repo.save_case(
            case_id=case.case_id, case_key=case_key, label=label,
            priority_score=case.priority.score, data_json=case.model_dump_json(),
            created_at=datetime.now(timezone.utc),
        )
        ledger_entries = [
            (source_type, source_id, _ALLOCATION_LEDGER.totals[(source_type, source_id)],
             _ALLOCATION_LEDGER.allocated.get((source_type, source_id), zero()))
            for (source_type, source_id) in _ALLOCATION_LEDGER.totals
        ]
        repo.save_ledger_entries(ledger_entries)
        repo.set_label_count(label, _CASE_LABEL_COUNTS.get(label, 0))
    finally:
        session.close()


def load_persisted_state() -> None:
    """Rehydrates the in-memory case store, idempotency index, allocation
    ledger, and label counters from SQLite. Called once at app startup
    (see app/main.py's lifespan, after init_db()) so a server restart does
    not erase prior investigation results. Safe to call multiple times."""
    global _CASE_STORE, _CASE_BY_KEY, _ALLOCATION_LEDGER, _CASE_LABEL_COUNTS
    session = get_session()
    try:
        repo = FinancialRepository(session)
        cases: Dict[str, InvestigationCase] = {}
        by_key: Dict[str, str] = {}
        for case_id, case_key, data_json in repo.get_all_cases_raw():
            try:
                cases[case_id] = InvestigationCase.model_validate_json(data_json)
                by_key[case_key] = case_id
            except Exception:
                continue  # skip any corrupted row rather than failing startup

        ledger = AllocationLedger()
        for source_type, source_id, total, allocated in repo.get_ledger_entries():
            key = (source_type, source_id)
            ledger.totals[key] = total
            ledger.allocated[key] = allocated

        label_counts = dict(repo.get_all_label_counts())
    finally:
        session.close()

    _CASE_STORE = cases
    _CASE_BY_KEY = by_key
    _ALLOCATION_LEDGER = ledger
    _CASE_LABEL_COUNTS = label_counts


@router.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    return HealthResponse()


@router.post("/data/load-sample", response_model=LoadSampleResponse)
def load_sample_data() -> LoadSampleResponse:
    init_db()
    try:
        payments, refunds, fees, settlements, bank_entries = ingestion.load_all_sample_data()
    except ingestion.IngestionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    session = get_session()
    try:
        repo = FinancialRepository(session)
        repo.clear_all()
        repo.bulk_load_payments(payments)
        repo.bulk_load_refunds(refunds)
        repo.bulk_load_fees(fees)
        repo.bulk_load_settlements(settlements)
        repo.bulk_load_bank_entries(bank_entries)
        repo.clear_investigation_state()
    finally:
        session.close()

    global _ALLOCATION_LEDGER, _CASE_STORE, _CASE_LABEL_COUNTS, _CASE_BY_KEY
    _ALLOCATION_LEDGER = AllocationLedger()
    _CASE_STORE = {}
    _CASE_LABEL_COUNTS = {}
    _CASE_BY_KEY = {}

    return LoadSampleResponse(
        message="Sample data loaded",
        payments=len(payments), refunds=len(refunds), fees=len(fees),
        settlements=len(settlements), bank_entries=len(bank_entries),
    )


@router.post("/investigations/run", response_model=InvestigationCase)
def run_investigation(request: RunInvestigationRequest) -> InvestigationCase:
    # Idempotency: replaying the same case (same label + period + mode)
    # returns the existing result untouched -- no re-investigation, no
    # additional evidence allocated from the shared ledger.
    case_key = _build_case_key(request)
    existing_case_id = _CASE_BY_KEY.get(case_key)
    if existing_case_id is not None:
        return _CASE_STORE[existing_case_id]

    session = get_session()
    try:
        repo = FinancialRepository(session)
        payments = repo.get_payments()
        refunds = repo.get_refunds()
        fees = repo.get_fees()
        settlements = repo.get_settlements()
        bank_entries = repo.get_bank_entries()
    finally:
        session.close()

    if not payments and not settlements:
        raise HTTPException(
            status_code=400,
            detail="No financial data loaded. Call POST /data/load-sample first.",
        )

    audit_trail: List[AuditEvent] = []
    now = datetime.now(timezone.utc)

    breakdown = finance_engine.build_cash_breakdown(
        payments, refunds, fees, settlements, bank_entries,
        request.period_start, request.period_end, request.reconciliation_mode,
    )
    audit_trail.append(AuditEvent(
        timestamp=now, actor="finance_engine", action="CALCULATE_CASH_GAP",
        detail=f"expected={breakdown.expected_cash} actual={breakdown.actual_cash} gap={breakdown.cash_gap}",
    ))

    matches = reconciliation.run_full_reconciliation(
        payments, refunds, fees, settlements, request.date_window_days,
    )
    settlement_ids = {s.id for s in settlements}
    matched_settlement_ids = reconciliation.get_matched_settlement_ids(matches, settlement_ids)
    audit_trail.append(AuditEvent(
        timestamp=now, actor="reconciliation_engine", action="RUN_MATCHING",
        detail=f"{len(matches)} match(es) found across 4 levels",
    ))

    # Discrepancy direction gates what gets investigated.
    #   MATCHED (gap == 0): nothing to investigate.
    #   UNDER_RECEIPT (expected > actual): normal investigation flow.
    #   OVER_RECEIPT (actual > expected): never auto-investigated; routed
    #     straight to human review.
    provider = explanation.get_default_provider()
    audit_trail.append(AuditEvent(
        timestamp=now, actor="system", action="SELECT_AI_PROVIDER",
        detail=f"provider={provider.name} "
               f"(CASHGUARD_LLM_PROVIDER={os.environ.get('CASHGUARD_LLM_PROVIDER', 'rule_based')})",
    ))

    raw_gap = breakdown.cash_gap
    if raw_gap == zero():
        direction = DiscrepancyDirection.MATCHED
        discrepancy_amount = zero()
        explanations = []
    elif raw_gap > zero():
        direction = DiscrepancyDirection.UNDER_RECEIPT
        discrepancy_amount = raw_gap
        explanations = investigation.investigate_gap(
            cash_gap=discrepancy_amount,
            payments=payments, refunds=refunds, fees=fees,
            settlements=settlements, bank_entries=bank_entries,
            period_start=request.period_start, period_end=request.period_end,
            ledger=_ALLOCATION_LEDGER, matched_settlement_ids=matched_settlement_ids,
            provider=provider, audit_sink=audit_trail,
        )
    else:
        direction = DiscrepancyDirection.OVER_RECEIPT
        discrepancy_amount = subtract(zero(), raw_gap)  # abs(raw_gap), non-negative
        explanations = investigation.build_over_receipt_explanations(discrepancy_amount)

    audit_trail.append(AuditEvent(
        timestamp=now, actor="investigation_engine",
        action="INVESTIGATE_GAP" if direction == DiscrepancyDirection.UNDER_RECEIPT else "SKIP_INVESTIGATION",
        detail=f"direction={direction.value} discrepancy_amount={discrepancy_amount} "
               f"{len(explanations)} explanation attempt(s) generated",
    ))

    explained_amount = zero()
    for e in explanations:
        if e.status in (VerificationStatus.VERIFIED, VerificationStatus.PARTIALLY_VERIFIED):
            explained_amount = add(explained_amount, e.verified_amount)
    unexplained_amount = subtract(discrepancy_amount, explained_amount)

    try:
        investigation.enforce_case_invariant(discrepancy_amount, explained_amount, unexplained_amount)
    except ValueError as exc:
        raise HTTPException(status_code=500, detail=f"Internal invariant check failed: {exc}") from exc

    label = request.case_label or "default"
    prior_occurrences = _CASE_LABEL_COUNTS.get(label, 0)
    _CASE_LABEL_COUNTS[label] = prior_occurrences + 1

    priority = priority_engine.calculate_priority(
        cash_gap=discrepancy_amount,
        unexplained_amount=unexplained_amount,
        explanations=explanations,
        period_end=request.period_end,
        evaluation_date=now.date(),
        prior_occurrences=prior_occurrences,
    )
    audit_trail.append(AuditEvent(
        timestamp=now, actor="priority_engine", action="SCORE_CASE",
        detail=f"score={priority.score} level={priority.level.value}",
    ))

    summary = provider.summarize_verified_case({
        "cash_gap": str(discrepancy_amount),
        "explained_amount": str(explained_amount),
        "unexplained_amount": str(unexplained_amount),
        "explanations": [
            {
                "type": e.type.value,
                "status": e.status.value,
                "verified_amount": str(e.verified_amount),
                "evidence": [
                    {"source_id": ev.source_id} for ev in e.evidence
                ] or [{"source_id": "N/A"}],
            }
            for e in explanations
        ],
    })
    audit_trail.append(AuditEvent(
        timestamp=now, actor=f"ai_provider:{provider.name}", action="SUMMARIZE_CASE",
        detail="Summary generated from verified evidence only",
    ))

    case_id = f"CG-{str(uuid.uuid4())[:8].upper()}"
    case = InvestigationCase(
        case_id=case_id,
        period=Period(start=request.period_start, end=request.period_end),
        expected_cash=breakdown.expected_cash,
        actual_cash=breakdown.actual_cash,
        cash_gap=breakdown.cash_gap,
        discrepancy_direction=direction,
        discrepancy_amount=discrepancy_amount,
        explained_amount=explained_amount,
        unexplained_amount=unexplained_amount,
        explanations=explanations,
        priority=priority,
        audit_trail=audit_trail,
        summary=summary,
    )
    _CASE_STORE[case_id] = case
    _CASE_BY_KEY[case_key] = case_id
    _persist_case_state(case, case_key, label)
    return case


def _build_review_reason(case: InvestigationCase) -> str:
    """Plain-English explanation of why automatic resolution stopped and
    what evidence was missing -- never resolves anything, purely
    descriptive of the deterministic engine's own findings."""
    if case.discrepancy_direction == DiscrepancyDirection.OVER_RECEIPT:
        return (
            "Actual cash exceeds expected cash (OVER_RECEIPT). This direction is never "
            "auto-investigated -- a human must confirm the source of the extra funds."
        )
    tried_types = sorted({
        e.type.value for e in case.explanations if e.type != ExplanationType.OTHER
    })
    rejected = [e for e in case.explanations if e.status == VerificationStatus.REJECTED]
    parts = []
    if tried_types:
        parts.append(f"Investigated: {', '.join(tried_types)}")
    if rejected:
        parts.append(
            f"{len(rejected)} candidate record(s) rejected (wrong status, outside the "
            f"period window, or already allocated to another case)"
        )
    parts.append(f"{case.unexplained_amount} remains with no verifiable evidence")
    return "; ".join(parts) + "."


# NOTE: registered BEFORE /investigations/{case_id} -- FastAPI/Starlette
# matches routes in registration order, and a literal path segment like
# "queue" would otherwise be swallowed by the {case_id} path parameter.
@router.get("/investigations/queue", response_model=List[HumanReviewItem])
def get_human_review_queue() -> List[HumanReviewItem]:
    """Human Review Queue: every case CASHGUARD did NOT fully auto-resolve
    -- unexplained_amount > 0, or OVER_RECEIPT (always routed to a human).
    Read-only: this endpoint never modifies or resolves a case, it only
    lists what still needs a person to look at it, sorted by priority."""
    items = [
        HumanReviewItem(
            case_id=c.case_id, period=c.period, discrepancy_direction=c.discrepancy_direction,
            unexplained_amount=c.unexplained_amount, priority=c.priority,
            reason=_build_review_reason(c),
        )
        for c in _CASE_STORE.values()
        if c.unexplained_amount > zero() or c.discrepancy_direction == DiscrepancyDirection.OVER_RECEIPT
    ]
    return sorted(items, key=lambda i: i.priority.score, reverse=True)


@router.get("/investigations/{case_id}", response_model=InvestigationCase)
def get_investigation(case_id: str) -> InvestigationCase:
    case = _CASE_STORE.get(case_id)
    if not case:
        raise HTTPException(status_code=404, detail=f"Case {case_id} not found")
    return case


@router.get("/investigations/{case_id}/audit-trail", response_model=List[AuditEvent])
def get_investigation_audit_trail(case_id: str) -> List[AuditEvent]:
    """Full audit trail for one case -- every deterministic engine step and
    every AI provider decision (including fallbacks), in order."""
    case = _CASE_STORE.get(case_id)
    if not case:
        raise HTTPException(status_code=404, detail=f"Case {case_id} not found")
    return case.audit_trail


def _extract_ai_provider(audit_trail: List[AuditEvent]) -> str:
    for event in audit_trail:
        if event.action == "SELECT_AI_PROVIDER" and "provider=" in event.detail:
            return event.detail.split("provider=", 1)[1].split(" ", 1)[0]
    return "unknown"


@router.get("/investigations/{case_id}/export", response_model=CaseExportReport)
def export_investigation(case_id: str, response: Response) -> CaseExportReport:
    """Downloadable JSON bundle: case details, explanations, evidence,
    priority, AI provider, and audit trail -- all fields already present on
    the stored case, no new computation."""
    case = _CASE_STORE.get(case_id)
    if not case:
        raise HTTPException(status_code=404, detail=f"Case {case_id} not found")
    response.headers["Content-Disposition"] = f'attachment; filename="{case_id}_report.json"'
    return CaseExportReport(
        **case.model_dump(), ai_provider=_extract_ai_provider(case.audit_trail),
    )


@router.get("/investigations", response_model=List[InvestigationCase])
def list_investigations() -> List[InvestigationCase]:
    return sorted(_CASE_STORE.values(), key=lambda c: c.priority.score, reverse=True)


@router.post("/evaluation/run", response_model=EvaluationReport)
def run_evaluation(request: EvaluationRequest) -> EvaluationReport:
    """Generates a fresh, reproducible synthetic dataset (default 50+
    records) and runs the real deterministic pipeline over it, reporting
    match rate, verification rate, unexplained rate, false-match rate
    (checked against independently-generated ground truth), and
    throughput. Does not touch the live case store or its allocation
    ledger."""
    report = metrics_service.run_evaluation(num_payments=request.num_records, seed=request.seed)
    _record_evaluation(report)
    return report


@router.get("/evaluation/latest", response_model=EvaluationReport)
def get_latest_evaluation() -> EvaluationReport:
    if _LAST_EVALUATION is None:
        raise HTTPException(
            status_code=404,
            detail="No evaluation has been run yet. Call POST /evaluation/run first.",
        )
    return _LAST_EVALUATION


@router.get("/evaluation/history", response_model=List[EvaluationReport])
def get_evaluation_history() -> List[EvaluationReport]:
    """Most recent evaluation runs, newest first (capped, in-memory only --
    evaluations are cheaply reproducible from their num_records/seed, so
    this is a convenience view, not a system of record)."""
    return _EVALUATION_HISTORY


@router.post("/evaluation/benchmark", response_model=BenchmarkReport)
def run_evaluation_benchmark(request: BenchmarkRequest) -> BenchmarkReport:
    """Runs the evaluation pipeline once per requested batch size (default
    50/100/500/1000) so accuracy and throughput can be compared side by
    side as data volume grows. Each run is also recorded into the regular
    evaluation history."""
    global _LAST_BENCHMARK
    sizes = request.batch_sizes[:6]  # keep a single request bounded
    results = []
    for size in sizes:
        clamped = max(10, min(2000, size))
        report = metrics_service.run_evaluation(num_payments=clamped, seed=request.seed)
        _record_evaluation(report)
        results.append(report)
    benchmark = BenchmarkReport(generated_at=datetime.now(timezone.utc), results=results)
    _LAST_BENCHMARK = benchmark
    return benchmark


@router.get("/evaluation/benchmark/latest", response_model=BenchmarkReport)
def get_latest_benchmark() -> BenchmarkReport:
    if _LAST_BENCHMARK is None:
        raise HTTPException(
            status_code=404,
            detail="No benchmark has been run yet. Call POST /evaluation/benchmark first.",
        )
    return _LAST_BENCHMARK


def _compute_metrics_summary() -> MetricsSummary:
    cases = list(_CASE_STORE.values())
    breakdown = PriorityBreakdown()
    total_expected = zero()
    total_actual = zero()
    total_discrepancy = zero()
    total_explained = zero()
    total_unexplained = zero()
    critical_or_high = 0
    human_review_amount = zero()
    human_review_case_count = 0
    all_explanations = []
    for c in cases:
        current = getattr(breakdown, c.priority.level.value)
        setattr(breakdown, c.priority.level.value, current + 1)
        total_expected = add(total_expected, c.expected_cash)
        total_actual = add(total_actual, c.actual_cash)
        total_discrepancy = add(total_discrepancy, c.discrepancy_amount)
        total_explained = add(total_explained, c.explained_amount)
        total_unexplained = add(total_unexplained, c.unexplained_amount)
        all_explanations.extend(c.explanations)
        if c.priority.level in (PriorityLevel.HIGH, PriorityLevel.CRITICAL):
            critical_or_high += 1
        if c.unexplained_amount > zero() or c.discrepancy_direction == DiscrepancyDirection.OVER_RECEIPT:
            human_review_amount = add(human_review_amount, c.unexplained_amount)
            human_review_case_count += 1

    verification_rate = metrics_service.calculate_verification_rate(all_explanations)
    avg_score = (sum(c.priority.score for c in cases) / len(cases)) if cases else 0.0
    resolution_rate = (float(total_explained) / float(total_discrepancy)) if total_discrepancy > zero() else 0.0

    return MetricsSummary(
        total_cases=len(cases),
        priority_breakdown=breakdown,
        total_expected_cash=total_expected,
        total_actual_cash=total_actual,
        total_discrepancy_amount=total_discrepancy,
        total_explained_amount=total_explained,
        total_unexplained_amount=total_unexplained,
        overall_verification_rate=round(verification_rate, 4),
        resolution_rate=round(resolution_rate, 4),
        average_priority_score=round(avg_score, 2),
        critical_or_high_count=critical_or_high,
        human_review_amount=human_review_amount,
        human_review_case_count=human_review_case_count,
    )


@router.get("/metrics/summary", response_model=MetricsSummary)
def get_metrics_summary() -> MetricsSummary:
    """Aggregate stats across every case currently in the (in-process) case
    store -- priority breakdown, totals, and overall verification rate."""
    return _compute_metrics_summary()


@router.get("/dashboard", response_model=DashboardResponse)
def get_dashboard() -> DashboardResponse:
    """Single payload for a demo dashboard: live case metrics, the top 5
    highest-priority cases, and the latest synthetic-data evaluation
    report (if one has been run)."""
    summary = _compute_metrics_summary()
    top_cases = sorted(_CASE_STORE.values(), key=lambda c: c.priority.score, reverse=True)[:5]
    return DashboardResponse(
        metrics_summary=summary, top_priority_cases=top_cases, latest_evaluation=_LAST_EVALUATION,
    )


@router.get("/demo/scenarios", response_model=List[DemoScenarioInfo])
def list_demo_scenarios() -> List[DemoScenarioInfo]:
    """Lists predefined demo scenarios a frontend can offer as one-click
    buttons. Each maps to real period(s) over the existing sample dataset."""
    return [
        DemoScenarioInfo(name=s.name, description=s.description, num_runs=len(s.runs))
        for s in DEMO_SCENARIOS.values()
    ]


@router.post("/demo/run/{scenario_name}", response_model=DemoRunResult)
def run_demo_scenario(scenario_name: str) -> DemoRunResult:
    """Runs a predefined scenario by replaying it through the exact same
    /investigations/run logic (called directly, not duplicated). Ensures
    sample data is loaded first, but only if the DB is currently empty --
    it never wipes cases/ledger state from an in-progress session."""
    scenario = DEMO_SCENARIOS.get(scenario_name)
    if not scenario:
        raise HTTPException(
            status_code=404,
            detail=f"Unknown demo scenario '{scenario_name}'. See GET /demo/scenarios.",
        )

    session = get_session()
    try:
        repo = FinancialRepository(session)
        has_data = bool(repo.get_payments())
    finally:
        session.close()
    if not has_data:
        load_sample_data()

    cases = [
        run_investigation(RunInvestigationRequest(
            period_start=run.period_start, period_end=run.period_end, case_label=run.case_label,
        ))
        for run in scenario.runs
    ]
    return DemoRunResult(scenario=scenario.name, description=scenario.description, cases=cases)
