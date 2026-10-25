"""The overlay must not let a restored panel pass for a live one.

Reads are paint-free by design: only the drive loop paints. Every later read
re-installs the panel from sessionStorage, so the panel is a snapshot of the last
drive and never updates again. That is correct, but it used to look current forever.
The panel now carries the paint time and says when it came back from storage.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path

from jev_driver.browser import Browser
from jev_driver.drive_agent import DriveAgent

STATE = {
    "goal": "Open the widget panel",
    "status": "done",
    "page": {"url": "https://example.test/widget", "fingerprint": "same", "actions": []},
    "decision": {"operation": "DONE", "confidence": 0.9, "operation_probabilities": {"DONE": 0.9}},
    "decisions": [],
    "history": [],
}


def test_the_payload_stamps_when_it_was_painted():
    """A payload without a paint time cannot be aged, so the panel cannot show it."""
    agent = DriveAgent.__new__(DriveAgent)
    agent.state = STATE

    stamp = agent._hud_payload()["painted_at"]
    painted = datetime.fromisoformat(stamp.replace("Z", "+00:00"))

    assert painted.tzinfo is not None
    assert timedelta(0) <= datetime.now(timezone.utc) - painted < timedelta(minutes=1)


def test_restoring_the_panel_asks_the_page_to_mark_it_restored():
    """Restore is the tell: without the flag the page cannot label a stale panel."""
    browser = Browser.__new__(Browser)
    browser.debug = True
    browser.session = "session"
    evaluated = []
    browser._install_hud = lambda: None
    browser._hud_eval = lambda expression: evaluated.append(expression)

    browser.restore_hud()

    assert evaluated == ["window.__jevHudRestore(true);"]


def test_the_page_script_ages_the_paint_and_flags_a_restore():
    """The payload fields only reach the panel if hud.js reads them."""
    src = Path("jev_driver/hud.js").read_text()

    assert "painted_at" in src
    assert "data-jev-hud-age" in src
    assert "restored" in src
    assert "setInterval" in src
