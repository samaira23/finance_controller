"""Predefined demo scenarios for the frontend.

Each scenario maps to one or more (case_label, period) runs over the
EXISTING bundled sample data (app/data/*.csv) -- no new financial logic,
just named shortcuts through the same POST /investigations/run path a
person would use manually. `double_counting` runs two overlapping periods
in sequence to demonstrate the shared allocation ledger rejecting reuse of
an already-spent settlement.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Dict, List


@dataclass(frozen=True)
class ScenarioRun:
    case_label: str
    period_start: date
    period_end: date


@dataclass(frozen=True)
class DemoScenario:
    name: str
    description: str
    runs: List[ScenarioRun]


DEMO_SCENARIOS: Dict[str, DemoScenario] = {
    "fully_explained": DemoScenario(
        name="fully_explained",
        description=(
            "CASE 1 (2025-01-01 to 2025-01-07): the gap is fully closed via "
            "FEE + PENDING_SETTLEMENT evidence -- unexplained_amount ends at 0."
        ),
        runs=[ScenarioRun("demo-fully-explained", date(2025, 1, 1), date(2025, 1, 7))],
    ),
    "partially_explained": DemoScenario(
        name="partially_explained",
        description=(
            "CASE 2 (2025-01-08 to 2025-01-14): REFUND + FEE explain part of the "
            "gap; a real remainder is left unexplained for human review."
        ),
        runs=[ScenarioRun("demo-partially-explained", date(2025, 1, 8), date(2025, 1, 14))],
    ),
    "unmatched": DemoScenario(
        name="unmatched",
        description=(
            "CASE 3 (2025-01-15 to 2025-01-21): a settlement still sitting in "
            "PENDING status creates a timing-difference gap, investigated via "
            "the PENDING_SETTLEMENT step."
        ),
        runs=[ScenarioRun("demo-unmatched", date(2025, 1, 15), date(2025, 1, 21))],
    ),
    "over_receipt": DemoScenario(
        name="over_receipt",
        description=(
            "2025-03-01 to 2025-03-05: actual cash exceeds expected cash. This "
            "direction is never auto-investigated -- it is routed straight to "
            "a single NEEDS_REVIEW explanation for a human."
        ),
        runs=[ScenarioRun("demo-over-receipt", date(2025, 3, 1), date(2025, 3, 5))],
    ),
    "double_counting": DemoScenario(
        name="double_counting",
        description=(
            "Two overlapping periods (2025-02-01→05 and 2025-02-03→09) share one "
            "PENDING settlement (SET008). The first run consumes it fully; the "
            "second run's attempt to reuse it is REJECTED by the shared "
            "allocation ledger -- demonstrating anti-double-counting across cases."
        ),
        runs=[
            ScenarioRun("demo-double-counting-a", date(2025, 2, 1), date(2025, 2, 5)),
            ScenarioRun("demo-double-counting-b", date(2025, 2, 3), date(2025, 2, 9)),
        ],
    ),
}
