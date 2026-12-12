"""Agent 1: Task Planning and Allocation Agent."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from vega.config import utc_now
from vega.db import db_session
from vega.models import AgentResult, TaskCreate
from vega.services.bottleneck import create_recommendation
from vega.services.operations import (
    create_dependency,
    create_task,
    get_departments,
    get_employee_skills,
    get_employee_workload,
    get_employees,
    get_projects,
)
from vega.agents.base import build_error_result, record_agent_audit

AGENT_NAME = "task_planning_agent"


def _match_best_assignee(
    required_keywords: list[str],
    department_name: str,
    employees: list[dict[str, Any]],
    skills: list[dict[str, Any]],
    workloads: dict[int, dict[str, Any]],
) -> dict[str, Any] | None:
    """Deterministically match an active employee with matching skills and available capacity."""
    skill_map: dict[int, list[str]] = {}
    for s in skills:
        skill_map.setdefault(s["employee_id"], []).append(s["skill_name"].lower())

    best_emp = None
    best_score = -1
    for emp in employees:
        if not emp["is_active"]:
            continue
        wl = workloads.get(emp["id"], {"active_tasks": 0, "available_slots": 5})
        if wl["available_slots"] <= 0:
            continue  # Guardrail: do not exceed configured employee capacity

        score = 0
        if emp["department_name"].lower() == department_name.lower():
            score += 10
        emp_skills = " ".join(skill_map.get(emp["id"], []))
        for kw in required_keywords:
            if kw.lower() in emp_skills:
                score += 5
        if emp["role"] == "employee":
            score += 2  # Prefer individual contributors for execution tasks
        score += min(wl["available_slots"], 4)

        if score > best_score:
            best_score = score
            best_emp = emp
    return best_emp


def run_task_planning_agent(
    objective: str,
    project_id: int | None = None,
    auto_assign: bool = False,
    actor_id: int = 1,
    db_path: str | None = None,
) -> AgentResult:
    """Break a business objective into tasks, suggest skill/capacity-aware owners, and record dependencies."""
    try:
        clean_obj = (objective or "").strip()
        if len(clean_obj) < 6:
            return AgentResult(
                agent=AGENT_NAME,
                status="partial",
                summary=(
                    "Clarification needed: please provide a clearer project or business objective "
                    "(e.g., 'Plan a product launch campaign' or 'Plan an API security upgrade')."
                ),
                data=[],
                recommendations=[],
                requires_approval=False,
                errors=[],
                source_attribution=["Task Planning Guardrail (Clarification Required)"],
            )

        employees = get_employees(active_only=True, db_path=db_path)
        skills = get_employee_skills(db_path=db_path)
        workloads_list = get_employee_workload(db_path=db_path)
        workloads = {w["employee_id"]: w for w in workloads_list}
        departments = {d["name"].lower(): d for d in get_departments(db_path=db_path)}
        projects = get_projects(db_path=db_path)

        target_project_id = project_id or (projects[0]["id"] if projects else None)
        if target_project_id is None:
            return build_error_result(AGENT_NAME, "No active project found to attach planned tasks.")

        obj_lower = clean_obj.lower()
        if any(k in obj_lower for k in ("marketing", "campaign", "launch", "brand")):
            plan_specs = [
                ("Scope & audience research", "Marketing", ["research", "strategy"], "high", 2),
                ("Campaign copy & messaging", "Marketing", ["copywriting", "content"], "high", 4),
                ("Creative asset production", "Marketing", ["design", "visual"], "high", 6),
                ("Budget & compliance approval", "Finance", ["approval", "compliance"], "critical", 7),
                ("Campaign go-live execution", "Marketing", ["campaign", "management"], "critical", 9),
            ]
        elif any(k in obj_lower for k in ("api", "platform", "security", "software", "release", "engineering")):
            plan_specs = [
                ("Technical design & scope spec", "Engineering", ["architecture", "backend"], "high", 2),
                ("Core implementation & unit tests", "Engineering", ["python", "api", "backend"], "high", 5),
                ("QA & security verification", "Engineering", ["qa", "security"], "high", 7),
                ("Release readiness sign-off", "Engineering", ["release", "monitoring"], "critical", 9),
            ]
        elif any(k in obj_lower for k in ("finance", "audit", "budget", "invoice", "close")):
            plan_specs = [
                ("Ledger & expense data gathering", "Finance", ["reconciliation", "billing"], "high", 2),
                ("Variance & compliance review", "Finance", ["financial", "compliance"], "high", 5),
                ("Executive budget approval", "Finance", ["approval", "close"], "critical", 7),
            ]
        else:
            plan_specs = [
                (f"Discovery & requirements: {clean_obj[:50]}", "Marketing", ["research", "strategy"], "medium", 2),
                (f"Core execution: {clean_obj[:50]}", "Engineering", ["backend", "qa"], "high", 5),
                (f"Compliance & budget review: {clean_obj[:50]}", "Finance", ["compliance", "approval"], "high", 7),
                (f"Final sign-off & delivery: {clean_obj[:50]}", "Marketing", ["management"], "medium", 9),
            ]

        now = utc_now()
        planned_items: list[dict[str, Any]] = []
        created_task_ids: list[int] = []
        recommendations: list[dict[str, Any]] = []

        for idx, (title, dept_name, kw_list, prio, due_days) in enumerate(plan_specs):
            dept = departments.get(dept_name.lower()) or next(iter(departments.values()))
            suggested_emp = _match_best_assignee(kw_list, dept["name"], employees, skills, workloads)
            start_iso = (now + timedelta(days=max(0, idx))).isoformat()
            due_iso = (now + timedelta(days=due_days)).isoformat()

            assigned_emp_id = suggested_emp["id"] if (auto_assign and suggested_emp) else None
            if assigned_emp_id and assigned_emp_id in workloads:
                workloads[assigned_emp_id]["active_tasks"] += 1
                workloads[assigned_emp_id]["available_slots"] = max(
                    0, workloads[assigned_emp_id]["available_slots"] - 1
                )

            task = create_task(
                TaskCreate(
                    project_id=target_project_id,
                    title=title,
                    description=f"Planned for objective: {clean_obj}",
                    department_id=dept["id"],
                    assigned_to=assigned_emp_id,
                    priority=prio,  # type: ignore[arg-type]
                    status="pending",
                    progress=0,
                    start_date=start_iso,
                    due_date=due_iso,
                ),
                actor_id=actor_id,
                actor_type="agent",
                db_path=db_path,
            )
            created_task_ids.append(task["id"])

            if idx > 0:
                create_dependency(
                    predecessor_task_id=created_task_ids[idx - 1],
                    successor_task_id=task["id"],
                    actor_id=actor_id,
                    actor_type="agent",
                    db_path=db_path,
                )

            rec_entry = None
            if not auto_assign and suggested_emp is not None:
                rec_entry = create_recommendation(
                    task_id=task["id"],
                    recommendation=f"Assign '{title}' to {suggested_emp['name']} ({dept['name']}).",
                    reason=(
                        f"Matched skills ({', '.join(kw_list)}) and available capacity "
                        f"({workloads[suggested_emp['id']]['available_slots']} slots free)."
                    ),
                    action_type="assign_planned_task",
                    action_payload={"task_id": task["id"], "assigned_to": suggested_emp["id"]},
                    requires_approval=True,
                    db_path=db_path,
                )
                recommendations.append(rec_entry)

            planned_items.append(
                {
                    "task_id": task["id"],
                    "title": title,
                    "department": dept["name"],
                    "priority": prio,
                    "due_date": due_iso,
                    "suggested_owner": suggested_emp["name"] if suggested_emp else "Unassigned (capacity full)",
                    "assignment_mode": "auto_assigned" if auto_assign else "pending_manager_approval",
                    "depends_on_task_id": created_task_ids[idx - 1] if idx > 0 else None,
                }
            )

        record_agent_audit(
            AGENT_NAME,
            "plan_tasks",
            {"objective": clean_obj, "tasks_created": len(planned_items), "auto_assign": auto_assign},
            db_path=db_path,
        )
        return AgentResult(
            agent=AGENT_NAME,
            status="success",
            summary=(
                f"Created {len(planned_items)} structured tasks with sequential dependencies for '{clean_obj}'. "
                + (
                    "Owners were automatically assigned."
                    if auto_assign
                    else "Owner assignments were staged for manager approval."
                )
            ),
            data=planned_items,
            recommendations=recommendations,
            requires_approval=not auto_assign and len(recommendations) > 0,
            errors=[],
            source_attribution=[
                "SQLite Database (employees, employee_skills, tasks, task_dependencies)",
                "Capacity & Skill Matching Rules",
            ],
        )
    except Exception as exc:
        return build_error_result(AGENT_NAME, str(exc))
