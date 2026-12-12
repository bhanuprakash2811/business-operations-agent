"""Tests for deterministic rule-v1 risk engine and bottleneck detection."""

from __future__ import annotations

from datetime import timedelta

import pytest

from vega.config import utc_now
from vega.seed import seed_demo_data
from vega.services.bottleneck import detect_bottlenecks
from vega.services.operations import ValidationErrorVEGA, create_dependency, get_tasks
from vega.services.risk_engine import RULE_VERSION, calculate_risk_score


@pytest.fixture()
def demo_db(tmp_path):
    db_file = str(tmp_path / "test_vega.db")
    seed_demo_data(force_reset=True, db_path=db_file)
    return db_file


def test_rule_v1_risk_levels():
    now = utc_now()

    overdue_task = {
        "id": 1,
        "status": "in_progress",
        "progress": 50,
        "start_date": (now - timedelta(days=4)).isoformat(),
        "due_date": (now - timedelta(hours=3)).isoformat(),
        "latest_blocker": "",
    }
    res_overdue = calculate_risk_score(overdue_task, now=now)
    assert res_overdue["risk_level"] == "Critical"
    assert res_overdue["model_or_rule_version"] == RULE_VERSION
    assert any("Overdue" in r for r in res_overdue["reasons"])

    due_24h_task = {
        "id": 2,
        "status": "in_progress",
        "progress": 60,
        "start_date": (now - timedelta(days=2)).isoformat(),
        "due_date": (now + timedelta(hours=12)).isoformat(),
        "latest_blocker": "",
    }
    res_24h = calculate_risk_score(due_24h_task, now=now)
    assert res_24h["risk_level"] == "High"

    # With blocker, High escalates to Critical
    due_24h_blocked = dict(due_24h_task, status="blocked", latest_blocker="Waiting on sign-off")
    res_24h_blocked = calculate_risk_score(due_24h_blocked, now=now)
    assert res_24h_blocked["risk_level"] == "Critical"
    assert any("escalated risk" in r.lower() for r in res_24h_blocked["reasons"])

    # Due within 48h and behind expected progress -> Medium
    due_48h_behind = {
        "id": 3,
        "status": "in_progress",
        "progress": 10,
        "start_date": (now - timedelta(days=4)).isoformat(),
        "due_date": (now + timedelta(hours=36)).isoformat(),
        "latest_blocker": "",
    }
    res_48h = calculate_risk_score(due_48h_behind, now=now)
    assert res_48h["risk_level"] == "Medium"

    # Low task escalated by blocker -> Medium
    low_blocked = {
        "id": 4,
        "status": "blocked",
        "progress": 40,
        "start_date": (now - timedelta(days=1)).isoformat(),
        "due_date": (now + timedelta(days=5)).isoformat(),
        "latest_blocker": "Waiting on external asset",
    }
    res_low_blocked = calculate_risk_score(low_blocked, now=now)
    assert res_low_blocked["risk_level"] == "Medium"

    # Completed task -> Low (0)
    completed = dict(overdue_task, status="completed", progress=100)
    res_comp = calculate_risk_score(completed, now=now)
    assert res_comp["risk_level"] == "Low"
    assert res_comp["risk_score"] == 0


def test_circular_dependency_rejected(demo_db):
    tasks = get_tasks(db_path=demo_db)
    by_title = {t["title"]: t["id"] for t in tasks}
    # Campaign launch already depends on Creative design, which depends on Content preparation
    with pytest.raises(ValidationErrorVEGA, match="circular"):
        create_dependency(
            predecessor_task_id=by_title["Campaign launch"],
            successor_task_id=by_title["Content preparation"],
            actor_id=2,
            db_path=demo_db,
        )


def test_demo_scenario_bottleneck_detection(demo_db):
    report = detect_bottlenecks(create_recommendations=False, db_path=demo_db)
    assert report["blocked_tasks_count"] >= 2
    titles = [f["task_title"] for f in report["findings"]]
    assert "Creative design" in titles
    assert "Campaign approval" in titles
