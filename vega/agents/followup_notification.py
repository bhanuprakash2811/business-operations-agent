"""Agent 4: Follow-up and Notification Agent."""

from __future__ import annotations

from typing import Any

from vega.config import parse_dt, utc_now
from vega.models import AgentResult
from vega.services.bottleneck import create_recommendation
from vega.services.notifications import (
    create_notification,
    get_notification_history,
    get_task_owner,
)
from vega.services.operations import get_tasks
from vega.services.risk_engine import evaluate_all_tasks_risk
from vega.agents.base import build_error_result, record_agent_audit

AGENT_NAME = "followup_notification_agent"


def run_followup_notification_agent(
    due_within_hours: int = 48,
    include_overdue: bool = True,
    channel: str = "in_app",
    db_path: str | None = None,
) -> AgentResult:
    """Generate contextual, idempotent reminders and stage high-impact escalations for manager approval."""
    try:
        now = utc_now()
        risks = evaluate_all_tasks_risk(persist=False, db_path=db_path)
        tasks_by_id = {t["id"]: t for t in get_tasks(db_path=db_path)}

        sent_notifications: list[dict[str, Any]] = []
        skipped_notifications: list[dict[str, Any]] = []
        escalation_recs: list[dict[str, Any]] = []

        for r in risks:
            tid = r["task_id"]
            task = tasks_by_id.get(tid)
            if not task or task["status"] == "completed":
                continue

            due_dt = parse_dt(task["due_date"])
            hours_rem = ((due_dt - now).total_seconds() / 3600.0) if due_dt else None
            is_overdue = hours_rem is not None and hours_rem < 0
            is_due_soon = hours_rem is not None and 0 <= hours_rem <= due_within_hours

            if not ((include_overdue and is_overdue) or is_due_soon or r["risk_level"] in ("High", "Critical")):
                continue

            owner = get_task_owner(tid, db_path=db_path)
            recipient_id = (owner or {}).get("employee_id") or (owner or {}).get("project_manager_id")
            if not recipient_id:
                continue

            if is_overdue:
                msg = (
                    f"Overdue Reminder: Task #{tid} ('{task['title']}') was due {task['due_date']} "
                    f"(current progress: {task['progress']}%, status: {task['status']}). Please submit an update."
                )
            elif task["status"] == "blocked":
                msg = (
                    f"Blocker Follow-up: Task #{tid} ('{task['title']}') is marked blocked. "
                    f"Reason: {task.get('latest_blocker') or 'Pending dependency/approval'}."
                )
            else:
                msg = (
                    f"Deadline Reminder: Task #{tid} ('{task['title']}') is due {task['due_date']} "
                    f"(progress: {task['progress']}%). Please share today's status update."
                )

            res = create_notification(
                recipient_id=recipient_id,
                task_id=tid,
                message=msg,
                channel=channel,
                actor_id=AGENT_NAME,
                db_path=db_path,
            )
            if res.get("created"):
                sent_notifications.append(res)
            else:
                skipped_notifications.append(res)

            # High-impact escalations require manager approval before notifying leadership/cross-team
            if r["risk_level"] == "Critical" and (is_overdue or task["status"] == "blocked"):
                rec = create_recommendation(
                    task_id=tid,
                    recommendation=f"Send manager escalation for Critical task '{task['title']}' ({task['department_name']}).",
                    reason="; ".join(r.get("reasons") or []),
                    action_type="send_escalation_reminder",
                    action_payload={
                        "task_id": tid,
                        "message": f"[ESCALATION] Critical task #{tid} ('{task['title']}') requires immediate attention.",
                    },
                    requires_approval=True,
                    db_path=db_path,
                )
                escalation_recs.append(rec)

        history = get_notification_history(limit=20, db_path=db_path)
        record_agent_audit(
            AGENT_NAME,
            "run_followups",
            {
                "sent": len(sent_notifications),
                "skipped_cooldown": len(skipped_notifications),
                "escalations_staged": len(escalation_recs),
            },
            db_path=db_path,
        )
        return AgentResult(
            agent=AGENT_NAME,
            status="success",
            summary=(
                f"Follow-up run complete: {len(sent_notifications)} notification(s) recorded, "
                f"{len(skipped_notifications)} skipped due to cooldown, "
                f"{len(escalation_recs)} escalation(s) staged for manager approval."
            ),
            data=[
                {
                    "sent_notifications": sent_notifications,
                    "skipped_notifications": skipped_notifications,
                    "recent_history": history,
                }
            ],
            recommendations=escalation_recs,
            requires_approval=len(escalation_recs) > 0,
            errors=[],
            source_attribution=[
                "In-App Notification Center (notifications table)",
                "Idempotency Cooldown Guardrail",
            ],
        )
    except Exception as exc:
        return build_error_result(AGENT_NAME, str(exc))
