"""Discrepancy investigation engine.

For a given cash gap, an LLMProvider (RuleBasedProvider by default) is
consulted, once per iteration, to choose which explanation TYPE to try
next -- refunds, fees, pending settlements, etc. The provider only
influences ORDER; every candidate it points at is still run through
`EvidenceVerifier`, the sole deterministic authority on whether any money
gets counted as explained. Every AI decision (including fallbacks) and
every verification result is appended to `audit_sink` when provided, so
the full investigation is auditable end to end.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional

from app.models.schemas import (
    PaymentRecord, RefundRecord, FeeRecord, SettlementRecord, BankEntryRecord,
    Explanation, ExplanationType, RefundStatus, SettlementStatus, VerificationStatus,
    AuditEvent,
)
from app.services.evidence_verifier import EvidenceVerifier, SourceRecord, AllocationLedger
from app.services.explanation import LLMProvider, RuleBasedProvider
from app.utils.money import zero, add, is_positive

# Fixed default investigation order, per project spec. This remains the
# fallback/reference ordering; an LLMProvider may reorder or skip steps
# within it, but can never introduce a step outside it.
INVESTIGATION_ORDER = [
    ExplanationType.REFUND,
    ExplanationType.FEE,
    ExplanationType.PENDING_SETTLEMENT,
    ExplanationType.UNMATCHED_SETTLEMENT,
    ExplanationType.TIMING_DIFFERENCE,
    ExplanationType.OTHER,
]


def _candidates_for_type(
    explanation_type: ExplanationType,
    refunds: List[RefundRecord],
    fees: List[FeeRecord],
    settlements: List[SettlementRecord],
    matched_settlement_ids: set,
) -> List[SourceRecord]:
    if explanation_type == ExplanationType.REFUND:
        return [SourceRecord(
            source_type="REFUND", source_id=r.id, amount=r.amount,
            status=r.status.value, created_at=r.created_at,
            reason="Completed refund reduces expected cash but may not be reflected in actual cash yet",
        ) for r in refunds if r.status == RefundStatus.COMPLETED]

    if explanation_type == ExplanationType.FEE:
        return [SourceRecord(
            source_type="FEE", source_id=f.id, amount=f.amount,
            status="CHARGED", created_at=f.created_at,
            reason="Fee deducted from gross payment amount",
        ) for f in fees]

    if explanation_type == ExplanationType.PENDING_SETTLEMENT:
        return [SourceRecord(
            source_type="SETTLEMENT", source_id=s.id, amount=s.amount,
            status=s.status.value, created_at=s.created_at,
            reason="Settlement is pending and has not yet reached the bank",
        ) for s in settlements if s.status == SettlementStatus.PENDING]

    if explanation_type == ExplanationType.UNMATCHED_SETTLEMENT:
        return [SourceRecord(
            source_type="SETTLEMENT", source_id=s.id, amount=s.amount,
            status=s.status.value, created_at=s.created_at,
            reason="Completed settlement not yet matched to a bank entry",
        ) for s in settlements
            if s.status == SettlementStatus.COMPLETED and s.id not in matched_settlement_ids]

    return []


def _summarize_candidates(
    candidates_by_type: Dict[ExplanationType, List[SourceRecord]],
    ledger: AllocationLedger,
) -> Dict[str, Dict[str, Any]]:
    """Deterministic, AGGREGATE-ONLY summary (candidate count + total
    remaining-available amount) per explanation type. No record ids or
    individual amounts are included -- this is the only view of the data an
    LLM provider ever receives."""
    summary: Dict[str, Dict[str, Any]] = {}
    for etype, candidates in candidates_by_type.items():
        total_available = zero()
        count = 0
        for c in candidates:
            ledger.register(c.source_type, c.source_id, c.amount)
            remaining = ledger.remaining(c.source_type, c.source_id)
            if is_positive(remaining):
                total_available = add(total_available, remaining)
                count += 1
        summary[etype.value] = {"candidate_count": count, "total_available": str(total_available)}
    return summary


def _log(audit_sink: Optional[List[AuditEvent]], actor: str, action: str, detail: str) -> None:
    if audit_sink is not None:
        audit_sink.append(AuditEvent(
            timestamp=datetime.now(timezone.utc), actor=actor, action=action, detail=detail,
        ))


def investigate_gap(
    cash_gap: Decimal,
    payments: List[PaymentRecord],
    refunds: List[RefundRecord],
    fees: List[FeeRecord],
    settlements: List[SettlementRecord],
    bank_entries: List[BankEntryRecord],
    period_start: date,
    period_end: date,
    ledger: AllocationLedger,
    matched_settlement_ids: set,
    provider: Optional[LLMProvider] = None,
    audit_sink: Optional[List[AuditEvent]] = None,
) -> List[Explanation]:
    """Investigates a single cash gap, returning the ordered list of
    explanations produced (accepted or rejected). `provider` defaults to
    RuleBasedProvider so behavior is unchanged when no AI provider is
    supplied."""
    provider = provider or RuleBasedProvider()
    verifier = EvidenceVerifier(ledger=ledger)
    explanations: List[Explanation] = []

    remaining_gap = cash_gap
    if not is_positive(remaining_gap):
        return explanations

    valid_statuses_by_type = {
        ExplanationType.REFUND: [RefundStatus.COMPLETED.value],
        ExplanationType.FEE: ["CHARGED"],
        ExplanationType.PENDING_SETTLEMENT: [SettlementStatus.PENDING.value],
        ExplanationType.UNMATCHED_SETTLEMENT: [SettlementStatus.COMPLETED.value],
    }

    tried_types: List[ExplanationType] = []
    counter = 0

    # Bounded by len(INVESTIGATION_ORDER): each iteration either commits a
    # new type to `tried_types` or breaks, so this can never loop forever
    # even if a provider misbehaves.
    for _ in range(len(INVESTIGATION_ORDER)):
        if not is_positive(remaining_gap):
            break

        candidates_by_type = {
            etype: _candidates_for_type(etype, refunds, fees, settlements, matched_settlement_ids)
            for etype in INVESTIGATION_ORDER if etype not in tried_types
        }
        candidate_summary = _summarize_candidates(candidates_by_type, ledger)

        context = {
            "remaining_gap": str(remaining_gap),
            "all_steps": INVESTIGATION_ORDER,
            "tried_types": tried_types,
            "candidate_summary": candidate_summary,
        }
        decision = provider.decide_next_step(context)

        _log(
            audit_sink,
            actor=f"ai_provider:{decision.provider_name}",
            action="CHOOSE_NEXT_STEP_FALLBACK" if decision.used_fallback else "CHOOSE_NEXT_STEP",
            detail=(
                f"step={decision.chosen_step.value if decision.chosen_step else 'NONE'} "
                f"confidence={decision.confidence:.2f} reasoning={decision.reasoning}"
            ),
        )

        step = decision.chosen_step
        if step is None or step in tried_types:
            break
        tried_types.append(step)

        for candidate in candidates_by_type.get(step, []):
            if not is_positive(remaining_gap):
                break
            counter += 1
            explanation_id = f"EXP-{counter:03d}"
            result = verifier.verify_explanation(
                explanation_id=explanation_id,
                explanation_type=step,
                candidate=candidate,
                remaining_gap=remaining_gap,
                period_start=period_start,
                period_end=period_end,
                valid_statuses=valid_statuses_by_type.get(step, []),
            )
            explanations.append(result)
            remaining_gap = result.remaining_gap_after

            _log(
                audit_sink, actor="evidence_verifier", action="VERIFY_EXPLANATION",
                detail=(
                    f"{explanation_id} type={step.value} "
                    f"source={result.evidence[0].source_id if result.evidence else 'N/A'} "
                    f"status={result.status.value} verified_amount={result.verified_amount} "
                    f"remaining_gap_after={result.remaining_gap_after}"
                ),
            )

    # If every investigation step has been tried and a positive gap remains,
    # record it explicitly as UNEXPLAINED so the case output is transparent
    # about what still requires human review. No evidence is fabricated.
    if is_positive(remaining_gap):
        counter += 1
        explanations.append(Explanation(
            explanation_id=f"EXP-{counter:03d}",
            type=ExplanationType.OTHER,
            claimed_amount=remaining_gap,
            verified_amount=zero(),
            status=VerificationStatus.UNEXPLAINED,
            evidence=[],
            remaining_gap_after=remaining_gap,
        ))
        _log(
            audit_sink, actor="investigation_engine", action="MARK_UNEXPLAINED",
            detail=f"remaining_gap={remaining_gap} could not be explained by any investigation step",
        )

    return explanations


def build_over_receipt_explanations(discrepancy_amount: Decimal) -> List[Explanation]:
    """OVER_RECEIPT (actual > expected) is never auto-investigated in the
    MVP -- extra, unexplained money is a fraud/data-error signal that must
    go to a human, not be matched against refunds/fees/settlements. Returns
    a single NEEDS_REVIEW explanation carrying the full amount."""
    if not is_positive(discrepancy_amount):
        return []
    return [Explanation(
        explanation_id="EXP-001",
        type=ExplanationType.OTHER,
        claimed_amount=discrepancy_amount,
        verified_amount=zero(),
        status=VerificationStatus.NEEDS_REVIEW,
        evidence=[],
        remaining_gap_after=discrepancy_amount,
    )]


def enforce_case_invariant(
    discrepancy_amount: Decimal, explained_amount: Decimal, unexplained_amount: Decimal,
) -> None:
    """Defensive check. Should never fail if the engine is correct -- raises
    ValueError instead of silently returning an inconsistent case."""
    if explained_amount < zero():
        raise ValueError(f"Invariant violated: explained_amount is negative ({explained_amount})")
    if unexplained_amount < zero():
        raise ValueError(f"Invariant violated: unexplained_amount is negative ({unexplained_amount})")
    if explained_amount > discrepancy_amount:
        raise ValueError(
            f"Invariant violated: explained_amount ({explained_amount}) exceeds "
            f"discrepancy_amount ({discrepancy_amount})"
        )
    if explained_amount + unexplained_amount != discrepancy_amount:
        raise ValueError(
            "Invariant violated: discrepancy_amount != explained_amount + unexplained_amount "
            f"({discrepancy_amount} != {explained_amount} + {unexplained_amount})"
        )
