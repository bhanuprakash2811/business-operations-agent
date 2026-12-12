"""Typed Pydantic models for VEGA domain records, APIs, and Agent contracts."""

from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, Field

TaskStatus = Literal["pending", "in_progress", "blocked", "completed"]
TaskPriority = Literal["low", "medium", "high", "critical"]
RiskLevel = Literal["Low", "Medium", "High", "Critical"]
ApprovalDecision = Literal["approved", "rejected"]
UserRole = Literal["employee", "manager", "admin"]


class TaskCreate(BaseModel):
    project_id: int
    title: str = Field(..., min_length=2, max_length=200)
    description: str = ""
    department_id: int
    assigned_to: int | None = None
    priority: TaskPriority = "medium"
    status: TaskStatus = "pending"
    progress: int = Field(default=0, ge=0, le=100)
    start_date: str
    due_date: str


class TaskUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=2, max_length=200)
    description: str | None = None
    department_id: int | None = None
    assigned_to: int | None = None
    priority: TaskPriority | None = None
    status: TaskStatus | None = None
    progress: int | None = Field(default=None, ge=0, le=100)
    start_date: str | None = None
    due_date: str | None = None


class ProgressUpdateCreate(BaseModel):
    task_id: int
    employee_id: int
    status: TaskStatus
    progress: int = Field(..., ge=0, le=100)
    work_completed: str = Field(..., min_length=2, max_length=2000)
    blocker: str = Field(default="", max_length=1000)
    expected_completion: str = ""
    notes: str = Field(default="", max_length=1000)


class ApprovalRequest(BaseModel):
    approver_id: int
    decision: ApprovalDecision
    comments: str = ""


class AgentChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000)
    actor_id: int = 1
    role: UserRole = "manager"


class AgentResult(BaseModel):
    agent: str
    status: Literal["success", "error", "partial"] = "success"
    summary: str
    data: list[dict[str, Any]] = Field(default_factory=list)
    recommendations: list[dict[str, Any]] = Field(default_factory=list)
    requires_approval: bool = False
    errors: list[str] = Field(default_factory=list)
    source_attribution: list[str] = Field(default_factory=list)
