"""Deterministic bottleneck detection across dependencies, approvals, departments, and event logs."""

from __future__ import annotations

import json
from typing import Any

from vega.config import parse_dt, utc_now, utc_now_iso
from vega.db import db_session
from vega.services.operations import (
    get_department_task_summary,
    get_task_dependencies,
    get_task_events,
    get_tasks,
    log_audit,
)


def get_blocked_tasks(db_path: str | None = None) -> list[dict[str, Any]]:
    tasks = get_tasks(db_path=db_path)
    return [
        t for t in tasks
        if t["status"] == "blocked" or bool((t.get("latest_blocker") or "").strip())
    ]


def create_recommendation(
    task_id: int | None,
    recommendation: str,
    reason: str,
    action_type: str = "review",
    action_payload: dict[str, Any] | None = None,
    requires_approval: bool = True,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Create a recommendation idempotently if an identical pending recommendation doesn't already exist."""
    status = "pending_approval" if requires_approval else "informational"
    payload_str = json.dumps(action_payload or {})
    now_iso = utc_now_iso()

    with db_session(db_path) as conn:
        existing = conn.execute(
            """
            SELECT * FROM recommendations
            WHERE task_id IS ? AND action_type = ? AND status = 'pending_approval'
            ORDER BY id DESC LIMIT 1
            """,
            (task_id, action_type),
        ).fetchone()
        if existing is not None:
            return dict(existing)

        cur = conn.execute(
            """
            INSERT INTO recommendations (
                task_id, recommendation, reason, status, action_type, action_payload, requires_approval, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                task_id,
                recommendation,
                reason,
                status,
                action_type,
                payload_str,
                1 if requires_approval else 0,
                now_iso,
            ),
        )
        rec_id = int(cur.lastrowid)
        log_audit(
            conn,
            actor_type="agent",
            actor_id="bottleneck_detection_agent",
            action="create_recommendation",
            entity_type="recommendation",
            entity_id=rec_id,
            details={"task_id": task_id, "action_type": action_type, "requires_approval": requires_approval},
        )
        saved = conn.execute("SELECT * FROM recommendations WHERE id = ?", (rec_id,)).fetchone()
        return dict(saved)


def get_recommendations(
    status: str | None = None,
    db_path: str | None = None,
) -> list[dict[str, Any]]:
    query = """
        SELECT
            r.*,
            t.title AS task_title,
            t.status AS task_status,
            t.department_id,
            d.name AS department_name
        FROM recommendations r
        LEFT JOIN tasks t ON r.task_id = t.id
        LEFT JOIN departments d ON t.department_id = d.id
    """
    params: list[Any] = []
    if status and status != "all":
        query += " WHERE r.status = ?"
        params.append(status)
    query += " ORDER BY r.created_at DESC, r.id DESC"
    with db_session(db_path) as conn:
        rows = conn.execute(query, params).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        try:
            item["action_payload"] = json.loads(item.get("action_payload") or "{}")
        except Exception:
            item["action_payload"] = {}
        result.append(item)
    return result


def detect_bottlenecks(
    create_recommendations: bool = True,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Identify observed and possible operational bottlenecks using deterministic database evidence."""
    now = utc_now()
    tasks = get_tasks(db_path=db_path)
    task_map = {t["id"]: t for t in tasks}
    blocked_tasks = get_blocked_tasks(db_path=db_path)
    dept_summary = get_department_task_summary(db_path=db_path)
    deps = get_task_dependencies(db_path=db_path)
    events = get_task_events(limit=200, db_path=db_path)

    findings: list[dict[str, Any]] = []
    created_recs: list[dict[str, Any]] = []

    # 1. Dependency bottlenecks: predecessor incomplete & successor waiting
    for dep in deps:
        if dep["predecessor_status"] != "completed" and dep["successor_status"] != "completed":
            pred_task = task_map.get(dep["predecessor_task_id"])
            succ_task = task_map.get(dep["successor_task_id"])
            pred_blocked = dep["predecessor_status"] == "blocked" or bool(
                pred_task and (pred_task.get("latest_blocker") or "").strip()
            )
            severity = "confirmed" if pred_blocked or (pred_task and pred_task.get("is_overdue")) else "possible"
            evidence = (
                f"Predecessor Task #{dep['predecessor_task_id']} ('{dep['predecessor_title']}', "
                f"status={dep['predecessor_status']}, progress={dep['predecessor_progress']}%) "
                f"is incomplete while Successor Task #{dep['successor_task_id']} ('{dep['successor_title']}', "
                f"status={dep['successor_status']}) depends on it."
            )
            if pred_task and pred_task.get("latest_blocker"):
                evidence += f" Reported blocker: '{pred_task['latest_blocker']}'."

            rec_text = (
                f"Expedite '{dep['predecessor_title']}' and notify approver/owner to unblock '{dep['successor_title']}'."
            )
            findings.append(
                {
                    "type": "dependency_bottleneck",
                    "classification": "Observed Bottleneck" if severity == "confirmed" else "Possible Bottleneck",
                    "task_id": dep["predecessor_task_id"],
                    "task_title": dep["predecessor_title"],
                    "affected_task_id": dep["successor_task_id"],
                    "affected_task_title": dep["successor_title"],
                    "department": pred_task["department_name"] if pred_task else "Unknown",
                    "observed_fact": evidence,
                    "inferred_impact": f"Downstream task '{dep['successor_title']}' cannot safely complete until predecessor resolves.",
                    "recommended_action": rec_text,
                    "requires_approval": True,
                }
            )
            if create_recommendations and severity == "confirmed":
                rec = create_recommendation(
                    task_id=dep["predecessor_task_id"],
                    recommendation=rec_text,
                    reason=evidence,
                    action_type="send_escalation_reminder",
                    action_payload={
                        "task_id": dep["predecessor_task_id"],
                        "affected_task_id": dep["successor_task_id"],
                        "message": (
                            f"Escalation: Task #{dep['predecessor_task_id']} ('{dep['predecessor_title']}') "
                            f"is blocking downstream task '{dep['successor_title']}'. Please resolve or approve."
                        ),
                    },
                    requires_approval=True,
                    db_path=db_path,
                )
                created_recs.append(rec)

    # 2. Approval bottlenecks (tasks involving approvals that are pending/blocked/overdue)
    for t in tasks:
        if t["status"] == "completed":
            continue
        title_lower = (t["title"] + " " + t.get("description", "")).lower()
        blocker_lower = (t.get("latest_blocker") or "").lower()
        is_approval_related = "approv" in title_lower or "approv" in blocker_lower or "sign-off" in blocker_lower
        if is_approval_related and (t["status"] in ("blocked", "pending") or t.get("is_overdue")):
            evidence = (
                f"Task #{t['id']} ('{t['title']}') in {t['department_name']} has status='{t['status']}', "
                f"overdue={t.get('is_overdue')}, blocker='{t.get('latest_blocker') or 'None'}'."
            )
            rec_text = f"Escalate pending approval on '{t['title']}' to department manager/approver."
            findings.append(
                {
                    "type": "approval_bottleneck",
                    "classification": "Observed Bottleneck",
                    "task_id": t["id"],
                    "task_title": t["title"],
                    "affected_task_id": None,
                    "affected_task_title": None,
                    "department": t["department_name"],
                    "observed_fact": evidence,
                    "inferred_impact": "Approval delays commonly stall downstream execution across teams.",
                    "recommended_action": rec_text,
                    "requires_approval": True,
                }
            )
            if create_recommendations:
                rec = create_recommendation(
                    task_id=t["id"],
                    recommendation=rec_text,
                    reason=evidence,
                    action_type="expedite_approval",
                    action_payload={"task_id": t["id"]},
                    requires_approval=True,
                    db_path=db_path,
                )
                created_recs.append(rec)

    # 3. Department workload concentration (accumulating pending/blocked tasks)
    for dept in dept_summary:
        open_backlog = dept["pending"] + dept["blocked"]
        if dept["blocked"] >= 1 or open_backlog >= 3:
            label = "Observed Bottleneck" if dept["blocked"] >= 2 else "Possible Bottleneck"
            evidence = (
                f"Department '{dept['department_name']}' currently has {dept['pending']} pending, "
                f"{dept['blocked']} blocked, and {dept['overdue']} overdue tasks out of {dept['total_tasks']} total."
            )
            findings.append(
                {
                    "type": "department_backlog",
                    "classification": label,
                    "task_id": None,
                    "task_title": f"{dept['department_name']} Queue",
                    "affected_task_id": None,
                    "affected_task_title": None,
                    "department": dept["department_name"],
                    "observed_fact": evidence,
                    "inferred_impact": "Accumulating pending/blocked work indicates possible capacity or review constraint.",
                    "recommended_action": f"Review {dept['department_name']} workload balance and clear blocked items.",
                    "requires_approval": False,
                }
            )

    # 4. Repeated blockers or reassignments from event history
    event_counts: dict[int, dict[str, int]] = {}
    for ev in events:
        tid = ev["task_id"]
        bucket = event_counts.setdefault(tid, {"blocker_reported": 0, "task_reassigned": 0})
        if ev["event_type"] == "blocker_reported":
            bucket["blocker_reported"] += 1
        elif ev["event_type"] == "task_reassigned":
            bucket["task_reassigned"] += 1

    for tid, counts in event_counts.items():
        if counts["blocker_reported"] >= 2 or counts["task_reassigned"] >= 2:
            t = task_map.get(tid)
            if not t or t["status"] == "completed":
                continue
            evidence = (
                f"Event history for Task #{tid} ('{t['title']}') records "
                f"{counts['blocker_reported']} blocker report(s) and {counts['task_reassigned']} reassignment(s)."
            )
            findings.append(
                {
                    "type": "recurring_friction",
                    "classification": "Possible Bottleneck",
                    "task_id": tid,
                    "task_title": t["title"],
                    "affected_task_id": None,
                    "affected_task_title": None,
                    "department": t["department_name"],
                    "observed_fact": evidence,
                    "inferred_impact": "Repeated blockers or reassignments suggest unclear scope or missing prerequisites.",
                    "recommended_action": f"Hold a brief manager check-in on '{t['title']}' to resolve recurring friction.",
                    "requires_approval": False,
                }
            )

    # 5. Long-pending tasks (> 48h since creation with 0 progress)
    for t in tasks:
        if t["status"] == "pending" and int(t["progress"] or 0) == 0:
            created_dt = parse_dt(t.get("created_at"))
            if created_dt and (now - created_dt).total_seconds() >= 48 * 3600:
                findings.append(
                    {
                        "type": "stale_pending",
                        "classification": "Possible Bottleneck",
                        "task_id": t["id"],
                        "task_title": t["title"],
                        "affected_task_id": None,
                        "affected_task_title": None,
                        "department": t["department_name"],
                        "observed_fact": f"Task #{t['id']} has remained 'pending' with 0% progress since {t['created_at']}.",
                        "inferred_impact": "Task may lack kickoff clarity or owner availability.",
                        "recommended_action": f"Confirm kickoff date with {t.get('assignee_name') or 'assignee'}.",
                        "requires_approval": False,
                    }
                )

    with db_session(db_path) as conn:
        log_audit(
            conn,
            actor_type="agent",
            actor_id="bottleneck_detection_agent",
            action="detect_bottlenecks",
            entity_type="bottlenecks",
            entity_id="scan",
            details={"findings_count": len(findings), "blocked_tasks_count": len(blocked_tasks)},
        )

    return {
        "as_of": utc_now_iso(),
        "blocked_tasks_count": len(blocked_tasks),
        "blocked_tasks": blocked_tasks,
        "department_summary": dept_summary,
        "findings": findings,
        "recommendations_created": created_recs,
    }
