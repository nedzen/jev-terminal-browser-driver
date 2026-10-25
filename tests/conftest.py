import importlib.util
import subprocess
from pathlib import Path

import pytest

from jev_driver import drive_agent, lease, runlog
from jev_driver import preflight as pf
from jev_driver.browser import StalePage, fingerprint
from plugin import handler
from plugin.core import env as core_env

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def home(monkeypatch, tmp_path):
    """A fake checkout the handler can run from: scripts, fixture, its own log dir."""
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "drive.py").write_text("# drive\n")
    (tmp_path / "scripts" / "read.py").write_text("# read\n")
    (tmp_path / "fixtures").mkdir()
    (tmp_path / "fixtures" / "click.html").write_text("<a>Widget</a>")
    monkeypatch.setenv("WWWDRIVE_HOME", str(tmp_path))
    # core.env owns the constant; the handler only re-exports it, so patching
    # the handler's copy would leave the writer reading the real ~/.cache.
    monkeypatch.setattr(core_env, "LOG_DIR", tmp_path / "logs")
    return tmp_path


class FakeProc:
    """A finished subprocess double. `timeout=True` raises once, then answers."""

    def __init__(self, stdout="", returncode=0, timeout=False, stderr=""):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        self.timeout = timeout
        self.pid = 4242
        self.killed = False

    def communicate(self, timeout=None):
        if self.timeout:
            self.timeout = False
            raise subprocess.TimeoutExpired(cmd="drive", timeout=timeout)
        return self.stdout, self.stderr

    def poll(self):
        return self.returncode

    def terminate(self):
        self.killed = True

    def kill(self):
        self.killed = True


# Default control the agent-loop doubles expose unless a test overrides `actions`.
DEFAULT_FAKE_ACTION = {
    "id": "e1",
    "kind": "click",
    "label": "Open Widget",
    "role": "button",
    "value": "",
    "node": 7,
}


@pytest.fixture()
def load_mcp():
    """Execute the packaged `jev_driver/mcp.py` under a module name the caller picks.

    The server moved out of scripts/ so an installed wheel can serve it; the
    shim at scripts/mcp.py only delegates. Loading the package file keeps each
    test's server module fresh, which a plain import would not.
    """

    def _load(name):
        spec = importlib.util.spec_from_file_location(name, ROOT / "jev_driver" / "mcp.py")
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    return _load


@pytest.fixture(autouse=True)
def isolated_state(monkeypatch, tmp_path):
    """Tests must never touch the user's real run log or remembered tab.

    Patches both runlog paths and plugin handler LOG_DIR: log_handler_event
    writes through core_env.LOG_DIR, and patching only the handler re-export
    left the real ~/.cache/wwwdrive open.
    """
    log_dir = tmp_path / "run-log"
    monkeypatch.setattr(runlog, "LOG_DIR", log_dir)
    monkeypatch.setattr(runlog, "JSONL_PATH", log_dir / "drive.jsonl")
    monkeypatch.setattr(runlog, "TEXT_PATH", log_dir / "drive.log")
    monkeypatch.setattr(lease, "LAST_PAGE_PATH", log_dir / "last-page.json")
    monkeypatch.setattr(lease, "HUD_STATE_PATH", log_dir / "hud.json")
    monkeypatch.setattr(core_env, "LOG_DIR", log_dir)


class Clock:
    """Monotonic clock the test drives by hand, so no wall time is spent."""

    def __init__(self, start=1000.0):
        self.now = float(start)

    def perf_counter(self):
        return self.now

    def advance(self, seconds):
        self.now += float(seconds)
        return self.now


class _Time:
    """Stands in for the time module production code reads its clock from."""

    def __init__(self, clock):
        self.perf_counter = clock.perf_counter


class FakeBrowser:
    """Agent-loop browser double: page snapshots and recorded mutations.

    Shared by time-budget, metrics, and low-confidence tests. Specialised
    doubles subclass this and override ``_page`` / ``act`` as needed.

    Not used by freshness (extends real Browser + evaluate queue) or final_view
    (observe-only page queue) — those APIs are too different to unify safely.
    """

    HYDRATE_SLEEP_S = 0

    def __init__(
        self,
        url,
        clock=None,
        *,
        actions=None,
        stable=False,
        stale_acts=0,
        keep_after_reads=None,
        costs=None,
        act_keys=("id", "label"),
        count_reads_in_page=False,
        fixed_url=False,
        growing_text=False,
    ):
        self.url = url
        self.clock = clock
        self.debug = False
        self.actions = [dict(item) for item in (actions if actions is not None else (DEFAULT_FAKE_ACTION,))]
        self.stable = stable
        self.stale_acts = stale_acts
        self.keep_after_reads = keep_after_reads
        self.costs = dict(costs or {})
        self.act_keys = tuple(act_keys)
        self.count_reads_in_page = count_reads_in_page
        self.fixed_url = fixed_url
        self.growing_text = growing_text
        self.acts = []
        self.reads = 0
        self.closed = False
        self.huds = []

    def _charge(self, phase):
        amount = self.costs.get(phase)
        if self.clock is not None and amount is not None:
            self.clock.advance(amount)

    def _page_url(self):
        if self.fixed_url or self.stable:
            return self.url
        # metrics increments reads inside _page; time_budget increments after.
        if self.count_reads_in_page:
            return f"{self.url}#read{self.reads}"
        return self.url if self.reads == 0 else f"{self.url}#read{self.reads}"

    def _page_text(self):
        base = "The widget list is here with the panel control at the top of the page."
        if self.growing_text:
            return base + " " + "." * self.reads
        return base

    def _page_actions(self):
        if self.keep_after_reads is not None and self.reads > self.keep_after_reads:
            return []
        return [dict(item) for item in self.actions]

    def _page(self):
        if self.count_reads_in_page:
            self.reads += 1
        page = {
            "url": self._page_url(),
            "title": "Widgets",
            "text": self._page_text(),
            "scroll": {"x": 0, "y": 0, "height": 900},
            "actions": self._page_actions(),
        }
        page["fingerprint"] = fingerprint(page)
        return page

    def observe(self, screenshot=True):
        self._charge("observe")
        page = self._page()
        if not self.count_reads_in_page:
            self.reads += 1
        return page

    def _observe_once(self, screenshot=False):
        if self.count_reads_in_page:
            # metrics: retry path pays the observe cost again via observe().
            return self.observe(screenshot=screenshot)
        page = self._page()
        self.reads += 1
        return page

    def fresh(self, page, action=None, kind=None):
        self._charge("fresh")
        return True

    def act(self, action, page, text=None, **kw):
        self.acts.append({key: action.get(key) for key in self.act_keys})
        self._charge("act")
        if self.stale_acts > 0:
            self.stale_acts -= 1
            raise StalePage("Page changed since this decision. Observe again.")

    def sleep(self, seconds):
        self._charge("sleep")
        return None

    def paint_hud(self, payload):
        self.huds.append(payload)

    def close(self):
        self.closed = True


@pytest.fixture()
def clock(monkeypatch):
    """A month of wall time in an instant: drive_agent reads this clock, not the system one."""
    fake = Clock()
    monkeypatch.setattr(drive_agent, "time", _Time(fake))
    return fake


@pytest.fixture()
def browsers(monkeypatch):
    """Patch the Browser DriveAgent builds, and hand back the fakes it created."""
    made = []

    def factory(url):
        fake = FakeBrowser(url)
        made.append(fake)
        return fake

    monkeypatch.setattr(drive_agent, "Browser", factory)
    return made


def blocked_agent(page=None, history=None):
    """A DriveAgent mid-tick on a BLOCKED decision, with the rescue inputs set."""
    from frozen_pages import GATE_CLICK, GATE_GOAL, IANA_PAGE, clicks

    page = IANA_PAGE if page is None else page
    history = clicks(1, GATE_CLICK) if history is None else list(history)
    agent = drive_agent.DriveAgent.__new__(drive_agent.DriveAgent)
    agent.state = {
        "goal": GATE_GOAL,
        "status": "predicted",
        "page": {**page, "actions": []},
        "decision": {"choice": "BLOCKED", "operation": "BLOCKED"},
        "history": history,
        "elapsed_ms": 100,
        "started_at": 0.0,
        "decisions": [{"choice": "BLOCKED", "operation": "BLOCKED"}],
    }
    agent._start_url = "https://example.com/"
    agent._weak_done = 0
    agent._degenerate_streak = 0
    agent._looked = drive_agent.DriveAgent.LOOK_SCROLLS
    agent._clicked = []
    agent.screenshots = False
    return agent


PREFLIGHT_KEY_VARS = ("DECISION_GATE_API_KEY", "TYPESAFE_API_KEY", "OPENROUTER_API_KEY")


@pytest.fixture()
def mcp_mod(load_mcp):
    """A freshly loaded copy of the packaged MCP server."""
    return load_mcp("wwwdrive_mcp_preflight")


@pytest.fixture()
def clean_env(monkeypatch, tmp_path):
    """No ambient key, no ambient checkout, no ambient binary on PATH.

    Preflight reads real PATH and the real home directory, so a developer machine
    that happens to have terminal-browser and uv installed would otherwise decide
    these tests. Empty the PATH and point HOME at tmp_path instead; tests that
    want a binary put one there. Apply with `pytestmark = pytest.mark.usefixtures`.
    """
    for var in PREFLIGHT_KEY_VARS + ("HERMES_HOME", "WWWDRIVE_HOME", "JEV_DRIVER_HOME", "TERMINAL_BROWSER"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path / "empty-path"))  # a directory that does not exist
    monkeypatch.setattr(pf.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(handler, "LOG_DIR", tmp_path / "logs")
    return tmp_path
