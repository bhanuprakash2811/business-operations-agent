"""Agent 6: Reporting and Analytics Agent."""

from __future__ import annotations

from vega.models import AgentResult
from vega.services.reporting import format_report_markdown, generate_daily_report
from vega.agents.base import build_error_result, record_agent_audit

AGENT_NAME = "reporting_analytics_agent"


def run_reporting_analytics_agent(db_path: str | None = None) -> AgentResult:
    """Generate a manager-friendly operational report strictly from database queries."""
    try:
        report = generate_daily_report(db_path=db_path)
        markdown = format_report_markdown(report)
        m = report["overall_metrics"]

        record_agent_audit(
            AGENT_NAME,
            "generate_daily_report",
            {
                "as_of": report["as_of"],
                "total_tasks": m["total_tasks"],
                "overdue_tasks": m["overdue_tasks"],
                "blocked_tasks": m["blocked_tasks"],
            },
            db_path=db_path,
        )
        return AgentResult(
            agent=AGENT_NAME,
            status="success",
            summary=(
                f"Daily Report (as of {report['as_of']}): {m['total_tasks']} total tasks — "
                f"{m['completed_tasks']} completed ({m['completion_rate']}%), "
                f"{m['overdue_tasks']} overdue, {m['blocked_tasks']} blocked, "
                f"{m['at_risk_tasks']} at risk, {m['pending_approvals']} pending approval(s)."
            ),
            data=[{"report": report, "markdown": markdown}],
            recommendations=report["pending_recommendations"],
            requires_approval=m["pending_approvals"] > 0,
            errors=[],
            source_attribution=report["data_sources"],
        )
    except Exception as exc:
        return build_error_result(AGENT_NAME, str(exc))
