"""One call's turn on the shared browser: find it, wait for our turn, pick the tab."""

from __future__ import annotations

import fcntl
import re
import time
from contextlib import contextmanager

from . import tabs
from .cdp import connect
from .discover import Discovery, discover

TURN_WAIT_S = 60


@contextmanager
def _turn(name: str):
    """Hold a named lock. Yields True when another agent held it first."""
    path = tabs.STATE_DIR / f"{re.sub(r'[^A-Za-z0-9-]', '_', name)}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as handle:
        deadline, waited = time.monotonic() + TURN_WAIT_S, False
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                waited = True
                if time.monotonic() >= deadline:
                    raise RuntimeError("Another agent is using this browser. Try again in a minute.") from None
                time.sleep(0.25)
        yield waited


def _find(cdp_url: str | None) -> Discovery:
    # Two agents starting together must not open two browsers.
    with _turn("open"):
        return discover(cdp_url)


@contextmanager
def page_session(
    url: str | None = None, *, target_id: str | None = None, cdp_url: str | None = None, fallback: str | None = None
):
    """Yield (browser found, tab to use), alone on that browser until the block ends.

    `fallback` is the page to open when there is no url and nothing is showing.
    """
    found = _find(cdp_url)
    with _turn(f"browser-{found.key or found.http_origin}") as waited:
        if waited:
            found = _find(cdp_url)  # whoever we waited for has moved the tabs
        connect(found.ws_url)
        try:
            tab = tabs.choose_tab(found, url, target_id)
        except tabs.NoPage:
            if not fallback:
                raise
            tab = tabs.choose_tab(found, fallback)
        yield found, tab
