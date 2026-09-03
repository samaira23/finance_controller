"""Explainable rule-based priority scoring (0-100). No machine learning.

Factors and max contribution:
  - unexplained amount relative to cash gap   -> up to 40 points
  - age of discrepancy (days since period end) -> up to 20 points
  - number of affected/rejected records         -> up to 15 points
  - lack of evidence (rejected/unexplained count) -> up to 15 points
  - repeated occurrence (case_label seen before)  -> up to 10 points
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import List

from app.models.schemas import Explanation, PriorityResult, PriorityLevel, VerificationStatus
from app.utils.money import zero, is_positive


def _level_from_score(score: int) -> PriorityLevel:
    if score >= 75:
        return PriorityLevel.CRITICAL
    if score >= 50:
        return PriorityLevel.HIGH
    if score >= 25:
        return PriorityLevel.MEDIUM
    return PriorityLevel.LOW


def calculate_priority(
    cash_gap: Decimal,
    unexplained_amount: Decimal,
    explanations: List[Explanation],
    period_end: date,
    evaluation_date: date,
    prior_occurrences: int = 0,
) -> PriorityResult:
    reasons: List[str] = []
    score = 0

    # 1. Unexplained proportion of the gap (0-40 points)
    if is_positive(cash_gap):
        proportion = float(unexplained_amount) / float(cash_gap)
    else:
        proportion = 0.0
    proportion_points = round(min(proportion, 1.0) * 40)
    score += proportion_points
    reasons.append(
        f"Unexplained amount is {proportion * 100:.1f}% of the total cash gap "
        f"(+{proportion_points} pts)"
    )

    # 2. Age of discrepancy (0-20 points): 1 point per day, capped at 20
    age_days = max((evaluation_date - period_end).days, 0)
    age_points = min(age_days, 20)
    score += age_points
    reasons.append(f"Discrepancy is {age_days} day(s) old (+{age_points} pts)")

    # 3. Number of affected records (0-15 points): 3 points per explanation, capped
    record_points = min(len(explanations) * 3, 15)
    score += record_points
    reasons.append(f"{len(explanations)} record(s) touched by investigation (+{record_points} pts)")

    # 4. Lack of evidence: rejected/unexplained explanations (0-15 points)
    weak_count = sum(
        1 for e in explanations
        if e.status in (VerificationStatus.REJECTED, VerificationStatus.UNEXPLAINED)
    )
    weak_points = min(weak_count * 5, 15)
    score += weak_points
    reasons.append(f"{weak_count} explanation attempt(s) lacked sufficient evidence (+{weak_points} pts)")

    # 5. Repeated occurrence (0-10 points): 5 points per prior occurrence, capped
    repeat_points = min(prior_occurrences * 5, 10)
    score += repeat_points
    if prior_occurrences:
        reasons.append(f"Similar discrepancy pattern seen {prior_occurrences} time(s) before (+{repeat_points} pts)")

    score = max(0, min(score, 100))
    return PriorityResult(score=score, level=_level_from_score(score), reasons=reasons)
