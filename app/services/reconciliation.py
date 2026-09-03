"""Deterministic record matching. No AI involved.

Matching is attempted in strict priority order:
  LEVEL 1: exact reference_id match (payment <-> settlement/bank_entry)
  LEVEL 2: exact payment/transaction id relationship (refund/fee -> payment_id)
  LEVEL 3: exact amount + configurable date window
  LEVEL 4: net-amount relationship: gross - fee - refund = net expected amount
"""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Dict, List, Optional

from app.models.schemas import (
    PaymentRecord, RefundRecord, FeeRecord, SettlementRecord, BankEntryRecord,
    MatchResult, MatchType, EvidenceStrength,
)
from app.utils.money import subtract, add


def match_by_reference(
    payments: List[PaymentRecord],
    settlements: List[SettlementRecord],
) -> List[MatchResult]:
    """LEVEL 1: exact reference_id match between payment and settlement."""
    matches = []
    for p in payments:
        if not p.reference_id:
            continue
        for s in settlements:
            if s.reference_id == p.reference_id:
                matches.append(MatchResult(
                    match_type=MatchType.EXACT_REFERENCE,
                    matched_record_ids=[p.id, s.id],
                    amount=s.amount,
                    evidence_strength=EvidenceStrength.HIGH,
                    reason="Matching reference_id between payment and settlement",
                ))
    return matches


def match_by_transaction_link(
    payments: List[PaymentRecord],
    refunds: List[RefundRecord],
    fees: List[FeeRecord],
) -> List[MatchResult]:
    """LEVEL 2: exact payment_id relationship for refunds/fees."""
    matches = []
    payment_ids = {p.id for p in payments}
    for r in refunds:
        if r.payment_id in payment_ids:
            matches.append(MatchResult(
                match_type=MatchType.EXACT_TRANSACTION_LINK,
                matched_record_ids=[r.payment_id, r.id],
                amount=r.amount,
                evidence_strength=EvidenceStrength.HIGH,
                reason="Refund linked to payment via payment_id",
            ))
    for f in fees:
        if f.payment_id in payment_ids:
            matches.append(MatchResult(
                match_type=MatchType.EXACT_TRANSACTION_LINK,
                matched_record_ids=[f.payment_id, f.id],
                amount=f.amount,
                evidence_strength=EvidenceStrength.HIGH,
                reason="Fee linked to payment via payment_id",
            ))
    return matches


def match_by_amount_and_date_window(
    payments: List[PaymentRecord],
    settlements: List[SettlementRecord],
    window_days: int = 3,
) -> List[MatchResult]:
    """LEVEL 3: exact amount + configurable date window, used when no
    reference_id link exists."""
    matches = []
    already_settled_refs = {s.reference_id for s in settlements if s.reference_id}
    for p in payments:
        if p.reference_id in already_settled_refs:
            continue  # already matched at Level 1
        for s in settlements:
            if s.amount != p.amount:
                continue
            delta = abs((s.created_at - p.created_at).days)
            if delta <= window_days:
                matches.append(MatchResult(
                    match_type=MatchType.AMOUNT_DATE_WINDOW,
                    matched_record_ids=[p.id, s.id],
                    amount=s.amount,
                    evidence_strength=EvidenceStrength.MEDIUM,
                    reason=f"Amount match within {window_days}-day window",
                ))
    return matches


def match_by_net_amount_relationship(
    payment: PaymentRecord,
    refunds: List[RefundRecord],
    fees: List[FeeRecord],
    settlement_id: str,
    settlement_amount: Decimal,
) -> Optional[MatchResult]:
    """LEVEL 4: gross payment - related fee - related refund == net expected amount.

    Confirms a settlement amount is explained by payment minus its
    directly-linked fees/refunds. BUG FIX: previously this returned
    matched_record_ids without the settlement's own id, making Level 4
    matches impossible to trace back to which settlement satisfied them.
    """
    related_refunds = [r for r in refunds if r.payment_id == payment.id]
    related_fees = [f for f in fees if f.payment_id == payment.id]
    refund_total = add(*(r.amount for r in related_refunds)) if related_refunds else Decimal("0.00")
    fee_total = add(*(f.amount for f in related_fees)) if related_fees else Decimal("0.00")
    net_expected = subtract(subtract(payment.amount, fee_total), refund_total)
    if net_expected == settlement_amount:
        ids = [payment.id, settlement_id] + [r.id for r in related_refunds] + [f.id for f in related_fees]
        return MatchResult(
            match_type=MatchType.NET_AMOUNT_RELATIONSHIP,
            matched_record_ids=ids,
            amount=net_expected,
            evidence_strength=EvidenceStrength.MEDIUM,
            reason="Payment minus linked fees/refunds equals settlement amount",
        )
    return None


def get_matched_settlement_ids(matches: List[MatchResult], settlement_ids: set) -> set:
    """Precomputes the set of settlement IDs that appear in any match result,
    in a single pass, so callers don't repeat the O(matches x ids) scan."""
    matched = set()
    for m in matches:
        for rid in m.matched_record_ids:
            if rid in settlement_ids:
                matched.add(rid)
    return matched


def run_full_reconciliation(
    payments: List[PaymentRecord],
    refunds: List[RefundRecord],
    fees: List[FeeRecord],
    settlements: List[SettlementRecord],
    window_days: int = 3,
) -> List[MatchResult]:
    """Runs all levels in priority order and returns the combined match set."""
    results: List[MatchResult] = []
    results.extend(match_by_reference(payments, settlements))
    results.extend(match_by_transaction_link(payments, refunds, fees))
    results.extend(match_by_amount_and_date_window(payments, settlements, window_days))
    results.extend(_match_net_amount_relationship_bulk(payments, refunds, fees, settlements))
    return results


def _match_net_amount_relationship_bulk(
    payments: List[PaymentRecord],
    refunds: List[RefundRecord],
    fees: List[FeeRecord],
    settlements: List[SettlementRecord],
) -> List[MatchResult]:
    """LEVEL 4 for the full dataset, computed in O(P + S + R + F) instead of
    the naive O(P x S) double loop (which does not scale past a few hundred
    records -- confirmed to collapse throughput at 1000+ records). Produces
    results identical to calling match_by_net_amount_relationship(p, refunds,
    fees, s.id, s.amount) for every (payment, settlement) pair; refunds/fees
    are grouped by payment_id once, and settlements are indexed by amount
    once, so no per-pair re-filtering happens.
    """
    refunds_by_payment: Dict[str, List[RefundRecord]] = {}
    for r in refunds:
        refunds_by_payment.setdefault(r.payment_id, []).append(r)
    fees_by_payment: Dict[str, List[FeeRecord]] = {}
    for f in fees:
        fees_by_payment.setdefault(f.payment_id, []).append(f)
    settlements_by_amount: Dict[Decimal, List[SettlementRecord]] = {}
    for s in settlements:
        settlements_by_amount.setdefault(s.amount, []).append(s)

    results: List[MatchResult] = []
    for p in payments:
        related_refunds = refunds_by_payment.get(p.id, [])
        related_fees = fees_by_payment.get(p.id, [])
        refund_total = add(*(r.amount for r in related_refunds)) if related_refunds else Decimal("0.00")
        fee_total = add(*(f.amount for f in related_fees)) if related_fees else Decimal("0.00")
        net_expected = subtract(subtract(p.amount, fee_total), refund_total)
        for s in settlements_by_amount.get(net_expected, []):
            ids = [p.id, s.id] + [r.id for r in related_refunds] + [f.id for f in related_fees]
            results.append(MatchResult(
                match_type=MatchType.NET_AMOUNT_RELATIONSHIP,
                matched_record_ids=ids,
                amount=net_expected,
                evidence_strength=EvidenceStrength.MEDIUM,
                reason="Payment minus linked fees/refunds equals settlement amount",
            ))
    return results
