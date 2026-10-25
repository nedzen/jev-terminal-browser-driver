"""Root-terminal placement: why provisioning refuses inside a herdr pane.

This module used to carry the fleet's process accounting (pid tables, zombie and
orphan reports, spawn tracking, implementation hashes, version manifests). No
tool result read any of it, and the live harness measures itself caller-side, so
it was removed in 1.2.0. What remains is the safety rule discover() needs: never
provision a browser inside the agent's own pane.
"""

from __future__ import annotations

import os

# Herdr traces that do not use the HERDR_ prefix.
NON_PREFIXED_HERDR_VARS = ("SSH_AUTH_SOCK", "TERM_PROGRAM", "TERM_PROGRAM_VERSION")

_HERDR_SOCKET_MARKERS = ("herdr",)


def is_nested_in_herdr(env=None) -> bool:
    """True when this process is running inside a herdr pane."""
    env = os.environ if env is None else env
    return bool(env.get("HERDR_PANE_ID"))


def scrubbed_env(env=None) -> dict:
    """Child env with herdr traces removed (prefix and non-prefixed vars).

    Drop `SSH_AUTH_SOCK` rather than blank it. Leave `PWD`/`OLDPWD` alone.
    """
    env = os.environ if env is None else env
    kept = {}
    for key, value in env.items():
        if key.startswith("HERDR_"):
            continue
        if key in NON_PREFIXED_HERDR_VARS and _mentions_herdr(value):
            continue
        kept[key] = value
    return kept


def _mentions_herdr(value) -> bool:
    text = str(value or "").lower()
    return any(marker in text for marker in _HERDR_SOCKET_MARKERS)


def root_terminal_blocker(env=None) -> str | None:
    """Human-readable reason provisioning would nest inside herdr, or None.

    terminal-browser can only split the current surface, not open a root tab.
    """
    env = os.environ if env is None else env
    if not is_nested_in_herdr(env):
        return None
    outer = env.get("CMUX_SURFACE_ID") and "cmux" or env.get("TERM_PROGRAM") or "the outer terminal"
    return (
        f"refusing to provision inside a herdr pane: terminal-browser splits the current "
        f"surface, and this surface belongs to herdr, so the browser would nest inside the "
        f"agent's own pane. This is only reached when cmux cannot be addressed directly (no "
        f"CMUX_SOCKET_PATH + CMUX_WORKSPACE_ID); in a cmux workspace the cmux route runs "
        f"instead and creates the split at cmux level. Otherwise, open a root-level tab in "
        f"{outer} and run the drive there (cmux new-workspace --command ...). Scrubbing "
        f"HERDR_* is not the fix: it changes which adapter terminal-browser picks but not "
        f"which surface it splits."
    )
