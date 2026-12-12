"""Documented FastAPI service exposing VEGA operational endpoints."""

from __future__ import annotations

from contextlib import asynccontextmanager

from typing import Any
from fastapi import FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field

from vega.agents.master import handle_manager_request, run_full_monitoring_workflow
from vega.models import (
    AgentChatRequest,
    ApprovalRequest,
    ProgressUpdateCreate,
    TaskCreate,
    TaskUpdate,
)
from vega.orchestrator import (
    execute_workflow,
    get_workflow_run_snapshot,
    get_workflow_runs,
    list_workflows,
)
from vega.seed import seed_demo_data
from vega.services.notifications import get_notification_history, process_approval
from vega.services.operations import (
    PermissionErrorVEGA,
    ValidationErrorVEGA,
    create_task,
    get_dashboard_metrics,
    get_task,
    get_task_dependencies,
    get_task_events,
    get_tasks,
    submit_progress_update,
    update_task,
)
from vega.services.reporting import generate_daily_report
from vega.services.risk_engine import calculate_risk_score, get_latest_risk_assessments, save_risk_assessment

@asynccontextmanager
async def lifespan(_app: FastAPI):
    seed_demo_data(force_reset=False)
    yield


app = FastAPI(
    title="VEGA AI Operations Manager API",
    version="0.1.0",
    description="Deterministic-first business operations monitoring, risk scoring, and multi-agent API.",
    lifespan=lifespan,
)


@app.get("/api/dashboard")
def api_dashboard() -> dict:
    return get_dashboard_metrics()


@app.get("/api/tasks")
def api_list_tasks(
    department_id: int | None = Query(default=None),
    assigned_to: int | None = Query(default=None),
    status: str | None = Query(default=None),
    priority: str | None = Query(default=None),
    project_id: int | None = Query(default=None),
) -> list[dict]:
    return get_tasks(
        department_id=department_id,
        assigned_to=assigned_to,
        status=status,
        priority=priority,
        project_id=project_id,
    )


@app.post("/api/tasks", status_code=201)
def api_create_task(
    payload: TaskCreate,
    x_actor_id: int = Header(default=1),
) -> dict:
    try:
        return create_task(payload, actor_id=x_actor_id, actor_type="manager")
    except PermissionErrorVEGA as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValidationErrorVEGA as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/tasks/{task_id}")
def api_get_task(task_id: int) -> dict:
    task = get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"Task {task_id} not found.")
    task["dependencies"] = get_task_dependencies(task_id=task_id)
    task["events"] = get_task_events(task_id=task_id, limit=25)
    return task


@app.patch("/api/tasks/{task_id}")
def api_update_task(
    task_id: int,
    payload: TaskUpdate,
    x_actor_id: int = Header(default=1),
) -> dict:
    try:
        return update_task(task_id, payload, actor_id=x_actor_id, actor_type="manager")
    except PermissionErrorVEGA as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValidationErrorVEGA as exc:
        code = 404 if "not found" in str(exc).lower() else 400
        raise HTTPException(status_code=code, detail=str(exc)) from exc


@app.post("/api/tasks/{task_id}/updates", status_code=201)
def api_submit_progress_update(task_id: int, payload: ProgressUpdateCreate) -> dict:
    if payload.task_id != task_id:
        raise HTTPException(status_code=400, detail="Path task_id does not match payload task_id.")
    try:
        saved = submit_progress_update(payload)
        task = get_task(task_id)
        if task:
            # Attach latest_blocker cleanly for risk refresh
            task["latest_blocker"] = payload.blocker
            deps = get_task_dependencies(task_id=task_id)
            assessment = calculate_risk_score(task, dependencies=deps)
            save_risk_assessment(assessment)
        return saved
    except ValidationErrorVEGA as exc:
        code = 404 if "not found" in str(exc).lower() else 400
        raise HTTPException(status_code=code, detail=str(exc)) from exc


@app.get("/api/risks")
def api_list_risks() -> list[dict]:
    return get_latest_risk_assessments()


@app.post("/api/monitor/run")
def api_run_monitoring(x_actor_id: int = Header(default=1)) -> dict:
    return run_full_monitoring_workflow(actor_id=x_actor_id)


@app.post("/api/agent/chat")
def api_agent_chat(payload: AgentChatRequest) -> dict:
    return handle_manager_request(
        message=payload.message,
        actor_id=payload.actor_id,
        role=payload.role,
    )


@app.get("/api/notifications")
def api_list_notifications(
    recipient_id: int | None = Query(default=None),
    task_id: int | None = Query(default=None),
) -> list[dict]:
    return get_notification_history(recipient_id=recipient_id, task_id=task_id)


@app.post("/api/approvals/{recommendation_id}")
def api_decide_approval(recommendation_id: int, payload: ApprovalRequest) -> dict:
    try:
        return process_approval(recommendation_id, payload)
    except PermissionErrorVEGA as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValidationErrorVEGA as exc:
        code = 404 if "not found" in str(exc).lower() else 400
        raise HTTPException(status_code=code, detail=str(exc)) from exc


@app.get("/api/reports/daily")
def api_daily_report() -> dict:
    return generate_daily_report()


class WorkflowExecuteRequest(BaseModel):
    params: dict[str, Any] = Field(default_factory=dict)
    disabled_nodes: list[str] = Field(default_factory=list)


@app.get("/api/workflows")
def api_list_workflows() -> list[dict]:
    return list_workflows()


@app.get("/api/workflows/runs")
def api_workflow_runs(limit: int = Query(default=20, ge=1, le=100)) -> list[dict]:
    return get_workflow_runs(limit=limit)


@app.get("/api/workflows/runs/{run_id}")
def api_workflow_run_detail(run_id: int) -> dict:
    snap = get_workflow_run_snapshot(run_id)
    if snap is None:
        raise HTTPException(status_code=404, detail=f"Workflow run {run_id} not found.")
    return snap


@app.post("/api/workflows/{workflow_id}/execute")
def api_execute_workflow(
    workflow_id: str,
    payload: WorkflowExecuteRequest | None = None,
    x_actor_id: int = Header(default=1),
) -> dict:
    req = payload or WorkflowExecuteRequest()
    try:
        return execute_workflow(
            workflow_id=workflow_id,
            actor_id=x_actor_id,
            params=req.params,
            disabled_nodes=req.disabled_nodes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
