"""VEGA AI Operations Manager — Streamlit Dashboard (7 Screens)."""

from __future__ import annotations

from datetime import datetime, timedelta
import pandas as pd
import plotly.express as px
import streamlit as st
import streamlit.components.v1 as components

from vega.agents.bottleneck_detection import run_bottleneck_detection_agent
from vega.agents.deadline_risk import run_deadline_risk_agent
from vega.agents.followup_notification import run_followup_notification_agent
from vega.agents.master import handle_manager_request, run_full_monitoring_workflow
from vega.config import get_settings, utc_now
from vega.llm import LLMClient
from vega.models import ApprovalRequest, ProgressUpdateCreate, TaskCreate, TaskUpdate
from vega.orchestrator import (
    get_workflow,
    get_workflow_run_snapshot,
    get_workflow_runs,
    iter_execute_workflow,
    list_workflows,
)
from vega.seed import seed_demo_data
from vega.ui_workflow_canvas import build_idle_snapshot, render_n8n_canvas_html
from vega.services.bottleneck import detect_bottlenecks, get_recommendations
from vega.services.notifications import get_approvals, get_notification_history, process_approval
from vega.services.operations import (
    PermissionErrorVEGA,
    ValidationErrorVEGA,
    create_dependency,
    create_task,
    get_audit_logs,
    get_dashboard_metrics,
    get_departments,
    get_employees,
    get_projects,
    get_recent_updates,
    get_task,
    get_task_dependencies,
    get_task_events,
    get_tasks,
    submit_progress_update,
    update_task,
)
from vega.services.reporting import format_report_csv, format_report_markdown, generate_daily_report
from vega.services.risk_engine import RULE_VERSION, calculate_risk_score, evaluate_all_tasks_risk, save_risk_assessment

st.set_page_config(
    page_title="VEGA AI Operations Manager",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Subtle professional styling
st.markdown(
    """
    <style>
    .block-container { padding-top: 1.4rem; padding-bottom: 2rem; }
    .vega-badge {
        display: inline-block;
        padding: 0.2rem 0.55rem;
        border-radius: 0.4rem;
        font-size: 0.78rem;
        font-weight: 600;
        margin-right: 0.35rem;
    }
    .badge-demo { background-color: #eef2ff; color: #3730a3; border: 1px solid #c7d2fe; }
    .badge-rule { background-color: #ecfdf5; color: #065f46; border: 1px solid #a7f3d0; }
    .badge-warn { background-color: #fef2f2; color: #991b1b; border: 1px solid #fecaca; }
    </style>
    """,
    unsafe_allow_html=True,
)

# Initialize and seed database on first startup
seed_demo_data(force_reset=False)
settings = get_settings()
llm_client = LLMClient()

# --- Sidebar Navigation & Context Controls ---
st.sidebar.title("VEGA Operations")
st.sidebar.caption("AI-Powered Business Operations & Task Monitoring Prototype")

employees = get_employees(active_only=True)
emp_labels = {f"{e['name']} ({e['role'].title()} · {e['department_name']})": e for e in employees}
selected_user_label = st.sidebar.selectbox(
    "Active User (RBAC Context)",
    options=list(emp_labels.keys()),
    index=1 if len(emp_labels) > 1 else 0,
    help="Switch between Admin, Manager, and Employee roles to verify access controls and approvals.",
)
active_user = emp_labels[selected_user_label]

SCREENS = [
    "1. Executive Overview",
    "2. Task Management",
    "3. Employee Daily Update",
    "4. AI Operations Center",
    "5. Risk & Bottleneck Analysis",
    "6. Notifications & Approvals",
    "7. Daily Reports",
    "8. Workflow Studio (n8n Live)",
]
screen = st.sidebar.radio("Navigation", SCREENS)

st.sidebar.divider()
st.sidebar.markdown("**System Mode**")
if llm_client.is_configured:
    st.sidebar.success(f"LLM: {settings.llm_provider} ({settings.llm_model})")
else:
    st.sidebar.info("Demo / Deterministic Fallback Mode (No LLM key configured)")

if settings.email_enabled:
    st.sidebar.success("Email: SMTP Configured")
else:
    st.sidebar.caption("Notifications: In-App Center (SMTP not configured)")

col_sb1, col_sb2 = st.sidebar.columns(2)
with col_sb1:
    if st.button("Run Monitor", use_container_width=True, help="Run all monitoring, risk, bottleneck, follow-up & reporting agents"):
        wf_result = run_full_monitoring_workflow(actor_id=active_user["id"])
        st.session_state["last_workflow_run"] = wf_result
        st.sidebar.success("Monitoring workflow completed.")
with col_sb2:
    if st.button("Reset Demo", use_container_width=True, help="Reset SQLite database to the initial synthetic demo dataset"):
        seed_demo_data(force_reset=True)
        st.session_state.pop("chat_history", None)
        st.session_state.pop("last_workflow_run", None)
        st.rerun()

if "last_workflow_run" in st.session_state:
    with st.sidebar.expander("Last Monitoring Run Summary", expanded=False):
        st.markdown(st.session_state["last_workflow_run"]["consolidated_summary"])


# ==============================================================================
# SCREEN 1: EXECUTIVE OVERVIEW
# ==============================================================================
if screen == "1. Executive Overview":
    st.title("Executive Operations Overview")
    st.markdown(
        '<span class="vega-badge badge-demo">Synthetic Demo Dataset</span>'
        f'<span class="vega-badge badge-rule">Risk Engine: {RULE_VERSION}</span>',
        unsafe_allow_html=True,
    )

    metrics = get_dashboard_metrics()
    st.caption(f"Database Metrics As Of (UTC): `{metrics['as_of']}`")

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Total Tasks", metrics["total_tasks"])
    c2.metric("Completed", metrics["completed_tasks"], f"{metrics['completion_rate']}% rate")
    c3.metric("In Progress", metrics["in_progress_tasks"])
    c4.metric("Pending", metrics["pending_tasks"])

    c5, c6, c7, c8 = st.columns(4)
    c5.metric("Overdue Tasks", metrics["overdue_tasks"])
    c6.metric("At-Risk (Med/High/Crit)", metrics["at_risk_tasks"])
    c7.metric("Blocked Tasks", metrics["blocked_tasks"])
    c8.metric("Pending Approvals", metrics["pending_approvals"])

    st.divider()
    left, right = st.columns([1.25, 1])

    with left:
        st.subheader("Department Workload & Status Breakdown")
        dept_df = pd.DataFrame(metrics["department_summary"])
        if not dept_df.empty:
            melted = dept_df.melt(
                id_vars=["department_name"],
                value_vars=["completed", "in_progress", "pending", "blocked"],
                var_name="Status",
                value_name="Tasks",
            )
            fig = px.bar(
                melted,
                x="department_name",
                y="Tasks",
                color="Status",
                barmode="stack",
                color_discrete_map={
                    "completed": "#10b981",
                    "in_progress": "#3b82f6",
                    "pending": "#f59e0b",
                    "blocked": "#ef4444",
                },
                labels={"department_name": "Department"},
            )
            fig.update_layout(margin=dict(l=10, r=10, t=20, b=10), height=340)
            st.plotly_chart(fig, use_container_width=True)
        else:
            st.info("No department task records found.")

    with right:
        st.subheader("High-Priority Issues Requiring Attention")
        all_tasks = get_tasks()
        attention_tasks = [
            t for t in all_tasks
            if t["status"] != "completed"
            and (t.get("is_overdue") or t["status"] == "blocked" or t.get("risk_level") in ("Critical", "High"))
        ]
        if attention_tasks:
            att_rows = [
                {
                    "ID": t["id"],
                    "Task": t["title"],
                    "Dept": t["department_name"],
                    "Status": t["status"],
                    "Risk": t.get("risk_level") or "Unassessed",
                    "Progress": f"{t['progress']}%",
                    "Overdue": "Yes" if t.get("is_overdue") else "No",
                }
                for t in attention_tasks[:8]
            ]
            st.dataframe(pd.DataFrame(att_rows), use_container_width=True, hide_index=True)
        else:
            st.success("No overdue, blocked, or high-risk tasks currently flagged.")

    st.subheader("Recent Operational Activity (Audit & Task Events)")
    recent_events = get_task_events(limit=12)
    if recent_events:
        ev_df = pd.DataFrame(
            [
                {
                    "Time (UTC)": e["created_at"],
                    "Task": f"#{e['task_id']} {e['task_title']}",
                    "Actor": e.get("actor_name") or "System/Agent",
                    "Event": e["event_type"],
                    "Details": e["event_description"],
                }
                for e in recent_events
            ]
        )
        st.dataframe(ev_df, use_container_width=True, hide_index=True)
    else:
        st.info("No operational events recorded yet.")

    with st.expander("Prototype Scope: Implemented Features vs. Planned Proposals", expanded=False):
        col_i, col_p = st.columns(2)
        with col_i:
            st.markdown(
                """
                **Implemented in This Prototype (Phases 1 & 2)**
                - SQLite operational database (13 normalized tables + indexes)
                - Task CRUD, dependencies (with cycle prevention), and RBAC checks
                - Employee daily update form preserving verbatim update records
                - Deterministic Rule-v1 deadline & risk scoring with explainable reasons
                - Bottleneck detection (dependencies, approvals, department queues, event history)
                - Idempotent In-App Notification Center (plus optional SMTP if configured)
                - Human-in-the-loop approval execution & full audit trail
                - Master Operations Agent + 6 specialized subagents with Pydantic contracts
                - Grounded Daily Reports with Markdown & CSV export
                """
            )
        with col_p:
            st.markdown(
                """
                **Planned / Future Proposals (Phases 3 & 4)**
                - Trained ML model for calibrated delay probability & remaining-time prediction
                - Dependency-aware Monte Carlo risk propagation across multi-project graphs
                - Bidirectional Slack / Microsoft Teams / Jira / Google Calendar connectors
                - Enterprise SSO / OAuth2 authentication & multi-tenant organization isolation
                - Event-driven background workers (queue-based scheduling & webhooks)
                """
            )


# ==============================================================================
# SCREEN 2: TASK MANAGEMENT
# ==============================================================================
elif screen == "2. Task Management":
    st.title("Task Management & Dependencies")
    departments = get_departments()
    projects = get_projects()
    all_emps = get_employees(active_only=True)

    # Filter controls
    f1, f2, f3, f4 = st.columns(4)
    dept_options = {"All Departments": None, **{d["name"]: d["id"] for d in departments}}
    emp_options = {"All Employees": None, **{e["name"]: e["id"] for e in all_emps}}
    sel_dept = f1.selectbox("Department", list(dept_options.keys()))
    sel_emp = f2.selectbox("Assignee", list(emp_options.keys()))
    sel_status = f3.selectbox("Status", ["all", "pending", "in_progress", "blocked", "completed"])
    sel_prio = f4.selectbox("Priority", ["all", "critical", "high", "medium", "low"])

    tasks = get_tasks(
        department_id=dept_options[sel_dept],
        assigned_to=emp_options[sel_emp],
        status=sel_status,
        priority=sel_prio,
    )

    if tasks:
        task_df = pd.DataFrame(
            [
                {
                    "ID": t["id"],
                    "Title": t["title"],
                    "Project": t["project_name"],
                    "Department": t["department_name"],
                    "Assignee": t.get("assignee_name") or "Unassigned",
                    "Priority": t["priority"],
                    "Status": t["status"],
                    "Progress %": t["progress"],
                    "Risk (Rule-v1)": t.get("risk_level") or "Unassessed",
                    "Due Date": t["due_date"],
                    "Overdue": "YES" if t.get("is_overdue") else "No",
                }
                for t in tasks
            ]
        )
        st.dataframe(task_df, use_container_width=True, hide_index=True)
    else:
        st.info("No tasks match the selected filters.")

    tab_create, tab_edit, tab_dep, tab_detail = st.tabs(
        ["Create Task", "Update Task", "Add Dependency", "Task Details & History"]
    )

    with tab_create:
        st.subheader("Create & Assign New Task")
        if active_user["role"] not in ("manager", "admin"):
            st.warning(
                f"Active user '{active_user['name']}' has role '{active_user['role']}'. "
                "Only Managers or Admins can create tasks (switch user in sidebar to test)."
            )
        with st.form("create_task_form"):
            c1, c2 = st.columns(2)
            proj_map = {p["name"]: p["id"] for p in projects}
            dept_map = {d["name"]: d["id"] for d in departments}
            assignee_map = {"Unassigned": None, **{e["name"]: e["id"] for e in all_emps}}

            chosen_proj = c1.selectbox("Project", list(proj_map.keys()))
            chosen_dept = c2.selectbox("Department", list(dept_map.keys()))
            title = st.text_input("Task Title", placeholder="e.g., Finalize Q1 campaign landing page")
            desc = st.text_area("Description", placeholder="Describe deliverable and acceptance criteria")
            c3, c4, c5 = st.columns(3)
            chosen_emp = c3.selectbox("Assign To", list(assignee_map.keys()))
            chosen_prio = c4.selectbox("Priority", ["medium", "high", "critical", "low"])
            chosen_status = c5.selectbox("Initial Status", ["pending", "in_progress", "blocked", "completed"])
            c6, c7, c8 = st.columns(3)
            now_dt = utc_now()
            start_d = c6.date_input("Start Date", value=now_dt.date())
            due_d = c7.date_input("Due Date", value=(now_dt + timedelta(days=3)).date())
            init_prog = c8.number_input("Initial Progress %", min_value=0, max_value=100, value=0)
            submitted = st.form_submit_button("Create Task", type="primary")

        if submitted:
            try:
                created = create_task(
                    TaskCreate(
                        project_id=proj_map[chosen_proj],
                        title=title,
                        description=desc,
                        department_id=dept_map[chosen_dept],
                        assigned_to=assignee_map[chosen_emp],
                        priority=chosen_prio,  # type: ignore[arg-type]
                        status=chosen_status,  # type: ignore[arg-type]
                        progress=int(init_prog),
                        start_date=f"{start_d.isoformat()}T09:00:00",
                        due_date=f"{due_d.isoformat()}T18:00:00",
                    ),
                    actor_id=active_user["id"],
                    actor_type=active_user["role"],
                )
                evaluate_all_tasks_risk(persist=True, actor_id="ui_task_create")
                st.success(f"Created Task #{created['id']}: {created['title']}")
                st.rerun()
            except (PermissionErrorVEGA, ValidationErrorVEGA, Exception) as exc:
                st.error(f"Could not create task: {exc}")

    with tab_edit:
        st.subheader("Update Existing Task")
        all_tasks_list = get_tasks()
        if not all_tasks_list:
            st.info("No tasks available.")
        else:
            t_map = {f"#{t['id']} — {t['title']} ({t['status']})": t for t in all_tasks_list}
            sel_t_label = st.selectbox("Select Task to Edit", list(t_map.keys()), key="edit_task_select")
            sel_t = t_map[sel_t_label]

            with st.form("edit_task_form"):
                e1, e2, e3 = st.columns(3)
                assignee_map = {"Unassigned": None, **{e["name"]: e["id"] for e in all_emps}}
                cur_emp_name = sel_t.get("assignee_name") or "Unassigned"
                emp_idx = list(assignee_map.keys()).index(cur_emp_name) if cur_emp_name in assignee_map else 0
                new_emp = e1.selectbox("Assignee", list(assignee_map.keys()), index=emp_idx)
                status_opts = ["pending", "in_progress", "blocked", "completed"]
                new_status = e2.selectbox("Status", status_opts, index=status_opts.index(sel_t["status"]))
                prio_opts = ["low", "medium", "high", "critical"]
                new_prio = e3.selectbox("Priority", prio_opts, index=prio_opts.index(sel_t["priority"]))

                e4, e5 = st.columns(2)
                new_prog = e4.slider("Progress %", 0, 100, int(sel_t["progress"]))
                cur_due_date = datetime.fromisoformat(sel_t["due_date"][:19]).date()
                new_due_d = e5.date_input("Due Date", value=cur_due_date)
                save_btn = st.form_submit_button("Save Task Changes", type="primary")

            if save_btn:
                try:
                    update_task(
                        sel_t["id"],
                        TaskUpdate(
                            assigned_to=assignee_map[new_emp],
                            status=new_status,  # type: ignore[arg-type]
                            priority=new_prio,  # type: ignore[arg-type]
                            progress=int(new_prog),
                            due_date=f"{new_due_d.isoformat()}T18:00:00",
                        ),
                        actor_id=active_user["id"],
                        actor_type=active_user["role"],
                    )
                    evaluate_all_tasks_risk(persist=True, actor_id="ui_task_update")
                    st.success(f"Updated Task #{sel_t['id']}.")
                    st.rerun()
                except (PermissionErrorVEGA, ValidationErrorVEGA, Exception) as exc:
                    st.error(f"Update failed: {exc}")

    with tab_dep:
        st.subheader("Manage Task Dependencies")
        all_tasks_list = get_tasks()
        t_choices = {f"#{t['id']} {t['title']}": t["id"] for t in all_tasks_list}
        with st.form("add_dep_form"):
            d1, d2 = st.columns(2)
            pred_label = d1.selectbox("Predecessor (must complete first)", list(t_choices.keys()))
            succ_label = d2.selectbox("Successor (depends on predecessor)", list(t_choices.keys()), index=min(1, len(t_choices) - 1))
            add_dep_btn = st.form_submit_button("Add Dependency")
        if add_dep_btn:
            try:
                create_dependency(
                    predecessor_task_id=t_choices[pred_label],
                    successor_task_id=t_choices[succ_label],
                    actor_id=active_user["id"],
                    actor_type=active_user["role"],
                )
                st.success("Dependency recorded.")
                st.rerun()
            except Exception as exc:
                st.error(f"Could not add dependency: {exc}")

        deps = get_task_dependencies()
        if deps:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "Predecessor": f"#{d['predecessor_task_id']} {d['predecessor_title']}",
                            "Pred Status": d["predecessor_status"],
                            "Successor": f"#{d['successor_task_id']} {d['successor_title']}",
                            "Succ Status": d["successor_status"],
                        }
                        for d in deps
                    ]
                ),
                use_container_width=True,
                hide_index=True,
            )

    with tab_detail:
        st.subheader("Task Details & Event History")
        all_tasks_list = get_tasks()
        if all_tasks_list:
            d_map = {f"#{t['id']} — {t['title']}": t["id"] for t in all_tasks_list}
            sel_detail = st.selectbox("Inspect Task", list(d_map.keys()), key="detail_task_select")
            tid = d_map[sel_detail]
            detail = get_task(tid)
            if detail:
                st.write(f"**Description:** {detail['description'] or 'None'}")
                st.write(
                    f"**Owner:** {detail.get('assignee_name') or 'Unassigned'} | "
                    f"**Department:** {detail['department_name']} | "
                    f"**Status:** `{detail['status']}` | **Progress:** `{detail['progress']}%`"
                )
                if detail.get("latest_risk"):
                    lr = detail["latest_risk"]
                    st.info(
                        f"**Latest Risk ({lr['model_or_rule_version']}):** {lr['risk_level']} "
                        f"(Score {lr['risk_score']}) — {'; '.join(lr['reasons'])}"
                    )
                evs = get_task_events(task_id=tid, limit=25)
                if evs:
                    st.dataframe(
                        pd.DataFrame(
                            [
                                {
                                    "Time (UTC)": e["created_at"],
                                    "Type": e["event_type"],
                                    "Actor": e.get("actor_name") or "System/Agent",
                                    "Description": e["event_description"],
                                }
                                for e in evs
                            ]
                        ),
                        use_container_width=True,
                        hide_index=True,
                    )


# ==============================================================================
# SCREEN 3: EMPLOYEE DAILY UPDATE
# ==============================================================================
elif screen == "3. Employee Daily Update":
    st.title("Employee Daily Progress Update")
    st.caption(
        "Updates submitted here are preserved verbatim with source attribution (`employee_reported`) "
        "and refresh deterministic task status and risk assessments."
    )

    all_emps = get_employees(active_only=True)
    all_tasks = get_tasks()

    emp_map = {f"{e['name']} ({e['department_name']})": e for e in all_emps}
    default_emp_idx = 0
    for idx, e in enumerate(all_emps):
        if e["id"] == active_user["id"]:
            default_emp_idx = idx
            break

    task_map = {f"#{t['id']} {t['title']} [{t['status']} · {t['progress']}%]": t for t in all_tasks}

    with st.form("employee_daily_update_form"):
        c1, c2 = st.columns(2)
        sel_emp_lbl = c1.selectbox("Employee", list(emp_map.keys()), index=default_emp_idx)
        sel_task_lbl = c2.selectbox("Task", list(task_map.keys()))

        chosen_task = task_map[sel_task_lbl]
        c3, c4 = st.columns(2)
        status_opts = ["in_progress", "blocked", "pending", "completed"]
        cur_idx = status_opts.index(chosen_task["status"]) if chosen_task["status"] in status_opts else 0
        upd_status = c3.selectbox("Current Status", status_opts, index=cur_idx)
        upd_progress = c4.number_input(
            "Progress Percentage (0-100)",
            min_value=0,
            max_value=100,
            value=int(chosen_task["progress"]),
            step=5,
        )

        work_done = st.text_area(
            "Work Completed Today *",
            placeholder="Describe concrete milestones completed today...",
        )
        blocker = st.text_input(
            "Blockers or Dependencies (leave blank if none)",
            placeholder="e.g., Waiting on brand compliance approval from Marketing manager",
        )
        c5, c6 = st.columns(2)
        exp_date = c5.date_input("Expected Completion Date", value=(utc_now() + timedelta(days=1)).date())
        exp_time = c6.time_input("Expected Completion Time", value=datetime.strptime("17:00", "%H:%M").time())
        notes = st.text_area("Additional Notes", placeholder="Optional context for your manager...")

        submit_upd = st.form_submit_button("Submit Daily Update", type="primary")

    if submit_upd:
        try:
            chosen_emp = emp_map[sel_emp_lbl]
            exp_iso = f"{exp_date.isoformat()}T{exp_time.strftime('%H:%M:%S')}"
            saved = submit_progress_update(
                ProgressUpdateCreate(
                    task_id=chosen_task["id"],
                    employee_id=chosen_emp["id"],
                    status=upd_status,  # type: ignore[arg-type]
                    progress=int(upd_progress),
                    work_completed=work_done,
                    blocker=blocker,
                    expected_completion=exp_iso,
                    notes=notes,
                )
            )
            # Refresh deterministic risk immediately and detect bottlenecks if blocked
            refreshed_task = get_task(chosen_task["id"])
            if refreshed_task:
                refreshed_task["latest_blocker"] = blocker
                deps = get_task_dependencies(task_id=chosen_task["id"])
                assessment = calculate_risk_score(refreshed_task, dependencies=deps)
                save_risk_assessment(assessment)
            if blocker.strip() or upd_status == "blocked":
                detect_bottlenecks(create_recommendations=True)
            st.success(
                f"Progress update #{saved['id']} recorded for Task #{chosen_task['id']} "
                f"('{chosen_task['title']}'). Dashboard and risk scoring refreshed."
            )
        except Exception as exc:
            st.error(f"Validation or database error: {exc}")

    st.divider()
    st.subheader("Recent Employee-Reported Updates")
    recent_upds = get_recent_updates(limit=15)
    if recent_upds:
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Submitted (UTC)": u["submitted_at"],
                        "Employee": u["employee_name"],
                        "Task": f"#{u['task_id']} {u['task_title']}",
                        "Status": u["status"],
                        "Progress %": u["progress"],
                        "Work Completed": u["work_completed"],
                        "Blocker": u["blocker"] or "None",
                        "Expected Completion": u["expected_completion"],
                    }
                    for u in recent_upds
                ]
            ),
            use_container_width=True,
            hide_index=True,
        )
    else:
        st.info("No progress updates submitted yet.")


# ==============================================================================
# SCREEN 4: AI OPERATIONS CENTER
# ==============================================================================
elif screen == "4. AI Operations Center":
    st.title("AI Operations Center (Master Operations Agent)")
    st.caption(
        f"Mode: **{llm_client.mode_label()}**. All task counts, deadlines, and risk results are retrieved "
        "from SQLite and deterministic subagents—never fabricated."
    )

    quick_prompts = [
        "What tasks are overdue?",
        "Which department has the most pending work?",
        "Summarize today's operational status.",
        "Which tasks are blocked?",
        "What needs my attention today?",
        "Prepare reminders for tasks due tomorrow.",
        "Create a project plan for a Q2 customer onboarding rollout",
    ]
    st.markdown("**Quick Prompts:**")
    qp_cols = st.columns(4)
    clicked_prompt = None
    for idx, qp in enumerate(quick_prompts):
        if qp_cols[idx % 4].button(qp, key=f"qp_{idx}", use_container_width=True):
            clicked_prompt = qp

    if "chat_history" not in st.session_state:
        st.session_state["chat_history"] = [
            {
                "role": "assistant",
                "content": (
                    "Hello! I am the **VEGA Master Operations Agent**. Ask me about overdue tasks, "
                    "department backlogs, blockers, follow-up reminders, daily summaries, or ask me to plan a new project."
                ),
                "meta": None,
            }
        ]

    user_prompt = st.chat_input("Ask VEGA Operations Manager...")
    active_prompt = clicked_prompt or user_prompt

    if active_prompt:
        st.session_state["chat_history"].append({"role": "user", "content": active_prompt, "meta": None})
        with st.spinner("Master Agent coordinating specialized subagents..."):
            response = handle_manager_request(
                message=active_prompt,
                actor_id=active_user["id"],
                role=active_user["role"],
            )
        st.session_state["chat_history"].append(
            {"role": "assistant", "content": response["answer"], "meta": response}
        )

    for msg in st.session_state["chat_history"]:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])
            meta = msg.get("meta")
            if meta:
                agents_str = ", ".join(meta.get("agents_invoked") or []) or "None"
                sources_str = " | ".join(meta.get("source_attribution") or [])
                st.caption(f"Subagents Invoked: `{agents_str}` · Sources: {sources_str}")
                if meta.get("requires_approval"):
                    st.warning("This workflow staged recommendation(s) requiring manager approval in **6. Notifications & Approvals**.")
                with st.expander("Structured Subagent Contract Outputs (JSON)", expanded=False):
                    st.json(meta.get("subagent_results", []))


# ==============================================================================
# SCREEN 5: RISK & BOTTLENECK ANALYSIS
# ==============================================================================
elif screen == "5. Risk & Bottleneck Analysis":
    st.title("Deadline Risk & Bottleneck Analysis")
    st.markdown(
        f'<span class="vega-badge badge-rule">Scoring Engine: {RULE_VERSION}</span>'
        '<span class="vega-badge badge-demo">Not ML Probability — Deterministic Rules</span>',
        unsafe_allow_html=True,
    )

    b_col1, b_col2 = st.columns([1, 3])
    if b_col1.button("Run Risk & Bottleneck Scan", type="primary", use_container_width=True):
        run_deadline_risk_agent(persist=True)
        run_bottleneck_detection_agent(create_recommendations=True)
        st.success("Completed rule-v1 risk scoring and bottleneck scan.")

    assessments = evaluate_all_tasks_risk(persist=False)
    bottleneck_data = detect_bottlenecks(create_recommendations=False)
    deps = get_task_dependencies()

    # Map downstream dependent tasks for each task
    downstream_map: dict[int, list[str]] = {}
    for d in deps:
        downstream_map.setdefault(d["predecessor_task_id"], []).append(
            f"#{d['successor_task_id']} {d['successor_title']} ({d['successor_status']})"
        )

    st.subheader("Rule-Based Risk Assessments")
    risk_counts = pd.Series([a["risk_level"] for a in assessments]).value_counts().reindex(
        ["Critical", "High", "Medium", "Low"], fill_value=0
    )
    rc_cols = st.columns(4)
    rc_cols[0].metric("Critical", int(risk_counts["Critical"]))
    rc_cols[1].metric("High", int(risk_counts["High"]))
    rc_cols[2].metric("Medium", int(risk_counts["Medium"]))
    rc_cols[3].metric("Low", int(risk_counts["Low"]))

    risk_rows = []
    for a in assessments:
        tid = a["task_id"]
        risk_rows.append(
            {
                "Task": f"#{tid} {a['task_title']}",
                "Department": a["department_name"],
                "Owner": a["assignee_name"],
                "Risk Level": a["risk_level"],
                "Status": a["status"],
                "Progress": f"{a['progress']}% (Exp {a['expected_progress']}%)",
                "Due Date": a["due_date"],
                "Blocker": a.get("latest_blocker") or "None",
                "Downstream Dependent Tasks": ", ".join(downstream_map.get(tid, [])) or "None",
                "Rule-v1 Reasons": " | ".join(a["reasons"]),
            }
        )
    st.dataframe(pd.DataFrame(risk_rows), use_container_width=True, hide_index=True)

    st.divider()
    st.subheader("Detected Operational Bottlenecks (Observed vs. Possible)")
    findings = bottleneck_data["findings"]
    if findings:
        bn_df = pd.DataFrame(
            [
                {
                    "Classification": f["classification"],
                    "Type": f["type"],
                    "Department": f["department"],
                    "Task / Area": f["task_title"],
                    "Affected Task": f.get("affected_task_title") or "—",
                    "Observed Fact": f["observed_fact"],
                    "Recommended Action": f["recommended_action"],
                    "Approval Req.": "Yes" if f["requires_approval"] else "No",
                }
                for f in findings
            ]
        )
        st.dataframe(bn_df, use_container_width=True, hide_index=True)
    else:
        st.success("No bottlenecks detected in current operational records.")


# ==============================================================================
# SCREEN 6: NOTIFICATIONS & APPROVALS
# ==============================================================================
elif screen == "6. Notifications & Approvals":
    st.title("Notifications, Manager Approvals & Audit Trail")

    n_col1, n_col2 = st.columns([1, 3])
    if n_col1.button("Generate Due/Overdue Reminders", type="primary", use_container_width=True):
        f_res = run_followup_notification_agent()
        st.success(f_res.summary)

    tab_appr, tab_notif, tab_audit = st.tabs(
        ["Pending Manager Approvals", "In-App Notification Center", "Audit & Decision Log"]
    )

    with tab_appr:
        st.subheader("Proposed Actions Requiring Human Approval")
        pending_recs = get_recommendations(status="pending_approval")
        if not pending_recs:
            st.success("No pending approvals right now.")
        else:
            can_approve = active_user["role"] in ("manager", "admin")
            if not can_approve:
                st.warning(
                    f"Active user '{active_user['name']}' is an employee. "
                    "Switch to a Manager or Admin in the sidebar to approve/reject actions."
                )
            for rec in pending_recs:
                with st.container(border=True):
                    st.markdown(
                        f"**Recommendation #{rec['id']}** · Action: `{rec['action_type']}` · "
                        f"Task: `{rec.get('task_title') or 'General'}` ({rec.get('department_name') or 'All'})"
                    )
                    st.write(f"**Proposed Action:** {rec['recommendation']}")
                    st.caption(f"Evidence / Reason: {rec['reason']} · Created: {rec['created_at']}")

                    c_com, c_app, c_rej = st.columns([3, 1, 1])
                    comments = c_com.text_input(
                        "Decision Comment",
                        key=f"comment_{rec['id']}",
                        placeholder="Optional approval note...",
                    )
                    if c_app.button("Approve", key=f"app_{rec['id']}", disabled=not can_approve, type="primary", use_container_width=True):
                        try:
                            res = process_approval(
                                rec["id"],
                                ApprovalRequest(approver_id=active_user["id"], decision="approved", comments=comments),
                            )
                            st.success(f"Approved! {res['execution_note']}")
                            st.rerun()
                        except Exception as exc:
                            st.error(f"Approval failed: {exc}")
                    if c_rej.button("Reject", key=f"rej_{rec['id']}", disabled=not can_approve, use_container_width=True):
                        try:
                            process_approval(
                                rec["id"],
                                ApprovalRequest(approver_id=active_user["id"], decision="rejected", comments=comments),
                            )
                            st.info(f"Recommendation #{rec['id']} rejected.")
                            st.rerun()
                        except Exception as exc:
                            st.error(f"Rejection failed: {exc}")

        st.subheader("Past Approval Decisions")
        past_apprs = get_approvals(limit=25)
        if past_apprs:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "Decided (UTC)": a["decided_at"],
                            "Rec #": a["recommendation_id"],
                            "Action": a["action_type"],
                            "Approver": a["approver_name"],
                            "Decision": a["decision"],
                            "Comments": a["comments"] or "—",
                        }
                        for a in past_apprs
                    ]
                ),
                use_container_width=True,
                hide_index=True,
            )

    with tab_notif:
        st.subheader("In-App Notification History")
        notifs = get_notification_history(limit=50)
        if notifs:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "Time (UTC)": n["created_at"],
                            "Recipient": n["recipient_name"],
                            "Task": n.get("task_title") or "General",
                            "Channel": n["channel"],
                            "Delivery": n["delivery_status"],
                            "Message": n["message"],
                        }
                        for n in notifs
                    ]
                ),
                use_container_width=True,
                hide_index=True,
            )
        else:
            st.info("No notifications recorded yet.")

    with tab_audit:
        st.subheader("System & Agent Audit Trail")
        audits = get_audit_logs(limit=60)
        if audits:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "Time (UTC)": a["created_at"],
                            "Actor Type": a["actor_type"],
                            "Actor ID": a["actor_id"],
                            "Action": a["action"],
                            "Entity": f"{a['entity_type']}:{a['entity_id']}",
                            "Details": a["details"],
                        }
                        for a in audits
                    ]
                ),
                use_container_width=True,
                hide_index=True,
            )


# ==============================================================================
# SCREEN 7: DAILY REPORTS
# ==============================================================================
elif screen == "7. Daily Reports":
    st.title("Operational Daily Report")
    report = generate_daily_report()
    md_text = format_report_markdown(report)
    csv_text = format_report_csv(report)

    st.caption(
        f"Report Date: `{report['report_date']}` · As Of (UTC): `{report['as_of']}` · "
        f"Sources: {', '.join(report['data_sources'])}"
    )

    d1, d2, _ = st.columns([1, 1, 2])
    d1.download_button(
        label="Download Markdown (.md)",
        data=md_text,
        file_name=f"vega_daily_report_{report['report_date']}.md",
        mime="text/markdown",
        use_container_width=True,
    )
    d2.download_button(
        label="Download Department CSV (.csv)",
        data=csv_text,
        file_name=f"vega_daily_summary_{report['report_date']}.csv",
        mime="text/csv",
        use_container_width=True,
    )

    st.divider()
    st.markdown(md_text)


# ==============================================================================
# SCREEN 8: WORKFLOW STUDIO (n8n-STYLE LIVE ORCHESTRATION)
# ==============================================================================
elif screen == "8. Workflow Studio (n8n Live)":
    st.title("Workflow Studio & Live Agent Orchestration")
    st.caption(
        "n8n-style visual DAG orchestration. Trigger live workflows to watch each node execute in real time, "
        "inspect node JSON payloads, toggle optional nodes, or replay historical runs."
    )

    workflows = list_workflows()
    wf_by_name = {w["name"]: w for w in workflows}
    sel_wf_name = st.selectbox("Select Workflow Blueprint", list(wf_by_name.keys()))
    wf_def = get_workflow(wf_by_name[sel_wf_name]["id"])
    st.info(wf_def.description)

    # Configuration & Optional Node Toggles
    with st.expander("Workflow Parameters & Node Controls", expanded=True):
        p_col1, p_col2, p_col3 = st.columns(3)
        params: dict[str, object] = dict(wf_def.default_params)
        if "stale_hours" in wf_def.default_params:
            params["stale_hours"] = p_col1.number_input(
                "Stale Update Threshold (hours)", min_value=1, max_value=168, value=int(wf_def.default_params["stale_hours"])
            )
        if "due_within_hours" in wf_def.default_params:
            params["due_within_hours"] = p_col2.number_input(
                "Reminder Window (hours)", min_value=1, max_value=168, value=int(wf_def.default_params["due_within_hours"])
            )
        if "objective" in wf_def.default_params:
            params["objective"] = p_col1.text_input(
                "Project Objective", value=str(wf_def.default_params["objective"])
            )
            params["auto_assign"] = p_col2.checkbox(
                "Authorize Auto-Assignment", value=bool(wf_def.default_params.get("auto_assign", False))
            )

        step_delay = p_col3.slider(
            "Live Animation Pace (sec/node)",
            min_value=0.0,
            max_value=0.8,
            value=0.25,
            step=0.05,
            help="Set > 0 to watch each node illuminate step-by-step during live execution.",
        )

        optional_nodes = [n for n in wf_def.nodes if n.optional]
        disabled_nodes: list[str] = []
        if optional_nodes:
            st.markdown("**Optional Nodes (uncheck to skip during run):**")
            opt_cols = st.columns(len(optional_nodes))
            for idx, onode in enumerate(optional_nodes):
                enabled = opt_cols[idx].checkbox(f"Enable '{onode.name}'", value=True, key=f"opt_{wf_def.id}_{onode.id}")
                if not enabled:
                    disabled_nodes.append(onode.id)

    btn_c1, btn_c2, btn_c3 = st.columns([1.4, 1.2, 2.4])
    run_live_clicked = btn_c1.button("▶ Execute Live Workflow", type="primary", use_container_width=True)
    reset_blueprint_clicked = btn_c2.button("Reset Canvas View", use_container_width=True)

    runs_history = get_workflow_runs(limit=20)
    run_options = {"Current / Live Canvas": None}
    for r in runs_history:
        if r["workflow_id"] == wf_def.id:
            run_options[f"Run #{r['id']} · {r['status']} · {r['started_at']}"] = r["id"]
    selected_hist_label = btn_c3.selectbox("Load Historical Run", list(run_options.keys()), label_visibility="collapsed")
    selected_hist_id = run_options[selected_hist_label]

    if reset_blueprint_clicked:
        st.session_state.pop(f"wf_snapshot_{wf_def.id}", None)

    status_banner = st.empty()
    canvas_slot = st.empty()

    active_snapshot: dict | None = None
    if run_live_clicked:
        for snap in iter_execute_workflow(
            workflow_id=wf_def.id,
            actor_id=active_user["id"],
            params=params,
            disabled_nodes=disabled_nodes,
            step_delay_sec=float(step_delay),
        ):
            active_snapshot = snap
            cur_id = snap.get("current_node_id")
            if snap["run_status"] == "running" and cur_id:
                cur_state = snap["node_states"].get(cur_id, {})
                status_banner.info(f"Executing Node: **{cur_state.get('node_name', cur_id)}** (`{cur_state.get('status')}`)")
            with canvas_slot.container():
                components.html(
                    render_n8n_canvas_html(snap, disabled_nodes=disabled_nodes),
                    height=510,
                    scrolling=False,
                )
        if active_snapshot:
            st.session_state[f"wf_snapshot_{wf_def.id}"] = active_snapshot
            if active_snapshot["run_status"] == "waiting_approval":
                status_banner.warning(active_snapshot.get("summary", "Workflow paused at Manager Approval Gate."))
            elif active_snapshot["run_status"] == "failed":
                status_banner.error(active_snapshot.get("summary", "Workflow completed with errors."))
            else:
                status_banner.success(active_snapshot.get("summary", "Workflow completed."))
    else:
        if selected_hist_id is not None:
            active_snapshot = get_workflow_run_snapshot(selected_hist_id)
        if active_snapshot is None:
            active_snapshot = st.session_state.get(f"wf_snapshot_{wf_def.id}")
        if active_snapshot is None:
            active_snapshot = build_idle_snapshot(wf_def.model_dump())

        with canvas_slot.container():
            components.html(
                render_n8n_canvas_html(active_snapshot, disabled_nodes=disabled_nodes),
                height=510,
                scrolling=False,
            )

    st.divider()
    insp_col, hist_col = st.columns([1.2, 1])

    with insp_col:
        st.subheader("Node Execution Inspector")
        node_states = active_snapshot.get("node_states", {})
        node_labels = {
            f"{n.name} [{node_states.get(n.id, {}).get('status', 'idle')}]": n.id
            for n in wf_def.nodes
        }
        sel_node_lbl = st.selectbox("Inspect Node Payload", list(node_labels.keys()))
        sel_nid = node_labels[sel_node_lbl]
        nst = node_states.get(sel_nid, {})
        m1, m2, m3 = st.columns(3)
        m1.metric("Status", str(nst.get("status", "idle")).upper())
        m2.metric("Duration", f"{nst.get('duration_ms', 0)} ms")
        m3.metric("Items", int(nst.get("items_count", 0)))
        st.caption(f"Input Summary: {nst.get('input_summary') or '—'}")
        st.json(nst.get("output") or {})

    with hist_col:
        st.subheader("Recent Workflow Executions")
        latest_runs = get_workflow_runs(limit=15)
        if latest_runs:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "Run #": r["id"],
                            "Workflow": r["workflow_name"],
                            "Status": r["status"],
                            "Started (UTC)": r["started_at"],
                            "Actor": r.get("triggered_by_name") or str(r.get("triggered_by") or "System"),
                        }
                        for r in latest_runs
                    ]
                ),
                use_container_width=True,
                hide_index=True,
            )
        else:
            st.info("No workflow runs recorded yet. Click 'Execute Live Workflow' above.")
