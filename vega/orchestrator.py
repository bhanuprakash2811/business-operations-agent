"""n8n-style DAG Workflow & Orchestration Engine for VEGA Operations."""

from __future__ import annotations

import json
import time
from typing import Any, Iterator, Literal

from pydantic import BaseModel, Field

from vega.agents.bottleneck_detection import run_bottleneck_detection_agent
from vega.agents.deadline_risk import run_deadline_risk_agent
from vega.agents.followup_notification import run_followup_notification_agent
from vega.agents.progress_monitoring import run_progress_monitoring_agent
from vega.agents.reporting_analytics import run_reporting_analytics_agent
from vega.agents.task_planning import run_task_planning_agent
from vega.config import utc_now_iso
from vega.db import db_session
from vega.services.bottleneck import get_recommendations
from vega.services.operations import log_audit

NodeCategory = Literal["trigger", "agent", "logic", "approval", "report"]
NodeStatus = Literal["idle", "running", "success", "skipped", "waiting_approval", "error"]


class WorkflowNode(BaseModel):
    id: str
    name: str
    subtitle: str
    category: NodeCategory
    handler: str
    x: int
    y: int
    optional: bool = False
    description: str = ""


class WorkflowEdge(BaseModel):
    source: str
    target: str
    condition: Literal["always", "true", "false"] = "always"
    label: str = ""


class WorkflowDefinition(BaseModel):
    id: str
    name: str
    description: str
    trigger_type: str
    nodes: list[WorkflowNode]
    edges: list[WorkflowEdge]
    default_params: dict[str, Any] = Field(default_factory=dict)


WORKFLOW_REGISTRY: dict[str, WorkflowDefinition] = {
    "daily_ops_pipeline": WorkflowDefinition(
        id="daily_ops_pipeline",
        name="Daily Operations Monitor (Full Pipeline)",
        description=(
            "End-to-end n8n-style monitoring workflow: collects progress state, runs Rule-v1 risk scoring, "
            "scans bottlenecks, conditionally sends follow-ups & stages manager approvals, and builds the Daily Report."
        ),
        trigger_type="Manual / Daily Schedule",
        default_params={"stale_hours": 24, "due_within_hours": 48, "channel": "in_app"},
        nodes=[
            WorkflowNode(
                id="trigger",
                name="Operations Trigger",
                subtitle="Manual / Schedule",
                category="trigger",
                handler="trigger_init",
                x=40,
                y=130,
                description="Starts the coordinated VEGA operations monitoring pipeline.",
            ),
            WorkflowNode(
                id="progress",
                name="Progress Monitor",
                subtitle="progress_monitoring_agent",
                category="agent",
                handler="agent_progress",
                x=290,
                y=130,
                description="Audits employee-reported updates and detects stale/incomplete tasks.",
            ),
            WorkflowNode(
                id="risk",
                name="Deadline & Risk",
                subtitle="deadline_risk_agent (rule-v1)",
                category="agent",
                handler="agent_risk",
                x=540,
                y=130,
                description="Runs deterministic rule-v1 deadline & blocker risk scoring.",
            ),
            WorkflowNode(
                id="bottleneck",
                name="Bottleneck Detector",
                subtitle="bottleneck_detection_agent",
                category="agent",
                handler="agent_bottleneck",
                x=790,
                y=130,
                description="Identifies blocked dependencies, overdue approvals, and department queues.",
            ),
            WorkflowNode(
                id="if_attention",
                name="IF: Attention Needed?",
                subtitle="Critical / Blocked / Approval",
                category="logic",
                handler="logic_if_attention",
                x=1040,
                y=130,
                description="Routes to escalation & follow-up if Critical/High risks, blockers, or approvals exist.",
            ),
            WorkflowNode(
                id="followup",
                name="Follow-up Notifier",
                subtitle="followup_notification_agent",
                category="agent",
                handler="agent_followup",
                x=1300,
                y=40,
                optional=True,
                description="Sends idempotent in-app reminders and stages critical escalations.",
            ),
            WorkflowNode(
                id="approval_gate",
                name="Approval Gate",
                subtitle="Human-in-the-Loop",
                category="approval",
                handler="gate_approvals",
                x=1560,
                y=40,
                description="Checks pending manager approvals staged by agents.",
            ),
            WorkflowNode(
                id="no_escalation",
                name="Healthy Operations",
                subtitle="No Escalation Path",
                category="logic",
                handler="logic_noop",
                x=1300,
                y=230,
                description="Logs that no critical escalations are currently required.",
            ),
            WorkflowNode(
                id="daily_report",
                name="Daily Report Builder",
                subtitle="reporting_analytics_agent",
                category="report",
                handler="agent_report",
                x=1820,
                y=130,
                optional=True,
                description="Compiles grounded metrics, bottlenecks, and recommendations into the Daily Report.",
            ),
        ],
        edges=[
            WorkflowEdge(source="trigger", target="progress"),
            WorkflowEdge(source="progress", target="risk"),
            WorkflowEdge(source="risk", target="bottleneck"),
            WorkflowEdge(source="bottleneck", target="if_attention"),
            WorkflowEdge(source="if_attention", target="followup", condition="true", label="true"),
            WorkflowEdge(source="followup", target="approval_gate"),
            WorkflowEdge(source="approval_gate", target="daily_report"),
            WorkflowEdge(source="if_attention", target="no_escalation", condition="false", label="false"),
            WorkflowEdge(source="no_escalation", target="daily_report"),
        ],
    ),
    "blocker_escalation_flow": WorkflowDefinition(
        id="blocker_escalation_flow",
        name="Blocker & Dependency Escalation Flow",
        description=(
            "Targeted workflow checking employee updates, recalculating Rule-v1 risk, branching on blockers/overdue tasks, "
            "and tracing downstream dependency impact before staging manager escalation."
        ),
        trigger_type="Event / Blocker Check",
        default_params={"stale_hours": 24, "due_within_hours": 24, "channel": "in_app"},
        nodes=[
            WorkflowNode(
                id="trigger",
                name="Update Event Trigger",
                subtitle="Progress / Blocker Event",
                category="trigger",
                handler="trigger_init",
                x=40,
                y=130,
                description="Triggered after daily employee updates or manual blocker inspection.",
            ),
            WorkflowNode(
                id="progress",
                name="Verify Updates",
                subtitle="progress_monitoring_agent",
                category="agent",
                handler="agent_progress",
                x=300,
                y=130,
                description="Reads latest employee-reported statuses and blockers.",
            ),
            WorkflowNode(
                id="risk",
                name="Recalculate Risk",
                subtitle="deadline_risk_agent (rule-v1)",
                category="agent",
                handler="agent_risk",
                x=560,
                y=130,
                description="Updates Rule-v1 scores (reported blockers escalate risk by +1 level).",
            ),
            WorkflowNode(
                id="if_blocked",
                name="IF: Blocked or Overdue?",
                subtitle="Condition Check",
                category="logic",
                handler="logic_if_blocked_or_overdue",
                x=820,
                y=130,
                description="Branches true if any task is blocked or overdue.",
            ),
            WorkflowNode(
                id="bottleneck",
                name="Dependency Impact",
                subtitle="bottleneck_detection_agent",
                category="agent",
                handler="agent_bottleneck",
                x=1090,
                y=40,
                description="Checks waiting downstream tasks and pending approvals.",
            ),
            WorkflowNode(
                id="followup",
                name="Stage Escalation",
                subtitle="followup_notification_agent",
                category="agent",
                handler="agent_followup",
                x=1350,
                y=40,
                optional=True,
                description="Dispatches cooldown-checked reminders and creates approval requests.",
            ),
            WorkflowNode(
                id="approval_gate",
                name="Manager Approval Gate",
                subtitle="Human Review Required",
                category="approval",
                handler="gate_approvals",
                x=1610,
                y=40,
                description="Surfaces staged escalations in Notifications & Approvals.",
            ),
            WorkflowNode(
                id="healthy_path",
                name="No Blockers Found",
                subtitle="Normal Operations",
                category="logic",
                handler="logic_noop",
                x=1090,
                y=230,
                description="Records clean check with zero active blockers.",
            ),
        ],
        edges=[
            WorkflowEdge(source="trigger", target="progress"),
            WorkflowEdge(source="progress", target="risk"),
            WorkflowEdge(source="risk", target="if_blocked"),
            WorkflowEdge(source="if_blocked", target="bottleneck", condition="true", label="true"),
            WorkflowEdge(source="bottleneck", target="followup"),
            WorkflowEdge(source="followup", target="approval_gate"),
            WorkflowEdge(source="if_blocked", target="healthy_path", condition="false", label="false"),
        ],
    ),
    "objective_planner_flow": WorkflowDefinition(
        id="objective_planner_flow",
        name="Project Objective Auto-Planner",
        description=(
            "Breaks a manager's business objective into tasks & dependencies, matches employees by skills & capacity, "
            "routes through an Auto-Assign IF gate, and initializes Rule-v1 risk tracking."
        ),
        trigger_type="Manager Objective",
        default_params={
            "objective": "Launch Q2 partner enablement campaign",
            "auto_assign": False,
        },
        nodes=[
            WorkflowNode(
                id="trigger",
                name="Objective Trigger",
                subtitle="Manager Goal Input",
                category="trigger",
                handler="trigger_init",
                x=40,
                y=130,
                description="Receives manager project objective and authorization mode.",
            ),
            WorkflowNode(
                id="planning",
                name="Task Planner",
                subtitle="task_planning_agent",
                category="agent",
                handler="agent_planning",
                x=310,
                y=130,
                description="Generates tasks, dependencies, and skill/capacity-aware owner suggestions.",
            ),
            WorkflowNode(
                id="if_auto",
                name="IF: Auto-Assign?",
                subtitle="Authorization Check",
                category="logic",
                handler="logic_if_auto_assign",
                x=580,
                y=130,
                description="Checks if manager authorized automatic task assignment.",
            ),
            WorkflowNode(
                id="auto_assigned",
                name="Owners Assigned",
                subtitle="Direct Assignment",
                category="logic",
                handler="logic_noop",
                x=850,
                y=40,
                description="Tasks assigned directly within capacity guardrails.",
            ),
            WorkflowNode(
                id="approval_gate",
                name="Approval Gate",
                subtitle="Stage Owner Approvals",
                category="approval",
                handler="gate_approvals",
                x=850,
                y=230,
                description="Requires manager approval before committing recommended owners.",
            ),
            WorkflowNode(
                id="risk_baseline",
                name="Risk Baseline",
                subtitle="deadline_risk_agent (rule-v1)",
                category="agent",
                handler="agent_risk",
                x=1130,
                y=130,
                optional=True,
                description="Computes initial Rule-v1 risk baseline for all planned tasks.",
            ),
        ],
        edges=[
            WorkflowEdge(source="trigger", target="planning"),
            WorkflowEdge(source="planning", target="if_auto"),
            WorkflowEdge(source="if_auto", target="auto_assigned", condition="true", label="true"),
            WorkflowEdge(source="if_auto", target="approval_gate", condition="false", label="false"),
            WorkflowEdge(source="auto_assigned", target="risk_baseline"),
            WorkflowEdge(source="approval_gate", target="risk_baseline"),
        ],
    ),
}


def list_workflows() -> list[dict[str, Any]]:
    return [wf.model_dump() for wf in WORKFLOW_REGISTRY.values()]


def get_workflow(workflow_id: str) -> WorkflowDefinition:
    if workflow_id not in WORKFLOW_REGISTRY:
        raise ValueError(f"Unknown workflow '{workflow_id}'.")
    return WORKFLOW_REGISTRY[workflow_id]


def _execute_node_handler(
    node: WorkflowNode,
    ctx: dict[str, Any],
    params: dict[str, Any],
    actor_id: int,
    db_path: str | None,
) -> dict[str, Any]:
    """Execute one workflow node and return status, items_count, input_summary, output, branch."""
    h = node.handler

    if h == "trigger_init":
        return {
            "status": "success",
            "items_count": 1,
            "input_summary": f"Triggered by actor #{actor_id} with params={json.dumps(params)}",
            "output": {"triggered_at": utc_now_iso(), "actor_id": actor_id, "params": params},
            "branch": None,
        }

    if h == "agent_progress":
        stale_hours = int(params.get("stale_hours", 24))
        res = run_progress_monitoring_agent(stale_hours=stale_hours, db_path=db_path)
        payload = res.data[0] if res.data else {}
        ctx["progress_result"] = res.model_dump()
        return {
            "status": "success" if res.status != "error" else "error",
            "items_count": payload.get("incomplete_task_count", 0),
            "input_summary": f"stale_hours={stale_hours}",
            "output": res.model_dump(),
            "branch": None,
        }

    if h == "agent_risk":
        res = run_deadline_risk_agent(persist=True, db_path=db_path)
        ctx["risk_result"] = res.model_dump()
        critical = sum(1 for r in res.data if r.get("risk_level") == "Critical" and r.get("status") != "completed")
        high = sum(1 for r in res.data if r.get("risk_level") == "High" and r.get("status") != "completed")
        overdue = sum(1 for r in res.data if r.get("deadline_status") == "overdue")
        ctx["critical_count"] = critical
        ctx["high_count"] = high
        ctx["overdue_count"] = overdue
        return {
            "status": "success" if res.status != "error" else "error",
            "items_count": critical + high,
            "input_summary": f"Evaluating {len(res.data)} tasks via Rule-v1",
            "output": {
                "summary": res.summary,
                "critical": critical,
                "high": high,
                "overdue": overdue,
                "top_risks": res.data[:5],
            },
            "branch": None,
        }

    if h == "agent_bottleneck":
        res = run_bottleneck_detection_agent(create_recommendations=True, db_path=db_path)
        ctx["bottleneck_result"] = res.model_dump()
        ctx["bottleneck_count"] = len(res.data)
        ctx["requires_approval"] = bool(res.requires_approval)
        return {
            "status": "success" if res.status != "error" else "error",
            "items_count": len(res.data),
            "input_summary": "Scanning tasks, dependencies, approvals & event logs",
            "output": res.model_dump(),
            "branch": None,
        }

    if h == "agent_planning":
        objective = str(params.get("objective", "")).strip()
        auto_assign = bool(params.get("auto_assign", False))
        res = run_task_planning_agent(
            objective=objective,
            auto_assign=auto_assign,
            actor_id=actor_id,
            db_path=db_path,
        )
        ctx["planning_result"] = res.model_dump()
        ctx["auto_assign"] = auto_assign
        return {
            "status": "success" if res.status == "success" else ("error" if res.status == "error" else "waiting_approval"),
            "items_count": len(res.data),
            "input_summary": f"objective='{objective[:60]}', auto_assign={auto_assign}",
            "output": res.model_dump(),
            "branch": None,
        }

    if h == "logic_if_attention":
        cond = (
            ctx.get("critical_count", 0) > 0
            or ctx.get("high_count", 0) > 0
            or ctx.get("bottleneck_count", 0) > 0
            or bool(ctx.get("requires_approval"))
        )
        return {
            "status": "success",
            "items_count": 1 if cond else 0,
            "input_summary": (
                f"critical={ctx.get('critical_count', 0)}, high={ctx.get('high_count', 0)}, "
                f"bottlenecks={ctx.get('bottleneck_count', 0)}"
            ),
            "output": {"condition": "attention_needed", "evaluated_to": cond},
            "branch": "true" if cond else "false",
        }

    if h == "logic_if_blocked_or_overdue":
        risk_data = (ctx.get("risk_result") or {}).get("data", [])
        blocked_count = sum(1 for r in risk_data if r.get("status") == "blocked" or r.get("latest_blocker"))
        overdue_count = ctx.get("overdue_count", 0)
        cond = (blocked_count + overdue_count) > 0
        return {
            "status": "success",
            "items_count": blocked_count + overdue_count,
            "input_summary": f"blocked={blocked_count}, overdue={overdue_count}",
            "output": {"condition": "blocked_or_overdue", "evaluated_to": cond},
            "branch": "true" if cond else "false",
        }

    if h == "logic_if_auto_assign":
        cond = bool(params.get("auto_assign", False))
        return {
            "status": "success",
            "items_count": 1 if cond else 0,
            "input_summary": f"auto_assign={cond}",
            "output": {"condition": "auto_assign_authorized", "evaluated_to": cond},
            "branch": "true" if cond else "false",
        }

    if h == "logic_noop":
        return {
            "status": "success",
            "items_count": 0,
            "input_summary": "Branch pass-through",
            "output": {"note": f"Executed '{node.name}'"},
            "branch": None,
        }

    if h == "agent_followup":
        due_within = int(params.get("due_within_hours", 48))
        channel = str(params.get("channel", "in_app"))
        res = run_followup_notification_agent(due_within_hours=due_within, channel=channel, db_path=db_path)
        payload = res.data[0] if res.data else {}
        sent = len(payload.get("sent_notifications", []))
        skipped = len(payload.get("skipped_notifications", []))
        ctx["followup_result"] = res.model_dump()
        return {
            "status": "success" if res.status != "error" else "error",
            "items_count": sent,
            "input_summary": f"due_within_hours={due_within}, channel={channel}",
            "output": {"summary": res.summary, "sent": sent, "skipped_cooldown": skipped, "recommendations": res.recommendations},
            "branch": None,
        }

    if h == "gate_approvals":
        pending = get_recommendations(status="pending_approval", db_path=db_path)
        ctx["pending_approvals_count"] = len(pending)
        gate_status: NodeStatus = "waiting_approval" if len(pending) > 0 else "success"
        return {
            "status": gate_status,
            "items_count": len(pending),
            "input_summary": "Checking recommendations awaiting manager decision",
            "output": {
                "pending_approvals": len(pending),
                "message": (
                    f"{len(pending)} action(s) awaiting human approval in Notifications & Approvals."
                    if pending
                    else "No pending approvals required."
                ),
                "items": [{"id": p["id"], "action_type": p["action_type"], "recommendation": p["recommendation"]} for p in pending[:6]],
            },
            "branch": None,
        }

    if h == "agent_report":
        res = run_reporting_analytics_agent(db_path=db_path)
        ctx["report_result"] = res.model_dump()
        report_obj = (res.data[0] if res.data else {}).get("report", {})
        metrics = report_obj.get("overall_metrics", {})
        return {
            "status": "success" if res.status != "error" else "error",
            "items_count": metrics.get("total_tasks", 0),
            "input_summary": "Aggregating grounded SQLite metrics & bottlenecks",
            "output": {"summary": res.summary, "overall_metrics": metrics, "as_of": report_obj.get("as_of")},
            "branch": None,
        }

    return {
        "status": "error",
        "items_count": 0,
        "input_summary": "",
        "output": {"error": f"Unknown handler '{h}'"},
        "branch": None,
    }


def iter_execute_workflow(
    workflow_id: str,
    actor_id: int = 1,
    params: dict[str, Any] | None = None,
    disabled_nodes: list[str] | None = None,
    step_delay_sec: float = 0.0,
    db_path: str | None = None,
) -> Iterator[dict[str, Any]]:
    """Generator yielding live state snapshots as each n8n-style node starts and completes."""
    wf = get_workflow(workflow_id)
    merged_params = {**wf.default_params, **(params or {})}
    disabled = set(disabled_nodes or [])
    started_at = utc_now_iso()

    with db_session(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO workflow_runs (workflow_id, workflow_name, trigger_type, triggered_by, status, started_at, summary, context_json)
            VALUES (?, ?, ?, ?, 'running', ?, '', '{}')
            """,
            (wf.id, wf.name, wf.trigger_type, actor_id, started_at),
        )
        run_id = int(cur.lastrowid)

    node_states: dict[str, dict[str, Any]] = {
        n.id: {
            "node_id": n.id,
            "node_name": n.name,
            "node_type": n.category,
            "status": "idle",
            "duration_ms": 0,
            "items_count": 0,
            "input_summary": "",
            "output": {},
            "executed_at": "",
        }
        for n in wf.nodes
    }
    active_edges: set[tuple[str, str]] = set()
    active_nodes: set[str] = {wf.nodes[0].id} if wf.nodes else set()
    ctx: dict[str, Any] = {}

    incoming_map: dict[str, list[WorkflowEdge]] = {n.id: [] for n in wf.nodes}
    outgoing_map: dict[str, list[WorkflowEdge]] = {n.id: [] for n in wf.nodes}
    for e in wf.edges:
        incoming_map.setdefault(e.target, []).append(e)
        outgoing_map.setdefault(e.source, []).append(e)

    def snapshot(current_node_id: str | None, run_status: str) -> dict[str, Any]:
        return {
            "run_id": run_id,
            "workflow": wf.model_dump(),
            "run_status": run_status,
            "current_node_id": current_node_id,
            "started_at": started_at,
            "node_states": dict(node_states),
            "active_edges": [f"{s}->{t}" for (s, t) in active_edges],
        }

    yield snapshot(None, "running")

    has_error = False
    has_waiting_approval = False

    # Nodes in WorkflowDefinition are ordered topologically
    for node in wf.nodes:
        is_root = len(incoming_map.get(node.id, [])) == 0
        is_reachable = is_root or (node.id in active_nodes)

        if not is_reachable or node.id in disabled:
            reason = "Disabled in Workflow Studio" if node.id in disabled else "Conditional branch not taken"
            node_states[node.id].update(
                {
                    "status": "skipped",
                    "duration_ms": 0,
                    "items_count": 0,
                    "input_summary": reason,
                    "output": {"skipped": True, "reason": reason},
                    "executed_at": utc_now_iso(),
                }
            )
            # If disabled optional node had unconditional outgoing edges, allow downstream convergence
            if node.id in disabled and is_reachable:
                for edge in outgoing_map.get(node.id, []):
                    if edge.condition == "always":
                        active_nodes.add(edge.target)
                        active_edges.add((edge.source, edge.target))
            with db_session(db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO workflow_node_logs (
                        run_id, node_id, node_name, node_type, status, duration_ms, items_count, input_summary, output_json, executed_at
                    ) VALUES (?, ?, ?, ?, 'skipped', 0, 0, ?, ?, ?)
                    """,
                    (run_id, node.id, node.name, node.category, reason, json.dumps({"skipped": True, "reason": reason}), utc_now_iso()),
                )
            yield snapshot(node.id, "running")
            continue

        # Emit "running" state for live UI animation
        node_states[node.id]["status"] = "running"
        yield snapshot(node.id, "running")
        if step_delay_sec > 0:
            time.sleep(step_delay_sec)

        t0 = time.perf_counter()
        try:
            outcome = _execute_node_handler(node, ctx, merged_params, actor_id=actor_id, db_path=db_path)
        except Exception as exc:
            outcome = {
                "status": "error",
                "items_count": 0,
                "input_summary": "Execution exception",
                "output": {"error": str(exc)},
                "branch": None,
            }
        duration_ms = max(1, int((time.perf_counter() - t0) * 1000))
        executed_at = utc_now_iso()
        status = outcome["status"]
        if status == "error":
            has_error = True
        if status == "waiting_approval":
            has_waiting_approval = True

        node_states[node.id].update(
            {
                "status": status,
                "duration_ms": duration_ms,
                "items_count": outcome.get("items_count", 0),
                "input_summary": outcome.get("input_summary", ""),
                "output": outcome.get("output", {}),
                "executed_at": executed_at,
            }
        )

        # Activate downstream edges based on branch decision
        branch = outcome.get("branch")
        for edge in outgoing_map.get(node.id, []):
            if edge.condition == "always" or (branch is not None and edge.condition == branch):
                active_nodes.add(edge.target)
                active_edges.add((edge.source, edge.target))

        with db_session(db_path) as conn:
            conn.execute(
                """
                INSERT INTO workflow_node_logs (
                    run_id, node_id, node_name, node_type, status, duration_ms, items_count, input_summary, output_json, executed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    node.id,
                    node.name,
                    node.category,
                    status,
                    duration_ms,
                    int(outcome.get("items_count", 0)),
                    outcome.get("input_summary", ""),
                    json.dumps(outcome.get("output", {}), default=str),
                    executed_at,
                ),
            )
        yield snapshot(node.id, "running")

    final_status = "failed" if has_error else ("waiting_approval" if has_waiting_approval else "completed")
    finished_at = utc_now_iso()
    executed_count = sum(1 for s in node_states.values() if s["status"] not in ("idle", "skipped"))
    skipped_count = sum(1 for s in node_states.values() if s["status"] == "skipped")
    summary = (
        f"Workflow '{wf.name}' finished with status='{final_status}' "
        f"({executed_count} nodes executed, {skipped_count} skipped)."
    )

    with db_session(db_path) as conn:
        conn.execute(
            """
            UPDATE workflow_runs
            SET status = ?, finished_at = ?, summary = ?, context_json = ?
            WHERE id = ?
            """,
            (final_status, finished_at, summary, json.dumps({"params": merged_params}, default=str), run_id),
        )
        log_audit(
            conn,
            actor_type="orchestrator",
            actor_id=str(actor_id),
            action="execute_workflow",
            entity_type="workflow_run",
            entity_id=run_id,
            details={"workflow_id": wf.id, "status": final_status, "executed_nodes": executed_count},
        )

    final_snap = snapshot(None, final_status)
    final_snap["finished_at"] = finished_at
    final_snap["summary"] = summary
    yield final_snap


def execute_workflow(
    workflow_id: str,
    actor_id: int = 1,
    params: dict[str, Any] | None = None,
    disabled_nodes: list[str] | None = None,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Synchronously run a workflow to completion and return the final run snapshot."""
    last_snap: dict[str, Any] = {}
    for snap in iter_execute_workflow(
        workflow_id=workflow_id,
        actor_id=actor_id,
        params=params,
        disabled_nodes=disabled_nodes,
        step_delay_sec=0.0,
        db_path=db_path,
    ):
        last_snap = snap
    return last_snap


def get_workflow_runs(limit: int = 20, db_path: str | None = None) -> list[dict[str, Any]]:
    with db_session(db_path) as conn:
        rows = conn.execute(
            """
            SELECT wr.*, e.name AS triggered_by_name
            FROM workflow_runs wr
            LEFT JOIN employees e ON wr.triggered_by = e.id
            ORDER BY wr.started_at DESC, wr.id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


def get_workflow_run_snapshot(run_id: int, db_path: str | None = None) -> dict[str, Any] | None:
    """Reconstruct a canvas-renderable snapshot from a historical workflow run."""
    with db_session(db_path) as conn:
        run_row = conn.execute("SELECT * FROM workflow_runs WHERE id = ?", (run_id,)).fetchone()
        if run_row is None:
            return None
        logs = conn.execute(
            "SELECT * FROM workflow_node_logs WHERE run_id = ? ORDER BY id ASC",
            (run_id,),
        ).fetchall()

    wf = get_workflow(run_row["workflow_id"])
    node_states: dict[str, dict[str, Any]] = {
        n.id: {
            "node_id": n.id,
            "node_name": n.name,
            "node_type": n.category,
            "status": "idle",
            "duration_ms": 0,
            "items_count": 0,
            "input_summary": "",
            "output": {},
            "executed_at": "",
        }
        for n in wf.nodes
    }
    executed_ids: set[str] = set()
    for log in logs:
        nid = log["node_id"]
        try:
            out = json.loads(log["output_json"] or "{}")
        except Exception:
            out = {}
        node_states[nid] = {
            "node_id": nid,
            "node_name": log["node_name"],
            "node_type": log["node_type"],
            "status": log["status"],
            "duration_ms": log["duration_ms"],
            "items_count": log["items_count"],
            "input_summary": log["input_summary"],
            "output": out,
            "executed_at": log["executed_at"],
        }
        if log["status"] not in ("idle", "skipped"):
            executed_ids.add(nid)

    active_edges = [
        f"{e.source}->{e.target}"
        for e in wf.edges
        if e.source in executed_ids and e.target in executed_ids
    ]
    return {
        "run_id": run_row["id"],
        "workflow": wf.model_dump(),
        "run_status": run_row["status"],
        "current_node_id": None,
        "started_at": run_row["started_at"],
        "finished_at": run_row["finished_at"],
        "summary": run_row["summary"],
        "node_states": node_states,
        "active_edges": active_edges,
    }
