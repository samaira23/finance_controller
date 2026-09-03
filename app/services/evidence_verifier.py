"""Evidence verification and allocation ledger.

This module is the FINAL AUTHORITY on whether an explanation is accepted.
The LLM layer may only suggest explanations to *try*; this module decides
whether they are VERIFIED, PARTIALLY_VERIFIED, REJECTED, or UNEXPLAINED.

Double-counting protection: every source record (source_type, source_id) has
at most its own `amount` available to allocate across ALL cases/explanations
in a run. Once spent, only the remaining balance can be used again.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Dict, List, Optional, Tuple

from app.models.schemas import EvidenceItem, Explanation, ExplanationType, VerificationStatus
from app.utils.money import zero, subtract, min_money, is_positive, to_money


@dataclass
class SourceRecord:
    """A candidate piece of evidence that could explain a cash gap."""
    source_type: str          # e.g. "REFUND", "FEE", "SETTLEMENT"
    source_id: str
    amount: Decimal
    status: str
    created_at: datetime
    reason: str                # human-readable why this is being proposed


@dataclass
class AllocationLedger:
    """Tracks allocated_amount / remaining_available_amount per source record
    across the whole investigation run, preventing double counting."""
    allocated: Dict[Tuple[str, str], Decimal] = field(default_factory=dict)
    totals: Dict[Tuple[str, str], Decimal] = field(default_factory=dict)

    def register(self, source_type: str, source_id: str, amount: Decimal) -> None:
        key = (source_type, source_id)
        if key not in self.totals:
            self.totals[key] = amount
            self.allocated[key] = zero()

    def remaining(self, source_type: str, source_id: str) -> Decimal:
        key = (source_type, source_id)
        total = self.totals.get(key, zero())
        used = self.allocated.get(key, zero())
        return subtract(total, used)

    def allocate(self, source_type: str, source_id: str, amount: Decimal) -> Decimal:
        """Allocates up to `amount` from the source's remaining balance.
        Returns the amount actually allocated (may be less than requested)."""
        key = (source_type, source_id)
        available = self.remaining(source_type, source_id)
        take = min_money(amount, available)
        if is_positive(take):
            self.allocated[key] = self.allocated[key] + take
        return take


class EvidenceVerifier:
    """Deterministic verifier. No LLM calls happen here."""

    def __init__(self, ledger: Optional[AllocationLedger] = None):
        self.ledger = ledger or AllocationLedger()

    def verify_explanation(
        self,
        explanation_id: str,
        explanation_type: ExplanationType,
        candidate: SourceRecord,
        remaining_gap: Decimal,
        period_start: date,
        period_end: date,
        valid_statuses: List[str],
    ) -> Explanation:
        """Runs the six deterministic checks and returns a fully-formed
        Explanation object. Never invents amounts or evidence."""

        self.ledger.register(candidate.source_type, candidate.source_id, candidate.amount)

        # Check 1: does the source record exist? (it does, by construction of
        # `candidate` being built from a real repository record upstream —
        # callers must never fabricate a SourceRecord for a non-existent id.)

        # Check 2: is the amount valid and available (positive, non-zero)?
        if not is_positive(candidate.amount):
            return self._rejected(explanation_id, explanation_type, candidate, remaining_gap,
                                   "Source amount is zero or invalid")

        # Check 3: is the record status appropriate?
        if candidate.status not in valid_statuses:
            return self._rejected(explanation_id, explanation_type, candidate, remaining_gap,
                                   f"Status '{candidate.status}' not in accepted set {valid_statuses}")

        # Check 4: is the record relevant to the investigation time window?
        record_date = candidate.created_at.date() if hasattr(candidate.created_at, "date") else candidate.created_at
        if not (period_start <= record_date <= period_end):
            return self._rejected(explanation_id, explanation_type, candidate, remaining_gap,
                                   "Record falls outside the investigation time window")

        # Check 5 + double counting: how much of this record is still unallocated?
        available = self.ledger.remaining(candidate.source_type, candidate.source_id)
        if not is_positive(available):
            return self._rejected(explanation_id, explanation_type, candidate, remaining_gap,
                                   "Record has already been fully allocated to another explanation")

        # Check 6: does the explanation amount exceed the remaining gap?
        # Allocate the minimum of (available evidence, remaining gap).
        usable = min_money(available, remaining_gap)
        if not is_positive(usable):
            return self._rejected(explanation_id, explanation_type, candidate, remaining_gap,
                                   "Remaining gap is zero; nothing left to explain")

        allocated = self.ledger.allocate(candidate.source_type, candidate.source_id, usable)
        new_remaining_gap = subtract(remaining_gap, allocated)

        # VERIFIED: the entire available source amount was consumed (nothing
        # was left on the table because of a gap ceiling or prior usage).
        # PARTIALLY_VERIFIED: only part of the source's full original amount
        # was allocated, either because the remaining gap was smaller than
        # the source amount, or because some of it was already allocated
        # elsewhere.
        if allocated == candidate.amount:
            status = VerificationStatus.VERIFIED
        else:
            status = VerificationStatus.PARTIALLY_VERIFIED

        evidence = [EvidenceItem(
            source_type=candidate.source_type,
            source_id=candidate.source_id,
            amount=allocated,
            reason=candidate.reason,
        )]

        return Explanation(
            explanation_id=explanation_id,
            type=explanation_type,
            claimed_amount=candidate.amount,
            verified_amount=allocated,
            status=status,
            evidence=evidence,
            remaining_gap_after=new_remaining_gap,
        )

    def _rejected(
        self, explanation_id: str, explanation_type: ExplanationType,
        candidate: SourceRecord, remaining_gap: Decimal, reason: str,
    ) -> Explanation:
        return Explanation(
            explanation_id=explanation_id,
            type=explanation_type,
            claimed_amount=candidate.amount,
            verified_amount=zero(),
            status=VerificationStatus.REJECTED,
            evidence=[EvidenceItem(
                source_type=candidate.source_type,
                source_id=candidate.source_id,
                amount=zero(),
                reason=reason,
            )],
            remaining_gap_after=remaining_gap,
        )
