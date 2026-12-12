"""Smoke test Streamlit app screens using Streamlit AppTest."""

from __future__ import annotations

from streamlit.testing.v1 import AppTest


def test_streamlit_screens_render_without_exceptions(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "ui_test.db"))
    at = AppTest.from_file("app.py", default_timeout=15)
    at.run()
    assert not at.exception

    # Navigate across all 8 screens in the sidebar radio
    radio = at.sidebar.radio[0]
    for screen_name in radio.options:
        radio.set_value(screen_name).run()
        assert not at.exception, f"Exception on screen {screen_name}: {at.exception}"

    # Verify live workflow execution button on Screen 8
    radio.set_value("8. Workflow Studio (n8n Live)").run()
    assert not at.exception
    # Set animation slider to 0.0 for fast test run and click Execute Live Workflow
    at.slider[0].set_value(0.0)
    exec_btn = next(b for b in at.button if "Execute Live Workflow" in b.label)
    exec_btn.click().run()
    assert not at.exception
