"""Shared agent execution and audit helpers."""

from __future__ import annotations

from typing import Any

from vega.db import db_session
from vega.models import AgentResult
from vega.services.operations import log_audit


def record_agent_audit(
    agent_name: str,
    action: str,
    details: dict[str, Any],
    db_path: str | None = None,
) -> None:
    with db_session(db_path) as conn:
        log_audit(
            conn,
            actor_type="agent",
            actor_id=agent_name,
            action=action,
            entity_type="agent_execution",
            entity_id=agent_name,
            details=details,
        )


def build_error_result(agent_name: str, message: str) -> AgentResult:
    return AgentResult(
        agent=agent_name,
        status="error",
        summary=f"{agent_name} encountered an error: {message}",
        data=[],
        recommendations=[],
        requires_approval=False,
        errors=[message],
        source_attribution=["Error Handler (business data preserved)"],
    )
