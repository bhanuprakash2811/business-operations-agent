"""Grounded operational daily report generator with Markdown and CSV exports."""

from __future__ import annotations

import csv
import io
from typing import Any

from vega.config import utc_now_iso
from vega.services.bottleneck import detect_bottlenecks, get_recommendations
from vega.services.notifications import get_notification_history
from vega.services.operations import get_dashboard_metrics, get_recent_updates, get_tasks
from vega.services.risk_engine import get_latest_risk_assessments


def generate_daily_report(db_path: str | None = None) -> dict[str, Any]:
    """Generate a fully grounded daily operations report from database queries."""
    as_of = utc_now_iso()
    metrics = get_dashboard_metrics(db_path=db_path)
    tasks = get_tasks(db_path=db_path)
    risks = get_latest_risk_assessments(db_path=db_path)
    bottleneck_report = detect_bottlenecks(create_recommendations=False, db_path=db_path)
    notifications = get_notification_history(limit=25, db_path=db_path)
    pending_recs = get_recommendations(status="pending_approval", db_path=db_path)
    recent_updates = get_recent_updates(limit=10, db_path=db_path)

    overdue_tasks = [t for t in tasks if t.get("is_overdue")]
    at_risk_tasks = [
        r for r in risks
        if r.get("status") != "completed" and r.get("risk_level") in ("Medium", "High", "Critical")
    ]

    return {
        "report_title": "VEGA Daily Business Operations Report",
        "report_date": as_of[:10],
        "as_of": as_of,
        "data_sources": [
            "SQLite Operational Database (tasks, progress_updates, notifications, recommendations)",
            "Rule-v1 Deterministic Risk Scoring Engine",
        ],
        "overall_metrics": {
            "total_tasks": metrics["total_tasks"],
            "completed_tasks": metrics["completed_tasks"],
            "in_progress_tasks": metrics["in_progress_tasks"],
            "pending_tasks": metrics["pending_tasks"],
            "blocked_tasks": metrics["blocked_tasks"],
            "overdue_tasks": metrics["overdue_tasks"],
            "at_risk_tasks": metrics["at_risk_tasks"],
            "completion_rate": metrics["completion_rate"],
            "pending_approvals": metrics["pending_approvals"],
        },
        "department_summary": metrics["department_summary"],
        "overdue_tasks": overdue_tasks,
        "at_risk_tasks": at_risk_tasks,
        "bottlenecks": bottleneck_report["findings"],
        "followups": notifications,
        "pending_recommendations": pending_recs,
        "recent_updates": recent_updates,
    }


def format_report_markdown(report: dict[str, Any]) -> str:
    m = report["overall_metrics"]
    lines = [
        f"# {report['report_title']}",
        f"**Report Date:** {report['report_date']}  ",
        f"**As Of (UTC):** {report['as_of']}  ",
        f"**Grounded Sources:** {', '.join(report['data_sources'])}",
        "",
        "## 1. Overall Task Statistics",
        f"- **Total Tasks:** {m['total_tasks']}",
        f"- **Completed:** {m['completed_tasks']} ({m['completion_rate']}%)",
        f"- **In Progress:** {m['in_progress_tasks']}",
        f"- **Pending:** {m['pending_tasks']}",
        f"- **Blocked:** {m['blocked_tasks']}",
        f"- **Overdue:** {m['overdue_tasks']}",
        f"- **At Risk (Medium/High/Critical):** {m['at_risk_tasks']}",
        f"- **Pending Manager Approvals:** {m['pending_approvals']}",
        "",
        "## 2. Department-Wise Summary",
        "| Department | Total | Completed | In Progress | Pending | Blocked | Overdue | At Risk |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for d in report["department_summary"]:
        lines.append(
            f"| {d['department_name']} | {d['total_tasks']} | {d['completed']} | "
            f"{d['in_progress']} | {d['pending']} | {d['blocked']} | {d['overdue']} | {d['at_risk']} |"
        )

    lines.append("")
    lines.append("## 3. Overdue and At-Risk Tasks (Rule-v1)")
    if not report["at_risk_tasks"] and not report["overdue_tasks"]:
        lines.append("- No overdue or at-risk tasks currently flagged.")
    else:
        for r in report["at_risk_tasks"]:
            reasons = "; ".join(r.get("reasons") or [])
            lines.append(
                f"- **#{r['task_id']} {r['task_title']}** ({r['department_name']}, Assignee: {r.get('assignee_name') or 'Unassigned'}) "
                f"— Risk: **{r['risk_level']}** | Progress: {r['progress']}% | Due: {r['due_date']} | Reasons: {reasons}"
            )

    lines.append("")
    lines.append("## 4. Blockers and Possible Bottlenecks")
    if not report["bottlenecks"]:
        lines.append("- No bottlenecks detected.")
    else:
        for b in report["bottlenecks"]:
            lines.append(
                f"- **[{b['classification']}] {b['task_title']}** ({b['department']}): "
                f"{b['observed_fact']} Recommended: {b['recommended_action']}"
            )

    lines.append("")
    lines.append("## 5. Follow-Ups Sent / Recorded")
    if not report["followups"]:
        lines.append("- No recent follow-up notifications recorded.")
    else:
        for n in report["followups"][:10]:
            lines.append(
                f"- To **{n['recipient_name']}** ({n['channel']}, {n['delivery_status']} at {n['created_at']}): {n['message']}"
            )

    lines.append("")
    lines.append("## 6. Recommended Management Actions (Pending Approval)")
    if not report["pending_recommendations"]:
        lines.append("- No pending management approvals.")
    else:
        for rec in report["pending_recommendations"]:
            lines.append(
                f"- **[Rec #{rec['id']}]** {rec['recommendation']} *(Reason: {rec['reason']})*"
            )

    return "\n".join(lines)


def format_report_csv(report: dict[str, Any]) -> str:
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "Report Date",
            "As Of UTC",
            "Department",
            "Total Tasks",
            "Completed",
            "In Progress",
            "Pending",
            "Blocked",
            "Overdue",
            "At Risk",
        ]
    )
    for d in report["department_summary"]:
        writer.writerow(
            [
                report["report_date"],
                report["as_of"],
                d["department_name"],
                d["total_tasks"],
                d["completed"],
                d["in_progress"],
                d["pending"],
                d["blocked"],
                d["overdue"],
                d["at_risk"],
            ]
        )
    return output.getvalue()
