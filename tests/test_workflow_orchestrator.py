"""Tests for n8n-style DAG workflow orchestration, live streaming, and canvas rendering."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from vega.orchestrator import (
    execute_workflow,
    get_workflow_run_snapshot,
    get_workflow_runs,
    iter_execute_workflow,
    list_workflows,
)
from vega.seed import seed_demo_data
from vega.ui_workflow_canvas import build_idle_snapshot, render_n8n_canvas_html


@pytest.fixture()
def demo_db(tmp_path):
    db_file = str(tmp_path / "test_wf.db")
    seed_demo_data(force_reset=True, db_path=db_file)
    return db_file


def test_live_streaming_and_conditional_branching(demo_db):
    workflows = list_workflows()
    assert len(workflows) == 3

    snapshots = list(
        iter_execute_workflow(
            workflow_id="daily_ops_pipeline",
            actor_id=1,
            step_delay_sec=0.0,
            db_path=demo_db,
        )
    )
    # Emits multiple live steps as nodes start and complete
    assert len(snapshots) >= 8
    final_snap = snapshots[-1]
    assert final_snap["run_status"] == "waiting_approval"  # Demo seed has pending approvals
    assert final_snap["node_states"]["trigger"]["status"] == "success"
    assert final_snap["node_states"]["risk"]["status"] == "success"
    assert final_snap["node_states"]["bottleneck"]["status"] == "success"
    assert final_snap["node_states"]["followup"]["status"] == "success"
    assert final_snap["node_states"]["approval_gate"]["status"] == "waiting_approval"
    assert final_snap["node_states"]["no_escalation"]["status"] == "skipped"
    assert final_snap["node_states"]["daily_report"]["status"] == "success"

    # Canvas HTML renders cleanly with nodes, edges, and status badges
    html_out = render_n8n_canvas_html(final_snap)
    assert "Daily Operations Monitor" in html_out
    assert "wf-node" in html_out
    assert "edges-layer" in html_out


def test_disabled_optional_node_and_historical_replay(demo_db):
    snap = execute_workflow(
        workflow_id="daily_ops_pipeline",
        actor_id=1,
        disabled_nodes=["followup"],
        db_path=demo_db,
    )
    assert snap["node_states"]["followup"]["status"] == "skipped"
    assert snap["node_states"]["approval_gate"]["status"] in ("waiting_approval", "success")
    assert snap["node_states"]["daily_report"]["status"] == "success"

    runs = get_workflow_runs(limit=10, db_path=demo_db)
    assert len(runs) == 1
    replayed = get_workflow_run_snapshot(runs[0]["id"], db_path=demo_db)
    assert replayed is not None
    assert replayed["run_id"] == runs[0]["id"]
    assert replayed["node_states"]["followup"]["status"] == "skipped"


def test_objective_planner_and_blocker_flows(demo_db):
    idle = build_idle_snapshot(list_workflows()[0])
    assert idle["run_status"] == "idle"

    blocker_snap = execute_workflow("blocker_escalation_flow", actor_id=1, db_path=demo_db)
    assert blocker_snap["node_states"]["bottleneck"]["status"] == "success"
    assert blocker_snap["node_states"]["healthy_path"]["status"] == "skipped"

    planner_snap = execute_workflow(
        "objective_planner_flow",
        actor_id=1,
        params={"objective": "Launch Q2 security compliance audit", "auto_assign": False},
        db_path=demo_db,
    )
    assert planner_snap["node_states"]["planning"]["status"] == "success"
    assert planner_snap["node_states"]["auto_assigned"]["status"] == "skipped"
    assert planner_snap["node_states"]["approval_gate"]["status"] == "waiting_approval"
    assert planner_snap["node_states"]["risk_baseline"]["status"] == "success"


def test_workflow_api_endpoints(tmp_path, monkeypatch):
    db_file = str(tmp_path / "test_wf_api.db")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    seed_demo_data(force_reset=True, db_path=db_file)

    from api import app
    client = TestClient(app)

    wfs = client.get("/api/workflows")
    assert wfs.status_code == 200
    assert len(wfs.json()) == 3

    exec_resp = client.post(
        "/api/workflows/daily_ops_pipeline/execute",
        headers={"X-Actor-Id": "1"},
        json={"params": {"stale_hours": 12}, "disabled_nodes": []},
    )
    assert exec_resp.status_code == 200
    run_id = exec_resp.json()["run_id"]

    runs_resp = client.get("/api/workflows/runs")
    assert runs_resp.status_code == 200
    assert any(r["id"] == run_id for r in runs_resp.json())

    detail_resp = client.get(f"/api/workflows/runs/{run_id}")
    assert detail_resp.status_code == 200
    assert detail_resp.json()["run_id"] == run_id
