"""Attach to this terminal's browser, opening a visible one when there is none."""

from __future__ import annotations

import json
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from . import terminal
from .terminal import Host, OpenFailed

BROWSERS_PATH = Path.home() / ".cache" / "wwwdrive" / "browsers.json"
READY_TIMEOUT_S = 40
READY_POLL_S = 0.25


@dataclass
class Discovery:
    ws_url: str
    http_origin: str
    source: str  # "terminal-browser" or "explicit"
    auto_launched: bool = False
    key: str | None = None
    tabs: list = field(default_factory=list)  # [{targetId, url, active}]

    @property
    def visibility(self) -> str:
        return "terminal-browser-pane" if self.source == "terminal-browser" else "background"


LAST: Discovery | None = None


def _http_json(url: str, timeout: float = 5.0):
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read())


def websocket_url(origin: str) -> str:
    """The browser-level CDP websocket behind an http origin."""
    try:
        ws = (_http_json(f"{origin}/json/version").get("webSocketDebuggerUrl") or "").strip()
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, AttributeError):
        ws = ""
    if not ws:
        raise RuntimeError(f"No webSocketDebuggerUrl at {origin}/json/version")
    return ws


def attach_explicit(raw: str) -> Discovery:
    """Attach to a CDP endpoint the user started: http(s)://, ws(s)://, or host:port."""
    value = raw.strip()
    parsed = urlparse(value if "://" in value else f"http://{value}")
    scheme = "https" if parsed.scheme in {"wss", "https"} else "http"
    origin = f"{scheme}://{parsed.netloc}"
    ws = value if "/devtools/browser/" in value else websocket_url(origin)
    pages = [page for page in _http_json(f"{origin}/json/list") if page.get("type") == "page"]
    tabs = [{"targetId": p.get("id"), "url": p.get("url") or "", "active": i == 0} for i, p in enumerate(pages)]
    return Discovery(ws, origin, "explicit", tabs=tabs)


def list_browsers(host: Host | None = None) -> list[dict]:
    """Running browsers. With a host, each also says whether it is in that terminal tab."""
    binary = terminal.browser_binary()
    if not binary:
        raise OpenFailed("terminal-browser is not installed. Install it from https://terminal-browser.dev")
    # Hostless on purpose: with no terminal to look up, `ls` cannot fail on one.
    env = (host or Host()).child_env()
    try:
        done = subprocess.run(
            [binary, "ls", "--all", "--json"],
            env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
        )
        browsers = json.loads(done.stdout).get("browsers") or []
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        return []
    return [browser for browser in browsers if browser.get("cdpPort") and browser.get("key")]


def _remembered() -> dict:
    try:
        data = json.loads(BROWSERS_PATH.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _remember(host_id: str, key: str, live: set) -> None:
    """Record which browser this terminal tab uses; forget the ones that closed."""
    kept = {name: value for name, value in _remembered().items() if value in live and name != host_id}
    try:
        BROWSERS_PATH.parent.mkdir(parents=True, exist_ok=True)
        BROWSERS_PATH.write_text(json.dumps({**kept, host_id: key}))
    except OSError:
        return


def _pick(host: Host | None, browsers: list[dict]) -> dict | None:
    """The browser this terminal tab already uses, or None.

    A browser in some other tab or workspace is not picked: the user would not see it.
    Without a terminal there is no "here", so the newest one is as visible as any.
    """
    by_key = {browser["key"]: browser for browser in browsers}
    known = by_key.get(_remembered().get(host.id if host else "window"))
    if known or not browsers:
        return known
    if host is None:
        return browsers[-1]
    here = [browser for browser in list_browsers(host) if browser.get("inCurrentTab")]
    return here[-1] if here else None


def _ready(browser: dict) -> bool:
    return any(tab.get("active") and tab.get("targetId") for tab in browser.get("tabs") or [])


def _open(host: Host | None, before: set) -> dict:
    # Blank first, then navigate over CDP: a dead address then reports a real error.
    terminal.open_browser(host, "about:blank")
    deadline = time.monotonic() + READY_TIMEOUT_S
    while True:
        fresh = [browser for browser in list_browsers() if browser["key"] not in before and _ready(browser)]
        if fresh:
            return fresh[-1]
        if time.monotonic() >= deadline:
            raise OpenFailed(f"The browser opened but was not ready after {READY_TIMEOUT_S}s. Try once more.")
        time.sleep(READY_POLL_S)


def discover(cdp_url: str | None = None) -> Discovery:
    """This terminal's visible browser. Never launches a hidden one."""
    global LAST
    if cdp_url:
        LAST = attach_explicit(cdp_url)
        return LAST
    host = terminal.find_host()
    browsers = list_browsers()
    browser = _pick(host, browsers)
    launched = browser is None
    if browser is None:
        browser = _open(host, {item["key"] for item in browsers})
    _remember(host.id if host else "window", browser["key"], {item["key"] for item in browsers} | {browser["key"]})
    origin = f"http://127.0.0.1:{browser['cdpPort']}"
    LAST = Discovery(
        websocket_url(origin), origin, "terminal-browser", launched, browser["key"], browser.get("tabs") or []
    )
    return LAST
