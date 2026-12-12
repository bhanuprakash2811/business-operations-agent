"""FastAPI endpoint smoke and integration tests."""

from __future__ import annotations

import os
import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_file = str(tmp_path / "test_api.db")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    from vega.seed import seed_demo_data
    seed_demo_data(force_reset=True, db_path=db_file)
    from api import app
    return TestClient(app)


def test_api_endpoints(client: TestClient):
    dash = client.get("/api/dashboard")
    assert dash.status_code == 200
    assert dash.json()["total_tasks"] == 18

    tasks = client.get("/api/tasks")
    assert tasks.status_code == 200
    assert len(tasks.json()) == 18

    detail = client.get("/api/tasks/1")
    assert detail.status_code == 200
    assert "events" in detail.json()

    # Employee (id=3) should get 403 creating a task
    forbidden = client.post(
        "/api/tasks",
        headers={"X-Actor-Id": "3"},
        json={
            "project_id": 1,
            "title": "Blocked by RBAC",
            "department_id": 1,
            "start_date": "2026-12-12T09:00:00",
            "due_date": "2026-12-14T18:00:00",
        },
    )
    assert forbidden.status_code == 403

    # Admin (id=1) can create a task
    created = client.post(
        "/api/tasks",
        headers={"X-Actor-Id": "1"},
        json={
            "project_id": 1,
            "title": "API Created Task",
            "department_id": 1,
            "assigned_to": 3,
            "priority": "high",
            "start_date": "2026-12-12T09:00:00",
            "due_date": "2026-12-15T18:00:00",
        },
    )
    assert created.status_code == 201
    new_id = created.json()["id"]

    # Submit employee progress update
    upd = client.post(
        f"/api/tasks/{new_id}/updates",
        json={
            "task_id": new_id,
            "employee_id": 3,
            "status": "in_progress",
            "progress": 50,
            "work_completed": "Halfway done via API test",
            "blocker": "",
            "expected_completion": "2026-12-15T17:00:00",
        },
    )
    assert upd.status_code == 201

    risks = client.get("/api/risks")
    assert risks.status_code == 200
    assert len(risks.json()) >= 18

    mon = client.post("/api/monitor/run", headers={"X-Actor-Id": "1"})
    assert mon.status_code == 200
    assert mon.json()["status"] == "success"

    chat = client.post(
        "/api/agent/chat",
        json={"message": "What tasks are overdue?", "actor_id": 1, "role": "admin"},
    )
    assert chat.status_code == 200
    assert "deadline_risk_agent" in chat.json()["agents_invoked"]

    notifs = client.get("/api/notifications")
    assert notifs.status_code == 200

    rep = client.get("/api/reports/daily")
    assert rep.status_code == 200
    assert rep.json()["overall_metrics"]["total_tasks"] == 19

    wfs = client.get("/api/workflows")
    assert wfs.status_code == 200
    assert len(wfs.json()) == 3

    wf_exec = client.post("/api/workflows/daily_ops_pipeline/execute", headers={"X-Actor-Id": "1"})
    assert wf_exec.status_code == 200
    run_id = wf_exec.json()["run_id"]

    wf_runs = client.get("/api/workflows/runs")
    assert wf_runs.status_code == 200
    assert any(r["id"] == run_id for r in wf_runs.json())

    wf_detail = client.get(f"/api/workflows/runs/{run_id}")
    assert wf_detail.status_code == 200
    assert wf_detail.json()["run_id"] == run_id
