"""Evaluation metrics for CASHGUARD.

Runs the REAL deterministic pipeline (reconciliation + investigation) over
a synthetic dataset with independently-generated ground truth, so every
number here is checked against reality rather than the algorithm grading
itself.

Uses RuleBasedProvider for reproducibility -- an evaluation run's numbers
should never depend on network/API availability.
"""

from __future__ import annotations

import time
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Dict, List, Set, Tuple

from app.models.schemas import (
    EvaluationReport,
    HonestException,
    MatchResult,
    MatchType,
    VerificationStatus,
)
from app.services import finance_engine, reconciliation, investigation
from app.services.evidence_verifier import AllocationLedger
from app.services.explanation import RuleBasedProvider
from app.services.synthetic_data import (
    generate_synthetic_dataset,
    SyntheticDataset,
)
from app.utils.money import zero, add, is_positive


_SETTLEMENT_MATCH_TYPES = {
    MatchType.EXACT_REFERENCE,
    MatchType.AMOUNT_DATE_WINDOW,
    MatchType.NET_AMOUNT_RELATIONSHIP,
}

_MAX_HONEST_EXCEPTIONS_LISTED = 25


def _payment_settlement_pairs(
    matches: List[MatchResult],
    settlement_ids: set,
) -> List[Tuple[str, str]]:
    """Extract payment -> settlement pairs from reconciliation results."""

    pairs = []

    for m in matches:
        if m.match_type not in _SETTLEMENT_MATCH_TYPES:
            continue

        payment_ids = [
            r
            for r in m.matched_record_ids
            if r.startswith("SYN-PAY-")
        ]

        settle_ids = [
            r
            for r in m.matched_record_ids
            if r in settlement_ids
        ]

        if payment_ids and settle_ids:
            pairs.append(
                (payment_ids[0], settle_ids[0])
            )

    return pairs


def calculate_match_rate(
    matches: List[MatchResult],
    dataset: SyntheticDataset,
) -> float:
    """Fraction of payments that DO have a genuine settlement (per ground
    truth) that reconciliation found SOME match for (right or wrong).

    Decoys are included in the reconciliation universe so that a match to
    a decoy is correctly counted as a match attempt rather than being
    silently ignored.
    """

    payments_with_truth = [
        pid
        for pid, sid in dataset.ground_truth_settlement_for_payment.items()
        if sid is not None
    ]

    if not payments_with_truth:
        return 0.0

    # IMPORTANT:
    # Reconciliation sees both real and decoy settlements.
    # This allows false matches against decoys to be measured.
    settlement_ids = {
        s.id for s in dataset.all_settlements
    }

    matched_payment_ids = {
        pid
        for pid, _ in _payment_settlement_pairs(
            matches,
            settlement_ids,
        )
    }

    matched_count = sum(
        1
        for pid in payments_with_truth
        if pid in matched_payment_ids
    )

    return matched_count / len(payments_with_truth)


def calculate_false_match_rate(
    matches: List[MatchResult],
    dataset: SyntheticDataset,
) -> float:
    """Of the matches actually produced, what fraction linked a payment to
    the WRONG settlement (checked only where ground truth exists).

    Both genuine and decoy settlements are considered valid candidates
    because reconciliation intentionally receives the complete settlement
    universe.
    """

    settlement_ids = {
        s.id for s in dataset.all_settlements
    }

    pairs = _payment_settlement_pairs(
        matches,
        settlement_ids,
    )

    if not pairs:
        return 0.0

    checked = 0
    false_count = 0

    for pid, sid in pairs:
        true_sid = dataset.ground_truth_settlement_for_payment.get(pid)

        # Only payments with a genuine ground-truth settlement can be
        # classified as correct/incorrect matches.
        if true_sid is None:
            continue

        checked += 1

        if sid != true_sid:
            false_count += 1

    return (
        false_count / checked
        if checked
        else 0.0
    )


def ground_truth_match_breakdown(
    matches: List[MatchResult],
    dataset: SyntheticDataset,
) -> Tuple[int, int, int, Set[str], Set[str]]:
    """Classifies every payment that SHOULD have matched a settlement
    (per independently-generated ground truth) into exactly one of:

    - correct
    - incorrect
    - missed

    Returns the three counts plus the sets of incorrect and missed
    payment ids (used to build honest exceptions).

    Decoys are included in the settlement universe so a payment matched
    to a decoy is correctly classified as an incorrect match.
    """

    # IMPORTANT:
    # Use the complete settlement universe here.
    settlement_ids = {
        s.id for s in dataset.all_settlements
    }

    pairs = _payment_settlement_pairs(
        matches,
        settlement_ids,
    )

    found_for_payment: Dict[str, Set[str]] = {}

    for pid, sid in pairs:
        found_for_payment.setdefault(
            pid,
            set(),
        ).add(sid)

    correct = 0
    incorrect = 0
    missed = 0

    incorrect_ids: Set[str] = set()
    missed_ids: Set[str] = set()

    for (
        pid,
        true_sid,
    ) in dataset.ground_truth_settlement_for_payment.items():

        # Only payments that genuinely should have a settlement are
        # included in this ground-truth classification.
        if true_sid is None:
            continue

        found = found_for_payment.get(pid)

        if not found:
            missed += 1
            missed_ids.add(pid)

        elif true_sid in found:
            correct += 1

        else:
            incorrect += 1
            incorrect_ids.add(pid)

    return (
        correct,
        incorrect,
        missed,
        incorrect_ids,
        missed_ids,
    )


def calculate_verification_rate(explanations) -> float:
    """Calculate the fraction of explanations that were verified."""

    if not explanations:
        return 0.0

    good = sum(
        1
        for e in explanations
        if e.status
        in (
            VerificationStatus.VERIFIED,
            VerificationStatus.PARTIALLY_VERIFIED,
        )
    )

    return good / len(explanations)


def calculate_unexplained_rate(
    discrepancy_amount: Decimal,
    unexplained_amount: Decimal,
) -> float:
    """Calculate what fraction of the discrepancy remains unexplained."""

    if not is_positive(discrepancy_amount):
        return 0.0

    return float(unexplained_amount) / float(
        discrepancy_amount
    )


def _build_honest_exceptions(
    dataset: SyntheticDataset,
    missed_ids: Set[str],
    incorrect_ids: Set[str],
    explanations,
) -> Tuple[List[HonestException], int]:
    """Plain-language, per-record list of everything CASHGUARD could NOT
    resolve with confidence.

    Includes:

    - payments with no match at all
    - payments matched to the wrong settlement
    - residual unexplained gaps

    The returned list is capped for payload size, while the true total
    count is always reported separately.
    """

    amounts_by_payment = {
        p.id: p.amount
        for p in dataset.payments
    }

    exceptions: List[HonestException] = []

    # ------------------------------------------------------------
    # MISSED MATCHES
    # ------------------------------------------------------------

    for pid in sorted(missed_ids):
        exceptions.append(
            HonestException(
                record_id=pid,
                type="MISSED_MATCH",
                amount=amounts_by_payment.get(
                    pid,
                    zero(),
                ),
                reason=(
                    "Ground truth expected a settlement match; "
                    "reconciliation found none."
                ),
            )
        )

    # ------------------------------------------------------------
    # INCORRECT MATCHES
    # ------------------------------------------------------------

    for pid in sorted(incorrect_ids):
        exceptions.append(
            HonestException(
                record_id=pid,
                type="INCORRECT_MATCH",
                amount=amounts_by_payment.get(
                    pid,
                    zero(),
                ),
                reason=(
                    "Matched to a settlement other than the "
                    "ground-truth one -- a false match."
                ),
            )
        )

    # ------------------------------------------------------------
    # UNEXPLAINED GAPS
    # ------------------------------------------------------------

    for e in explanations:
        if (
            e.status == VerificationStatus.UNEXPLAINED
            and is_positive(e.claimed_amount)
        ):
            exceptions.append(
                HonestException(
                    record_id=e.explanation_id,
                    type="UNEXPLAINED_GAP",
                    amount=e.claimed_amount,
                    reason=(
                        "Remaining discrepancy with no verifiable "
                        "evidence after every investigation step "
                        "was tried."
                    ),
                )
            )

    total_count = len(exceptions)

    return (
        exceptions[:_MAX_HONEST_EXCEPTIONS_LISTED],
        total_count,
    )


def run_evaluation(
    num_payments: int = 50,
    seed: int = 42,
    date_window_days: int = 3,
) -> EvaluationReport:
    """Run the deterministic CASHGUARD evaluation pipeline."""

    dataset = generate_synthetic_dataset(
        num_payments=num_payments,
        seed=seed,
    )

    total_records = dataset.total_records

    # ------------------------------------------------------------
    # EVALUATION PERIOD
    # ------------------------------------------------------------

    all_dates = (
        [p.created_at for p in dataset.payments]
        + [s.created_at for s in dataset.settlements]
        + [r.created_at for r in dataset.refunds]
        + [f.created_at for f in dataset.fees]
    )

    period_start = (
        min(all_dates).date()
        if all_dates
        else date.today()
    )

    period_end = (
        max(all_dates).date()
        if all_dates
        else date.today()
    )

    t0 = time.perf_counter()

    # ------------------------------------------------------------
    # RECONCILIATION
    # ------------------------------------------------------------
    #
    # IMPORTANT:
    # Reconciliation MUST receive both real settlements and decoys.
    #
    # This is what allows the evaluation to test whether the
    # reconciliation engine can reject false matches.
    # ------------------------------------------------------------

    matches = reconciliation.run_full_reconciliation(
        dataset.payments,
        dataset.refunds,
        dataset.fees,
        dataset.all_settlements,
        date_window_days,
    )

    # The matched-settlement calculation must also know about the
    # complete reconciliation universe.
    settlement_ids = {
        s.id for s in dataset.all_settlements
    }

    matched_settlement_ids = (
        reconciliation.get_matched_settlement_ids(
            matches,
            settlement_ids,
        )
    )

    # ------------------------------------------------------------
    # CASH BREAKDOWN
    # ------------------------------------------------------------
    #
    # IMPORTANT:
    # Do NOT pass dataset.all_settlements here.
    #
    # Decoys are not real cash receipts and must not inflate actual
    # cash or change the cash gap.
    # ------------------------------------------------------------

    breakdown = finance_engine.build_cash_breakdown(
        dataset.payments,
        dataset.refunds,
        dataset.fees,
        dataset.settlements,
        dataset.bank_entries,
        period_start,
        period_end,
    )

    # ------------------------------------------------------------
    # INVESTIGATION
    # ------------------------------------------------------------

    ledger = AllocationLedger()
    explanations = []

    discrepancy_amount = zero()

    if breakdown.cash_gap > zero():
        discrepancy_amount = breakdown.cash_gap

        # Investigation also receives REAL settlements only.
        # Decoys must never become fabricated evidence.
        explanations = investigation.investigate_gap(
            cash_gap=discrepancy_amount,
            payments=dataset.payments,
            refunds=dataset.refunds,
            fees=dataset.fees,
            settlements=dataset.settlements,
            bank_entries=dataset.bank_entries,
            period_start=period_start,
            period_end=period_end,
            ledger=ledger,
            matched_settlement_ids=matched_settlement_ids,
            provider=RuleBasedProvider(),
        )

    # ------------------------------------------------------------
    # PERFORMANCE
    # ------------------------------------------------------------

    elapsed = max(
        time.perf_counter() - t0,
        1e-9,
    )

    throughput = total_records / elapsed

    # ------------------------------------------------------------
    # EXPLAINED / UNEXPLAINED
    # ------------------------------------------------------------

    explained_amount = zero()

    for e in explanations:
        if e.status in (
            VerificationStatus.VERIFIED,
            VerificationStatus.PARTIALLY_VERIFIED,
        ):
            explained_amount = add(
                explained_amount,
                e.verified_amount,
            )

    unexplained_amount = (
        discrepancy_amount - explained_amount
        if discrepancy_amount
        else zero()
    )

    # ------------------------------------------------------------
    # MATCH / VERIFICATION METRICS
    # ------------------------------------------------------------

    match_rate = calculate_match_rate(
        matches,
        dataset,
    )

    false_match_rate = calculate_false_match_rate(
        matches,
        dataset,
    )

    verification_rate = calculate_verification_rate(
        explanations,
    )

    unexplained_rate = calculate_unexplained_rate(
        discrepancy_amount,
        unexplained_amount,
    )

    # ------------------------------------------------------------
    # GROUND-TRUTH BREAKDOWN
    # ------------------------------------------------------------

    (
        correct,
        incorrect,
        missed,
        incorrect_ids,
        missed_ids,
    ) = ground_truth_match_breakdown(
        matches,
        dataset,
    )

    checkable = (
        correct
        + incorrect
        + missed
    )

    match_accuracy = (
        correct / checkable
        if checkable
        else 0.0
    )

    # ------------------------------------------------------------
    # HONEST EXCEPTIONS
    # ------------------------------------------------------------

    (
        honest_exceptions,
        honest_exceptions_total,
    ) = _build_honest_exceptions(
        dataset,
        missed_ids,
        incorrect_ids,
        explanations,
    )

    # ------------------------------------------------------------
    # NOTES
    # ------------------------------------------------------------

    notes = [
        (
            f"{len(dataset.payments)} synthetic payments, "
            f"{len(dataset.settlements)} settlements and "
            f"{len(dataset.decoy_settlements)} decoy settlements "
            f"(used only to test false-match rejection, excluded "
            f"from the real cash-gap calculation), "
            f"{len(dataset.refunds)} refunds, "
            f"{len(dataset.fees)} fees, "
            f"{len(dataset.bank_entries)} bank entries."
        ),
        (
            f"Ground truth checked against {checkable} payments "
            f"known to have a real settlement "
            f"(correct={correct}, incorrect={incorrect}, "
            f"missed={missed})."
        ),
        (
            "Evaluation always uses RuleBasedProvider for "
            "reproducibility, independent of the "
            "CASHGUARD_LLM_PROVIDER setting used for live "
            "investigations."
        ),
    ]

    # ------------------------------------------------------------
    # FINAL REPORT
    # ------------------------------------------------------------

    return EvaluationReport(
        generated_at=datetime.now(timezone.utc),
        batch_size=num_payments,
        num_payments=num_payments,
        num_records_total=total_records,

        match_rate=round(
            match_rate,
            4,
        ),

        verification_rate=round(
            verification_rate,
            4,
        ),

        unexplained_rate=round(
            unexplained_rate,
            4,
        ),

        false_match_rate=round(
            false_match_rate,
            4,
        ),

        throughput_records_per_sec=round(
            throughput,
            2,
        ),

        total_expected_cash=breakdown.expected_cash,
        total_actual_cash=breakdown.actual_cash,
        total_discrepancy=discrepancy_amount,
        total_explained=explained_amount,
        total_unexplained=unexplained_amount,

        matches_found=len(matches),
        explanation_attempts=len(explanations),

        correct_matches=correct,
        incorrect_matches=incorrect,
        missed_matches=missed,

        match_accuracy=round(
            match_accuracy,
            4,
        ),

        honest_exceptions=honest_exceptions,
        honest_exceptions_total_count=honest_exceptions_total,

        notes=notes,
    )