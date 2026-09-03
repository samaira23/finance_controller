from datetime import date, datetime
from decimal import Decimal

import pytest

from app.models.schemas import (
    RefundRecord, FeeRecord, SettlementRecord, RefundStatus, SettlementStatus,
    VerificationStatus, ExplanationType,
)
from app.services import investigation
from app.services.evidence_verifier import AllocationLedger
from app.utils.money import to_money, add, zero


def _dt(s: str) -> datetime:
    return datetime.fromisoformat(s)


def test_fully_explained_case_leaves_zero_unexplained():
    refunds = [RefundRecord(id="RF1", payment_id="P1", amount=to_money(3000),
                             status=RefundStatus.COMPLETED, created_at=_dt("2025-01-05"))]
    settlements = [SettlementRecord(id="S1", amount=to_money(7000), status=SettlementStatus.PENDING,
                                     created_at=_dt("2025-01-06"), reference_id=None)]
    explanations = investigation.investigate_gap(
        cash_gap=to_money(10000), payments=[], refunds=refunds, fees=[],
        settlements=settlements, bank_entries=[],
        period_start=date(2025, 1, 1), period_end=date(2025, 1, 31),
        ledger=AllocationLedger(), matched_settlement_ids=set(),
    )
    explained = sum(
        (e.verified_amount for e in explanations
         if e.status in (VerificationStatus.VERIFIED, VerificationStatus.PARTIALLY_VERIFIED)),
        zero(),
    )
    unexplained = to_money(10000) - explained
    assert explained == to_money(10000)
    assert unexplained == to_money(0)
    assert not any(e.status == VerificationStatus.UNEXPLAINED for e in explanations)


def test_partially_explained_case_preserves_exact_remaining_amount():
    refunds = [RefundRecord(id="RF1", payment_id="P1", amount=to_money(1000),
                             status=RefundStatus.COMPLETED, created_at=_dt("2025-01-05"))]
    explanations = investigation.investigate_gap(
        cash_gap=to_money(4750), payments=[], refunds=refunds, fees=[],
        settlements=[], bank_entries=[],
        period_start=date(2025, 1, 1), period_end=date(2025, 1, 31),
        ledger=AllocationLedger(), matched_settlement_ids=set(),
    )
    explained = sum(
        (e.verified_amount for e in explanations
         if e.status in (VerificationStatus.VERIFIED, VerificationStatus.PARTIALLY_VERIFIED)),
        zero(),
    )
    unexplained = to_money(4750) - explained
    assert explained == to_money(1000)
    assert unexplained == to_money(3750)
    assert explained + unexplained == to_money(4750)
    unexplained_records = [e for e in explanations if e.status == VerificationStatus.UNEXPLAINED]
    assert len(unexplained_records) == 1
    assert unexplained_records[0].claimed_amount == to_money(3750)


def test_matched_case_produces_no_investigation():
    explanations = investigation.investigate_gap(
        cash_gap=to_money(0), payments=[], refunds=[], fees=[],
        settlements=[], bank_entries=[],
        period_start=date(2025, 1, 1), period_end=date(2025, 1, 31),
        ledger=AllocationLedger(), matched_settlement_ids=set(),
    )
    assert explanations == []


def test_over_receipt_produces_single_needs_review_explanation():
    explanations = investigation.build_over_receipt_explanations(to_money(2500))
    assert len(explanations) == 1
    exp = explanations[0]
    assert exp.status == VerificationStatus.NEEDS_REVIEW
    assert exp.claimed_amount == to_money(2500)
    assert exp.verified_amount == to_money(0)
    assert exp.evidence == []


def test_over_receipt_zero_amount_produces_no_explanations():
    assert investigation.build_over_receipt_explanations(to_money(0)) == []


def test_enforce_case_invariant_passes_for_consistent_values():
    investigation.enforce_case_invariant(to_money(1000), to_money(400), to_money(600))


@pytest.mark.parametrize("discrepancy,explained,unexplained", [
    (to_money(1000), to_money(-1), to_money(1001)),
    (to_money(1000), to_money(400), to_money(-1)),
    (to_money(1000), to_money(1500), to_money(-500)),
    (to_money(1000), to_money(400), to_money(700)),
])
def test_enforce_case_invariant_raises_on_violation(discrepancy, explained, unexplained):
    with pytest.raises(ValueError):
        investigation.enforce_case_invariant(discrepancy, explained, unexplained)


def test_double_counting_protection_across_two_investigation_runs_sharing_a_ledger():
    """Simulates two case runs (e.g. two overlapping periods) sharing one
    PENDING settlement worth 10000. The second run must not be able to
    reuse more than what remains after the first run consumed it."""
    shared_ledger = AllocationLedger()
    shared_settlement = SettlementRecord(
        id="SET-SHARED", amount=to_money(10000), status=SettlementStatus.PENDING,
        created_at=_dt("2025-02-04"), reference_id=None,
    )

    run1 = investigation.investigate_gap(
        cash_gap=to_money(12600), payments=[], refunds=[], fees=[],
        settlements=[shared_settlement], bank_entries=[],
        period_start=date(2025, 2, 1), period_end=date(2025, 2, 5),
        ledger=shared_ledger, matched_settlement_ids=set(),
    )
    run1_explained = sum(
        (e.verified_amount for e in run1
         if e.status in (VerificationStatus.VERIFIED, VerificationStatus.PARTIALLY_VERIFIED)),
        zero(),
    )
    assert run1_explained == to_money(10000)
    assert shared_ledger.remaining("SETTLEMENT", "SET-SHARED") == to_money(0)

    run2 = investigation.investigate_gap(
        cash_gap=to_money(5900), payments=[], refunds=[], fees=[],
        settlements=[shared_settlement], bank_entries=[],
        period_start=date(2025, 2, 3), period_end=date(2025, 2, 9),
        ledger=shared_ledger, matched_settlement_ids=set(),
    )
    rejected = [e for e in run2 if e.status == VerificationStatus.REJECTED
                and e.evidence and e.evidence[0].source_id == "SET-SHARED"]
    assert len(rejected) == 1
    run2_explained = sum(
        (e.verified_amount for e in run2
         if e.status in (VerificationStatus.VERIFIED, VerificationStatus.PARTIALLY_VERIFIED)),
        zero(),
    )
    assert run2_explained == to_money(0)
