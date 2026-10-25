"""Live cmux pane placement, one entry path each, plus the pane-list assertions.

Needs a real cmux-in-herdr session. Each check provisions a pane through an entry
path, asks cmux and herdr what they made, and closes everything it opened. Skipped
when those preconditions do not hold; the unit route and ledger tests live in
test_cmux_provision.py and test_cmux_ledger.py.
"""

import contextlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from cmux_support import (
    REAL_SOCKET_PATH,
    REAL_WORKSPACE,
    _cmux_close,
    _ReachedSpawn,
    isolated_state,  # noqa: F401 — autouse fixture, imported for pytest
)

from jev_driver import discover as disc

ROOT = Path(__file__).resolve().parents[1]

# --- live: the pane really lands outside herdr, per entry path ---


def _cmux_pane_ids():
    """Pane ids from cmux's own listing. None when cmux cannot be asked."""
    if not shutil.which("cmux"):
        return None
    try:
        out = subprocess.run(["cmux", "list-panes"], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return {token.strip("*") for token in out.split() if token.strip("*").startswith("pane:")}


def _cmux_panes():
    """Pane ref -> surface refs, from cmux's JSON listing. {} when cmux cannot be asked.

    The surface ref is what `cmux close-surface` takes, so the mapping is what
    lets a test close the pane it opened instead of guessing.
    """
    if not shutil.which("cmux"):
        return {}
    try:
        out = subprocess.run(["cmux", "list-panes", "--json"], capture_output=True, text=True, timeout=20).stdout
        panes = json.loads(out)["panes"]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        return {}
    return {pane["ref"]: list(pane.get("surface_refs") or []) for pane in panes}


def _browser_pids():
    """pids of every terminal-browser instance. {} when the CLI cannot be asked."""
    try:
        data = json.loads(
            subprocess.run(
                ["terminal-browser", "ls", "--all", "--json"], capture_output=True, text=True, timeout=20
            ).stdout
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return set()
    return {int(item["pid"]) for item in data.get("browsers") or [] if item.get("pid")}


def _wait_for(predicate, *, timeout=20.0, interval=0.25):
    """Poll until predicate() is truthy. Returns its value, or None on timeout."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    return None


def _herdr_pane_ids():
    """Pane ids from herdr's own listing. None when herdr cannot be asked."""
    if not shutil.which("herdr"):
        return None
    try:
        out = subprocess.run(["herdr", "pane", "list"], capture_output=True, text=True, timeout=20).stdout
        panes = json.loads(out)["result"]["panes"]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        return None
    return {pane["pane_id"] for pane in panes}


def _live_session_ready():
    """A live check needs a real socket, both CLIs, and both listings answering."""
    if not REAL_SOCKET_PATH or not Path(REAL_SOCKET_PATH).exists():
        return False
    return _cmux_pane_ids() is not None and _herdr_pane_ids() is not None


live_only = pytest.mark.skipif(not _live_session_ready(), reason="needs a live cmux-in-herdr session")


@pytest.fixture
def real_cmux_session(monkeypatch):
    """Put the real cmux socket and workspace back for a live check.

    `isolated_state` clears CMUX_* for every test so the adapter-route tests cannot
    be satisfied by the ambient terminal. The live checks are the opposite case and
    must see the genuine socket, or they do not test the cmux route at all.

    That failure was real and it was silent: with the variables cleared, these tests
    took the adapter path — which still opens a pane through ghostty — so "the pane
    landed outside herdr" passed while asserting something about the fallback. Every
    live test therefore also asserts the cmux route was the one taken.
    """
    assert _live_session_ready(), "live check without a live cmux session"
    monkeypatch.setenv("CMUX_SOCKET_PATH", REAL_SOCKET_PATH)
    if REAL_WORKSPACE:
        monkeypatch.setenv("CMUX_WORKSPACE_ID", REAL_WORKSPACE)
    yield


def _assert_pane_landed_outside_herdr(provision, *, ledger=None):
    """Assert where the new pane went, then close everything this test opened.

    Nothing the provisioner says about itself is trusted: cmux reports its own
    panes and herdr reports its own. A pane created inside the herdr pane tree
    grows herdr's list and leaves cmux's untouched — exactly the nesting this fixes
    — so both assertions fail together if it recurs.

    Hygiene, and it is asserted rather than assumed: the pane and every browser
    this test caused are closed, and the pane list is checked to be back at the
    baseline before the test returns. A test that leaks a pane fails here instead
    of quietly leaving one behind.
    """
    before_panes = _cmux_panes()
    before_cmux = set(before_panes)
    before_herdr = _herdr_pane_ids() or set()
    before_browsers = _browser_pids()
    closed = []

    try:
        with contextlib.suppress(_ReachedSpawn):
            provision()

        # `cmux new-split` returns before the pane is registered, so the pane list
        # has to be polled. Asserting straight after the call reads an empty diff
        # and then leaks the pane that arrives a moment later — which is exactly
        # what an earlier version of this test did.
        _wait_for(lambda: set(_cmux_panes()) - before_cmux, timeout=25)

        after_cmux = set(_cmux_panes())
        after_herdr = _herdr_pane_ids() or set()
        new_cmux = after_cmux - before_cmux
        new_herdr = after_herdr - before_herdr

        assert new_cmux, f"cmux reported no new pane; it has {sorted(after_cmux)}"
        assert not new_herdr, (
            f"the pane was created inside the herdr pane tree (new herdr panes: {sorted(new_herdr)}); "
            "the browser is nested where nobody can see it"
        )
    finally:
        closed = _close_what_it_opened(before_panes, before_browsers)

    assert set(_cmux_panes()) == before_cmux, (
        f"this test leaked a cmux pane: baseline {sorted(before_cmux)}, "
        f"now {sorted(set(_cmux_panes()))}; closes={closed}"
    )
    assert not (_browser_pids() - before_browsers), "this test leaked a terminal-browser instance"
    if ledger is not None:
        ledger.unlink(missing_ok=True)


def _close_what_it_opened(before_panes, before_browsers):
    """Return cmux and terminal-browser to the state they were in before the test.

    Order is load-bearing, and it is the other way round from the obvious one. The
    browser is killed first and the pane closed second: a live terminal-browser
    holds its pane open, so closing the surface while it runs leaves the pane
    behind and the ref shifts underneath the next close. Killing first lets the pane
    close cleanly.

    One surface per pass, re-listing between closes, for the same reason: cmux
    re-assigns surface refs as panes go away, so a batch of refs captured up front
    addresses the wrong panes and silently leaks the ones that were meant.

    Best-effort by design: the assertions in the caller are what turn a failed
    cleanup into a test failure.
    """
    said = []
    for pid in _browser_pids() - before_browsers:
        with contextlib.suppress(OSError, ProcessLookupError):
            os.kill(pid, 15)
    _wait_for(lambda: not (_browser_pids() - before_browsers), timeout=10)
    for _attempt in range(10):
        extra = set(_cmux_panes()) - set(before_panes)
        if not extra:
            break
        surfaces = [s for ref in extra for s in _cmux_panes().get(ref, [])]
        if not surfaces:
            break
        before_close = set(_cmux_panes())
        complaint = _cmux_close(surfaces[0])
        if complaint:
            said.append(complaint)
            break  # cmux refused: retrying the same call ten times only buries the reason
        said.append(surfaces[0])
        _wait_for(lambda: set(_cmux_panes()) != before_close, timeout=5)
    return said


def _assert_cmux_route_was_taken(monkeypatch):
    """Fail unless this run provisioned through cmux rather than the adapter path.

    Without this the live checks can pass while testing the wrong thing: the adapter
    path also opens a pane (through ghostty), so "the pane is outside herdr" says
    nothing about which route ran. This is the assertion that would have caught the
    false pass where the cmux environment had been cleared and the fallback was
    silently exercised instead.
    """
    seen = []
    real_run = disc.subprocess.run

    def run(argv, **kwargs):
        argv = [str(item) for item in argv]
        if len(argv) >= 3 and os.path.basename(argv[0]) == "cmux" and argv[1] == "new-split":
            seen.append(argv)
        return real_run(argv, **kwargs)

    monkeypatch.setattr(disc.subprocess, "run", run)
    return seen


def _stop_after_pane_exists(monkeypatch):
    """Let the real cmux split happen, then stop before anything drives a page.

    The pane placement is the thing under test, and it is settled the moment cmux
    has made the pane. Letting the run continue would navigate to example.com and
    spend a model call to learn nothing further about where the pane went, so the
    readiness poll is where the entry path is stopped.

    The two readers are called twice per run — once by `discover` to ask whether a
    pane already exists, once by the provisioner to poll for the new one. Only the
    second pair is stopped: answering the first with "no pane" is what makes the
    run provision at all, and stubbing it to raise would stop the run before cmux
    was ever asked.
    """
    calls = {"n": 0}

    def reader():
        calls["n"] += 1
        if calls["n"] <= 2:
            return None  # no existing pane: go and provision
        raise _ReachedSpawn  # the pane cmux made is not ours to drive

    monkeypatch.setattr(disc, "_terminal_browser_discovery", reader)
    monkeypatch.setattr(disc, "_daemon_db_discovery", reader)


@live_only
def test_live_cli_entry_path_puts_the_pane_outside_herdr(monkeypatch, tmp_path, real_cmux_session):
    """scripts/drive.py: cli.main()'s own discover() call, with a real cmux split."""
    from jev_driver import cli

    ledger = tmp_path / "cmux-instance.json"
    monkeypatch.setattr(disc, "LEDGER_PATH", ledger)
    route = _assert_cmux_route_was_taken(monkeypatch)
    _stop_after_pane_exists(monkeypatch)

    def provision():
        with contextlib.suppress(SystemExit):
            cli.main(["--goal", "noop", "--url", "https://example.com", "--no-debug"])

    _assert_pane_landed_outside_herdr(provision, ledger=ledger)
    assert route, "the live check exercised the adapter path, not the cmux route"


@live_only
def test_live_mcp_entry_path_puts_the_pane_outside_herdr(monkeypatch, tmp_path, real_cmux_session):
    """scripts/mcp.py's route: the handler's own subprocess boundary, really spawned.

    `handler.run_drive` builds argv and spawns `uv run python scripts/drive.py`
    as a genuine child process. A `sitecustomize.py` on the child's PYTHONPATH
    makes that child stop right after cmux has made its pane: a real split,
    observed from a separate process — which is the only honest way to cover the
    MCP stdio case — with no page driven and no paid call.
    """
    from plugin import handler

    stub_dir = tmp_path / "child-stub"
    stub_dir.mkdir()
    marker = tmp_path / "child-route.txt"
    # Same two-call shape as _stop_after_pane_exists: answer "no pane" to
    # discover()'s existence check so the run provisions, then exit the child once
    # the provisioner starts polling for the pane cmux just made.
    #
    # The marker is how this test avoids the false pass it was written for: the
    # provisioning happens in the child, so the parent's spy on subprocess.run never
    # sees it. The child records which route it took, and the test asserts on that.
    (stub_dir / "sitecustomize.py").write_text(
        "import os\n"
        "from jev_driver import discover as d\n"
        f"_MARKER = {str(marker)!r}\n"
        "_calls = []\n"
        "def _reader():\n"
        "    _calls.append(1)\n"
        "    if len(_calls) <= 2:\n"
        "        return None\n"
        "    raise SystemExit(97)\n"
        "d._terminal_browser_discovery = _reader\n"
        "d._daemon_db_discovery = _reader\n"
        "_cmux, _adapter = d._provision_via_cmux, d._provision_terminal_browser\n"
        "def _via_cmux(*a, **k):\n"
        "    open(_MARKER, 'w').write('cmux')\n"
        "    return _cmux(*a, **k)\n"
        "def _via_adapter(*a, **k):\n"
        "    open(_MARKER, 'w').write('adapter')\n"
        "    return _adapter(*a, **k)\n"
        "d._provision_via_cmux = _via_cmux\n"
        "d._provision_terminal_browser = _via_adapter\n"
    )
    monkeypatch.setenv("PYTHONPATH", f"{stub_dir}{os.pathsep}{ROOT}")

    def provision():
        with contextlib.suppress(BaseException):
            handler.run_drive({"goal": "noop", "url": "https://example.com", "max_steps": 1})

    _assert_pane_landed_outside_herdr(provision)
    assert marker.read_text() == "cmux", (
        f"the child took the {marker.read_text()!r} route; the cmux path was not exercised"
    )


@live_only
def test_live_read_entry_path_puts_the_pane_outside_herdr(monkeypatch, real_cmux_session):
    """jev_driver.read_cli: read.main()'s own discover() call."""
    from jev_driver import read_cli as read_entry  # noqa: PLC0415

    route = _assert_cmux_route_was_taken(monkeypatch)
    _stop_after_pane_exists(monkeypatch)

    def provision():
        read_entry.main(["--url", "https://example.com", "--no-debug"])

    _assert_pane_landed_outside_herdr(provision)
    assert route, "the live check exercised the adapter path, not the cmux route"
