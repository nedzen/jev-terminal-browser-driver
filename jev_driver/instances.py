"""Root-terminal placement, and the one home for terminal-environment reading.

Two jobs, both about where a browser pane may be created:

- the safety rule `discover()` needs: never provision inside the agent's own pane;
- the `CMUX_*` / `HERDR_*` environment reads, so discovery never parses the
  environment itself.

This module used to carry the fleet's process accounting (pid tables, zombie and
orphan reports, spawn tracking, implementation hashes, version manifests). No tool
result read any of it, and the live harness measures itself caller-side, so it was
removed in 1.2.0.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

# Herdr traces that do not use the HERDR_ prefix.
NON_PREFIXED_HERDR_VARS = ("SSH_AUTH_SOCK", "TERM_PROGRAM", "TERM_PROGRAM_VERSION")

_HERDR_SOCKET_MARKERS = ("herdr",)


def _env(env=None) -> dict:
    return os.environ if env is None else env


def cmux_socket_path(env=None) -> str:
    """The exported cmux control socket, or ""."""
    return (env or os.environ).get("CMUX_SOCKET_PATH", "").strip()


def cmux_workspace_id(env=None) -> str:
    """The exported cmux workspace a split should be created in, or ""."""
    return (env or os.environ).get("CMUX_WORKSPACE_ID", "").strip()


def cmux_bundled_cli(env=None) -> str:
    """The cmux CLI path exported by the app bundle, or ""."""
    return (env or os.environ).get("CMUX_BUNDLED_CLI_PATH", "").strip()


def cmux_context(env=None, *, require_socket: bool = True) -> dict | None:
    """Socket (+ workspace) for cmux control, or None. No credentials returned.

    ``require_socket`` is False for the provisioning path, which is reached only
    after the caller's own context check and must not re-stat the socket.
    """
    path = cmux_socket_path(env)
    if not path:
        return None
    if require_socket and not Path(path).exists():
        return None  # stale socket path → fall through to adapter path
    context = {"socket_path": path}
    workspace = cmux_workspace_id(env)
    if workspace:
        context["workspace"] = workspace
    return context


def in_cmux_context(env=None) -> bool:
    """True when both CMUX_SOCKET_PATH and CMUX_WORKSPACE_ID are set."""
    return bool(cmux_socket_path(env) and cmux_workspace_id(env))


def ledger_key(env=None) -> str:
    """Digest of CMUX_SOCKET_PATH for this session's ledger records."""
    path = cmux_socket_path(env)
    return hashlib.sha256(path.encode("utf-8")).hexdigest()[:16] if path else ""


def explicit_cdp_url(explicit=None, env=None) -> str:
    """The CDP URL to attach to: the caller's, else the two exported fallbacks."""
    values = env or os.environ
    return (explicit or values.get("JEV_CDP_URL") or values.get("BROWSER_CDP_URL") or "").strip()


def is_nested_in_herdr(env=None) -> bool:
    """True when this process is running inside a herdr pane."""
    env = _env(env)
    return bool(env.get("HERDR_PANE_ID"))


def scrubbed_env(env=None) -> dict:
    """Child env with herdr traces removed (prefix and non-prefixed vars).

    Drop `SSH_AUTH_SOCK` rather than blank it. Leave `PWD`/`OLDPWD` alone.
    """
    env = _env(env)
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
    env = _env(env)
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

