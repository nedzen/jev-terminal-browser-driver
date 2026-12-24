import subprocess

import pytest

from jev_driver import discover, drive_agent, runlog, tabs


@pytest.fixture(autouse=True)
def isolated_state(monkeypatch, tmp_path):
    """No test touches the user's log, tabs or terminal, or waits on the wall clock.

    A suite that "only" missed one mock used to open real cmux panes and fill the real
    log. Spawning the programs that open things now fails the test instead.
    """
    state = tmp_path / "run-log"
    monkeypatch.setattr(runlog, "JSONL_PATH", state / "drive.jsonl")
    monkeypatch.setattr(tabs, "STATE_DIR", state)
    monkeypatch.setattr(tabs, "OWNED_PATH", state / "tabs.json")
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
    """The clock the drive loop reads. It moves only when the test moves it."""

    def __init__(self):
        self.now = 1000.0

    def perf_counter(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


@pytest.fixture()
def clock(monkeypatch):
    fake = Clock()
    monkeypatch.setattr(drive_agent, "time", fake)
    return fake
