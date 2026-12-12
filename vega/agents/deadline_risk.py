"""Agent 3: Deadline and Risk Agent (Rule-Based Risk Scoring)."""

from __future__ import annotations

from vega.models import AgentResult
from vega.services.risk_engine import RULE_VERSION, evaluate_all_tasks_risk
from vega.agents.base import build_error_result, record_agent_audit

AGENT_NAME = "deadline_risk_agent"


def run_deadline_risk_agent(persist: bool = True, db_path: str | None = None) -> AgentResult:
    """Evaluate all tasks using deterministic rule-v1 scoring and persist risk assessments."""
    try:
        assessments = evaluate_all_tasks_risk(persist=persist, actor_id=AGENT_NAME, db_path=db_path)
        critical = [a for a in assessments if a["risk_level"] == "Critical" and a["status"] != "completed"]
        high = [a for a in assessments if a["risk_level"] == "High" and a["status"] != "completed"]
        medium = [a for a in assessments if a["risk_level"] == "Medium" and a["status"] != "completed"]
        overdue = [a for a in assessments if a["deadline_status"] == "overdue"]

        attention_count = len(critical) + len(high) + len(medium)
        record_agent_audit(
            AGENT_NAME,
            "assess_deadline_risk",
            {
                "rule_version": RULE_VERSION,
                "critical": len(critical),
                "high": len(high),
                "medium": len(medium),
                "overdue": len(overdue),
            },
            db_path=db_path,
        )
        return AgentResult(
            agent=AGENT_NAME,
            status="success",
            summary=(
                f"Rule-based risk scoring ({RULE_VERSION}) evaluated {len(assessments)} tasks: "
                f"{len(critical)} Critical ({len(overdue)} overdue), {len(high)} High, "
                f"{len(medium)} Medium. {attention_count} task(s) require attention."
            ),
            data=assessments,
            recommendations=[],
            requires_approval=False,
            errors=[],
            source_attribution=[
                f"Deterministic Rule Engine ({RULE_VERSION})",
                "SQLite Database (tasks, task_dependencies, progress_updates)",
            ],
        )
    except Exception as exc:
        return build_error_result(AGENT_NAME, str(exc))
