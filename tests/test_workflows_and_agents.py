"""End-to-end tests for workflows, RBAC, idempotency, agents, and reporting."""

from __future__ import annotations

import pytest

from vega.agents.master import handle_manager_request, run_full_monitoring_workflow
from vega.agents.task_planning import run_task_planning_agent
from vega.models import ApprovalRequest, ProgressUpdateCreate, TaskCreate
from vega.seed import seed_demo_data
from vega.services.bottleneck import get_recommendations
from vega.services.notifications import create_notification, get_notification_history, process_approval
from vega.services.operations import (
    PermissionErrorVEGA,
    create_task,
    get_audit_logs,
    get_dashboard_metrics,
    get_employees,
    get_projects,
    get_task,
    get_tasks,
    submit_progress_update,
)
from vega.services.reporting import format_report_csv, format_report_markdown, generate_daily_report


@pytest.fixture()
def demo_db(tmp_path):
    db_file = str(tmp_path / "test_vega_wf.db")
    seed_demo_data(force_reset=True, db_path=db_file)
    return db_file


def test_seed_dataset_and_rbac(demo_db):
    emps = get_employees(db_path=demo_db)
    tasks = get_tasks(db_path=demo_db)
    projects = get_projects(db_path=demo_db)
    assert len(emps) == 10
    assert len(tasks) == 18
    assert len(projects) == 3

    employee_user = next(e for e in emps if e["role"] == "employee")
    manager_user = next(e for e in emps if e["role"] == "manager" and e["department_name"] == "Marketing")

    # Employee cannot create tasks
    with pytest.raises(PermissionErrorVEGA):
        create_task(
            TaskCreate(
                project_id=projects[0]["id"],
                title="Unauthorized task",
                department_id=employee_user["department_id"],
                start_date="2026-12-12T09:00:00",
                due_date="2026-12-14T18:00:00",
            ),
            actor_id=employee_user["id"],
            db_path=demo_db,
        )

    # Manager can create and assign task
    created = create_task(
        TaskCreate(
            project_id=projects[0]["id"],
            title="Verify ad tracking pixels",
            department_id=manager_user["department_id"],
            assigned_to=employee_user["id"],
            priority="high",
            start_date="2026-12-12T09:00:00",
            due_date="2026-12-14T18:00:00",
        ),
        actor_id=manager_user["id"],
        db_path=demo_db,
    )
    assert created["title"] == "Verify ad tracking pixels"
    assert len(get_tasks(db_path=demo_db)) == 19


def test_progress_update_persistence_and_dashboard_sync(demo_db):
    tasks = get_tasks(db_path=demo_db)
    target = next(t for t in tasks if t["title"] == "Content preparation")
    upd = submit_progress_update(
        ProgressUpdateCreate(
            task_id=target["id"],
            employee_id=target["assigned_to"],
            status="completed",
            progress=100,
            work_completed="Finalized all 4 launch emails and landing copy.",
            blocker="",
            expected_completion="2026-12-12T17:00:00",
            notes="Ready for review",
        ),
        db_path=demo_db,
    )
    assert upd["progress"] == 100
    refreshed = get_task(target["id"], db_path=demo_db)
    assert refreshed["status"] == "completed"
    assert refreshed["progress"] == 100


def test_notification_idempotency_and_approval_execution(demo_db):
    tasks = get_tasks(db_path=demo_db)
    target = next(t for t in tasks if t["title"] == "API rate-limiting middleware")

    first = create_notification(
        recipient_id=target["assigned_to"],
        task_id=target["id"],
        message="Please update API rate-limiting progress.",
        db_path=demo_db,
    )
    assert first["created"] is True

    second = create_notification(
        recipient_id=target["assigned_to"],
        task_id=target["id"],
        message="Please update API rate-limiting progress.",
        db_path=demo_db,
    )
    assert second["created"] is False
    assert "Cooldown active" in second["skipped_reason"]

    # Manager approval execution
    pending = get_recommendations(status="pending_approval", db_path=demo_db)
    assert len(pending) >= 1
    emps = get_employees(db_path=demo_db)
    emp_user = next(e for e in emps if e["role"] == "employee")
    mgr_user = next(e for e in emps if e["role"] == "admin")

    with pytest.raises(PermissionErrorVEGA):
        process_approval(
            pending[0]["id"],
            ApprovalRequest(approver_id=emp_user["id"], decision="approved", comments="nope"),
            db_path=demo_db,
        )

    before_notif_count = len(get_notification_history(limit=200, db_path=demo_db))
    result = process_approval(
        pending[0]["id"],
        ApprovalRequest(approver_id=mgr_user["id"], decision="approved", comments="Approved escalation"),
        db_path=demo_db,
    )
    assert result["decision"] == "approved"
    assert result["recommendation_status"] in ("approved", "executed")
    after_notif_count = len(get_notification_history(limit=200, db_path=demo_db))
    assert after_notif_count >= before_notif_count


def test_master_agent_and_subagents_demo_mode(demo_db):
    wf = run_full_monitoring_workflow(actor_id=1, db_path=demo_db)
    assert wf["status"] == "success"
    assert len(wf["subagent_results"]) == 5

    for query, expected_agent in [
        ("What tasks are overdue?", "deadline_risk_agent"),
        ("Which tasks are blocked?", "bottleneck_detection_agent"),
        ("Remind employees about pending tasks", "followup_notification_agent"),
        ("Generate today's report", "reporting_analytics_agent"),
        ("Show today's updates", "progress_monitoring_agent"),
        ("Create a project plan for Q2 security audit", "task_planning_agent"),
    ]:
        resp = handle_manager_request(query, actor_id=1, role="admin", db_path=demo_db)
        assert resp["status"] == "success"
        assert expected_agent in resp["agents_invoked"]
        assert resp["answer"]

    # Ambiguous task planning objective triggers clarification guardrail
    clarify = run_task_planning_agent("plan", db_path=demo_db)
    assert clarify.status == "partial"
    assert "Clarification" in clarify.summary

    # Grounded daily report & exports
    metrics = get_dashboard_metrics(db_path=demo_db)
    report = generate_daily_report(db_path=demo_db)
    assert report["overall_metrics"]["total_tasks"] == metrics["total_tasks"]
    md = format_report_markdown(report)
    csv_out = format_report_csv(report)
    assert "VEGA Daily Business Operations Report" in md
    assert "Marketing" in csv_out
    assert len(get_audit_logs(db_path=demo_db)) > 0
