"""Which tab a call uses. The rule: the page you and the user both see.

- No url: the active tab, whoever opened it. That is what makes "I logged in, go on" work.
- A url: reuse the active tab when it is ours, blank, or already on that page. Otherwise
  open a new tab, so a page the user opened is never navigated away.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from . import discover, terminal
from .cdp import cdp

STATE_DIR = Path.home() / ".cache" / "wwwdrive"
OWNED_PATH = STATE_DIR / "tabs.json"
HUD_STATE_PATH = STATE_DIR / "hud.json"
OWNED_MAX = 50
BLANK = ("", "about:blank")
BROWSER_PAGES = ("chrome:", "chrome-untrusted:", "chrome-extension:", "devtools:")
NO_PAGE = "No page is open yet. Pass url to open one."


class NoPage(RuntimeError):
    """The call needs a page and none is open."""


@dataclass
class Tab:
    target_id: str
    url: str
    navigate: bool
    new: bool = False


def same_document(left: str | None, right: str | None) -> bool:
    """True when both URLs are the same page, ignoring a trailing slash and fragment."""

    def norm(raw):
        parts = urlsplit((raw or "").strip())
        return parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/") or "/", parts.query

    return bool(left and right) and norm(left) == norm(right)


def with_scheme(url: str | None) -> str | None:
    """`x.com` is what people and small models write; CDP needs `https://x.com`."""
    url = (url or "").strip()
    if not url or re.match(r"^(?:[a-z][a-z0-9+.-]*://|about:|data:|file:)", url, re.IGNORECASE):
        return url or None
    local = re.match(r"^(?:localhost|127\.|0\.0\.0\.0|\[::1\])", url)
    return f"{'http' if local else 'https'}://{url}"


def site_in(goal: str) -> str | None:
    """The first website a goal names. Small models write "go to x.com" and forget the url."""
    found = re.search(
        r"https?://[^\s\"'<>)]+|(?<![@\w.-])(?:[a-z0-9-]+\.)+(?:com|org|net|io|ai|dev|app|co|edu|gov|me|tv|uk|de|eu)"
        r"\b(?:/[^\s\"'<>)]*)?",
        goal, re.IGNORECASE,
    )
    return found.group(0).rstrip(".,;:!?") if found else None


def owned_tabs() -> list[str]:
    try:
        data = json.loads(OWNED_PATH.read_text())
        return [item for item in data if isinstance(item, str)] if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def remember_owned(target_id: str) -> None:
    """Record a tab this driver opened, so a later url may navigate it."""
    kept = [item for item in owned_tabs() if item != target_id][-(OWNED_MAX - 1):]
    _write_state(OWNED_PATH, [*kept, target_id])


def _write_state(path: Path, value) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value))
    except OSError:
        return


def hud_open() -> bool:
    """Whether the debug panel is expanded. Only an explicit collapse is remembered."""
    try:
        return json.loads(HUD_STATE_PATH.read_text()).get("open") is not False
    except (OSError, ValueError, AttributeError):
        return True


def save_hud_open(opened: bool) -> None:
    _write_state(HUD_STATE_PATH, {"open": bool(opened)})


def choose_tab(found: discover.Discovery, url: str | None, target_id: str | None = None) -> Tab:
    """The tab this call works in. Raises NoPage when there is nothing to work on."""
    url = with_scheme(url)
    tabs = {tab.get("targetId"): tab.get("url") or "" for tab in found.tabs if tab.get("targetId")}
    if target_id:
        return Tab(target_id, url or tabs.get(target_id, ""), navigate=bool(url))
    active = next((tab["targetId"] for tab in found.tabs if tab.get("active") and tab.get("targetId")), None)
    current = tabs.get(active, "")
    if not url:
        if active is None or current in BLANK:
            raise NoPage(NO_PAGE)
        if current.startswith(BROWSER_PAGES):
            raise NoPage(f"The open tab is a browser page ({current[:60]}). Pass url to open a website.")
        return Tab(active, current, navigate=False)
    if active and same_document(url, current):
        return Tab(active, current, navigate=False)
    if active and (current in BLANK or active in owned_tabs()):
        remember_owned(active)
        return Tab(active, url, navigate=True)
    created = _new_tab(found)
    remember_owned(created)
    return Tab(created, url, navigate=True, new=True)


def _new_tab(found: discover.Discovery) -> str:
    """Open a blank tab and return its CDP target id."""
    if found.source != "terminal-browser":
        return cdp("Target.createTarget", url="about:blank", background=True)["targetId"]
    # `new-tab`, never Target.createTarget: this Electron does not support it.
    done = subprocess.run(
        [terminal.browser_binary() or "terminal-browser", "new-tab", "--browser", found.key, "about:blank"],
        env=terminal.Host().child_env(), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
    )
    opened = re.search(r"opened tab (\d+)", done.stdout)
    if done.returncode or not opened:
        raise RuntimeError(f"Could not open a tab: {(done.stderr or done.stdout).strip()[-200:]}")
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        for browser in discover.list_browsers():
            for tab in browser.get("tabs") or []:
                if browser["key"] == found.key and tab.get("id") == int(opened.group(1)) and tab.get("targetId"):
                    return tab["targetId"]
        time.sleep(0.1)
    raise RuntimeError("The new tab did not become ready.")
