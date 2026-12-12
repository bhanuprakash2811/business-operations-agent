"""Idempotent notifications, optional SMTP email, and manager approval execution."""

from __future__ import annotations

import json
import smtplib
from datetime import timedelta
from email.message import EmailMessage
from typing import Any

from vega.config import get_settings, parse_dt, utc_now, utc_now_iso
from vega.db import db_session
from vega.models import ApprovalRequest
from vega.services.operations import (
    ValidationErrorVEGA,
    check_permission,
    log_audit,
    record_task_event,
)


def get_task_owner(task_id: int, db_path: str | None = None) -> dict[str, Any] | None:
    with db_session(db_path) as conn:
        row = conn.execute(
            """
            SELECT
                t.id AS task_id,
                t.title AS task_title,
                t.department_id,
                e.id AS employee_id,
                e.name AS employee_name,
                e.email AS employee_email,
                e.role AS employee_role,
                p.manager_id AS project_manager_id
            FROM tasks t
            LEFT JOIN employees e ON t.assigned_to = e.id
            LEFT JOIN projects p ON t.project_id = p.id
            WHERE t.id = ?
            """,
            (task_id,),
        ).fetchone()
        return dict(row) if row else None


def get_notification_history(
    recipient_id: int | None = None,
    task_id: int | None = None,
    limit: int = 100,
    db_path: str | None = None,
) -> list[dict[str, Any]]:
    query = """
        SELECT
            n.*,
            e.name AS recipient_name,
            e.email AS recipient_email,
            t.title AS task_title
        FROM notifications n
        JOIN employees e ON n.recipient_id = e.id
        LEFT JOIN tasks t ON n.task_id = t.id
        WHERE 1=1
    """
    params: list[Any] = []
    if recipient_id is not None:
        query += " AND n.recipient_id = ?"
        params.append(recipient_id)
    if task_id is not None:
        query += " AND n.task_id = ?"
        params.append(task_id)
    query += " ORDER BY n.created_at DESC, n.id DESC LIMIT ?"
    params.append(limit)
    with db_session(db_path) as conn:
        return [dict(r) for r in conn.execute(query, params).fetchall()]


def send_email_if_configured(
    to_email: str,
    subject: str,
    body: str,
) -> dict[str, Any]:
    """Send real email ONLY if SMTP settings are configured; never fabricate delivery."""
    settings = get_settings()
    if not settings.email_enabled:
        return {
            "sent": False,
            "channel": "in_app",
            "status": "skipped_smtp_not_configured",
            "detail": "SMTP integration is not configured; notification kept in-app only.",
        }
    try:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = settings.smtp_from
        msg["To"] = to_email
        msg.set_content(body)
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as server:
            server.starttls()
            if settings.smtp_user and settings.smtp_password:
                server.login(settings.smtp_user, settings.smtp_password)
            server.send_message(msg)
        return {"sent": True, "channel": "email", "status": "delivered", "detail": f"Email sent to {to_email}."}
    except Exception as exc:
        return {"sent": False, "channel": "email", "status": "failed", "detail": str(exc)}


def create_notification(
    recipient_id: int,
    task_id: int | None,
    message: str,
    channel: str = "in_app",
    actor_id: str = "followup_notification_agent",
    bypass_cooldown: bool = False,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Create an in-app (or configured email) notification with idempotency cooldown."""
    settings = get_settings()
    now = utc_now()
    now_iso = now.isoformat()
    cooldown_cutoff = now - timedelta(hours=settings.notification_cooldown_hours)

    with db_session(db_path) as conn:
        emp = conn.execute(
            "SELECT id, name, email FROM employees WHERE id = ? AND is_active = 1",
            (recipient_id,),
        ).fetchone()
        if emp is None:
            raise ValidationErrorVEGA(f"Active recipient employee {recipient_id} not found.")

        if not bypass_cooldown and task_id is not None:
            recent = conn.execute(
                """
                SELECT id, created_at, message FROM notifications
                WHERE recipient_id = ? AND task_id = ?
                ORDER BY created_at DESC, id DESC LIMIT 1
                """,
                (recipient_id, task_id),
            ).fetchone()
            if recent is not None:
                recent_dt = parse_dt(recent["created_at"])
                if recent_dt is not None and recent_dt >= cooldown_cutoff:
                    return {
                        "created": False,
                        "skipped_reason": f"Cooldown active ({settings.notification_cooldown_hours}h) for recipient={recipient_id}, task={task_id}.",
                        "existing_notification_id": recent["id"],
                        "recipient_id": recipient_id,
                        "recipient_name": emp["name"],
                        "task_id": task_id,
                    }

        actual_channel = "in_app"
        delivery_status = "delivered_in_app"
        if channel == "email":
            email_res = send_email_if_configured(
                to_email=emp["email"],
                subject=f"VEGA Operations Alert (Task #{task_id})" if task_id else "VEGA Operations Alert",
                body=message,
            )
            if email_res["sent"]:
                actual_channel = "email"
                delivery_status = "delivered_email"
            else:
                # Honest fallback: store in-app rather than pretending email succeeded
                actual_channel = "in_app"
                delivery_status = "delivered_in_app (email_not_configured)"

        cur = conn.execute(
            """
            INSERT INTO notifications (recipient_id, task_id, message, channel, delivery_status, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (recipient_id, task_id, message.strip(), actual_channel, delivery_status, now_iso),
        )
        notif_id = int(cur.lastrowid)
        log_audit(
            conn,
            actor_type="agent",
            actor_id=actor_id,
            action="create_notification",
            entity_type="notification",
            entity_id=notif_id,
            details={
                "recipient_id": recipient_id,
                "task_id": task_id,
                "channel": actual_channel,
                "delivery_status": delivery_status,
            },
        )
        saved = conn.execute(
            """
            SELECT n.*, e.name AS recipient_name, t.title AS task_title
            FROM notifications n
            JOIN employees e ON n.recipient_id = e.id
            LEFT JOIN tasks t ON n.task_id = t.id
            WHERE n.id = ?
            """,
            (notif_id,),
        ).fetchone()
        result = dict(saved)
        result["created"] = True
        return result


def get_approvals(limit: int = 100, db_path: str | None = None) -> list[dict[str, Any]]:
    with db_session(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                a.*,
                e.name AS approver_name,
                r.recommendation,
                r.task_id,
                r.action_type
            FROM approvals a
            JOIN employees e ON a.approver_id = e.id
            JOIN recommendations r ON a.recommendation_id = r.id
            ORDER BY a.decided_at DESC, a.id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


def process_approval(
    recommendation_id: int,
    payload: ApprovalRequest,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Record manager approval/rejection and execute approved consequential actions safely."""
    approver = check_permission(payload.approver_id, ("manager", "admin"), db_path=db_path)
    now_iso = utc_now_iso()

    with db_session(db_path) as conn:
        rec_row = conn.execute(
            "SELECT * FROM recommendations WHERE id = ?",
            (recommendation_id,),
        ).fetchone()
        if rec_row is None:
            raise ValidationErrorVEGA(f"Recommendation {recommendation_id} not found.")
        rec = dict(rec_row)
        if rec["status"] not in ("pending_approval", "informational"):
            raise ValidationErrorVEGA(
                f"Recommendation {recommendation_id} already finalized with status '{rec['status']}'."
            )

        cur = conn.execute(
            """
            INSERT INTO approvals (recommendation_id, approver_id, decision, comments, decided_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (recommendation_id, payload.approver_id, payload.decision, payload.comments.strip(), now_iso),
        )
        approval_id = int(cur.lastrowid)

        execution_note = "No automatic action configured."
        final_rec_status = payload.decision

        if payload.decision == "approved":
            try:
                action_payload = json.loads(rec.get("action_payload") or "{}")
            except Exception:
                action_payload = {}

            action_type = rec.get("action_type", "review")
            task_id = rec.get("task_id")

            if action_type in ("send_escalation_reminder", "expedite_approval") and task_id is not None:
                task_row = conn.execute(
                    """
                    SELECT t.*, p.manager_id, d.name AS department_name
                    FROM tasks t
                    JOIN projects p ON t.project_id = p.id
                    JOIN departments d ON t.department_id = d.id
                    WHERE t.id = ?
                    """,
                    (task_id,),
                ).fetchone()
                if task_row:
                    # Notify task assignee and/or department manager
                    dept_mgr = conn.execute(
                        "SELECT id FROM employees WHERE department_id = ? AND role IN ('manager', 'admin') AND is_active = 1 LIMIT 1",
                        (task_row["department_id"],),
                    ).fetchone()
                    recipients = []
                    if task_row["assigned_to"]:
                        recipients.append(task_row["assigned_to"])
                    if dept_mgr and dept_mgr["id"] not in recipients:
                        recipients.append(dept_mgr["id"])
                    if task_row["manager_id"] and task_row["manager_id"] not in recipients:
                        recipients.append(task_row["manager_id"])

                    msg = action_payload.get(
                        "message",
                        f"[Manager-Approved Escalation] Action required on '{task_row['title']}': {rec['recommendation']}",
                    )
                    sent_count = 0
                    for rid in recipients:
                        conn.execute(
                            """
                            INSERT INTO notifications (recipient_id, task_id, message, channel, delivery_status, created_at)
                            VALUES (?, ?, ?, 'in_app', 'delivered_in_app', ?)
                            """,
                            (rid, task_id, msg, now_iso),
                        )
                        sent_count += 1
                    record_task_event(
                        conn,
                        task_id=task_id,
                        actor_id=payload.approver_id,
                        event_type="escalation_approved",
                        event_description=f"Manager {approver['name']} approved escalation; {sent_count} notification(s) dispatched.",
                    )
                    execution_note = f"Dispatched {sent_count} escalation notification(s)."
                    final_rec_status = "executed"

            elif action_type in ("reassign_task", "assign_planned_task") and task_id is not None:
                new_emp_id = action_payload.get("assigned_to") or action_payload.get("new_assignee_id")
                if new_emp_id:
                    emp = conn.execute(
                        "SELECT id, name FROM employees WHERE id = ? AND is_active = 1",
                        (new_emp_id,),
                    ).fetchone()
                    if emp:
                        conn.execute(
                            "UPDATE tasks SET assigned_to = ?, updated_at = ? WHERE id = ?",
                            (new_emp_id, now_iso, task_id),
                        )
                        record_task_event(
                            conn,
                            task_id=task_id,
                            actor_id=payload.approver_id,
                            event_type="task_reassigned",
                            event_description=f"Approved assignment to {emp['name']}.",
                        )
                        execution_note = f"Task #{task_id} assigned to {emp['name']}."
                        final_rec_status = "executed"

            elif action_type == "extend_deadline" and task_id is not None:
                new_due = action_payload.get("new_due_date")
                if new_due:
                    conn.execute(
                        "UPDATE tasks SET due_date = ?, updated_at = ? WHERE id = ?",
                        (new_due, now_iso, task_id),
                    )
                    record_task_event(
                        conn,
                        task_id=task_id,
                        actor_id=payload.approver_id,
                        event_type="deadline_extended",
                        event_description=f"Approved deadline change to {new_due}.",
                    )
                    execution_note = f"Task #{task_id} due date updated to {new_due}."
                    final_rec_status = "executed"

        conn.execute(
            "UPDATE recommendations SET status = ? WHERE id = ?",
            (final_rec_status, recommendation_id),
        )
        log_audit(
            conn,
            actor_type="manager",
            actor_id=payload.approver_id,
            action=f"approval_{payload.decision}",
            entity_type="recommendation",
            entity_id=recommendation_id,
            details={
                "approval_id": approval_id,
                "final_status": final_rec_status,
                "execution_note": execution_note,
                "comments": payload.comments,
            },
        )
        return {
            "approval_id": approval_id,
            "recommendation_id": recommendation_id,
            "decision": payload.decision,
            "recommendation_status": final_rec_status,
            "approver_name": approver["name"],
            "execution_note": execution_note,
            "decided_at": now_iso,
        }
