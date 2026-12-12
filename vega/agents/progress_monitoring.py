"""Agent 2: Progress Monitoring Agent."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from vega.config import parse_dt, utc_now
from vega.models import AgentResult, ProgressUpdateCreate
from vega.services.operations import (
    get_recent_updates,
    get_task,
    get_task_events,
    get_tasks,
    submit_progress_update,
)
from vega.agents.base import build_error_result, record_agent_audit

AGENT_NAME = "progress_monitoring_agent"


def run_progress_monitoring_agent(
    new_update: ProgressUpdateCreate | None = None,
    stale_hours: int = 24,
    db_path: str | None = None,
) -> AgentResult:
    """Collect/validate updates, preserve auditability, and identify missing updates & incomplete work."""
    try:
        submitted_record = None
        if new_update is not None:
            submitted_record = submit_progress_update(new_update, db_path=db_path)

        now = utc_now()
        tasks = get_tasks(db_path=db_path)
        recent_updates = get_recent_updates(limit=50, db_path=db_path)
        updates_by_task: dict[int, list[dict[str, Any]]] = {}
        for u in recent_updates:
            updates_by_task.setdefault(u["task_id"], []).append(u)

        incomplete_tasks = [t for t in tasks if t["status"] != "completed"]
        missing_update_tasks: list[dict[str, Any]] = []
        cutoff = now - timedelta(hours=stale_hours)

        for t in incomplete_tasks:
            task_updates = updates_by_task.get(t["id"], [])
            latest_upd = task_updates[0] if task_updates else None
            latest_dt = parse_dt(latest_upd["submitted_at"]) if latest_upd else None
            if latest_dt is None or latest_dt < cutoff:
                missing_update_tasks.append(
                    {
                        "task_id": t["id"],
                        "title": t["title"],
                        "department": t["department_name"],
                        "assignee": t.get("assignee_name") or "Unassigned",
                        "status": t["status"],
                        "progress": t["progress"],
                        "last_update_at": latest_upd["submitted_at"] if latest_upd else "Never",
                        "progress_source": "employee_reported" if latest_upd else "initial_task_record",
                    }
                )

        # Build concise summary of recent employee-reported updates
        summarized_updates = []
        for u in recent_updates[:10]:
            summarized_updates.append(
                {
                    "update_id": u["id"],
                    "task_id": u["task_id"],
                    "task_title": u["task_title"],
                    "employee_name": u["employee_name"],
                    "reported_status": u["status"],
                    "reported_progress": u["progress"],
                    "blocker": u["blocker"],
                    "submitted_at": u["submitted_at"],
                    "verification_state": "employee_reported_unverified",
                }
            )

        data = [
            {
                "submitted_update": submitted_record,
                "incomplete_task_count": len(incomplete_tasks),
                "missing_update_count": len(missing_update_tasks),
                "missing_update_tasks": missing_update_tasks,
                "recent_employee_updates": summarized_updates,
            }
        ]
        if new_update is not None and submitted_record:
            # Attach chronological events for the updated task
            data[0]["task_events"] = get_task_events(task_id=new_update.task_id, limit=10, db_path=db_path)

        record_agent_audit(
            AGENT_NAME,
            "monitor_progress",
            {
                "submitted_new_update": bool(new_update),
                "incomplete_tasks": len(incomplete_tasks),
                "missing_updates": len(missing_update_tasks),
            },
            db_path=db_path,
        )
        return AgentResult(
            agent=AGENT_NAME,
            status="success",
            summary=(
                f"Monitored {len(tasks)} tasks: {len(incomplete_tasks)} incomplete, "
                f"{len(missing_update_tasks)} missing an update in the last {stale_hours}h, "
                f"{len(recent_updates)} employee-reported updates on record."
            ),
            data=data,
            recommendations=[],
            requires_approval=False,
            errors=[],
            source_attribution=[
                "SQLite Database (tasks, progress_updates, task_events)",
                "Employee-Reported Progress Records",
            ],
        )
    except Exception as exc:
        return build_error_result(AGENT_NAME, str(exc))
