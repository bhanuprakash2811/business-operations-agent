# VEGA AI Operations Manager

> A deterministic-first operations management prototype that helps teams turn project and task activity into clear, explainable next steps.

VEGA brings project tasks, employee progress updates, deadlines, dependencies, operational risks, notifications, and management approvals into one workspace. It is designed to help a manager answer practical questions such as **“What needs attention today?”**, **“Why is this project blocked?”**, and **“Who should follow up?”** using current operational records rather than invented status information.

VEGA combines a Streamlit dashboard, a FastAPI service, a SQLite operational database, and a Master Operations Agent that coordinates six specialized agents. Optional language-model integration can make verified summaries easier to read; it is not required for monitoring, scoring, or core application behavior.

> **Project status:** Demonstration/prototype. The included organization, people, projects, and task records are synthetic demo data. This is not a production workforce-management or identity system.

---

## Table of Contents

- [Why VEGA](#why-vega)
- [What VEGA Does](#what-vega-does)
- [How the Workflow Works](#how-the-workflow-works)
- [Architecture](#architecture)
- [Dashboard Tour](#dashboard-tour)
- [Agents and Responsibilities](#agents-and-responsibilities)
- [Example: Follow a Project Blocker](#example-follow-a-project-blocker)
- [Data and Decision Principles](#data-and-decision-principles)
- [Technology](#technology)
- [Quick Start](#quick-start)
- [Configuration](#configuration)
- [REST API](#rest-api)
- [Project Structure](#project-structure)
- [Tests](#tests)
- [Current Scope and Limitations](#current-scope-and-limitations)
- [Possible Next Steps](#possible-next-steps)

---

## Why VEGA

When project information is spread across task lists and status updates, managers can miss the relationships that explain a delay: an overdue approval may block a design task, which in turn blocks a launch. A raw task list also does not tell a manager whether a reminder was already sent or whether a suggested intervention needs approval.

VEGA demonstrates an operations loop that connects those pieces:

1. **Capture work** as projects, tasks, dependencies, and employee-reported updates.
2. **Evaluate the current state** using explicit deadline, progress, blocker, and dependency rules.
3. **Surface causes and options** such as bottlenecks, stale updates, or follow-up recommendations.
4. **Keep people in control** of consequential actions by staging manager approvals.
5. **Report what happened** with traceable summaries, audit records, and workflow run details.

The goal is not to replace operational judgment. It is to make the current state more visible and the next step easier to decide.

## What VEGA Does

- Organizes projects, departments, employees, tasks, and task dependencies.
- Records employee progress updates, including reported blockers and expected completion.
- Monitors stale or missing updates on incomplete tasks.
- Calculates explainable deadline risk using deterministic `rule-v1` rules (not a machine-learning probability).
- Detects dependency and operational bottlenecks.
- Prepares skill- and capacity-aware task-owner recommendations.
- Records cooldown-protected in-app reminders and optionally sends email when SMTP is configured.
- Stages selected actions for manager review, then records decisions and audit events.
- Produces a grounded daily report with department summaries, risks, bottlenecks, follow-ups, and pending approvals.
- Exposes operational functions through both a Streamlit UI and a REST API.
- Provides a visual workflow studio to execute, inspect, and replay workflow runs.

## How the Workflow Works

The typical monitoring cycle starts with operational records already in VEGA. A user can run the monitor from the dashboard, execute a workflow in Workflow Studio, or call the relevant API endpoint. The integrated diagram in [Architecture](#architecture) shows this operational sequence alongside the application layers and data flow.

### Workflow stages

1. **Capture:** Users manage tasks and dependencies or submit daily progress updates. Updates are stored as employee-reported records.
2. **Monitor:** Progress monitoring identifies incomplete tasks without a recent update and summarizes recent employee reports.
3. **Assess:** The risk engine compares task progress and due dates and applies blocker escalation. It stores a score, level, rule version, and human-readable reasons.
4. **Trace:** Bottleneck analysis checks blocked work, dependency chains, overdue approvals, and queues.
5. **Recommend:** Follow-up logic creates reminders with a cooldown guardrail and stages consequential recommendations for approval.
6. **Approve:** A manager or admin can approve or reject recommendations. Approval decisions and resulting actions are recorded.
7. **Report:** VEGA compiles current database metrics and findings into a daily report, with Markdown and CSV export in the dashboard.

The visual workflow studio includes three workflow blueprints:

| Workflow | Purpose |
| --- | --- |
| **Daily Operations Monitor (Full Pipeline)** | Runs progress, risk, and bottleneck checks; branches to follow-ups and approvals when attention is needed; builds a daily report. |
| **Blocker & Dependency Escalation Flow** | Checks updates and risk, branches on blocked or overdue work, traces dependency impact, and can stage an escalation. |
| **Project Objective Auto-Planner** | Generates a proposed task plan, suggests owners based on skills and capacity, routes assignment through an authorization/approval gate, and can establish a risk baseline. |

These are executable, inspectable workflows in the application; the trigger labels describe workflow intent. The project does not include a separately deployed background scheduler.

## Architecture

The diagram combines the project's architecture and its end-to-end daily monitoring workflow. The upper portion shows how requests enter and are routed; the lower portion follows the monitoring, decision, approval, and reporting path.

```mermaid
flowchart TD
    U["Manager or employee"] --> UI["Streamlit dashboard<br/>8 sections"]
    U --> API["FastAPI REST API"]

    subgraph Entry["Application entry points"]
        UI
        API
    end

    UI --> ROUTER["Request routing"]
    API --> ROUTER

    subgraph Coordination["Orchestration layer"]
        ROUTER --> MASTER["Master Operations Agent<br/>intent routing and response"]
        ROUTER --> DAG["Workflow Studio / DAG Orchestrator<br/>conditional branches and run history"]
    end

    subgraph Workflows["Specialized agents and daily monitoring workflow"]
        PLAN["Task Planning Agent<br/>objective → tasks and owner suggestions"]
        PROGRESS["Progress Monitoring Agent<br/>updates and stale work"]
        RISK["Deadline & Risk Agent<br/>deterministic rule-v1"]
        BOTTLENECK["Bottleneck Detection Agent<br/>blockers and dependencies"]
        ATTENTION{"Attention required?"}
        FOLLOWUP["Follow-up & Notification Agent<br/>cooldown-checked reminders"]
        APPROVAL["Human approval gate"]
        EXECUTE["Execute approved action"]
        QUEUED["Keep recommendation pending<br/>or record rejection"]
        REPORT["Reporting & Analytics Agent<br/>daily report"]

        DAG --> PROGRESS
        PROGRESS --> RISK
        RISK --> BOTTLENECK
        BOTTLENECK --> ATTENTION
        ATTENTION -->|Yes| FOLLOWUP
        FOLLOWUP --> APPROVAL
        APPROVAL -->|Approved| EXECUTE
        APPROVAL -->|Pending or rejected| QUEUED
        ATTENTION -->|No| REPORT
        EXECUTE --> REPORT
        QUEUED --> REPORT
    end

    MASTER --> SPECIALIST_ROUTER["Intent-based specialist selection"]
    SPECIALIST_ROUTER --> PLAN
    SPECIALIST_ROUTER --> PROGRESS
    SPECIALIST_ROUTER --> RISK
    SPECIALIST_ROUTER --> BOTTLENECK
    SPECIALIST_ROUTER --> FOLLOWUP
    SPECIALIST_ROUTER --> REPORT
    PLAN -. "sourced result" .-> MASTER
    PROGRESS -. "sourced result" .-> MASTER
    RISK -. "sourced result" .-> MASTER
    BOTTLENECK -. "sourced result" .-> MASTER
    FOLLOWUP -. "sourced result" .-> MASTER
    REPORT -. "sourced result" .-> MASTER
    MASTER -->|Grounded results| RESPONSE["Answer with source attribution"]
    REPORT --> RESPONSE
    RESPONSE --> UI
    RESPONSE --> API
    LLM["Optional LLM client<br/>wording synthesis only"]:::optional
    MASTER -. "verified results only" .-> LLM
    LLM -. "polished summary" .-> RESPONSE

    subgraph Data["Deterministic services and persistence"]
        SERVICES["Operations and domain services<br/>validation, permissions, audit"]
        DB[("SQLite database<br/>15 tables")]
        SERVICES <--> DB
    end

    ROUTER -->|Task and progress operations| SERVICES
    PLAN --> SERVICES
    PROGRESS --> SERVICES
    RISK --> SERVICES
    BOTTLENECK --> SERVICES
    FOLLOWUP --> SERVICES
    APPROVAL --> SERVICES
    EXECUTE --> SERVICES
    REPORT --> SERVICES
    SERVICES -->|Current operational records| MASTER

    classDef optional stroke-dasharray: 5 5;
```

### Architectural boundaries

- **Deterministic core:** Task operations, permissions, risk rules, workflow branching, database writes, and approval execution are Python application logic.
- **Agent coordination:** The Master Operations Agent classifies manager requests and invokes relevant specialist agents. Workflow blueprints provide explicit nodes, conditional edges, and persisted run snapshots.
- **Optional language model:** If configured, the model may synthesize verified agent outputs. It is not the source of task facts or risk scores; without it, the deterministic response is used.
- **Persistence:** SQLite stores operational records, employee-reported updates, risk assessments, notifications, recommendations, approvals, audit logs, workflow runs, and workflow node logs.
- **Human oversight:** Approval-gated recommendations are not silently treated as completed actions. Authorized manager decisions are recorded before supported actions are executed.

## Dashboard Tour

The Streamlit app has eight sections:

1. **Executive Overview** — At-a-glance operational and project metrics.
2. **Task Management** — Create and update tasks, inspect task details, and manage dependencies.
3. **Employee Daily Update** — Submit progress, completed work, blockers, and expected completion.
4. **AI Operations Center** — Ask operational questions or request a project plan through the Master Operations Agent.
5. **Risk & Bottleneck Analysis** — Review rule-based risk assessments and dependency/bottleneck findings.
6. **Notifications & Approvals** — Review reminders, approve or reject recommendations, and inspect audit activity.
7. **Daily Reports** — Read operational summaries and export Markdown or CSV.
8. **Workflow Studio** — Execute workflow blueprints, watch node execution, inspect node results, disable optional nodes, and load historical runs.

The sidebar includes a demo active-user selector for exploring employee, manager, and admin experiences. This is a prototype role context, not production authentication.

## Agents and Responsibilities

| Agent | Responsibility |
| --- | --- |
| **Master Operations Agent** | Routes a manager request to one or more specialist agents and consolidates their sourced results. |
| **Task Planning Agent** | Builds a structured plan from supported objective categories and suggests skill/capacity-aware owners. |
| **Progress Monitoring Agent** | Summarizes reported updates and detects incomplete tasks with stale or missing updates. |
| **Deadline & Risk Agent** | Applies deterministic `rule-v1` scoring and records explainable risk assessments. |
| **Bottleneck Detection Agent** | Finds blocked work, dependency impact, approval friction, and department queues. |
| **Follow-up & Notification Agent** | Records cooldown-checked reminders and stages escalation recommendations. |
| **Reporting & Analytics Agent** | Prepares database-grounded operational metrics and daily report data. |

## Example: Follow a Project Blocker

The synthetic **Launch Marketing Campaign** demo project illustrates how VEGA connects an operational issue to downstream work:

1. Market research is complete and content preparation is underway.
2. Campaign approval is overdue.
3. Creative design has a reported blocker waiting on approval.
4. Campaign launch depends on both creative design and approval.
5. Run **Run Monitor** or execute the **Daily Operations Monitor** workflow.
6. The risk agent flags tasks using due dates, progress, and blocker context. The bottleneck agent highlights the dependency chain.
7. The follow-up agent records an in-app reminder subject to the cooldown. Escalations requiring consequential action are staged for manager review.
8. A manager reviews the recommendation in **Notifications & Approvals**. VEGA records the decision and any supported action.
9. The daily report summarizes task counts, risk, bottlenecks, follow-ups, and pending recommendations from the stored records.

The seeded demo dataset contains synthetic Marketing, Engineering, and Finance departments, 10 demo employees, 3 projects, and 18 tasks. The seed operation is idempotent on startup; use **Reset Demo** to restore the initial scenario.

## Data and Decision Principles

### Explainable risk, not ML prediction

Risk is calculated by explicit `rule-v1` rules. Among other signals, the engine considers deadline proximity, expected versus actual progress, reported blockers, and dependency context. Results include a risk level and reasons so users can inspect why a task was flagged. These labels are not calibrated probabilities of delay.

### Employee updates remain attributed

Progress monitoring distinguishes employee-reported updates from task records and retains update history. The application summarizes reports; a reported status should not be mistaken for an independently verified fact.

### Optional AI does not replace operational data

The default mode works without an LLM API key. When an LLM provider is configured, it is used for language synthesis over grounded results rather than to invent or independently determine operational metrics.

### Actions are traceable

The database stores task events, agent audit activity, notifications, recommendations, approvals, and workflow execution records. Notifications have a configurable cooldown to reduce duplicate reminders.

### Prototype permissions are not identity security

The app and API demonstrate role checks and approval behavior. The Streamlit user selector is simulated context, and the project does not include an external identity provider or production-grade authentication.

## Technology

- **Language:** Python
- **Dashboard:** Streamlit
- **REST API:** FastAPI and Uvicorn
- **Validation and data models:** Pydantic
- **Persistence:** SQLite
- **Reporting and charts:** pandas and Plotly
- **Configuration:** environment variables and `python-dotenv`
- **Tests:** pytest

## Quick Start

### Requirements

- Python 3.10 or later
- `pip`

### Install and run the dashboard

From the project directory:

```bash
python -m venv .venv
```

Activate the virtual environment:

```powershell
# Windows PowerShell
.\.venv\Scripts\Activate.ps1
```

```bash
# macOS / Linux
source .venv/bin/activate
```

Install dependencies and launch the app:

```bash
python -m pip install -r requirements.txt
streamlit run app.py
```

Open the local URL printed by Streamlit. On first startup, VEGA creates the SQLite schema and seeds the synthetic demo records.

### Run the REST API (optional)

In another terminal with the environment activated:

```bash
uvicorn api:app --reload --port 8000
```

- API base URL: `http://localhost:8000`
- Interactive OpenAPI docs: `http://localhost:8000/docs`

### Run the tests

```bash
pytest -v
```

## Configuration

The app runs without an `.env` file or external API key. To customize it, copy the example and edit the values:

```bash
cp .env.example .env
```

On Windows PowerShell, use:

```powershell
Copy-Item .env.example .env
```

| Variable | Example/default | Purpose |
| --- | --- | --- |
| `APP_ENV` | `development` | Application environment label. |
| `DATABASE_PATH` | `data/vega_ops.db` in `.env.example` | SQLite database location. |
| `LLM_PROVIDER` | `none` | Optional provider: `none`, `openai`, or `gemini`. |
| `LLM_API_KEY` | *(empty)* | Provider key; leave empty for deterministic mode. |
| `LLM_MODEL` | `gpt-4o-mini` | Model identifier used by the configured provider. |
| `SMTP_HOST` | *(empty)* | SMTP host; leave empty for in-app notifications only. |
| `SMTP_PORT` | `587` | SMTP port. |
| `SMTP_USER` | *(empty)* | Optional SMTP login username. |
| `SMTP_PASSWORD` | *(empty)* | Optional SMTP login password. |
| `SMTP_FROM` | *(empty)* | Sender address; required with the host to enable email. |
| `DEFAULT_EMPLOYEE_CAPACITY` | `5` | Capacity limit used for planning recommendations. |
| `NOTIFICATION_COOLDOWN_HOURS` | `12` | Reminder cooldown for a recipient/task pair. |

Do not commit real API keys, SMTP credentials, or other secrets to source control.

## REST API

The API is documented interactively at `/docs`. Main endpoints include:

| Method | Endpoint | Purpose |
| --- | --- | --- |
| `GET` | `/api/dashboard` | Dashboard metrics. |
| `GET`, `POST` | `/api/tasks` | List tasks or create a task. |
| `GET`, `PATCH` | `/api/tasks/{task_id}` | Retrieve task details or update a task. |
| `POST` | `/api/tasks/{task_id}/updates` | Submit a progress update. |
| `GET` | `/api/risks` | Retrieve latest stored risk assessments. |
| `POST` | `/api/monitor/run` | Run the monitoring pipeline. |
| `POST` | `/api/agent/chat` | Send a manager request to the Master Operations Agent. |
| `GET` | `/api/notifications` | List recorded notifications. |
| `POST` | `/api/approvals/{recommendation_id}` | Approve or reject a recommendation. |
| `GET` | `/api/reports/daily` | Get a grounded daily report. |
| `GET` | `/api/workflows` | List workflow blueprints. |
| `GET` | `/api/workflows/runs` | List recent workflow runs. |
| `GET` | `/api/workflows/runs/{run_id}` | Retrieve a workflow run snapshot. |
| `POST` | `/api/workflows/{workflow_id}/execute` | Execute a workflow blueprint. |

Some endpoints accept an `X-Actor-Id` header to identify the demo actor for role-checked operations. See the endpoint schemas and examples in `/docs`.

## Project Structure

```text
.
├── app.py                       # Streamlit dashboard
├── api.py                       # FastAPI application and REST endpoints
├── requirements.txt             # Python dependencies
├── .env.example                 # Optional configuration template
├── data/
│   └── vega_ops.db              # Local SQLite database (created/used at runtime)
├── tests/                       # API, UI, agent, risk, and workflow tests
└── vega/
    ├── agents/                  # Master and six specialist agents
    ├── services/                # Operations, risk, bottleneck, notification, reporting
    ├── config.py                # Environment configuration and time helpers
    ├── db.py                    # SQLite schema and connection management
    ├── llm.py                   # Optional language-model client
    ├── models.py                # Shared request and result models
    ├── orchestrator.py          # Workflow definitions, execution, and run history
    ├── seed.py                  # Synthetic demo dataset
    └── ui_workflow_canvas.py    # Workflow canvas rendering
```

## Tests

The pytest suite covers API behavior, UI behavior, agent workflows, risk and bottleneck logic, and workflow orchestration. Run all tests from the project root:

```bash
pytest -v
```

## Current Scope and Limitations

- Risk scoring is deterministic and explainable; it is **not** trained ML or a probability forecast.
- SQLite is suitable for local demonstration and single-instance prototyping, not a concurrent multi-tenant production deployment.
- The default notification channel is in-app. Email is optional and requires valid SMTP configuration.
- Streamlit's active-user switch is a demonstration mechanism, not production authentication or SSO.
- The task planner uses rule-based objective categories and templates; it is not a general-purpose project-planning model.
- Workflow execution is initiated through the UI or API. A production scheduler or distributed job queue is not included.
- Slack, Teams, Jira, Calendar, cloud database integrations, and enterprise identity are not implemented.

## Possible Next Steps

Potential future directions—not current features—include:

- Production identity and authorization integration (for example, SSO/OAuth).
- A shared relational database and deployment model for multiple teams.
- Scheduled or event-driven workflow execution with durable job handling.
- External collaboration integrations such as Slack or Microsoft Teams.
- More flexible planning and forecasting, evaluated against historical outcomes.
- Additional operational dashboards and configurable reporting.

---

**VEGA is a prototype for exploring transparent, human-supervised business operations automation.**
