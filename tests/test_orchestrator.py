"""Tests for n8n-style DAG Workflow & Orchestration Engine and HTML Canvas."""

from __future__ import annotations

import pytest

from vega.orchestrator import (
    execute_workflow,
    get_workflow,
    get_workflow_run_snapshot,
    get_workflow_runs,
    iter_execute_workflow,
    list_workflows,
)
from vega.seed import seed_demo_data
from vega.ui_workflow_canvas import build_idle_snapshot, render_n8n_canvas_html


@pytest.fixture()
def demo_db(tmp_path):
    db_file = str(tmp_path / "test_wf_orch.db")
    seed_demo_data(force_reset=True, db_path=db_file)
    return db_file


def test_list_workflows_and_idle_canvas():
    wfs = list_workflows()
    assert len(wfs) == 3
    ids = {w["id"] for w in wfs}
    assert {"daily_ops_pipeline", "blocker_escalation_flow", "objective_planner_flow"} == ids

    wf = get_workflow("daily_ops_pipeline").model_dump()
    idle_snap = build_idle_snapshot(wf)
    html_out = render_n8n_canvas_html(idle_snap)
    assert "Daily Operations Monitor" in html_out
    assert "<svg" in html_out
    assert "Progress Monitor" in html_out


def test_live_streaming_execution_and_persistence(demo_db):
    snapshots = list(
        iter_execute_workflow(
            workflow_id="daily_ops_pipeline",
            actor_id=1,
            step_delay_sec=0.0,
            db_path=demo_db,
        )
    )
    # Should yield initial snapshot + node running/complete transitions + final snapshot
    assert len(snapshots) >= 8
    final = snapshots[-1]
    assert final["run_status"] == "waiting_approval"  # Demo dataset has pending approvals
    assert final["node_states"]["progress"]["status"] == "success"
    assert final["node_states"]["risk"]["status"] == "success"
    assert final["node_states"]["bottleneck"]["status"] == "success"
    assert final["node_states"]["if_attention"]["output"]["evaluated_to"] is True
    assert final["node_states"]["followup"]["status"] == "success"
    assert final["node_states"]["approval_gate"]["status"] == "waiting_approval"
    assert final["node_states"]["no_escalation"]["status"] == "skipped"
    assert final["node_states"]["daily_report"]["status"] == "success"

    # Verify DB persistence & replay reconstruction
    runs = get_workflow_runs(limit=10, db_path=demo_db)
    assert len(runs) == 1
    replayed = get_workflow_run_snapshot(runs[0]["id"], db_path=demo_db)
    assert replayed is not None
    assert replayed["run_status"] == "waiting_approval"
    assert replayed["node_states"]["daily_report"]["status"] == "success"


def test_optional_node_disable_and_planner_workflow(demo_db):
    snap = execute_workflow(
        workflow_id="daily_ops_pipeline",
        actor_id=1,
        disabled_nodes=["followup"],
        db_path=demo_db,
    )
    assert snap["node_states"]["followup"]["status"] == "skipped"

    plan_snap = execute_workflow(
        workflow_id="objective_planner_flow",
        actor_id=1,
        params={"objective": "Launch Q2 partner marketing campaign", "auto_assign": False},
        db_path=demo_db,
    )
    assert plan_snap["node_states"]["planning"]["status"] == "success"
    assert plan_snap["node_states"]["if_auto"]["output"]["evaluated_to"] is False
    assert plan_snap["node_states"]["auto_assigned"]["status"] == "skipped"
    assert plan_snap["node_states"]["approval_gate"]["status"] == "waiting_approval"
    assert plan_snap["node_states"]["risk_baseline"]["status"] == "success"
