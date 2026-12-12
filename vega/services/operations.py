"""Core operational CRUD, progress updates, task events, RBAC, and audit logging."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from vega.config import get_settings, parse_dt, utc_now, utc_now_iso
from vega.db import db_session
from vega.models import ProgressUpdateCreate, TaskCreate, TaskUpdate, UserRole


class PermissionErrorVEGA(PermissionError):
    """Raised when an actor lacks permission for an operation."""


class ValidationErrorVEGA(ValueError):
    """Raised when domain validation fails."""


def log_audit(
    conn: sqlite3.Connection,
    actor_type: str,
    actor_id: str | int,
    action: str,
    entity_type: str,
    entity_id: str | int,
    details: dict[str, Any] | str = "",
) -> int:
    details_str = json.dumps(details) if isinstance(details, dict) else str(details)
    cur = conn.execute(
        """
        INSERT INTO audit_logs (actor_type, actor_id, action, entity_type, entity_id, details, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (actor_type, str(actor_id), action, entity_type, str(entity_id), details_str, utc_now_iso()),
    )
    return int(cur.lastrowid)


def record_task_event(
    conn: sqlite3.Connection,
    task_id: int,
    actor_id: int | None,
    event_type: str,
    event_description: str,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO task_events (task_id, actor_id, event_type, event_description, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (task_id, actor_id, event_type, event_description, utc_now_iso()),
    )
    return int(cur.lastrowid)


def check_permission(
    actor_id: int | None,
    required_roles: tuple[UserRole, ...],
    department_id: int | None = None,
    db_path: str | None = None,
) -> dict[str, Any]:
    if actor_id is None:
        raise PermissionErrorVEGA("Actor ID is required for state-changing operations.")
    with db_session(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM employees WHERE id = ? AND is_active = 1",
            (actor_id,),
        ).fetchone()
    if row is None:
        raise PermissionErrorVEGA(f"Active employee {actor_id} not found.")
    actor = dict(row)
    if actor["role"] not in required_roles:
        raise PermissionErrorVEGA(
            f"Role '{actor['role']}' is not permitted. Required: {', '.join(required_roles)}."
        )
    # Managers are scoped to their department unless admin; allow cross-dept project leads if they manage the project
    if (
        actor["role"] == "manager"
        and department_id is not None
        and actor["department_id"] != department_id
    ):
        with db_session(db_path) as conn:
            proj = conn.execute(
                "SELECT id FROM projects WHERE manager_id = ? LIMIT 1",
                (actor_id,),
            ).fetchone()
        if proj is None:
            raise PermissionErrorVEGA(
                f"Manager {actor['name']} is not authorized for department {department_id}."
            )
    return actor


def get_departments(db_path: str | None = None) -> list[dict[str, Any]]:
    with db_session(db_path) as conn:
        rows = conn.execute("SELECT * FROM departments ORDER BY id").fetchall()
        return [dict(r) for r in rows]


def get_projects(db_path: str | None = None) -> list[dict[str, Any]]:
    with db_session(db_path) as conn:
        rows = conn.execute(
            """
            SELECT p.*, e.name AS manager_name
            FROM projects p
            LEFT JOIN employees e ON p.manager_id = e.id
            ORDER BY p.id
            """
        ).fetchall()
        return [dict(r) for r in rows]


def get_employees(
    department_id: int | None = None,
    active_only: bool = True,
    db_path: str | None = None,
) -> list[dict[str, Any]]:
    query = """
        SELECT e.*, d.name AS department_name
        FROM employees e
        JOIN departments d ON e.department_id = d.id
        WHERE 1=1
    """
    params: list[Any] = []
    if active_only:
        query += " AND e.is_active = 1"
    if department_id is not None:
        query += " AND e.department_id = ?"
        params.append(department_id)
    query += " ORDER BY e.id"
    with db_session(db_path) as conn:
        rows = conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]


def get_employee_skills(
    employee_id: int | None = None,
    db_path: str | None = None,
) -> list[dict[str, Any]]:
    query = """
        SELECT es.*, e.name AS employee_name, e.department_id
        FROM employee_skills es
        JOIN employees e ON es.employee_id = e.id
    """
    params: list[Any] = []
    if employee_id is not None:
        query += " WHERE es.employee_id = ?"
        params.append(employee_id)
    query += " ORDER BY es.employee_id, es.skill_name"
    with db_session(db_path) as conn:
        rows = conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]


def get_employee_workload(
    employee_id: int | None = None,
    db_path: str | None = None,
) -> list[dict[str, Any]]:
    capacity = get_settings().default_employee_capacity
    query = """
        SELECT
            e.id AS employee_id,
            e.name AS employee_name,
            e.role,
            d.name AS department_name,
            COUNT(CASE WHEN t.status != 'completed' THEN 1 END) AS active_tasks,
            COUNT(CASE WHEN t.status = 'blocked' THEN 1 END) AS blocked_tasks,
            COUNT(t.id) AS total_tasks
        FROM employees e
        JOIN departments d ON e.department_id = d.id
        LEFT JOIN tasks t ON t.assigned_to = e.id
        WHERE e.is_active = 1
    """
    params: list[Any] = []
    if employee_id is not None:
        query += " AND e.id = ?"
        params.append(employee_id)
    query += " GROUP BY e.id, e.name, e.role, d.name ORDER BY active_tasks ASC, e.id ASC"
    with db_session(db_path) as conn:
        rows = conn.execute(query, params).fetchall()
        result = []
        for r in rows:
            item = dict(r)
            item["capacity"] = capacity
            item["available_slots"] = max(0, capacity - item["active_tasks"])
            result.append(item)
        return result


def get_task(task_id: int, db_path: str | None = None) -> dict[str, Any] | None:
    with db_session(db_path) as conn:
        row = conn.execute(
            """
            SELECT
                t.*,
                p.name AS project_name,
                d.name AS department_name,
                e.name AS assignee_name,
                e.email AS assignee_email
            FROM tasks t
            JOIN projects p ON t.project_id = p.id
            JOIN departments d ON t.department_id = d.id
            LEFT JOIN employees e ON t.assigned_to = e.id
            WHERE t.id = ?
            """,
            (task_id,),
        ).fetchone()
        if not row:
            return None
        task = dict(row)
        latest_risk = conn.execute(
            """
            SELECT risk_level, risk_score, reasons, assessed_at, model_or_rule_version
            FROM risk_assessments
            WHERE task_id = ?
            ORDER BY assessed_at DESC, id DESC
            LIMIT 1
            """,
            (task_id,),
        ).fetchone()
        if latest_risk:
            rdict = dict(latest_risk)
            try:
                rdict["reasons"] = json.loads(rdict["reasons"])
            except Exception:
                rdict["reasons"] = [rdict["reasons"]]
            task["latest_risk"] = rdict
        else:
            task["latest_risk"] = None
        return task


def get_tasks(
    department_id: int | None = None,
    assigned_to: int | None = None,
    status: str | None = None,
    priority: str | None = None,
    project_id: int | None = None,
    db_path: str | None = None,
) -> list[dict[str, Any]]:
    query = """
        SELECT
            t.*,
            p.name AS project_name,
            d.name AS department_name,
            e.name AS assignee_name,
            (
                SELECT pu.blocker
                FROM progress_updates pu
                WHERE pu.task_id = t.id
                ORDER BY pu.submitted_at DESC, pu.id DESC
                LIMIT 1
            ) AS latest_blocker,
            (
                SELECT ra.risk_level
                FROM risk_assessments ra
                WHERE ra.task_id = t.id
                ORDER BY ra.assessed_at DESC, ra.id DESC
                LIMIT 1
            ) AS risk_level,
            (
                SELECT ra.risk_score
                FROM risk_assessments ra
                WHERE ra.task_id = t.id
                ORDER BY ra.assessed_at DESC, ra.id DESC
                LIMIT 1
            ) AS risk_score
        FROM tasks t
        JOIN projects p ON t.project_id = p.id
        JOIN departments d ON t.department_id = d.id
        LEFT JOIN employees e ON t.assigned_to = e.id
        WHERE 1=1
    """
    params: list[Any] = []
    if department_id is not None:
        query += " AND t.department_id = ?"
        params.append(department_id)
    if assigned_to is not None:
        query += " AND t.assigned_to = ?"
        params.append(assigned_to)
    if status is not None and status != "all":
        query += " AND t.status = ?"
        params.append(status)
    if priority is not None and priority != "all":
        query += " AND t.priority = ?"
        params.append(priority)
    if project_id is not None:
        query += " AND t.project_id = ?"
        params.append(project_id)
    query += " ORDER BY t.due_date ASC, t.id ASC"

    now = utc_now()
    with db_session(db_path) as conn:
        rows = conn.execute(query, params).fetchall()
        tasks: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            due_dt = parse_dt(item["due_date"])
            item["is_overdue"] = bool(
                due_dt is not None and due_dt < now and item["status"] != "completed"
            )
            tasks.append(item)
        return tasks


def create_task(
    payload: TaskCreate,
    actor_id: int,
    actor_type: str = "manager",
    db_path: str | None = None,
) -> dict[str, Any]:
    if actor_type != "system":
        check_permission(actor_id, ("manager", "admin"), department_id=payload.department_id, db_path=db_path)

    start_dt = parse_dt(payload.start_date)
    due_dt = parse_dt(payload.due_date)
    if start_dt and due_dt and due_dt < start_dt:
        raise ValidationErrorVEGA("Task due_date cannot be earlier than start_date.")

    now_iso = utc_now_iso()
    with db_session(db_path) as conn:
        if conn.execute("SELECT id FROM projects WHERE id = ?", (payload.project_id,)).fetchone() is None:
            raise ValidationErrorVEGA(f"Project {payload.project_id} does not exist.")
        if conn.execute("SELECT id FROM departments WHERE id = ?", (payload.department_id,)).fetchone() is None:
            raise ValidationErrorVEGA(f"Department {payload.department_id} does not exist.")
        if payload.assigned_to is not None:
            emp = conn.execute(
                "SELECT id FROM employees WHERE id = ? AND is_active = 1",
                (payload.assigned_to,),
            ).fetchone()
            if emp is None:
                raise ValidationErrorVEGA(f"Active employee {payload.assigned_to} does not exist.")

        status = payload.status
        progress = payload.progress
        if status == "completed" and progress < 100:
            progress = 100

        cur = conn.execute(
            """
            INSERT INTO tasks (
                project_id, title, description, department_id, assigned_to,
                priority, status, progress, start_date, due_date, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.project_id,
                payload.title.strip(),
                payload.description.strip(),
                payload.department_id,
                payload.assigned_to,
                payload.priority,
                status,
                progress,
                payload.start_date,
                payload.due_date,
                now_iso,
                now_iso,
            ),
        )
        task_id = int(cur.lastrowid)
        record_task_event(
            conn,
            task_id=task_id,
            actor_id=actor_id if actor_type != "system" else None,
            event_type="task_created",
            event_description=f"Task '{payload.title.strip()}' created with priority={payload.priority}, status={status}.",
        )
        log_audit(
            conn,
            actor_type=actor_type,
            actor_id=actor_id,
            action="create_task",
            entity_type="task",
            entity_id=task_id,
            details={"title": payload.title, "assigned_to": payload.assigned_to, "due_date": payload.due_date},
        )
    return get_task(task_id, db_path=db_path)  # type: ignore[return-value]


def update_task(
    task_id: int,
    payload: TaskUpdate,
    actor_id: int,
    actor_type: str = "manager",
    db_path: str | None = None,
) -> dict[str, Any]:
    existing = get_task(task_id, db_path=db_path)
    if existing is None:
        raise ValidationErrorVEGA(f"Task {task_id} not found.")

    if actor_type != "system":
        check_permission(actor_id, ("manager", "admin"), department_id=existing["department_id"], db_path=db_path)

    updates = payload.model_dump(exclude_none=True)
    if not updates:
        return existing

    new_start = parse_dt(updates.get("start_date", existing["start_date"]))
    new_due = parse_dt(updates.get("due_date", existing["due_date"]))
    if new_start and new_due and new_due < new_start:
        raise ValidationErrorVEGA("Task due_date cannot be earlier than start_date.")

    with db_session(db_path) as conn:
        if "assigned_to" in updates and updates["assigned_to"] is not None:
            emp = conn.execute(
                "SELECT id FROM employees WHERE id = ? AND is_active = 1",
                (updates["assigned_to"],),
            ).fetchone()
            if emp is None:
                raise ValidationErrorVEGA(f"Active employee {updates['assigned_to']} does not exist.")

        if updates.get("status") == "completed" and "progress" not in updates:
            updates["progress"] = 100

        updates["updated_at"] = utc_now_iso()
        set_clause = ", ".join(f"{col} = ?" for col in updates.keys())
        values = list(updates.values()) + [task_id]
        conn.execute(f"UPDATE tasks SET {set_clause} WHERE id = ?", values)

        changed_fields = [k for k in updates.keys() if k != "updated_at"]
        event_type = "task_reassigned" if "assigned_to" in changed_fields else "task_updated"
        record_task_event(
            conn,
            task_id=task_id,
            actor_id=actor_id if actor_type != "system" else None,
            event_type=event_type,
            event_description=f"Updated fields: {', '.join(changed_fields)}.",
        )
        log_audit(
            conn,
            actor_type=actor_type,
            actor_id=actor_id,
            action="update_task",
            entity_type="task",
            entity_id=task_id,
            details=updates,
        )
    return get_task(task_id, db_path=db_path)  # type: ignore[return-value]


def update_task_status(
    task_id: int,
    status: str,
    progress: int | None,
    actor_id: int,
    actor_type: str = "system",
    db_path: str | None = None,
) -> dict[str, Any]:
    return update_task(
        task_id=task_id,
        payload=TaskUpdate(status=status, progress=progress),  # type: ignore[arg-type]
        actor_id=actor_id,
        actor_type=actor_type,
        db_path=db_path,
    )


def create_dependency(
    predecessor_task_id: int,
    successor_task_id: int,
    actor_id: int = 1,
    actor_type: str = "manager",
    db_path: str | None = None,
) -> dict[str, Any]:
    if predecessor_task_id == successor_task_id:
        raise ValidationErrorVEGA("A task cannot depend on itself.")
    with db_session(db_path) as conn:
        for tid in (predecessor_task_id, successor_task_id):
            if conn.execute("SELECT id FROM tasks WHERE id = ?", (tid,)).fetchone() is None:
                raise ValidationErrorVEGA(f"Task {tid} does not exist.")

        # Detect cycles via BFS from successor -> predecessors/successors
        rows = conn.execute("SELECT predecessor_task_id, successor_task_id FROM task_dependencies").fetchall()
        graph: dict[int, list[int]] = {}
        for r in rows:
            graph.setdefault(r["predecessor_task_id"], []).append(r["successor_task_id"])
        # Would adding predecessor -> successor create a path successor -> ... -> predecessor?
        stack = [successor_task_id]
        visited: set[int] = set()
        while stack:
            cur = stack.pop()
            if cur == predecessor_task_id:
                raise ValidationErrorVEGA("Adding this dependency would create a circular dependency.")
            if cur not in visited:
                visited.add(cur)
                stack.extend(graph.get(cur, []))

        conn.execute(
            """
            INSERT OR IGNORE INTO task_dependencies (predecessor_task_id, successor_task_id)
            VALUES (?, ?)
            """,
            (predecessor_task_id, successor_task_id),
        )
        record_task_event(
            conn,
            task_id=successor_task_id,
            actor_id=actor_id if actor_type != "system" else None,
            event_type="dependency_added",
            event_description=f"Task #{successor_task_id} now depends on Task #{predecessor_task_id}.",
        )
        log_audit(
            conn,
            actor_type=actor_type,
            actor_id=actor_id,
            action="create_dependency",
            entity_type="task_dependency",
            entity_id=f"{predecessor_task_id}->{successor_task_id}",
            details={"predecessor_task_id": predecessor_task_id, "successor_task_id": successor_task_id},
        )
    return {"predecessor_task_id": predecessor_task_id, "successor_task_id": successor_task_id}


def get_task_dependencies(
    task_id: int | None = None,
    db_path: str | None = None,
) -> list[dict[str, Any]]:
    query = """
        SELECT
            td.id,
            td.predecessor_task_id,
            p.title AS predecessor_title,
            p.status AS predecessor_status,
            p.progress AS predecessor_progress,
            p.due_date AS predecessor_due_date,
            td.successor_task_id,
            s.title AS successor_title,
            s.status AS successor_status,
            s.progress AS successor_progress,
            s.due_date AS successor_due_date
        FROM task_dependencies td
        JOIN tasks p ON td.predecessor_task_id = p.id
        JOIN tasks s ON td.successor_task_id = s.id
    """
    params: list[Any] = []
    if task_id is not None:
        query += " WHERE td.predecessor_task_id = ? OR td.successor_task_id = ?"
        params.extend([task_id, task_id])
    query += " ORDER BY td.id"
    with db_session(db_path) as conn:
        return [dict(r) for r in conn.execute(query, params).fetchall()]


def submit_progress_update(
    payload: ProgressUpdateCreate,
    db_path: str | None = None,
) -> dict[str, Any]:
    now_iso = utc_now_iso()
    with db_session(db_path) as conn:
        task_row = conn.execute("SELECT * FROM tasks WHERE id = ?", (payload.task_id,)).fetchone()
        if task_row is None:
            raise ValidationErrorVEGA(f"Task {payload.task_id} not found.")
        emp_row = conn.execute(
            "SELECT * FROM employees WHERE id = ? AND is_active = 1",
            (payload.employee_id,),
        ).fetchone()
        if emp_row is None:
            raise ValidationErrorVEGA(f"Active employee {payload.employee_id} not found.")

        # Preserve original employee update verbatim for auditability
        cur = conn.execute(
            """
            INSERT INTO progress_updates (
                task_id, employee_id, status, progress, work_completed,
                blocker, expected_completion, notes, submitted_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.task_id,
                payload.employee_id,
                payload.status,
                payload.progress,
                payload.work_completed.strip(),
                payload.blocker.strip(),
                payload.expected_completion.strip(),
                payload.notes.strip(),
                now_iso,
            ),
        )
        update_id = int(cur.lastrowid)

        # Deterministic task record refresh from explicit employee submission
        new_status = payload.status
        if payload.blocker.strip() and new_status != "completed":
            new_status = "blocked"
        new_progress = 100 if new_status == "completed" else payload.progress

        conn.execute(
            "UPDATE tasks SET status = ?, progress = ?, updated_at = ? WHERE id = ?",
            (new_status, new_progress, now_iso, payload.task_id),
        )

        blocker_note = f" Blocker reported: {payload.blocker.strip()}" if payload.blocker.strip() else ""
        record_task_event(
            conn,
            task_id=payload.task_id,
            actor_id=payload.employee_id,
            event_type="blocker_reported" if payload.blocker.strip() else "progress_updated",
            event_description=(
                f"[Employee-Reported] {emp_row['name']} set status={new_status}, "
                f"progress={new_progress}%. Work: {payload.work_completed.strip()}.{blocker_note}"
            ),
        )
        log_audit(
            conn,
            actor_type="employee",
            actor_id=payload.employee_id,
            action="submit_progress_update",
            entity_type="progress_update",
            entity_id=update_id,
            details={
                "task_id": payload.task_id,
                "status": new_status,
                "progress": new_progress,
                "has_blocker": bool(payload.blocker.strip()),
                "source": "employee_reported",
            },
        )
        saved = conn.execute(
            """
            SELECT pu.*, e.name AS employee_name, t.title AS task_title
            FROM progress_updates pu
            JOIN employees e ON pu.employee_id = e.id
            JOIN tasks t ON pu.task_id = t.id
            WHERE pu.id = ?
            """,
            (update_id,),
        ).fetchone()
        return dict(saved)


def get_recent_updates(limit: int = 20, task_id: int | None = None, db_path: str | None = None) -> list[dict[str, Any]]:
    query = """
        SELECT pu.*, e.name AS employee_name, t.title AS task_title, d.name AS department_name
        FROM progress_updates pu
        JOIN employees e ON pu.employee_id = e.id
        JOIN tasks t ON pu.task_id = t.id
        JOIN departments d ON t.department_id = d.id
    """
    params: list[Any] = []
    if task_id is not None:
        query += " WHERE pu.task_id = ?"
        params.append(task_id)
    query += " ORDER BY pu.submitted_at DESC, pu.id DESC LIMIT ?"
    params.append(limit)
    with db_session(db_path) as conn:
        return [dict(r) for r in conn.execute(query, params).fetchall()]


def get_task_events(task_id: int | None = None, limit: int = 50, db_path: str | None = None) -> list[dict[str, Any]]:
    query = """
        SELECT te.*, e.name AS actor_name, t.title AS task_title
        FROM task_events te
        LEFT JOIN employees e ON te.actor_id = e.id
        JOIN tasks t ON te.task_id = t.id
    """
    params: list[Any] = []
    if task_id is not None:
        query += " WHERE te.task_id = ?"
        params.append(task_id)
    query += " ORDER BY te.created_at DESC, te.id DESC LIMIT ?"
    params.append(limit)
    with db_session(db_path) as conn:
        return [dict(r) for r in conn.execute(query, params).fetchall()]


def get_audit_logs(limit: int = 100, db_path: str | None = None) -> list[dict[str, Any]]:
    with db_session(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM audit_logs ORDER BY created_at DESC, id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


def get_department_task_summary(db_path: str | None = None) -> list[dict[str, Any]]:
    now = utc_now()
    tasks = get_tasks(db_path=db_path)
    departments = get_departments(db_path=db_path)
    summary_map: dict[int, dict[str, Any]] = {
        d["id"]: {
            "department_id": d["id"],
            "department_name": d["name"],
            "total_tasks": 0,
            "completed": 0,
            "in_progress": 0,
            "pending": 0,
            "blocked": 0,
            "overdue": 0,
            "at_risk": 0,
        }
        for d in departments
    }
    for t in tasks:
        bucket = summary_map.get(t["department_id"])
        if not bucket:
            continue
        bucket["total_tasks"] += 1
        status = t["status"]
        if status in bucket:
            bucket[status] += 1
        due_dt = parse_dt(t["due_date"])
        if due_dt and due_dt < now and status != "completed":
            bucket["overdue"] += 1
        if t.get("risk_level") in ("Medium", "High", "Critical") and status != "completed":
            bucket["at_risk"] += 1
    return list(summary_map.values())


def get_dashboard_metrics(db_path: str | None = None) -> dict[str, Any]:
    tasks = get_tasks(db_path=db_path)
    total = len(tasks)
    completed = sum(1 for t in tasks if t["status"] == "completed")
    in_progress = sum(1 for t in tasks if t["status"] == "in_progress")
    pending = sum(1 for t in tasks if t["status"] == "pending")
    blocked = sum(1 for t in tasks if t["status"] == "blocked")
    overdue = sum(1 for t in tasks if t.get("is_overdue"))
    at_risk = sum(
        1
        for t in tasks
        if t["status"] != "completed" and t.get("risk_level") in ("Medium", "High", "Critical")
    )
    completion_rate = round((completed / total) * 100, 1) if total > 0 else 0.0
    with db_session(db_path) as conn:
        pending_approvals = conn.execute(
            "SELECT COUNT(*) FROM recommendations WHERE status = 'pending_approval'"
        ).fetchone()[0]
    return {
        "as_of": utc_now_iso(),
        "total_tasks": total,
        "completed_tasks": completed,
        "in_progress_tasks": in_progress,
        "pending_tasks": pending,
        "blocked_tasks": blocked,
        "overdue_tasks": overdue,
        "at_risk_tasks": at_risk,
        "completion_rate": completion_rate,
        "pending_approvals": int(pending_approvals),
        "department_summary": get_department_task_summary(db_path=db_path),
    }
