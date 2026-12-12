"""Deterministic rule-based deadline and risk scoring engine (rule-v1)."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from vega.config import parse_dt, utc_now, utc_now_iso
from vega.db import db_session
from vega.services.operations import get_task_dependencies, get_tasks, log_audit

RULE_VERSION = "rule-v1 (deterministic)"

RISK_ORDER = ["Low", "Medium", "High", "Critical"]
RISK_SCORE_MAP = {
    "Low": 20,
    "Medium": 50,
    "High": 75,
    "Critical": 95,
}


def calculate_expected_progress(task: dict[str, Any], now: datetime | None = None) -> int:
    """Compute linear expected progress (0-100) between start_date and due_date."""
    ref = now or utc_now()
    start_dt = parse_dt(task.get("start_date"))
    due_dt = parse_dt(task.get("due_date"))
    if start_dt is None or due_dt is None:
        return 50
    if ref <= start_dt:
        return 0
    if ref >= due_dt:
        return 100
    total_seconds = (due_dt - start_dt).total_seconds()
    if total_seconds <= 0:
        return 100
    elapsed = (ref - start_dt).total_seconds()
    return int(round(max(0.0, min(1.0, elapsed / total_seconds)) * 100))


def calculate_deadline_status(task: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    """Deterministically evaluate deadline status relative to current time."""
    ref = now or utc_now()
    due_dt = parse_dt(task.get("due_date"))
    status = task.get("status", "pending")
    if status == "completed":
        return {"deadline_status": "completed", "hours_remaining": None}
    if due_dt is None:
        return {"deadline_status": "no_due_date", "hours_remaining": None}

    hours_remaining = round((due_dt - ref).total_seconds() / 3600.0, 1)
    if hours_remaining < 0:
        d_status = "overdue"
    elif hours_remaining <= 24:
        d_status = "due_within_24h"
    elif hours_remaining <= 48:
        d_status = "due_within_48h"
    else:
        d_status = "on_schedule"
    return {"deadline_status": d_status, "hours_remaining": hours_remaining}


def calculate_risk_score(
    task: dict[str, Any],
    dependencies: list[dict[str, Any]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Apply deterministic rule-v1 risk scoring with explicit explainable reasons."""
    ref = now or utc_now()
    status = task.get("status", "pending")
    progress = int(task.get("progress", 0) or 0)
    latest_blocker = (task.get("latest_blocker") or "").strip()
    deadline_info = calculate_deadline_status(task, now=ref)
    d_status = deadline_info["deadline_status"]
    hours_remaining = deadline_info["hours_remaining"]
    expected_progress = calculate_expected_progress(task, now=ref)

    if status == "completed":
        return {
            "task_id": task["id"],
            "risk_level": "Low",
            "risk_score": 0,
            "reasons": ["Task is marked completed."],
            "deadline_status": "completed",
            "hours_remaining": None,
            "expected_progress": 100,
            "model_or_rule_version": RULE_VERSION,
        }

    reasons: list[str] = []
    if d_status == "overdue":
        base_level = "Critical"
        reasons.append(
            f"Overdue by {abs(hours_remaining)} hours (due {task.get('due_date')})."
        )
    elif d_status == "due_within_24h":
        base_level = "High"
        reasons.append(
            f"Due within 24 hours ({hours_remaining}h remaining) and status is '{status}' ({progress}% complete)."
        )
    elif d_status == "due_within_48h" and progress < expected_progress:
        base_level = "Medium"
        reasons.append(
            f"Due within 48 hours ({hours_remaining}h remaining) and actual progress ({progress}%) "
            f"is behind expected progress ({expected_progress}%)."
        )
    else:
        base_level = "Low"
        if progress < expected_progress and expected_progress - progress >= 20:
            reasons.append(
                f"Progress ({progress}%) trails linear schedule ({expected_progress}%), "
                f"though deadline is >48h away ({hours_remaining}h remaining)."
            )
        else:
            reasons.append("Deadline and progress are within normal rule-v1 thresholds.")

    level_idx = RISK_ORDER.index(base_level)
    has_blocker = status == "blocked" or bool(latest_blocker)
    if has_blocker:
        blocker_detail = latest_blocker if latest_blocker else "Task status is 'blocked'."
        if level_idx < len(RISK_ORDER) - 1:
            level_idx += 1
            reasons.append(
                f"Reported blocker escalated risk by one level ({base_level} -> {RISK_ORDER[level_idx]}): {blocker_detail}"
            )
        else:
            reasons.append(f"Reported blocker present (already at maximum Critical level): {blocker_detail}")

    # Annotate dependency context (informational reason, deterministic)
    if dependencies:
        waiting_successors = [
            d for d in dependencies
            if d["predecessor_task_id"] == task["id"] and d["successor_status"] != "completed"
        ]
        if waiting_successors:
            titles = ", ".join(d["successor_title"] for d in waiting_successors[:3])
            reasons.append(f"Downstream dependent tasks waiting on this task: {titles}.")
        incomplete_preds = [
            d for d in dependencies
            if d["successor_task_id"] == task["id"] and d["predecessor_status"] != "completed"
        ]
        if incomplete_preds:
            titles = ", ".join(d["predecessor_title"] for d in incomplete_preds[:3])
            reasons.append(f"Blocked/waiting on incomplete predecessor task(s): {titles}.")

    final_level = RISK_ORDER[level_idx]
    final_score = RISK_SCORE_MAP[final_level]
    if final_level == "Low" and status == "completed":
        final_score = 0

    return {
        "task_id": task["id"],
        "risk_level": final_level,
        "risk_score": final_score,
        "reasons": reasons,
        "deadline_status": d_status,
        "hours_remaining": hours_remaining,
        "expected_progress": expected_progress,
        "model_or_rule_version": RULE_VERSION,
    }


def save_risk_assessment(
    assessment: dict[str, Any],
    db_path: str | None = None,
) -> dict[str, Any]:
    now_iso = utc_now_iso()
    with db_session(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO risk_assessments (task_id, risk_level, risk_score, reasons, assessed_at, model_or_rule_version)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                assessment["task_id"],
                assessment["risk_level"],
                assessment["risk_score"],
                json.dumps(assessment["reasons"]),
                now_iso,
                assessment["model_or_rule_version"],
            ),
        )
        assessment_id = int(cur.lastrowid)
    saved = dict(assessment)
    saved["id"] = assessment_id
    saved["assessed_at"] = now_iso
    return saved


def evaluate_all_tasks_risk(
    persist: bool = True,
    actor_id: str = "deadline_risk_agent",
    db_path: str | None = None,
) -> list[dict[str, Any]]:
    """Run deterministic rule-v1 risk assessment across all tasks."""
    now = utc_now()
    tasks = get_tasks(db_path=db_path)
    all_deps = get_task_dependencies(db_path=db_path)
    results: list[dict[str, Any]] = []
    for task in tasks:
        task_deps = [
            d for d in all_deps
            if d["predecessor_task_id"] == task["id"] or d["successor_task_id"] == task["id"]
        ]
        assessment = calculate_risk_score(task, dependencies=task_deps, now=now)
        assessment["task_title"] = task["title"]
        assessment["department_name"] = task["department_name"]
        assessment["assignee_name"] = task.get("assignee_name") or "Unassigned"
        assessment["status"] = task["status"]
        assessment["progress"] = task["progress"]
        assessment["due_date"] = task["due_date"]
        assessment["latest_blocker"] = task.get("latest_blocker") or ""
        if persist:
            saved = save_risk_assessment(assessment, db_path=db_path)
            assessment["id"] = saved["id"]
            assessment["assessed_at"] = saved["assessed_at"]
        results.append(assessment)

    if persist:
        with db_session(db_path) as conn:
            log_audit(
                conn,
                actor_type="agent",
                actor_id=actor_id,
                action="evaluate_all_tasks_risk",
                entity_type="risk_assessments",
                entity_id="batch",
                details={"tasks_evaluated": len(results), "rule_version": RULE_VERSION},
            )

    # Sort highest risk first
    results.sort(key=lambda r: (-RISK_ORDER.index(r["risk_level"]), r.get("due_date") or ""))
    return results


def get_latest_risk_assessments(db_path: str | None = None) -> list[dict[str, Any]]:
    """Return latest stored risk assessment per task, joined with task metadata."""
    with db_session(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                ra.*,
                t.title AS task_title,
                t.status,
                t.progress,
                t.due_date,
                t.priority,
                d.name AS department_name,
                e.name AS assignee_name
            FROM risk_assessments ra
            JOIN tasks t ON ra.task_id = t.id
            JOIN departments d ON t.department_id = d.id
            LEFT JOIN employees e ON t.assigned_to = e.id
            WHERE ra.id IN (
                SELECT MAX(id) FROM risk_assessments GROUP BY task_id
            )
            ORDER BY ra.risk_score DESC, t.due_date ASC
            """
        ).fetchall()
    output: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        try:
            item["reasons"] = json.loads(item["reasons"])
        except Exception:
            item["reasons"] = [item["reasons"]]
        output.append(item)
    return output
