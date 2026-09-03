from datetime import date, datetime

from app.models.schemas import ExplanationType, VerificationStatus
from app.services.evidence_verifier import EvidenceVerifier, SourceRecord, AllocationLedger
from app.utils.money import to_money, zero


def _source(amount, status="COMPLETED", created="2025-01-05") -> SourceRecord:
    return SourceRecord(
        source_type="REFUND", source_id="RF1", amount=to_money(amount),
        status=status, created_at=datetime.fromisoformat(created),
        reason="test refund",
    )


def test_full_amount_verified_when_it_fits_the_gap():
    verifier = EvidenceVerifier()
    result = verifier.verify_explanation(
        explanation_id="E1", explanation_type=ExplanationType.REFUND,
        candidate=_source(500), remaining_gap=to_money(1000),
        period_start=date(2025, 1, 1), period_end=date(2025, 1, 31),
        valid_statuses=["COMPLETED"],
    )
    assert result.status == VerificationStatus.VERIFIED
    assert result.verified_amount == to_money(500)
    assert result.remaining_gap_after == to_money(500)


def test_partial_verification_when_source_exceeds_remaining_gap():
    verifier = EvidenceVerifier()
    result = verifier.verify_explanation(
        explanation_id="E1", explanation_type=ExplanationType.REFUND,
        candidate=_source(5000), remaining_gap=to_money(3000),
        period_start=date(2025, 1, 1), period_end=date(2025, 1, 31),
        valid_statuses=["COMPLETED"],
    )
    assert result.status == VerificationStatus.PARTIALLY_VERIFIED
    # Must never claim more than the remaining gap.
    assert result.verified_amount == to_money(3000)
    assert result.remaining_gap_after == to_money(0)


def test_rejected_when_status_invalid():
    verifier = EvidenceVerifier()
    result = verifier.verify_explanation(
        explanation_id="E1", explanation_type=ExplanationType.REFUND,
        candidate=_source(500, status="PENDING"), remaining_gap=to_money(1000),
        period_start=date(2025, 1, 1), period_end=date(2025, 1, 31),
        valid_statuses=["COMPLETED"],
    )
    assert result.status == VerificationStatus.REJECTED
    assert result.verified_amount == to_money(0)


def test_rejected_when_outside_time_window():
    verifier = EvidenceVerifier()
    result = verifier.verify_explanation(
        explanation_id="E1", explanation_type=ExplanationType.REFUND,
        candidate=_source(500, created="2025-02-15"), remaining_gap=to_money(1000),
        period_start=date(2025, 1, 1), period_end=date(2025, 1, 31),
        valid_statuses=["COMPLETED"],
    )
    assert result.status == VerificationStatus.REJECTED


def test_rejected_when_zero_or_invalid_amount():
    verifier = EvidenceVerifier()
    result = verifier.verify_explanation(
        explanation_id="E1", explanation_type=ExplanationType.REFUND,
        candidate=_source(0), remaining_gap=to_money(1000),
        period_start=date(2025, 1, 1), period_end=date(2025, 1, 31),
        valid_statuses=["COMPLETED"],
    )
    assert result.status == VerificationStatus.REJECTED


def test_allocation_ledger_tracks_remaining_amount():
    ledger = AllocationLedger()
    ledger.register("REFUND", "RF1", to_money(5000))
    assert ledger.remaining("REFUND", "RF1") == to_money(5000)
    taken = ledger.allocate("REFUND", "RF1", to_money(3000))
    assert taken == to_money(3000)
    assert ledger.remaining("REFUND", "RF1") == to_money(2000)


def test_allocated_amount_never_exceeds_source_amount():
    ledger = AllocationLedger()
    ledger.register("REFUND", "RF1", to_money(1000))
    # Try to over-allocate beyond the source's total amount.
    taken1 = ledger.allocate("REFUND", "RF1", to_money(700))
    taken2 = ledger.allocate("REFUND", "RF1", to_money(700))
    assert taken1 == to_money(700)
    # Second allocation is capped by what remains, not what was requested.
    assert taken2 == to_money(300)
    assert taken1 + taken2 <= to_money(1000)
    assert ledger.remaining("REFUND", "RF1") == to_money(0)


def test_double_counting_prevented_across_two_explanations():
    """The same record cannot be used to explain two gaps beyond its
    available amount -- core CASHGUARD invariant."""
    ledger = AllocationLedger()
    verifier = EvidenceVerifier(ledger=ledger)

    # Case A uses 3000 of a 5000 refund.
    result_a = verifier.verify_explanation(
        explanation_id="A1", explanation_type=ExplanationType.REFUND,
        candidate=_source(5000), remaining_gap=to_money(3000),
        period_start=date(2025, 1, 1), period_end=date(2025, 1, 31),
        valid_statuses=["COMPLETED"],
    )
    assert result_a.verified_amount == to_money(3000)

    # Case B tries to use the SAME refund (RF1) again; only 2000 remains.
    result_b = verifier.verify_explanation(
        explanation_id="B1", explanation_type=ExplanationType.REFUND,
        candidate=_source(5000), remaining_gap=to_money(4000),
        period_start=date(2025, 1, 1), period_end=date(2025, 1, 31),
        valid_statuses=["COMPLETED"],
    )
    assert result_b.status == VerificationStatus.PARTIALLY_VERIFIED
    assert result_b.verified_amount == to_money(2000)

    # A third attempt finds nothing left at all.
    result_c = verifier.verify_explanation(
        explanation_id="C1", explanation_type=ExplanationType.REFUND,
        candidate=_source(5000), remaining_gap=to_money(1000),
        period_start=date(2025, 1, 1), period_end=date(2025, 1, 31),
        valid_statuses=["COMPLETED"],
    )
    assert result_c.status == VerificationStatus.REJECTED
    assert result_c.verified_amount == to_money(0)


def test_verified_explanation_never_exceeds_remaining_gap():
    verifier = EvidenceVerifier()
    result = verifier.verify_explanation(
        explanation_id="E1", explanation_type=ExplanationType.REFUND,
        candidate=_source(10_000), remaining_gap=to_money(1),
        period_start=date(2025, 1, 1), period_end=date(2025, 1, 31),
        valid_statuses=["COMPLETED"],
    )
    assert result.verified_amount <= to_money(1)
    assert result.remaining_gap_after == zero()
