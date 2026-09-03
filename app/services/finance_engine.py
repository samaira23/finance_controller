"""Deterministic finance calculations. No LLM involvement whatsoever.

EXPECTED_CASH = SUCCESSFUL_PAYMENT_AMOUNT - COMPLETED_REFUND_AMOUNT - FEE_AMOUNT
    (chargebacks not modeled in this MVP; formula documented per project spec)

ACTUAL_CASH depends on reconciliation mode:
  - SETTLEMENT mode: sum of COMPLETED settlement amounts
  - BANK_ENTRY mode: sum of CREDIT bank entries minus sum of DEBIT bank entries
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import List

from app.models.schemas import (
    PaymentRecord, RefundRecord, FeeRecord, SettlementRecord, BankEntryRecord,
    CashBreakdown, PaymentStatus, RefundStatus, SettlementStatus, BankEntryType,
    ReconciliationMode,
)
from app.utils.money import add, subtract, zero


def _in_period(dt: date, start: date, end: date) -> bool:
    d = dt.date() if hasattr(dt, "date") else dt
    return start <= d <= end


def calculate_gross_payments(payments: List[PaymentRecord], start: date, end: date) -> Decimal:
    total = zero()
    for p in payments:
        if p.status == PaymentStatus.SUCCESS and _in_period(p.created_at, start, end):
            total = add(total, p.amount)
    return total


def calculate_completed_refunds(refunds: List[RefundRecord], start: date, end: date) -> Decimal:
    total = zero()
    for r in refunds:
        if r.status == RefundStatus.COMPLETED and _in_period(r.created_at, start, end):
            total = add(total, r.amount)
    return total


def calculate_fees(fees: List[FeeRecord], start: date, end: date) -> Decimal:
    total = zero()
    for f in fees:
        if _in_period(f.created_at, start, end):
            total = add(total, f.amount)
    return total


def calculate_expected_cash(
    payments: List[PaymentRecord],
    refunds: List[RefundRecord],
    fees: List[FeeRecord],
    start: date,
    end: date,
) -> Decimal:
    gross = calculate_gross_payments(payments, start, end)
    ref = calculate_completed_refunds(refunds, start, end)
    fee_total = calculate_fees(fees, start, end)
    return subtract(subtract(gross, ref), fee_total)


def calculate_actual_cash(
    settlements: List[SettlementRecord],
    bank_entries: List[BankEntryRecord],
    start: date,
    end: date,
    mode: ReconciliationMode = ReconciliationMode.SETTLEMENT,
) -> Decimal:
    if mode == ReconciliationMode.SETTLEMENT:
        total = zero()
        for s in settlements:
            if s.status == SettlementStatus.COMPLETED and _in_period(s.created_at, start, end):
                total = add(total, s.amount)
        return total
    # BANK_ENTRY mode
    credit = zero()
    debit = zero()
    for b in bank_entries:
        if not _in_period(b.created_at, start, end):
            continue
        if b.entry_type == BankEntryType.CREDIT:
            credit = add(credit, b.amount)
        else:
            debit = add(debit, b.amount)
    return subtract(credit, debit)


def calculate_cash_gap(expected: Decimal, actual: Decimal) -> Decimal:
    return subtract(expected, actual)


def build_cash_breakdown(
    payments: List[PaymentRecord],
    refunds: List[RefundRecord],
    fees: List[FeeRecord],
    settlements: List[SettlementRecord],
    bank_entries: List[BankEntryRecord],
    start: date,
    end: date,
    mode: ReconciliationMode = ReconciliationMode.SETTLEMENT,
) -> CashBreakdown:
    gross = calculate_gross_payments(payments, start, end)
    ref = calculate_completed_refunds(refunds, start, end)
    fee_total = calculate_fees(fees, start, end)
    expected = calculate_expected_cash(payments, refunds, fees, start, end)
    actual = calculate_actual_cash(settlements, bank_entries, start, end, mode)
    gap = calculate_cash_gap(expected, actual)
    return CashBreakdown(
        gross_payments=gross, refunds=ref, fees=fee_total,
        expected_cash=expected, actual_cash=actual, cash_gap=gap,
    )
