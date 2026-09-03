from datetime import datetime

from app.models.schemas import (
    PaymentRecord, RefundRecord, FeeRecord, SettlementRecord,
    PaymentStatus, RefundStatus, SettlementStatus, MatchType,
)
from app.services import reconciliation
from app.utils.money import to_money


def _dt(s: str) -> datetime:
    return datetime.fromisoformat(s)


def test_exact_reference_match():
    payments = [PaymentRecord(id="P1", amount=to_money(1000), status=PaymentStatus.SUCCESS,
                               created_at=_dt("2025-01-01"), reference_id="REF1")]
    settlements = [SettlementRecord(id="S1", amount=to_money(980), status=SettlementStatus.COMPLETED,
                                     created_at=_dt("2025-01-02"), reference_id="REF1")]
    matches = reconciliation.match_by_reference(payments, settlements)
    assert len(matches) == 1
    assert matches[0].match_type == MatchType.EXACT_REFERENCE
    assert matches[0].matched_record_ids == ["P1", "S1"]


def test_transaction_link_match_for_refund_and_fee():
    payments = [PaymentRecord(id="P1", amount=to_money(1000), status=PaymentStatus.SUCCESS,
                               created_at=_dt("2025-01-01"), reference_id="REF1")]
    refunds = [RefundRecord(id="RF1", payment_id="P1", amount=to_money(100),
                             status=RefundStatus.COMPLETED, created_at=_dt("2025-01-02"))]
    fees = [FeeRecord(id="F1", payment_id="P1", amount=to_money(20), created_at=_dt("2025-01-01"))]
    matches = reconciliation.match_by_transaction_link(payments, refunds, fees)
    types = {tuple(m.matched_record_ids) for m in matches}
    assert ("P1", "RF1") in types
    assert ("P1", "F1") in types


def test_amount_and_date_window_match_within_window():
    payments = [PaymentRecord(id="P1", amount=to_money(500), status=PaymentStatus.SUCCESS,
                               created_at=_dt("2025-01-01"), reference_id=None)]
    settlements = [SettlementRecord(id="S1", amount=to_money(500), status=SettlementStatus.COMPLETED,
                                     created_at=_dt("2025-01-03"), reference_id=None)]
    matches = reconciliation.match_by_amount_and_date_window(payments, settlements, window_days=3)
    assert len(matches) == 1
    assert matches[0].match_type == MatchType.AMOUNT_DATE_WINDOW


def test_amount_and_date_window_no_match_outside_window():
    payments = [PaymentRecord(id="P1", amount=to_money(500), status=PaymentStatus.SUCCESS,
                               created_at=_dt("2025-01-01"), reference_id=None)]
    settlements = [SettlementRecord(id="S1", amount=to_money(500), status=SettlementStatus.COMPLETED,
                                     created_at=_dt("2025-01-10"), reference_id=None)]
    matches = reconciliation.match_by_amount_and_date_window(payments, settlements, window_days=3)
    assert matches == []


def test_net_amount_relationship_match():
    payment = PaymentRecord(id="P1", amount=to_money(1000), status=PaymentStatus.SUCCESS,
                             created_at=_dt("2025-01-01"), reference_id=None)
    refunds = [RefundRecord(id="RF1", payment_id="P1", amount=to_money(100),
                             status=RefundStatus.COMPLETED, created_at=_dt("2025-01-02"))]
    fees = [FeeRecord(id="F1", payment_id="P1", amount=to_money(50), created_at=_dt("2025-01-01"))]
    # 1000 - 50 - 100 = 850
    match = reconciliation.match_by_net_amount_relationship(payment, refunds, fees, "S1", to_money(850))
    assert match is not None
    assert match.match_type == MatchType.NET_AMOUNT_RELATIONSHIP
    assert match.amount == to_money(850)
    # BUG FIX regression: the settlement id must be traceable in the match.
    assert "S1" in match.matched_record_ids


def test_net_amount_relationship_no_match_when_amount_differs():
    payment = PaymentRecord(id="P1", amount=to_money(1000), status=PaymentStatus.SUCCESS,
                             created_at=_dt("2025-01-01"), reference_id=None)
    match = reconciliation.match_by_net_amount_relationship(payment, [], [], "S1", to_money(999))
    assert match is None


def test_get_matched_settlement_ids_precomputes_set():
    payments = [PaymentRecord(id="P1", amount=to_money(500), status=PaymentStatus.SUCCESS,
                               created_at=_dt("2025-01-01"), reference_id="REF1")]
    settlements = [
        SettlementRecord(id="S1", amount=to_money(500), status=SettlementStatus.COMPLETED,
                          created_at=_dt("2025-01-02"), reference_id="REF1"),
        SettlementRecord(id="S2", amount=to_money(999), status=SettlementStatus.COMPLETED,
                          created_at=_dt("2025-01-02"), reference_id=None),
    ]
    matches = reconciliation.match_by_reference(payments, settlements)
    settlement_ids = {s.id for s in settlements}
    matched = reconciliation.get_matched_settlement_ids(matches, settlement_ids)
    assert matched == {"S1"}
    assert "S2" not in matched


def test_bulk_net_amount_matching_matches_per_pair_semantics():
    """The optimized O(P+S) bulk Level-4 matcher used by
    run_full_reconciliation must produce results identical in substance to
    calling match_by_net_amount_relationship for every (payment, settlement)
    pair -- this is a pure performance refactor, not a behavior change."""
    payments = [
        PaymentRecord(id="P1", amount=to_money(1000), status=PaymentStatus.SUCCESS,
                      created_at=_dt("2025-01-01"), reference_id=None),
        PaymentRecord(id="P2", amount=to_money(2000), status=PaymentStatus.SUCCESS,
                      created_at=_dt("2025-01-02"), reference_id=None),
    ]
    refunds = [RefundRecord(id="RF1", payment_id="P1", amount=to_money(100),
                             status=RefundStatus.COMPLETED, created_at=_dt("2025-01-02"))]
    fees = [FeeRecord(id="F1", payment_id="P1", amount=to_money(50), created_at=_dt("2025-01-01"))]
    settlements = [
        SettlementRecord(id="S1", amount=to_money(850), status=SettlementStatus.COMPLETED,
                          created_at=_dt("2025-01-03"), reference_id=None),  # matches P1 net
        SettlementRecord(id="S2", amount=to_money(2000), status=SettlementStatus.COMPLETED,
                          created_at=_dt("2025-01-03"), reference_id=None),  # matches P2 net (no fee/refund)
        SettlementRecord(id="S3", amount=to_money(9999), status=SettlementStatus.COMPLETED,
                          created_at=_dt("2025-01-03"), reference_id=None),  # matches nothing
    ]

    # Expected results via the original per-pair function, for every pair.
    expected = []
    for p in payments:
        for s in settlements:
            m = reconciliation.match_by_net_amount_relationship(p, refunds, fees, s.id, s.amount)
            if m:
                expected.append((m.matched_record_ids, m.amount))

    bulk_results = reconciliation._match_net_amount_relationship_bulk(payments, refunds, fees, settlements)
    actual = [(m.matched_record_ids, m.amount) for m in bulk_results]

    assert sorted(actual) == sorted(expected)
    assert len(actual) == 2  # P1<->S1, P2<->S2


def test_run_full_reconciliation_uses_bulk_matcher_for_level_4():
    payments = [PaymentRecord(id="P1", amount=to_money(500), status=PaymentStatus.SUCCESS,
                               created_at=_dt("2025-01-01"), reference_id=None)]
    settlements = [SettlementRecord(id="S1", amount=to_money(500), status=SettlementStatus.COMPLETED,
                                     created_at=_dt("2025-01-20"), reference_id=None)]
    # Outside the amount/date window (17 days) but net-amount matches exactly
    # with zero fees/refunds -- should still be found via Level 4.
    matches = reconciliation.run_full_reconciliation(payments, [], [], settlements, window_days=3)
    net_matches = [m for m in matches if m.match_type == MatchType.NET_AMOUNT_RELATIONSHIP]
    assert len(net_matches) == 1
    assert "S1" in net_matches[0].matched_record_ids
