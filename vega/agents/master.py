"""Master Operations Agent: Central orchestrator routing requests to specialized subagents."""

from __future__ import annotations

from typing import Any

from vega.config import utc_now_iso
from vega.llm import LLMClient
from vega.models import AgentResult
from vega.services.operations import get_department_task_summary, get_tasks
from vega.agents.base import build_error_result, record_agent_audit
from vega.agents.bottleneck_detection import run_bottleneck_detection_agent
from vega.agents.deadline_risk import run_deadline_risk_agent
from vega.agents.followup_notification import run_followup_notification_agent
from vega.agents.progress_monitoring import run_progress_monitoring_agent
from vega.agents.reporting_analytics import run_reporting_analytics_agent
from vega.agents.task_planning import run_task_planning_agent

AGENT_NAME = "master_operations_agent"


def run_full_monitoring_workflow(
    actor_id: int = 1,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Execute the end-to-end operational monitoring pipeline across subagents."""
    progress_res = run_progress_monitoring_agent(db_path=db_path)
    risk_res = run_deadline_risk_agent(persist=True, db_path=db_path)
    bottleneck_res = run_bottleneck_detection_agent(create_recommendations=True, db_path=db_path)
    followup_res = run_followup_notification_agent(db_path=db_path)
    report_res = run_reporting_analytics_agent(db_path=db_path)

    subagent_results = [
        progress_res.model_dump(),
        risk_res.model_dump(),
        bottleneck_res.model_dump(),
        followup_res.model_dump(),
        report_res.model_dump(),
    ]
    requires_approval = any(r["requires_approval"] for r in subagent_results)

    record_agent_audit(
        AGENT_NAME,
        "run_full_monitoring_workflow",
        {
            "actor_id": actor_id,
            "agents_invoked": [r["agent"] for r in subagent_results],
            "requires_approval": requires_approval,
        },
        db_path=db_path,
    )

    return {
        "master_agent": AGENT_NAME,
        "as_of": utc_now_iso(),
        "status": "success",
        "requires_approval": requires_approval,
        "consolidated_summary": "\n".join(
            [
                f"- **Progress:** {progress_res.summary}",
                f"- **Deadline & Risk:** {risk_res.summary}",
                f"- **Bottlenecks:** {bottleneck_res.summary}",
                f"- **Follow-ups:** {followup_res.summary}",
                f"- **Daily Report:** {report_res.summary}",
            ]
        ),
        "subagent_results": subagent_results,
    }


def _classify_intent(message: str) -> list[str]:
    """Deterministically route natural-language manager requests to one or more subagents."""
    q = message.lower()

    if any(k in q for k in ("create a project plan", "plan a ", "plan project", "break down", "task plan", "create tasks for")):
        return ["task_planning"]
    if any(k in q for k in ("attention today", "need my attention", "full check", "run monitoring", "what needs")):
        return ["deadline_risk", "bottleneck", "reporting"]
    if any(k in q for k in ("remind", "follow up", "follow-up", "notify", "notification", "tomorrow")):
        return ["followup", "deadline_risk"]
    if any(k in q for k in ("blocked", "delay", "delayed", "bottleneck", "why is", "waiting", "pending approval")):
        return ["bottleneck", "deadline_risk"]
    if any(k in q for k in ("overdue", "miss deadline", "deadline", "risk", "at risk")):
        return ["deadline_risk"]
    if any(k in q for k in ("department", "most pending", "workload")):
        return ["reporting", "bottleneck"]
    if any(k in q for k in ("update", "progress", "today's updates", "missing update")):
        return ["progress"]
    if any(k in q for k in ("report", "summarize", "summary", "operational status", "dashboard")):
        return ["reporting"]

    # Default multi-agent overview for general questions
    return ["reporting", "deadline_risk", "bottleneck"]


def handle_manager_request(
    message: str,
    actor_id: int = 1,
    role: str = "manager",
    db_path: str | None = None,
) -> dict[str, Any]:
    """Orchestrate specialized subagents to answer a manager request with grounded facts."""
    clean_msg = (message or "").strip()
    if not clean_msg:
        return {
            "master_agent": AGENT_NAME,
            "status": "error",
            "answer": "Please enter an operational question or request.",
            "agents_invoked": [],
            "subagent_results": [],
            "requires_approval": False,
            "llm_mode": LLMClient().mode_label(),
            "source_attribution": [],
        }

    intents = _classify_intent(clean_msg)
    results: list[AgentResult] = []
    answer_sections: list[str] = []

    try:
        for intent in intents:
            if intent == "task_planning":
                res = run_task_planning_agent(
                    objective=clean_msg,
                    auto_assign=False,
                    actor_id=actor_id,
                    db_path=db_path,
                )
                results.append(res)
                lines = [f"**Task Planning Agent:** {res.summary}"]
                for item in res.data[:6]:
                    lines.append(
                        f"- **#{item['task_id']} {item['title']}** ({item['department']}, "
                        f"Priority: {item['priority']}, Suggested Owner: {item['suggested_owner']})"
                    )
                answer_sections.append("\n".join(lines))

            elif intent == "progress":
                res = run_progress_monitoring_agent(db_path=db_path)
                results.append(res)
                payload = res.data[0] if res.data else {}
                updates = payload.get("recent_employee_updates", [])
                missing = payload.get("missing_update_tasks", [])
                lines = [f"**Progress Monitoring Agent:** {res.summary}"]
                if updates:
                    lines.append("Recent employee-reported updates:")
                    for u in updates[:5]:
                        blk = f" | Blocker: {u['blocker']}" if u["blocker"] else ""
                        lines.append(
                            f"- **{u['task_title']}** ({u['employee_name']}): "
                            f"{u['reported_status']} ({u['reported_progress']}%){blk}"
                        )
                if missing:
                    lines.append(f"Tasks missing recent updates ({len(missing)}):")
                    for m_item in missing[:5]:
                        lines.append(f"- **#{m_item['task_id']} {m_item['title']}** ({m_item['assignee']})")
                answer_sections.append("\n".join(lines))

            elif intent == "deadline_risk":
                res = run_deadline_risk_agent(persist=True, db_path=db_path)
                results.append(res)
                flagged = [
                    r for r in res.data
                    if r["status"] != "completed" and r["risk_level"] in ("Critical", "High", "Medium")
                ]
                lines = [f"**Deadline & Risk Agent (Rule-v1):** {res.summary}"]
                if not flagged:
                    lines.append("- No overdue or medium/high/critical risk tasks found.")
                for item in flagged[:8]:
                    reasons = "; ".join(item.get("reasons") or [])
                    lines.append(
                        f"- **[{item['risk_level']}] #{item['task_id']} {item['task_title']}** "
                        f"({item['department_name']}, Owner: {item['assignee_name']}, "
                        f"Progress: {item['progress']}%, Due: {item['due_date']}) — {reasons}"
                    )
                answer_sections.append("\n".join(lines))

            elif intent == "bottleneck":
                res = run_bottleneck_detection_agent(create_recommendations=True, db_path=db_path)
                results.append(res)
                lines = [f"**Bottleneck Detection Agent:** {res.summary}"]
                if not res.data:
                    lines.append("- No operational bottlenecks detected.")
                for f in res.data[:8]:
                    lines.append(
                        f"- **[{f['classification']}] {f['task_title']}** ({f['department']}): "
                        f"{f['observed_fact']} *Next step:* {f['recommended_action']}"
                    )
                answer_sections.append("\n".join(lines))

            elif intent == "followup":
                res = run_followup_notification_agent(db_path=db_path)
                results.append(res)
                payload = res.data[0] if res.data else {}
                sent = payload.get("sent_notifications", [])
                skipped = payload.get("skipped_notifications", [])
                lines = [f"**Follow-up & Notification Agent:** {res.summary}"]
                for n in sent[:6]:
                    lines.append(f"- Recorded ({n['channel']}): To **{n['recipient_name']}** — {n['message']}")
                if skipped:
                    lines.append(f"- {len(skipped)} reminder(s) skipped by cooldown guardrail to prevent spam.")
                answer_sections.append("\n".join(lines))

            elif intent == "reporting":
                res = run_reporting_analytics_agent(db_path=db_path)
                results.append(res)
                report = res.data[0]["report"] if res.data else {}
                dept_summary = report.get("department_summary", get_department_task_summary(db_path=db_path))
                lines = [f"**Reporting & Analytics Agent:** {res.summary}"]
                if "department" in clean_msg.lower() or "pending" in clean_msg.lower():
                    sorted_depts = sorted(
                        dept_summary,
                        key=lambda d: (d["pending"] + d["blocked"]),
                        reverse=True,
                    )
                    lines.append("Department backlog breakdown (pending + blocked):")
                    for d in sorted_depts:
                        lines.append(
                            f"- **{d['department_name']}**: {d['pending']} pending, {d['blocked']} blocked, "
                            f"{d['overdue']} overdue ({d['total_tasks']} total)"
                        )
                answer_sections.append("\n".join(lines))

        deterministic_answer = "\n\n".join(answer_sections)
        llm = LLMClient()
        final_answer = deterministic_answer

        # Optional LLM polishing ONLY over grounded subagent summaries
        if llm.is_configured:
            llm_summary = llm.summarize_grounded_response(
                clean_msg,
                {
                    "subagents": [
                        {
                            "agent": r.agent,
                            "summary": r.summary,
                            "top_items": r.data[:5] if isinstance(r.data, list) else r.data,
                            "requires_approval": r.requires_approval,
                        }
                        for r in results
                    ]
                },
            )
            if llm_summary:
                final_answer = f"{llm_summary}\n\n---\n### Verified Subagent Details\n{deterministic_answer}"

        sources = sorted({src for r in results for src in r.source_attribution})
        requires_approval = any(r.requires_approval for r in results)

        record_agent_audit(
            AGENT_NAME,
            "handle_manager_request",
            {
                "actor_id": actor_id,
                "role": role,
                "intents": intents,
                "agents_invoked": [r.agent for r in results],
                "llm_enabled": llm.is_configured,
            },
            db_path=db_path,
        )

        return {
            "master_agent": AGENT_NAME,
            "as_of": utc_now_iso(),
            "status": "success",
            "answer": final_answer,
            "agents_invoked": [r.agent for r in results],
            "subagent_results": [r.model_dump() for r in results],
            "requires_approval": requires_approval,
            "llm_mode": llm.mode_label(),
            "source_attribution": sources,
        }
    except Exception as exc:
        err = build_error_result(AGENT_NAME, str(exc))
        return {
            "master_agent": AGENT_NAME,
            "as_of": utc_now_iso(),
            "status": "error",
            "answer": err.summary,
            "agents_invoked": [],
            "subagent_results": [err.model_dump()],
            "requires_approval": False,
            "llm_mode": LLMClient().mode_label(),
            "source_attribution": err.source_attribution,
        }
