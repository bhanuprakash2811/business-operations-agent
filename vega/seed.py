"""Idempotent synthetic demo dataset seeding for VEGA AI Operations Manager."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from vega.config import utc_now, utc_now_iso
from vega.db import db_session, init_db, resolve_db_path
from vega.services.bottleneck import detect_bottlenecks
from vega.services.notifications import create_notification
from vega.services.operations import log_audit
from vega.services.risk_engine import evaluate_all_tasks_risk


def seed_demo_data(force_reset: bool = False, db_path: str | None = None) -> bool:
    """Seed synthetic demo data if database is empty (or reset when requested). Returns True if seeded."""
    resolved = resolve_db_path(db_path)
    if force_reset and resolved != ":memory:":
        p = Path(resolved)
        if p.exists():
            p.unlink()

    init_db(db_path=db_path)

    with db_session(db_path) as conn:
        existing = conn.execute("SELECT COUNT(*) FROM departments").fetchone()[0]
        if existing > 0 and not force_reset:
            return False

        if force_reset:
            # Clear tables in reverse FK order for :memory: resets
            for tbl in (
                "workflow_node_logs",
                "workflow_runs",
                "audit_logs",
                "approvals",
                "recommendations",
                "notifications",
                "risk_assessments",
                "task_events",
                "progress_updates",
                "task_dependencies",
                "tasks",
                "projects",
                "employee_skills",
                "employees",
                "departments",
            ):
                conn.execute(f"DELETE FROM {tbl}")

        now = utc_now()
        now_iso = now.isoformat()

        def dt_iso(days_offset: float = 0.0, hours_offset: float = 0.0) -> str:
            return (now + timedelta(days=days_offset, hours=hours_offset)).replace(microsecond=0).isoformat()

        # 1. Departments (3)
        departments = [
            ("Marketing", "Campaign strategy, content creation, brand design, and product launches."),
            ("Engineering", "Core platform, APIs, QA automation, and infrastructure reliability."),
            ("Finance", "Budgeting, vendor approvals, financial close, and compliance audits."),
        ]
        dept_ids: dict[str, int] = {}
        for name, desc in departments:
            cur = conn.execute(
                "INSERT INTO departments (name, description) VALUES (?, ?)",
                (name, desc),
            )
            dept_ids[name] = int(cur.lastrowid)

        # 2. Synthetic Employees (10)
        employees = [
            ("Maya Lin [Demo]", "maya.lin.demo@vega-ops.local", dept_ids["Marketing"], "admin"),
            ("Daniel Brooks [Demo]", "daniel.brooks.demo@vega-ops.local", dept_ids["Marketing"], "manager"),
            ("Sophia Patel [Demo]", "sophia.patel.demo@vega-ops.local", dept_ids["Marketing"], "employee"),
            ("Liam Chen [Demo]", "liam.chen.demo@vega-ops.local", dept_ids["Marketing"], "employee"),
            ("Elena Rostova [Demo]", "elena.rostova.demo@vega-ops.local", dept_ids["Engineering"], "manager"),
            ("Marcus Vance [Demo]", "marcus.vance.demo@vega-ops.local", dept_ids["Engineering"], "employee"),
            ("Priya Nair [Demo]", "priya.nair.demo@vega-ops.local", dept_ids["Engineering"], "employee"),
            ("Noah Kim [Demo]", "noah.kim.demo@vega-ops.local", dept_ids["Engineering"], "employee"),
            ("Hannah Abbott [Demo]", "hannah.abbott.demo@vega-ops.local", dept_ids["Finance"], "manager"),
            ("Carlos Rivera [Demo]", "carlos.rivera.demo@vega-ops.local", dept_ids["Finance"], "employee"),
        ]
        emp_ids: dict[str, int] = {}
        for name, email, dept_id, role in employees:
            cur = conn.execute(
                "INSERT INTO employees (name, email, department_id, role, is_active) VALUES (?, ?, ?, ?, 1)",
                (name, email, dept_id, role),
            )
            emp_ids[name] = int(cur.lastrowid)

        # 3. Employee Skills
        skills = [
            ("Maya Lin [Demo]", "Operations Strategy", "expert"),
            ("Maya Lin [Demo]", "Executive Reporting", "expert"),
            ("Daniel Brooks [Demo]", "Campaign Management", "expert"),
            ("Daniel Brooks [Demo]", "Brand Approval", "expert"),
            ("Sophia Patel [Demo]", "Market Research", "expert"),
            ("Sophia Patel [Demo]", "Copywriting", "advanced"),
            ("Liam Chen [Demo]", "Creative Design", "expert"),
            ("Liam Chen [Demo]", "Visual Assets", "advanced"),
            ("Elena Rostova [Demo]", "System Architecture", "expert"),
            ("Elena Rostova [Demo]", "Release Management", "expert"),
            ("Marcus Vance [Demo]", "Backend Python", "expert"),
            ("Marcus Vance [Demo]", "API Development", "advanced"),
            ("Priya Nair [Demo]", "QA Automation", "expert"),
            ("Priya Nair [Demo]", "Security Testing", "advanced"),
            ("Noah Kim [Demo]", "Cloud Infrastructure", "advanced"),
            ("Noah Kim [Demo]", "Monitoring", "expert"),
            ("Hannah Abbott [Demo]", "Financial Close", "expert"),
            ("Hannah Abbott [Demo]", "Compliance Approval", "expert"),
            ("Carlos Rivera [Demo]", "Reconciliation", "expert"),
            ("Carlos Rivera [Demo]", "Vendor Billing", "advanced"),
        ]
        for emp_name, skill, prof in skills:
            conn.execute(
                "INSERT INTO employee_skills (employee_id, skill_name, proficiency) VALUES (?, ?, ?)",
                (emp_ids[emp_name], skill, prof),
            )

        # 4. Projects (3)
        projects = [
            (
                "[DEMO] Launch Marketing Campaign",
                "End-to-end Q1 product marketing campaign launch across research, content, creative, approval, and launch.",
                emp_ids["Daniel Brooks [Demo]"],
                dt_iso(days_offset=-6),
                dt_iso(days_offset=4),
                "active",
            ),
            (
                "[DEMO] Core Platform Reliability Upgrade",
                "Database migration, API rate-limiting, telemetry alerts, and regression QA suite.",
                emp_ids["Elena Rostova [Demo]"],
                dt_iso(days_offset=-5),
                dt_iso(days_offset=7),
                "active",
            ),
            (
                "[DEMO] Q1 Financial Close & Vendor Audit",
                "Monthly ledger reconciliation, contractor invoice verification, and executive budget sign-off.",
                emp_ids["Hannah Abbott [Demo]"],
                dt_iso(days_offset=-4),
                dt_iso(days_offset=5),
                "active",
            ),
        ]
        proj_ids: dict[str, int] = {}
        for name, desc, mgr_id, start_d, due_d, status in projects:
            cur = conn.execute(
                """
                INSERT INTO projects (name, description, manager_id, start_date, due_date, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (name, desc, mgr_id, start_d, due_d, status, now_iso),
            )
            proj_ids[name] = int(cur.lastrowid)

        # 5. Tasks (18 total: 5 in Marketing Campaign scenario + 7 Engineering + 6 Finance)
        # Note: carefully craft timestamps so deterministic rule-v1 produces a realistic spread of Critical/High/Medium/Low!
        mkt_p = proj_ids["[DEMO] Launch Marketing Campaign"]
        eng_p = proj_ids["[DEMO] Core Platform Reliability Upgrade"]
        fin_p = proj_ids["[DEMO] Q1 Financial Close & Vendor Audit"]

        tasks_spec = [
            # --- Marketing Campaign Demo Scenario (Tasks 1-5) ---
            (
                mkt_p,
                "Market research",
                "Analyze target buyer segments, competitor positioning, and campaign messaging benchmarks.",
                dept_ids["Marketing"],
                emp_ids["Sophia Patel [Demo]"],
                "high",
                "completed",
                100,
                dt_iso(days_offset=-6),
                dt_iso(days_offset=-2),
                dt_iso(days_offset=-6),
            ),
            (
                mkt_p,
                "Content preparation",
                "Draft landing page copy, email nurture sequence, and social launch posts.",
                dept_ids["Marketing"],
                emp_ids["Sophia Patel [Demo]"],
                "high",
                "in_progress",
                75,
                dt_iso(days_offset=-3),
                dt_iso(days_offset=1, hours_offset=12),
                dt_iso(days_offset=-3),
            ),
            (
                mkt_p,
                "Creative design",
                "Produce hero banners, paid ad creatives, and launch deck visuals.",
                dept_ids["Marketing"],
                emp_ids["Liam Chen [Demo]"],
                "critical",
                "blocked",
                40,
                dt_iso(days_offset=-3),
                dt_iso(hours_offset=18),
                dt_iso(days_offset=-3),
            ),
            (
                mkt_p,
                "Campaign approval",
                "Brand and compliance sign-off required before creative assets and launch ads go live.",
                dept_ids["Marketing"],
                emp_ids["Daniel Brooks [Demo]"],
                "critical",
                "pending",
                10,
                dt_iso(days_offset=-3),
                dt_iso(hours_offset=-14),  # Overdue!
                dt_iso(days_offset=-3),
            ),
            (
                mkt_p,
                "Campaign launch",
                "Publish landing page, activate ad sets, and send launch announcement email.",
                dept_ids["Marketing"],
                emp_ids["Daniel Brooks [Demo]"],
                "critical",
                "pending",
                0,
                dt_iso(days_offset=-1),
                dt_iso(hours_offset=36),
                dt_iso(days_offset=-3),  # Pending >48h with 0 progress
            ),
            # --- Additional Marketing task ---
            (
                mkt_p,
                "Partner co-marketing outreach",
                "Coordinate launch webinar calendar with 3 strategic partners.",
                dept_ids["Marketing"],
                emp_ids["Sophia Patel [Demo]"],
                "medium",
                "in_progress",
                60,
                dt_iso(days_offset=-2),
                dt_iso(days_offset=4),
                dt_iso(days_offset=-2),
            ),
            # --- Engineering Tasks ---
            (
                eng_p,
                "Database schema migration",
                "Deploy indexed operational schema and verify rollback script.",
                dept_ids["Engineering"],
                emp_ids["Marcus Vance [Demo]"],
                "high",
                "completed",
                100,
                dt_iso(days_offset=-5),
                dt_iso(days_offset=-1),
                dt_iso(days_offset=-5),
            ),
            (
                eng_p,
                "API rate-limiting middleware",
                "Implement token-bucket rate limiter on public webhook endpoints.",
                dept_ids["Engineering"],
                emp_ids["Marcus Vance [Demo]"],
                "high",
                "in_progress",
                65,
                dt_iso(days_offset=-3),
                dt_iso(hours_offset=20),  # Due within 24h -> High
                dt_iso(days_offset=-3),
            ),
            (
                eng_p,
                "Telemetry & latency alerts",
                "Configure p95 latency alerts and dashboard panels in monitoring stack.",
                dept_ids["Engineering"],
                emp_ids["Noah Kim [Demo]"],
                "medium",
                "in_progress",
                25,
                dt_iso(days_offset=-3),
                dt_iso(hours_offset=38),  # Due within 48h & behind schedule -> Medium
                dt_iso(days_offset=-3),
            ),
            (
                eng_p,
                "Automated regression test suite",
                "Run end-to-end API and UI regression suite on staging environment.",
                dept_ids["Engineering"],
                emp_ids["Priya Nair [Demo]"],
                "high",
                "blocked",
                30,
                dt_iso(days_offset=-2),
                dt_iso(days_offset=2),
                dt_iso(days_offset=-2),
            ),
            (
                eng_p,
                "Security header & IAM audit",
                "Validate service-to-service token scopes and TLS enforcement.",
                dept_ids["Engineering"],
                emp_ids["Priya Nair [Demo]"],
                "medium",
                "completed",
                100,
                dt_iso(days_offset=-5),
                dt_iso(days_offset=-2),
                dt_iso(days_offset=-5),
            ),
            (
                eng_p,
                "Staging load test execution",
                "Simulate 5x peak traffic for 30 minutes and verify zero dropped requests.",
                dept_ids["Engineering"],
                emp_ids["Noah Kim [Demo]"],
                "medium",
                "pending",
                0,
                dt_iso(days_offset=0),
                dt_iso(days_offset=5),
                dt_iso(days_offset=-1),
            ),
            (
                eng_p,
                "Production release sign-off",
                "Engineering manager final release checklist and deployment approval.",
                dept_ids["Engineering"],
                emp_ids["Elena Rostova [Demo]"],
                "high",
                "pending",
                0,
                dt_iso(days_offset=1),
                dt_iso(days_offset=6),
                dt_iso(days_offset=-1),
            ),
            # --- Finance Tasks ---
            (
                fin_p,
                "January bank ledger reconciliation",
                "Reconcile operating accounts against ERP journal entries.",
                dept_ids["Finance"],
                emp_ids["Carlos Rivera [Demo]"],
                "high",
                "completed",
                100,
                dt_iso(days_offset=-4),
                dt_iso(days_offset=-1),
                dt_iso(days_offset=-4),
            ),
            (
                fin_p,
                "Contractor invoice verification",
                "Verify Q1 agency and cloud contractor invoices against purchase orders.",
                dept_ids["Finance"],
                emp_ids["Carlos Rivera [Demo]"],
                "high",
                "in_progress",
                45,
                dt_iso(days_offset=-4),
                dt_iso(hours_offset=-8),  # Overdue -> Critical
                dt_iso(days_offset=-4),
            ),
            (
                fin_p,
                "Cloud spend variance review",
                "Investigate 14% compute spend increase over Q1 baseline.",
                dept_ids["Finance"],
                emp_ids["Carlos Rivera [Demo]"],
                "medium",
                "in_progress",
                55,
                dt_iso(days_offset=-2),
                dt_iso(days_offset=3),
                dt_iso(days_offset=-2),
            ),
            (
                fin_p,
                "Marketing budget approval",
                "Approve supplemental paid-media allocation for Q1 campaign launch.",
                dept_ids["Finance"],
                emp_ids["Hannah Abbott [Demo]"],
                "high",
                "pending",
                20,
                dt_iso(days_offset=-2),
                dt_iso(hours_offset=40),  # Behind schedule within 48h -> Medium
                dt_iso(days_offset=-2),
            ),
            (
                fin_p,
                "Executive Q1 financial close packet",
                "Compile final P&L summary and variance notes for leadership.",
                dept_ids["Finance"],
                emp_ids["Hannah Abbott [Demo]"],
                "medium",
                "pending",
                0,
                dt_iso(days_offset=1),
                dt_iso(days_offset=5),
                dt_iso(days_offset=-1),
            ),
        ]

        task_ids: dict[str, int] = {}
        for proj_id, title, desc, dept_id, assignee_id, prio, status, prog, start_d, due_d, created_d in tasks_spec:
            cur = conn.execute(
                """
                INSERT INTO tasks (
                    project_id, title, description, department_id, assigned_to,
                    priority, status, progress, start_date, due_date, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (proj_id, title, desc, dept_id, assignee_id, prio, status, prog, start_d, due_d, created_d, now_iso),
            )
            tid = int(cur.lastrowid)
            task_ids[title] = tid
            conn.execute(
                """
                INSERT INTO task_events (task_id, actor_id, event_type, event_description, created_at)
                VALUES (?, ?, 'task_created', ?, ?)
                """,
                (tid, assignee_id, f"[DEMO] Task '{title}' initialized in {status} state.", created_d),
            )

        # 6. Task Dependencies
        deps = [
            ("Market research", "Content preparation"),
            ("Content preparation", "Creative design"),
            ("Campaign approval", "Creative design"),
            ("Creative design", "Campaign launch"),
            ("Campaign approval", "Campaign launch"),
            ("Database schema migration", "API rate-limiting middleware"),
            ("API rate-limiting middleware", "Automated regression test suite"),
            ("Automated regression test suite", "Production release sign-off"),
            ("January bank ledger reconciliation", "Contractor invoice verification"),
            ("Contractor invoice verification", "Executive Q1 financial close packet"),
        ]
        for pred, succ in deps:
            conn.execute(
                "INSERT INTO task_dependencies (predecessor_task_id, successor_task_id) VALUES (?, ?)",
                (task_ids[pred], task_ids[succ]),
            )

        # 7. Progress Updates (synthetic employee daily updates)
        updates = [
            (
                task_ids["Market research"],
                emp_ids["Sophia Patel [Demo]"],
                "completed",
                100,
                "Finalized ICP interview synthesis and competitor messaging matrix.",
                "",
                dt_iso(days_offset=-2),
                "Shared research deck with Content & Design.",
                dt_iso(days_offset=-2),
            ),
            (
                task_ids["Content preparation"],
                emp_ids["Sophia Patel [Demo]"],
                "in_progress",
                75,
                "Completed landing page hero copy and 3 of 4 launch email drafts.",
                "",
                dt_iso(days_offset=1),
                "Final email draft under peer review.",
                dt_iso(hours_offset=-5),
            ),
            (
                task_ids["Creative design"],
                emp_ids["Liam Chen [Demo]"],
                "blocked",
                40,
                "Designed initial social banner concepts and typography templates.",
                "Waiting on pending Campaign approval and brand compliance sign-off before exporting final assets.",
                dt_iso(days_offset=1),
                "Ready to resume immediately once approval clears.",
                dt_iso(hours_offset=-3),
            ),
            (
                task_ids["API rate-limiting middleware"],
                emp_ids["Marcus Vance [Demo]"],
                "in_progress",
                65,
                "Implemented Redis-backed rate limiter core and unit tests.",
                "",
                dt_iso(hours_offset=18),
                "Integrating middleware into webhook router next.",
                dt_iso(hours_offset=-4),
            ),
            (
                task_ids["Automated regression test suite"],
                emp_ids["Priya Nair [Demo]"],
                "blocked",
                30,
                "Updated 12 regression specs for new schema.",
                "Blocked on incomplete API rate-limiting middleware deployment to staging.",
                dt_iso(days_offset=2),
                "Will run full suite once Marcus deploys rate limiter.",
                dt_iso(hours_offset=-2),
            ),
            (
                task_ids["Contractor invoice verification"],
                emp_ids["Carlos Rivera [Demo]"],
                "in_progress",
                45,
                "Matched 8 of 14 contractor invoices with approved POs.",
                "Missing revised SOW PDF from external creative vendor.",
                dt_iso(days_offset=1),
                "Requested SOW copy from procurement.",
                dt_iso(hours_offset=-6),
            ),
        ]
        for tid, emp_id, status, prog, work, blocker, exp_comp, notes, sub_at in updates:
            conn.execute(
                """
                INSERT INTO progress_updates (
                    task_id, employee_id, status, progress, work_completed,
                    blocker, expected_completion, notes, submitted_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (tid, emp_id, status, prog, work, blocker, exp_comp, notes, sub_at),
            )
            conn.execute(
                """
                INSERT INTO task_events (task_id, actor_id, event_type, event_description, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    tid,
                    emp_id,
                    "blocker_reported" if blocker else "progress_updated",
                    f"[Employee-Reported] Status={status}, Progress={prog}%. {work}"
                    + (f" Blocker: {blocker}" if blocker else ""),
                    sub_at,
                ),
            )

        log_audit(
            conn,
            actor_type="system",
            actor_id="seed_demo_data",
            action="initialize_demo_dataset",
            entity_type="database",
            entity_id="vega_ops",
            details={"departments": 3, "employees": len(employees), "projects": len(projects), "tasks": len(tasks_spec)},
        )

    # Run deterministic risk engine, bottleneck detection (which creates pending approvals!), and initial follow-up notification
    evaluate_all_tasks_risk(persist=True, actor_id="seed_init", db_path=db_path)
    detect_bottlenecks(create_recommendations=True, db_path=db_path)

    # Seed one initial in-app reminder for the demo scenario
    with db_session(db_path) as conn:
        camp_approval = conn.execute(
            "SELECT id, assigned_to FROM tasks WHERE title = 'Campaign approval' LIMIT 1"
        ).fetchone()
    if camp_approval and camp_approval["assigned_to"]:
        create_notification(
            recipient_id=camp_approval["assigned_to"],
            task_id=camp_approval["id"],
            message=(
                "[DEMO Reminder] 'Campaign approval' is overdue and blocking 'Creative design' "
                "and 'Campaign launch'. Please review and approve."
            ),
            channel="in_app",
            actor_id="seed_init",
            db_path=db_path,
        )

    return True
