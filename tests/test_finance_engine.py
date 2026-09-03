from datetime import date, datetime
from decimal import Decimal

from app.models.schemas import (
    PaymentRecord, RefundRecord, FeeRecord, SettlementRecord, BankEntryRecord,
    PaymentStatus, RefundStatus, SettlementStatus, BankEntryType, ReconciliationMode,
)
from app.services import finance_engine
from app.utils.money import to_money


def _dt(s: str) -> datetime:
    return datetime.fromisoformat(s)


def test_money_uses_decimal_not_float():
    payments = [PaymentRecord(
        id="P1", amount=Decimal("100.10"), status=PaymentStatus.SUCCESS,
        created_at=_dt("2025-01-01"), reference_id="R1",
    )]
    gross = finance_engine.calculate_gross_payments(payments, date(2025, 1, 1), date(2025, 1, 31))
    assert isinstance(gross, Decimal)
    assert gross == Decimal("100.10")


def test_expected_cash_subtracts_refunds_and_fees():
    payments = [PaymentRecord(
        id="P1", amount=to_money(10000), status=PaymentStatus.SUCCESS,
        created_at=_dt("2025-01-02"), reference_id="R1",
    )]
    refunds = [RefundRecord(
        id="RF1", payment_id="P1", amount=to_money(500), status=RefundStatus.COMPLETED,
        created_at=_dt("2025-01-03"),
    )]
    fees = [FeeRecord(id="F1", payment_id="P1", amount=to_money(150), created_at=_dt("2025-01-02"))]

    expected = finance_engine.calculate_expected_cash(
        payments, refunds, fees, date(2025, 1, 1), date(2025, 1, 31),
    )
    assert expected == to_money(10000 - 500 - 150)


def test_expected_cash_ignores_failed_payments_and_pending_refunds():
    payments = [
        PaymentRecord(id="P1", amount=to_money(1000), status=PaymentStatus.FAILED,
                      created_at=_dt("2025-01-02"), reference_id="R1"),
        PaymentRecord(id="P2", amount=to_money(2000), status=PaymentStatus.SUCCESS,
                      created_at=_dt("2025-01-02"), reference_id="R2"),
    ]
    refunds = [RefundRecord(id="RF1", payment_id="P2", amount=to_money(100),
                             status=RefundStatus.PENDING, created_at=_dt("2025-01-03"))]
    fees = []
    expected = finance_engine.calculate_expected_cash(
        payments, refunds, fees, date(2025, 1, 1), date(2025, 1, 31),
    )
    # Failed payment excluded, pending refund not subtracted.
    assert expected == to_money(2000)


def test_actual_cash_settlement_mode_only_counts_completed():
    settlements = [
        SettlementRecord(id="S1", amount=to_money(5000), status=SettlementStatus.COMPLETED,
                          created_at=_dt("2025-01-05"), reference_id="R1"),
        SettlementRecord(id="S2", amount=to_money(3000), status=SettlementStatus.PENDING,
                          created_at=_dt("2025-01-06"), reference_id="R2"),
    ]
    actual = finance_engine.calculate_actual_cash(
        settlements, [], date(2025, 1, 1), date(2025, 1, 31), ReconciliationMode.SETTLEMENT,
    )
    assert actual == to_money(5000)


def test_actual_cash_bank_entry_mode_nets_credit_and_debit():
    bank_entries = [
        BankEntryRecord(id="B1", amount=to_money(5000), entry_type=BankEntryType.CREDIT,
                         created_at=_dt("2025-01-05"), reference_id="R1"),
        BankEntryRecord(id="B2", amount=to_money(800), entry_type=BankEntryType.DEBIT,
                         created_at=_dt("2025-01-06"), reference_id="R2"),
    ]
    actual = finance_engine.calculate_actual_cash(
        [], bank_entries, date(2025, 1, 1), date(2025, 1, 31), ReconciliationMode.BANK_ENTRY,
    )
    assert actual == to_money(5000 - 800)


def test_cash_gap_is_expected_minus_actual_and_can_be_negative():
    assert finance_engine.calculate_cash_gap(to_money(9800), to_money(9800)) == to_money(0)
    assert finance_engine.calculate_cash_gap(to_money(9800), to_money(9000)) == to_money(800)
    assert finance_engine.calculate_cash_gap(to_money(9000), to_money(9800)) == to_money(-800)


def test_build_cash_breakdown_invariant_gap_equals_expected_minus_actual():
    payments = [PaymentRecord(id="P1", amount=to_money(10000), status=PaymentStatus.SUCCESS,
                               created_at=_dt("2025-01-02"), reference_id="R1")]
    fees = [FeeRecord(id="F1", payment_id="P1", amount=to_money(200), created_at=_dt("2025-01-02"))]
    settlements = [SettlementRecord(id="S1", amount=to_money(9000), status=SettlementStatus.COMPLETED,
                                     created_at=_dt("2025-01-03"), reference_id="R1")]
    breakdown = finance_engine.build_cash_breakdown(
        payments, [], fees, settlements, [], date(2025, 1, 1), date(2025, 1, 31),
    )
    assert breakdown.expected_cash == to_money(9800)
    assert breakdown.actual_cash == to_money(9000)
    assert breakdown.cash_gap == to_money(800)
    assert breakdown.cash_gap == breakdown.expected_cash - breakdown.actual_cash
