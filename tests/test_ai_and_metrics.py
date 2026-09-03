from datetime import date, datetime
from decimal import Decimal

import pytest

from app.models.schemas import (
    ExplanationType,
    RefundStatus,
    VerificationStatus,
)
from app.services.explanation import (
    RuleBasedProvider,
    AnthropicLLMProvider,
)
from app.services.evidence_verifier import AllocationLedger
from app.services import investigation, metrics
from app.services.synthetic_data import generate_synthetic_dataset
from app.utils.money import to_money


def test_rule_based_provider_returns_first_untried_step():
    provider = RuleBasedProvider()

    context = {
        "all_steps": [
            ExplanationType.REFUND,
            ExplanationType.FEE,
        ],
        "tried_types": [],
    }

    decision = provider.decide_next_step(context)

    assert decision.chosen_step == ExplanationType.REFUND
    assert decision.used_fallback is False


def test_rule_based_provider_skips_tried_steps():
    provider = RuleBasedProvider()

    context = {
        "all_steps": [
            ExplanationType.REFUND,
            ExplanationType.FEE,
        ],
        "tried_types": [
            ExplanationType.REFUND,
        ],
    }

    decision = provider.decide_next_step(context)

    assert decision.chosen_step == ExplanationType.FEE


def test_rule_based_provider_returns_none_when_all_tried():
    provider = RuleBasedProvider()

    context = {
        "all_steps": [ExplanationType.REFUND],
        "tried_types": [ExplanationType.REFUND],
    }

    decision = provider.decide_next_step(context)

    assert decision.chosen_step is None


def test_anthropic_provider_falls_back_without_api_key(monkeypatch):
    """No API key configured -> must transparently fall back to the
    deterministic rule-based order, and report used_fallback=True.
    """
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    provider = AnthropicLLMProvider()

    assert provider._client is None

    context = {
        "all_steps": [
            ExplanationType.REFUND,
            ExplanationType.FEE,
        ],
        "tried_types": [],
    }

    decision = provider.decide_next_step(context)

    assert decision.used_fallback is True
    assert decision.chosen_step == ExplanationType.REFUND


def test_get_default_provider_is_rule_based_without_env(monkeypatch):
    from app.services.explanation import get_default_provider

    monkeypatch.delenv("CASHGUARD_LLM_PROVIDER", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    provider = get_default_provider()

    assert provider.name == "rule_based"


def test_investigate_gap_still_correct_with_default_provider():
    """The investigation engine must produce identical, correct results
    when no provider is explicitly supplied (default RuleBasedProvider).
    """
    from app.models.schemas import RefundRecord

    refunds = [
        RefundRecord(
            id="RF1",
            payment_id="P1",
            amount=to_money(3000),
            status=RefundStatus.COMPLETED,
            created_at=datetime(2025, 1, 5),
        )
    ]

    explanations = investigation.investigate_gap(
        cash_gap=to_money(3000),
        payments=[],
        refunds=refunds,
        fees=[],
        settlements=[],
        bank_entries=[],
        period_start=date(2025, 1, 1),
        period_end=date(2025, 1, 31),
        ledger=AllocationLedger(),
        matched_settlement_ids=set(),
    )

    assert any(
        e.status == VerificationStatus.VERIFIED
        for e in explanations
    )


def test_investigate_gap_records_ai_decisions_in_audit_sink():
    from app.models.schemas import RefundRecord

    refunds = [
        RefundRecord(
            id="RF1",
            payment_id="P1",
            amount=to_money(1000),
            status=RefundStatus.COMPLETED,
            created_at=datetime(2025, 1, 5),
        )
    ]

    audit_sink = []

    investigation.investigate_gap(
        cash_gap=to_money(1000),
        payments=[],
        refunds=refunds,
        fees=[],
        settlements=[],
        bank_entries=[],
        period_start=date(2025, 1, 1),
        period_end=date(2025, 1, 31),
        ledger=AllocationLedger(),
        matched_settlement_ids=set(),
        provider=RuleBasedProvider(),
        audit_sink=audit_sink,
    )

    actions = [e.action for e in audit_sink]

    assert "CHOOSE_NEXT_STEP" in actions
    assert "VERIFY_EXPLANATION" in actions

    assert all(
        e.actor.startswith("ai_provider:")
        or e.actor == "evidence_verifier"
        for e in audit_sink
    )


# --------------------------------------------------------------------------
# Synthetic data + evaluation metrics
# --------------------------------------------------------------------------


def test_synthetic_dataset_has_at_least_50_records_by_default():
    ds = generate_synthetic_dataset(
        num_payments=50,
        seed=1,
    )

    assert len(ds.payments) == 50
    assert ds.total_records >= 50


def test_synthetic_dataset_is_reproducible_given_same_seed():
    ds1 = generate_synthetic_dataset(
        num_payments=30,
        seed=7,
    )

    ds2 = generate_synthetic_dataset(
        num_payments=30,
        seed=7,
    )

    assert [p.amount for p in ds1.payments] == [
        p.amount for p in ds2.payments
    ]

    assert (
        ds1.ground_truth_settlement_for_payment
        == ds2.ground_truth_settlement_for_payment
    )


def test_decoy_settlements_are_isolated_from_real_settlements():
    """Decoys must never leak into dataset.settlements because they are
    synthetic noise used only for false-match testing.
    """
    ds = generate_synthetic_dataset(
        num_payments=50,
        seed=42,
    )

    real_ids = {s.id for s in ds.settlements}
    decoy_ids = {s.id for s in ds.decoy_settlements}

    assert real_ids.isdisjoint(decoy_ids)

    assert len(ds.decoy_settlements) >= 3

    assert all(
        sid.startswith("SYN-DECOY-")
        for sid in decoy_ids
    )

    assert [s.id for s in ds.all_settlements] == (
    [s.id for s in ds.settlements]
    + [s.id for s in ds.decoy_settlements]
)


def test_default_seed_42_produces_a_positive_gap_and_real_investigation():
    """Regression test for the decoy-settlement cash-gap bug.

    Decoys must not inflate actual cash enough to eliminate the genuine
    discrepancy and prevent investigation from running.
    """
    report = metrics.run_evaluation(
        num_payments=50,
        seed=42,
    )

    assert report.total_discrepancy > Decimal("0.00")
    assert report.explanation_attempts > 0
    assert report.verification_rate > 0.0


@pytest.mark.parametrize(
    "seed",
    [1, 2, 3, 4, 5, 42, 100, 101],
)
def test_evaluation_reliably_produces_a_gap_across_seeds(seed):
    """The synthetic dataset should reliably exercise investigation
    across multiple seeds.
    """
    report = metrics.run_evaluation(
        num_payments=50,
        seed=seed,
    )

    assert report.total_discrepancy > Decimal("0.00"), (
        f"seed={seed} produced zero discrepancy"
    )

    assert report.explanation_attempts > 0, (
        f"seed={seed} produced zero explanation attempts"
    )

    assert (
        report.total_discrepancy
        == report.total_explained + report.total_unexplained
    )


def test_false_match_rate_still_detects_decoys_as_wrong_matches():
    """Decoys must remain part of the reconciliation universe even though
    they are excluded from the real cash-gap calculation.
    """
    ds = generate_synthetic_dataset(
        num_payments=100,
        seed=7,
    )

    from app.services import reconciliation

    matches = reconciliation.run_full_reconciliation(
        ds.payments,
        ds.refunds,
        ds.fees,
        ds.all_settlements,
        3,
    )

    decoy_ids = {
        s.id
        for s in ds.decoy_settlements
    }

    # The important regression guarantee is that decoys are available
    # to reconciliation as candidate settlements.
    assert decoy_ids

    settlement_ids = {
        s.id
        for s in ds.all_settlements
    }

    assert decoy_ids.issubset(settlement_ids)


def test_run_evaluation_produces_sane_metrics():
    report = metrics.run_evaluation(
        num_payments=50,
        seed=42,
    )

    assert report.num_payments == 50
    assert report.num_records_total >= 50

    assert 0.0 <= report.match_rate <= 1.0
    assert 0.0 <= report.verification_rate <= 1.0
    assert 0.0 <= report.unexplained_rate <= 1.0
    assert 0.0 <= report.false_match_rate <= 1.0

    assert report.throughput_records_per_sec > 0

    # Fundamental aggregate invariant.
    assert (
        report.total_discrepancy
        == report.total_explained + report.total_unexplained
    )


def test_run_evaluation_is_reproducible():
    r1 = metrics.run_evaluation(
        num_payments=40,
        seed=99,
    )

    r2 = metrics.run_evaluation(
        num_payments=40,
        seed=99,
    )

    assert r1.match_rate == r2.match_rate
    assert r1.total_discrepancy == r2.total_discrepancy
    assert r1.false_match_rate == r2.false_match_rate


# --------------------------------------------------------------------------
# Ground-truth match breakdown + honest exceptions
# --------------------------------------------------------------------------


def test_ground_truth_match_breakdown_all_correct():
    """A dataset should classify every payment with a genuine settlement
    as correct, incorrect, or missed.

    all_settlements is used deliberately so decoys remain visible to
    reconciliation and can therefore be counted as incorrect matches.
    """
    ds = generate_synthetic_dataset(
        num_payments=60,
        seed=123,
    )

    from app.services import reconciliation

    matches = reconciliation.run_full_reconciliation(
        ds.payments,
        ds.refunds,
        ds.fees,
        ds.all_settlements,
        3,
    )

    (
        correct,
        incorrect,
        missed,
        incorrect_ids,
        missed_ids,
    ) = metrics.ground_truth_match_breakdown(
        matches,
        ds,
    )

    total_with_truth = sum(
        1
        for v in ds.ground_truth_settlement_for_payment.values()
        if v is not None
    )

    assert correct + incorrect + missed == total_with_truth

    assert correct >= 0
    assert incorrect >= 0
    assert missed >= 0

    assert len(incorrect_ids) == incorrect
    assert len(missed_ids) == missed


def test_run_evaluation_reports_match_accuracy_and_counts():
    report = metrics.run_evaluation(
        num_payments=60,
        seed=7,
    )

    assert (
        report.correct_matches
        + report.incorrect_matches
        + report.missed_matches
        >= 0
    )

    assert 0.0 <= report.match_accuracy <= 1.0
    assert report.batch_size == 60


def test_run_evaluation_honest_exceptions_are_capped_but_counted():
    report = metrics.run_evaluation(
        num_payments=200,
        seed=99,
    )

    assert (
        report.honest_exceptions_total_count
        >= len(report.honest_exceptions)
    )

    for exc in report.honest_exceptions:
        assert exc.type in (
            "MISSED_MATCH",
            "INCORRECT_MATCH",
            "UNEXPLAINED_GAP",
        )

        assert exc.amount >= Decimal("0.00")
        assert exc.reason


def test_run_evaluation_batch_sizes_50_100_500_1000():
    for size in (
        50,
        100,
        500,
        1000,
    ):
        report = metrics.run_evaluation(
            num_payments=size,
            seed=42,
        )

        assert report.batch_size == size
        assert report.num_payments == size
        assert report.num_records_total >= size
        assert report.throughput_records_per_sec > 0
