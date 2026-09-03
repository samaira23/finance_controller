"""Tests for restart-durability: cases, the allocation ledger, and label
counts persisted to SQLite and rehydrated into the in-memory case store.
"""
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.repositories.financial_repository import get_session, FinancialRepository, init_db
from app.models.schemas import (
    InvestigationCase, Period, PriorityResult, PriorityLevel, DiscrepancyDirection,
)
import app.api.routes as routes_module


def _make_case(case_id="CG-TEST0001") -> InvestigationCase:
    return InvestigationCase(
        case_id=case_id,
        period=Period(start=date(2025, 1, 1), end=date(2025, 1, 7)),
        expected_cash=Decimal("1000.00"), actual_cash=Decimal("800.00"), cash_gap=Decimal("200.00"),
        discrepancy_direction=DiscrepancyDirection.UNDER_RECEIPT, discrepancy_amount=Decimal("200.00"),
        explained_amount=Decimal("150.00"), unexplained_amount=Decimal("50.00"),
        explanations=[], priority=PriorityResult(score=42, level=PriorityLevel.MEDIUM, reasons=["test"]),
        audit_trail=[], summary="test case",
    )


@pytest.fixture()
def client():
    with TestClient(app) as c:
        c.post("/data/load-sample")
        yield c


def test_repository_round_trips_a_case(client):
    init_db()
    session = get_session()
    try:
        repo = FinancialRepository(session)
        case = _make_case()
        repo.save_case(
            case_id=case.case_id, case_key="mykey|2025-01-01|2025-01-07|SETTLEMENT",
            label="mykey", priority_score=case.priority.score,
            data_json=case.model_dump_json(), created_at=datetime.now(timezone.utc),
        )
        rows = repo.get_all_cases_raw()
        matching = [r for r in rows if r[0] == case.case_id]
        assert len(matching) == 1
        case_id, case_key, data_json = matching[0]
        restored = InvestigationCase.model_validate_json(data_json)
        assert restored.case_id == case.case_id
        assert restored.discrepancy_amount == case.discrepancy_amount
        assert case_key == "mykey|2025-01-01|2025-01-07|SETTLEMENT"
    finally:
        session.close()


def test_repository_round_trips_ledger_entries(client):
    init_db()
    session = get_session()
    try:
        repo = FinancialRepository(session)
        entries = [
            ("REFUND", "RF1", Decimal("5000.00"), Decimal("3000.00")),
            ("SETTLEMENT", "SET1", Decimal("10000.00"), Decimal("10000.00")),
        ]
        repo.save_ledger_entries(entries)
        restored = repo.get_ledger_entries()
        assert sorted(restored) == sorted(entries)
    finally:
        session.close()


def test_repository_round_trips_label_counts(client):
    init_db()
    session = get_session()
    try:
        repo = FinancialRepository(session)
        repo.set_label_count("case-a", 3)
        assert repo.get_label_count("case-a") == 3
        repo.set_label_count("case-a", 4)
        assert repo.get_label_count("case-a") == 4
        assert repo.get_label_count("never-seen") == 0
    finally:
        session.close()


def test_run_investigation_persists_case_and_survives_reload(client):
    """Simulates a restart: run an investigation, wipe the in-memory dicts
    by hand, then call load_persisted_state() and confirm the case (and
    the allocation ledger) come back exactly as they were."""
    result = client.post("/investigations/run", json={
        "period_start": "2025-01-01", "period_end": "2025-01-07", "case_label": "durability-check",
    }).json()
    case_id = result["case_id"]

    # Simulate process restart: clear in-memory state without touching the DB.
    routes_module._CASE_STORE.clear()
    routes_module._CASE_BY_KEY.clear()
    routes_module._CASE_LABEL_COUNTS.clear()
    routes_module._ALLOCATION_LEDGER.totals.clear()
    routes_module._ALLOCATION_LEDGER.allocated.clear()
    assert case_id not in routes_module._CASE_STORE

    routes_module.load_persisted_state()

    assert case_id in routes_module._CASE_STORE
    restored = routes_module._CASE_STORE[case_id]
    assert restored.discrepancy_amount == Decimal(result["discrepancy_amount"])
    assert restored.explained_amount == Decimal(result["explained_amount"])

    # Idempotency index must also survive: re-running the same request
    # returns the SAME case_id, not a freshly computed one.
    rerun = client.post("/investigations/run", json={
        "period_start": "2025-01-01", "period_end": "2025-01-07", "case_label": "durability-check",
    }).json()
    assert rerun["case_id"] == case_id


def test_allocation_ledger_persists_across_simulated_restart(client):
    """The double_counting scenario's shared settlement must remain fully
    allocated even after in-memory state is wiped and reloaded from disk."""
    client.post("/demo/run/double_counting")

    # Confirm SET008 is fully allocated in-memory right now.
    remaining = routes_module._ALLOCATION_LEDGER.remaining("SETTLEMENT", "SET008")
    assert remaining == Decimal("0.00")

    # Simulate restart.
    routes_module._CASE_STORE.clear()
    routes_module._CASE_BY_KEY.clear()
    routes_module._CASE_LABEL_COUNTS.clear()
    routes_module._ALLOCATION_LEDGER.totals.clear()
    routes_module._ALLOCATION_LEDGER.allocated.clear()
    routes_module.load_persisted_state()

    remaining_after_reload = routes_module._ALLOCATION_LEDGER.remaining("SETTLEMENT", "SET008")
    assert remaining_after_reload == Decimal("0.00")

    # A brand-new case trying to reuse SET008 must still be rejected.
    result = client.post("/investigations/run", json={
        "period_start": "2025-02-01", "period_end": "2025-02-09", "case_label": "reuse-after-reload",
    }).json()
    rejections = [
        e for e in result["explanations"] if e["status"] == "REJECTED"
        and any(ev["source_id"] == "SET008" for ev in e["evidence"])
    ]
    assert len(rejections) == 1
    assert "already been fully allocated" in rejections[0]["evidence"][0]["reason"]


def test_load_sample_clears_persisted_investigation_state(client):
    client.post("/investigations/run", json={
        "period_start": "2025-01-01", "period_end": "2025-01-07", "case_label": "will-be-wiped",
    })
    init_db()
    session = get_session()
    try:
        repo = FinancialRepository(session)
        assert len(repo.get_all_cases_raw()) >= 1
    finally:
        session.close()

    client.post("/data/load-sample")  # should clear persisted cases/ledger/labels too

    session = get_session()
    try:
        repo = FinancialRepository(session)
        assert repo.get_all_cases_raw() == []
        assert repo.get_ledger_entries() == []
    finally:
        session.close()
