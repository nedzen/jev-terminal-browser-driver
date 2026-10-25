"""The overlay must not lie about what it is showing, and must move when work happens.

Two rules, both learned from a session where the panel sat frozen on an old drive
while a hundred reads ran behind it:

  - a paint carries its own time, so a panel restored from storage can say how old
    it is instead of passing for the current page;
  - a read paints too. It makes no decision, so it reports the page it touched and
    says so, rather than freezing on the last drive.
"""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from jev_driver import read_cli
from jev_driver.browser import Browser

PAINT_PREFIX = "window.__jevHudPaint("


def _browser_with_recorder():
    browser = Browser.__new__(Browser)
    browser.debug = True
    browser.session = "session"
    evaluated = []
    browser._install_hud = lambda: None
    browser._hud_eval = lambda expression: evaluated.append(expression)
    return browser, evaluated


def _stamped(expression):
    """The payload JSON inside a paint expression."""
    assert expression.startswith(PAINT_PREFIX)
    assert expression.endswith(");")
    return json.loads(expression[len(PAINT_PREFIX) : -2])


def test_every_paint_carries_its_own_time():
    """Without a stamp the panel cannot age itself, and a stale one looks live."""
    browser, evaluated = _browser_with_recorder()

    browser.paint_hud({"goal": "Open the panel", "status": "done"})

    painted = datetime.fromisoformat(_stamped(evaluated[-1])["painted_at"].replace("Z", "+00:00"))
    assert painted.tzinfo is not None
    assert timedelta(0) <= datetime.now(timezone.utc) - painted < timedelta(minutes=1)


def test_restoring_the_panel_asks_the_page_to_mark_it_restored():
    """Restore is the tell: without the flag the page cannot label a stale panel."""
    browser, evaluated = _browser_with_recorder()

    browser.restore_hud()

    assert evaluated == ["window.__jevHudRestore(true);"]


def test_the_page_script_ages_the_paint_and_flags_a_restore():
    """The payload fields only reach the panel if hud.js reads them."""
    src = Path("jev_driver/hud.js").read_text()

    assert "painted_at" in src
    assert "data-jev-hud-age" in src
    assert "restored" in src
    assert "setInterval" in src


def test_a_paint_saves_the_panel_state_the_page_ended_up_with(tmp_path, monkeypatch):
    """Two writers hold the panel state: hud.json and the live `window.__jevHudOpen`.
    hud.js lets the live value win, so a paint reports it back and the file follows —
    a collapse the human made is remembered instead of being overwritten by the next
    paint's default. Without this the two disagree until the next navigation."""
    from jev_driver import lease

    monkeypatch.setattr(lease, "HUD_STATE_PATH", tmp_path / "hud.json")
    browser = Browser.__new__(Browser)
    browser.debug = True
    browser.session = "session"
    browser._install_hud = lambda: None
    browser.call = lambda method, **params: {"result": {"value": False}}

    browser.paint_hud({"goal": "Read the page"})

    assert lease.hud_open() is False


def _read_cli_fakes(monkeypatch, painted, *, result=None, raises=None):
    """Drive read_cli.main() with the browser replaced, so paints are observable."""

    class PanelBrowser:
        def __init__(self, url):
            self.url = url
            self.debug = False

        def restore_hud(self):
            painted.append({"restored": True})

        def paint_hud(self, payload):
            painted.append(payload)

    def fake_read_page(browser, script, scrolls):
        if raises is not None:
            raise raises
        return dict(result)

    monkeypatch.setattr(read_cli, "discover", lambda **kw: SimpleNamespace(ws_url="ws://fake", source="fake"))
    monkeypatch.setattr(read_cli, "connect", lambda ws_url: None)
    monkeypatch.setattr(read_cli, "continuable_or_adopted", lambda: (None, None))
    monkeypatch.setattr(read_cli, "Browser", PanelBrowser)
    monkeypatch.setattr(read_cli, "read_page", fake_read_page)


def test_a_read_paints_the_page_it_touched_before_and_after(monkeypatch):
    """A read is not a decision, but it is work: the panel has to show it."""
    painted = []
    _read_cli_fakes(
        monkeypatch,
        painted,
        result={"success": True, "url": "https://example.test/profile", "outline": [{"text": "a"}]},
    )

    assert read_cli.main(["--url", "https://example.test/profile", "--scrolls", "2", "--debug"]) == 0

    states = [p for p in painted if "status" in p]
    assert [p["status"] for p in states] == ["reading", "read"]
    assert painted[0] == {"restored": True}  # the old panel is re-shown first
    assert states[-1]["url"] == "https://example.test/profile"
    assert states[-1]["operation"] == "READ"
    assert states[-1]["confidence"] is None, "a read invented a confidence"
    assert "no decision" in states[-1]["why"]
    assert states[0]["url"] == "https://example.test/profile"


def test_a_failed_read_paints_blocked_with_the_reason(monkeypatch):
    """The panel must not keep showing the last good read when this one blew up."""
    painted = []
    _read_cli_fakes(monkeypatch, painted, raises=RuntimeError("stale document"))

    assert read_cli.main(["--url", "https://example.test/profile", "--debug"]) == 1

    states = [p for p in painted if "status" in p]
    assert [p["status"] for p in states] == ["reading", "blocked"]
    assert "stale document" in states[-1]["reason"]
