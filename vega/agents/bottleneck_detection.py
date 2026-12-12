"""Agent 5: Bottleneck Detection Agent."""

from __future__ import annotations

from vega.models import AgentResult
from vega.services.bottleneck import detect_bottlenecks
from vega.agents.base import build_error_result, record_agent_audit

AGENT_NAME = "bottleneck_detection_agent"


def run_bottleneck_detection_agent(
    create_recommendations: bool = True,
    db_path: str | None = None,
) -> AgentResult:
    """Identify blocked tasks, dependency stalls, overdue approvals, and department backlogs."""
    try:
        report = detect_bottlenecks(create_recommendations=create_recommendations, db_path=db_path)
        findings = report["findings"]
        observed = [f for f in findings if f["classification"] == "Observed Bottleneck"]
        possible = [f for f in findings if f["classification"] == "Possible Bottleneck"]
        requires_approval = any(f.get("requires_approval") for f in findings)

        record_agent_audit(
            AGENT_NAME,
            "detect_bottlenecks",
            {
                "observed_count": len(observed),
                "possible_count": len(possible),
                "blocked_tasks": report["blocked_tasks_count"],
            },
            db_path=db_path,
        )
        return AgentResult(
            agent=AGENT_NAME,
            status="success",
            summary=(
                f"Detected {len(observed)} observed bottleneck(s) and {len(possible)} possible bottleneck(s) "
                f"across {report['blocked_tasks_count']} blocked task(s)."
            ),
            data=findings,
            recommendations=report["recommendations_created"],
            requires_approval=requires_approval,
            errors=[],
            source_attribution=[
                "SQLite Database (tasks, task_dependencies, task_events, progress_updates)",
                "Deterministic Bottleneck Rules (Observed vs Possible separation)",
            ],
        )
    except Exception as exc:
        return build_error_result(AGENT_NAME, str(exc))
