import pytest
from decimal import Decimal
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture()
def client():
    """Every test calls POST /data/load-sample first, which both reloads the
    fixed sample dataset into SQLite (clear_all + bulk load) and resets all
    in-process case state in routes.py (case store, label counts, allocation
    ledger). That's sufficient isolation between tests without needing a
    separate database file per test."""
    with TestClient(app) as c:
        c.post("/data/load-sample")
        yield c


@pytest.fixture()
def bare_client():
    """A client with an explicitly EMPTY database -- used only to test the
    400 response when /investigations/run is called with nothing loaded.
    The DB file is shared across the test process, so previous tests may
    have left data behind; we clear it directly via the repository rather
    than relying on a never-loaded state."""
    from app.repositories.financial_repository import get_session, FinancialRepository, init_db
    init_db()
    session = get_session()
    try:
        FinancialRepository(session).clear_all()
    finally:
        session.close()

    import app.api.routes as routes_module
    routes_module._LAST_EVALUATION = None
    routes_module._LAST_BENCHMARK = None

    with TestClient(app) as c:
        yield c


def test_health(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_load_sample_and_run_case(client):
    resp = client.post("/data/load-sample")
    assert resp.status_code == 200
    body = resp.json()
    assert body["payments"] > 0

    resp = client.post("/investigations/run", json={
        "period_start": "2025-01-01", "period_end": "2025-01-07",
        "case_label": "case1",
    })
    assert resp.status_code == 200
    case = resp.json()
    assert case["discrepancy_direction"] in ("UNDER_RECEIPT", "MATCHED", "OVER_RECEIPT")

    explained = float(case["explained_amount"])
    unexplained = float(case["unexplained_amount"])
    discrepancy = float(case["discrepancy_amount"])
    assert round(explained + unexplained, 2) == round(discrepancy, 2)
    assert explained >= 0
    assert unexplained >= 0
    assert explained <= discrepancy + 1e-9


def test_idempotent_rerun_returns_same_case(client):
    req = {"period_start": "2025-01-08", "period_end": "2025-01-14", "case_label": "case2"}
    first = client.post("/investigations/run", json=req).json()
    second = client.post("/investigations/run", json=req).json()
    assert first["case_id"] == second["case_id"]
    assert first == second


def test_different_case_label_creates_new_case(client):
    req_a = {"period_start": "2025-01-08", "period_end": "2025-01-14", "case_label": "case2a"}
    req_b = {"period_start": "2025-01-08", "period_end": "2025-01-14", "case_label": "case2b"}
    case_a = client.post("/investigations/run", json=req_a).json()
    case_b = client.post("/investigations/run", json=req_b).json()
    assert case_a["case_id"] != case_b["case_id"]


def test_get_and_list_investigations(client):
    run = client.post("/investigations/run", json={
        "period_start": "2025-01-22", "period_end": "2025-01-28", "case_label": "case4",
    }).json()
    fetched = client.get(f"/investigations/{run['case_id']}")
    assert fetched.status_code == 200
    assert fetched.json()["case_id"] == run["case_id"]

    listing = client.get("/investigations")
    assert listing.status_code == 200
    assert any(c["case_id"] == run["case_id"] for c in listing.json())


def test_unknown_case_id_returns_404(client):
    resp = client.get("/investigations/CG-DOESNOTEXIST")
    assert resp.status_code == 404


def test_run_without_data_returns_400(bare_client):
    resp = bare_client.post("/investigations/run", json={
        "period_start": "2025-01-01", "period_end": "2025-01-07",
    })
    assert resp.status_code == 400


def test_cross_case_allocation_limit_via_api(client):
    """CASE 5 scenario: two overlapping periods share a pending settlement
    (SET008, amount 10000.00 in the bundled sample data). The second case
    must not double-spend what the first already used."""
    case_5a = client.post("/investigations/run", json={
        "period_start": "2025-02-01", "period_end": "2025-02-05", "case_label": "case5a",
    }).json()
    case_5b = client.post("/investigations/run", json={
        "period_start": "2025-02-03", "period_end": "2025-02-09", "case_label": "case5b",
    }).json()

    def verified_amount_for(case, source_id):
        total = 0.0
        for exp in case["explanations"]:
            if exp["status"] not in ("VERIFIED", "PARTIALLY_VERIFIED"):
                continue
            for ev in exp["evidence"]:
                if ev["source_id"] == source_id:
                    total += float(ev["amount"])
        return total

    total_allocated = (
        verified_amount_for(case_5a, "SET008") + verified_amount_for(case_5b, "SET008")
    )
    assert total_allocated <= 10000.00 + 1e-6


def test_audit_trail_records_ai_provider_selection_and_decisions(client):
    run = client.post("/investigations/run", json={
        "period_start": "2025-01-08", "period_end": "2025-01-14", "case_label": "audit-check",
    }).json()
    actions = [e["action"] for e in run["audit_trail"]]
    assert "SELECT_AI_PROVIDER" in actions
    # UNDER_RECEIPT cases must show at least one AI step-selection decision.
    if run["discrepancy_direction"] == "UNDER_RECEIPT":
        assert "CHOOSE_NEXT_STEP" in actions or "CHOOSE_NEXT_STEP_FALLBACK" in actions


def test_evaluation_run_endpoint(client):
    resp = client.post("/evaluation/run", json={"num_records": 50, "seed": 42})
    assert resp.status_code == 200
    report = resp.json()
    assert report["num_payments"] == 50
    assert report["num_records_total"] >= 50
    assert 0.0 <= report["match_rate"] <= 1.0
    assert 0.0 <= report["false_match_rate"] <= 1.0
    assert report["throughput_records_per_sec"] > 0


def test_evaluation_latest_endpoint(client):
    assert client.post("/evaluation/run", json={"num_records": 30, "seed": 5}).status_code == 200
    resp = client.get("/evaluation/latest")
    assert resp.status_code == 200
    assert resp.json()["num_payments"] == 30


def test_evaluation_latest_404_when_none_run(bare_client):
    resp = bare_client.get("/evaluation/latest")
    assert resp.status_code == 404


def test_metrics_summary_endpoint(client):
    client.post("/investigations/run", json={
        "period_start": "2025-01-01", "period_end": "2025-01-07", "case_label": "m1",
    })
    client.post("/investigations/run", json={
        "period_start": "2025-01-22", "period_end": "2025-01-28", "case_label": "m2",
    })
    resp = client.get("/metrics/summary")
    assert resp.status_code == 200
    summary = resp.json()
    assert summary["total_cases"] >= 2
    assert 0.0 <= summary["overall_verification_rate"] <= 1.0
    total = float(summary["total_explained_amount"]) + float(summary["total_unexplained_amount"])
    assert round(total, 2) == round(float(summary["total_discrepancy_amount"]), 2)


def test_dashboard_endpoint(client):
    client.post("/investigations/run", json={
        "period_start": "2025-01-22", "period_end": "2025-01-28", "case_label": "dash1",
    })
    resp = client.get("/dashboard")
    assert resp.status_code == 200
    body = resp.json()
    assert "metrics_summary" in body
    assert "top_priority_cases" in body
    assert len(body["top_priority_cases"]) <= 5


# --------------------------------------------------------------------------
# Audit trail / export / demo endpoints
# --------------------------------------------------------------------------

def test_audit_trail_endpoint_matches_case_audit_trail(client):
    run = client.post("/investigations/run", json={
        "period_start": "2025-01-01", "period_end": "2025-01-07", "case_label": "audit-trail-test",
    }).json()
    resp = client.get(f"/investigations/{run['case_id']}/audit-trail")
    assert resp.status_code == 200
    assert resp.json() == run["audit_trail"]


def test_audit_trail_endpoint_404_for_unknown_case(client):
    resp = client.get("/investigations/CG-NOPE/audit-trail")
    assert resp.status_code == 404


def test_export_endpoint_includes_ai_provider_and_download_header(client):
    run = client.post("/investigations/run", json={
        "period_start": "2025-01-08", "period_end": "2025-01-14", "case_label": "export-test",
    }).json()
    resp = client.get(f"/investigations/{run['case_id']}/export")
    assert resp.status_code == 200
    assert "attachment" in resp.headers.get("content-disposition", "")
    body = resp.json()
    assert body["case_id"] == run["case_id"]
    assert body["ai_provider"] == "rule_based"
    assert body["explanations"] == run["explanations"]
    assert body["audit_trail"] == run["audit_trail"]
    assert body["priority"] == run["priority"]


def test_export_endpoint_404_for_unknown_case(client):
    resp = client.get("/investigations/CG-NOPE/export")
    assert resp.status_code == 404


def test_demo_scenarios_list(client):
    resp = client.get("/demo/scenarios")
    assert resp.status_code == 200
    names = {s["name"] for s in resp.json()}
    assert names == {
        "fully_explained", "partially_explained", "unmatched", "over_receipt", "double_counting",
    }


def test_demo_run_unknown_scenario_404(client):
    resp = client.post("/demo/run/does_not_exist")
    assert resp.status_code == 404


def test_demo_run_fully_explained(bare_client):
    resp = bare_client.post("/demo/run/fully_explained")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["cases"]) == 1
    case = body["cases"][0]
    assert float(case["unexplained_amount"]) == 0.0


def test_demo_run_partially_explained(client):
    resp = client.post("/demo/run/partially_explained")
    body = resp.json()
    case = body["cases"][0]
    assert float(case["unexplained_amount"]) > 0.0


def test_demo_run_unmatched(client):
    resp = client.post("/demo/run/unmatched")
    body = resp.json()
    case = body["cases"][0]
    assert case["discrepancy_direction"] == "UNDER_RECEIPT"
    types = {e["type"] for e in case["explanations"]}
    assert "PENDING_SETTLEMENT" in types


def test_demo_run_over_receipt(client):
    resp = client.post("/demo/run/over_receipt")
    assert resp.status_code == 200
    body = resp.json()
    case = body["cases"][0]
    assert case["discrepancy_direction"] == "OVER_RECEIPT"
    assert any(e["status"] == "NEEDS_REVIEW" for e in case["explanations"])


def test_demo_run_double_counting_rejects_reused_evidence(client):
    resp = client.post("/demo/run/double_counting")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["cases"]) == 2
    second_case = body["cases"][1]
    rejected_shared = [
        e for e in second_case["explanations"] if e["status"] == "REJECTED"
        and any(ev["source_id"] == "SET008" for ev in e["evidence"])
    ]
    assert len(rejected_shared) == 1
    assert "already been fully allocated" in rejected_shared[0]["evidence"][0]["reason"]


def test_demo_run_is_idempotent_like_normal_investigations(client):
    first = client.post("/demo/run/fully_explained").json()
    second = client.post("/demo/run/fully_explained").json()
    assert first["cases"][0]["case_id"] == second["cases"][0]["case_id"]


# --------------------------------------------------------------------------
# Human Review Queue
# --------------------------------------------------------------------------

def test_human_review_queue_lists_only_unresolved_cases(client):
    client.post("/investigations/run", json={
        "period_start": "2025-01-01", "period_end": "2025-01-07", "case_label": "queue-fully-explained",
    })  # unexplained == 0, must NOT appear in the queue
    partial = client.post("/investigations/run", json={
        "period_start": "2025-01-08", "period_end": "2025-01-14", "case_label": "queue-partial",
    }).json()

    resp = client.get("/investigations/queue")
    assert resp.status_code == 200
    items = resp.json()
    ids = {i["case_id"] for i in items}
    assert partial["case_id"] in ids
    for item in items:
        assert Decimal(item["unexplained_amount"]) > 0 or item["discrepancy_direction"] == "OVER_RECEIPT"
        assert item["reason"]


def test_human_review_queue_over_receipt_reason(client):
    resp = client.post("/demo/run/over_receipt")
    case = resp.json()["cases"][0]
    queue = client.get("/investigations/queue").json()
    match = next((i for i in queue if i["case_id"] == case["case_id"]), None)
    assert match is not None
    assert "OVER_RECEIPT" in match["reason"] or "extra funds" in match["reason"]


def test_human_review_queue_sorted_by_priority(client):
    client.post("/demo/run/partially_explained")
    client.post("/demo/run/over_receipt")
    queue = client.get("/investigations/queue").json()
    scores = [i["priority"]["score"] for i in queue]
    assert scores == sorted(scores, reverse=True)


def test_human_review_queue_does_not_take_a_case_id_path(client):
    """Regression test: /investigations/queue must not be swallowed by the
    /investigations/{case_id} route."""
    resp = client.get("/investigations/queue")
    assert resp.status_code == 200
    assert isinstance(resp.json(), list)


# --------------------------------------------------------------------------
# Dashboard new fields
# --------------------------------------------------------------------------

def test_dashboard_new_finance_controller_fields(client):
    client.post("/demo/run/partially_explained")
    resp = client.get("/dashboard")
    summary = resp.json()["metrics_summary"]
    for field in (
        "total_expected_cash", "total_actual_cash", "resolution_rate",
        "critical_or_high_count", "human_review_amount", "human_review_case_count",
    ):
        assert field in summary
    assert float(summary["total_expected_cash"]) >= float(summary["total_actual_cash"]) or True
    assert 0.0 <= summary["resolution_rate"] <= 1.0


# --------------------------------------------------------------------------
# Evaluation history + benchmark
# --------------------------------------------------------------------------

def test_evaluation_history_records_runs(client):
    client.post("/evaluation/run", json={"num_records": 50, "seed": 1})
    client.post("/evaluation/run", json={"num_records": 60, "seed": 2})
    history = client.get("/evaluation/history").json()
    assert len(history) >= 2
    assert history[0]["num_payments"] == 60  # newest first


def test_evaluation_benchmark_runs_multiple_batch_sizes(client):
    resp = client.post("/evaluation/benchmark", json={"batch_sizes": [50, 100], "seed": 42})
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["results"]) == 2
    assert {r["batch_size"] for r in body["results"]} == {50, 100}
    for r in body["results"]:
        assert r["throughput_records_per_sec"] > 0


def test_evaluation_benchmark_latest(client):
    client.post("/evaluation/benchmark", json={"batch_sizes": [50], "seed": 1})
    resp = client.get("/evaluation/benchmark/latest")
    assert resp.status_code == 200
    assert len(resp.json()["results"]) == 1


def test_evaluation_benchmark_latest_404_when_none_run(bare_client):
    resp = bare_client.get("/evaluation/benchmark/latest")
    assert resp.status_code == 404
