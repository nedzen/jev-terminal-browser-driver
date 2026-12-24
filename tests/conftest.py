import subprocess

import pytest

from jev_driver import discover, drive_agent, runlog, tabs
from jev_driver.browser import StalePage
from jev_driver.probe import fingerprint

# Default control the agent-loop doubles expose unless a test overrides `actions`.
DEFAULT_FAKE_ACTION = {
    "id": "e1",
    "kind": "click",
    "label": "Open Widget",
    "role": "button",
    "value": "",
    "node": 7,
}


@pytest.fixture(autouse=True)
def isolated_state(monkeypatch, tmp_path):
    """No test touches the user's log, tabs or terminal.

    A suite that "only" missed one mock used to open real cmux panes and fill the real
    log. Spawning the programs that open things now fails the test instead.
    """
    state = tmp_path / "run-log"
    monkeypatch.setattr(runlog, "LOG_DIR", state)
    monkeypatch.setattr(runlog, "JSONL_PATH", state / "drive.jsonl")
    monkeypatch.setattr(runlog, "TEXT_PATH", state / "drive.log")
    monkeypatch.setattr(tabs, "STATE_DIR", state)
    monkeypatch.setattr(tabs, "OWNED_PATH", state / "tabs.json")
    monkeypatch.setattr(tabs, "HUD_STATE_PATH", state / "hud.json")
    monkeypatch.setattr(discover, "BROWSERS_PATH", state / "browsers.json")
    monkeypatch.setattr(discover, "LAST", None)
    real = subprocess.Popen

    class GuardedPopen(real):
        def __init__(self, argv, *args, **kwargs):
            program = str(argv if isinstance(argv, str) else argv[0]).rsplit("/", 1)[-1]
            if program in {"cmux", "herdr", "open", "terminal-browser", "ghostty", "kitty", "wezterm"}:
                pytest.fail(f"a test tried to run the real {program}")
            super().__init__(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", GuardedPopen)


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
    return agent
