"""Startup preflight: shape, secrecy, --check, and the MCP status tool.

No browser, no model call, no paid anything: these checks are exactly what runs
when nothing is installed, so that is the state under test.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from jev_driver import preflight as pf
from jev_driver.cli import main, parse_args

ROOT = Path(__file__).resolve().parents[1]

KEY_VARS = ("DECISION_GATE_API_KEY", "TYPESAFE_API_KEY", "OPENROUTER_API_KEY")


pytestmark = pytest.mark.usefixtures("clean_env")


# --- shape -----------------------------------------------------------------


def test_shape_is_fixed_and_json_serializable():
    out = pf.preflight()
    assert set(out) == {"decision_key", "terminal_browser", "package", "ready", "missing", "fixes"}
    assert set(pf.CHECKS) == {"decision_key", "terminal_browser", "package"}
    json.loads(json.dumps(out))  # must survive the MCP content encoding


def test_every_check_is_ok_or_missing_and_agrees_with_ready():
    out = pf.preflight()
    for name in pf.CHECKS:
        assert out[name] in {"ok", "missing"}, name
        assert out[name] == ("ok" if name not in out["missing"] else "missing"), name
    assert out["ready"] is (not out["missing"])
    assert out["missing"] == [name for name in pf.CHECKS if out[name] == "missing"]


def test_fixes_cover_exactly_what_is_missing():
    out = pf.preflight()
    assert set(out["fixes"]) == set(out["missing"])
    assert all(text.strip() for text in out["fixes"].values())
    assert set(pf.FIXES) == set(pf.CHECKS)  # every check has a hint on file


def test_a_fully_provisioned_machine_is_ready(monkeypatch, tmp_path):
    home = tmp_path / "repo"
    (home / "scripts").mkdir(parents=True)
    (home / "scripts" / "drive.py").write_text("# drive\n")
    (home / ".venv").mkdir()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tb = bindir / "terminal-browser"
    tb.write_text("#!/bin/sh\n")
    tb.chmod(0o755)
    monkeypatch.setenv("WWWDRIVE_HOME", str(home))
    monkeypatch.setenv("PATH", str(bindir))  # no uv here; .venv covers python_env
    monkeypatch.setenv("TYPESAFE_API_KEY", "sk-ok")
    out = pf.preflight()
    assert out["ready"] is True
    assert out["missing"] == []
    assert out["fixes"] == {}


# --- secrecy ---------------------------------------------------------------


def test_no_key_value_ever_appears_in_the_output(monkeypatch):
    secret = "sk-or-v1-SUPERSECRET-do-not-leak"
    monkeypatch.setenv("DECISION_GATE_API_KEY", secret)
    blob = json.dumps(pf.preflight())
    assert secret not in blob
    assert "SUPERSECRET" not in blob
    # A key that is present is still only reported as a status.
    assert pf.preflight()["decision_key"] == "ok"


def test_key_in_hermes_env_file_is_detected_without_leaking(monkeypatch, tmp_path):
    hermes = tmp_path / "hermes"
    hermes.mkdir()
    secret = "sk-hermes-SECRET-42"
    (hermes / ".env").write_text(f"# comment\nTYPESAFE_API_KEY={secret}\nOTHER=x\n")
    monkeypatch.setenv("HERMES_HOME", str(hermes))
    out = pf.preflight()
    assert out["decision_key"] == "ok"
    assert secret not in json.dumps(out)


def test_blank_key_counts_as_missing(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "   ")
    assert pf.preflight()["decision_key"] == "missing"


def test_empty_assignment_in_hermes_env_file_counts_as_missing(monkeypatch, tmp_path):
    hermes = tmp_path / "hermes"
    hermes.mkdir()
    (hermes / ".env").write_text('DECISION_GATE_API_KEY=""\n')
    monkeypatch.setenv("HERMES_HOME", str(hermes))
    assert pf.preflight()["decision_key"] == "missing"


def test_no_paths_leaked_into_the_report(monkeypatch, tmp_path):
    """Statuses only: a home directory path is not part of the contract."""
    monkeypatch.setenv("TYPESAFE_API_KEY", "sk-abc")
    out = pf.preflight()
    assert str(tmp_path) not in json.dumps(out)


# --- individual checks -----------------------------------------------------


def test_terminal_browser_found_on_path(monkeypatch, tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tb = bindir / "terminal-browser"
    tb.write_text("#!/bin/sh\n")
    tb.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    assert pf.preflight()["terminal_browser"] == "ok"


def test_terminal_browser_missing_without_path_or_override(monkeypatch):
    monkeypatch.setenv("PATH", str(Path("/nonexistent")))
    assert pf.preflight()["terminal_browser"] == "missing"


def test_terminal_browser_override_must_be_executable(monkeypatch, tmp_path):
    fake = tmp_path / "tb"
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o644)  # present but not executable
    monkeypatch.setenv("TERMINAL_BROWSER", str(fake))
    assert pf.preflight()["terminal_browser"] == "missing"
    fake.chmod(0o755)
    assert pf.preflight()["terminal_browser"] == "ok"


def test_package_missing_without_a_module_or_checkout(monkeypatch, tmp_path):
    """No importable driver and an override that holds no scripts/drive.py."""
    monkeypatch.setenv("WWWDRIVE_HOME", str(tmp_path / "empty"))
    monkeypatch.setattr(pf, "_spec", lambda name: False)
    assert pf.preflight()["package"] == "missing"


def test_package_ok_from_an_installed_wheel(monkeypatch):
    """The release shape: nothing on disk but the installed distribution."""
    monkeypatch.delenv("WWWDRIVE_HOME", raising=False)
    monkeypatch.delenv("JEV_DRIVER_HOME", raising=False)
    monkeypatch.setattr(pf, "_spec", lambda name: True)
    assert pf.preflight()["package"] == "ok"


def test_package_override_must_hold_drive_py(monkeypatch, tmp_path):
    fake = tmp_path / "elsewhere"
    (fake / "scripts").mkdir(parents=True)
    (fake / "scripts" / "drive.py").write_text("# drive\n")
    monkeypatch.setenv("WWWDRIVE_HOME", str(fake))
    assert pf.preflight()["package"] == "ok"


def test_legacy_driver_home_var_still_resolves(monkeypatch, tmp_path):
    """Pre-1.0 configs set JEV_DRIVER_HOME; the 1.0.0 rename keeps reading it."""
    fake = tmp_path / "elsewhere"
    (fake / "scripts").mkdir(parents=True)
    (fake / "scripts" / "drive.py").write_text("# drive\n")
    monkeypatch.setenv("JEV_DRIVER_HOME", str(fake))
    assert pf.driver_home() == fake
    assert pf.preflight()["package"] == "ok"


def test_wwwdrive_home_wins_over_the_legacy_var(monkeypatch, tmp_path):
    new, old = tmp_path / "new", tmp_path / "old"
    for home in (new, old):
        (home / "scripts").mkdir(parents=True)
        (home / "scripts" / "drive.py").write_text("# drive\n")
    monkeypatch.setenv("WWWDRIVE_HOME", str(new))
    monkeypatch.setenv("JEV_DRIVER_HOME", str(old))
    assert pf.driver_home() == new


def test_installed_package_does_not_need_uv_on_path(monkeypatch):
    """A wheel runs under its own interpreter; uv was only a checkout requirement."""
    monkeypatch.delenv("WWWDRIVE_HOME", raising=False)
    monkeypatch.delenv("JEV_DRIVER_HOME", raising=False)
    monkeypatch.setattr(pf, "_spec", lambda name: True)
    monkeypatch.setenv("PATH", str(Path("/nonexistent")))
    assert pf.preflight()["package"] == "ok"


def test_missing_everything_is_not_ready(monkeypatch, tmp_path):
    monkeypatch.setenv("WWWDRIVE_HOME", str(tmp_path / "bare"))
    monkeypatch.setattr(pf, "_spec", lambda name: False)
    out = pf.preflight()
    assert out["ready"] is False
    assert out["missing"] == ["decision_key", "terminal_browser", "package"]
    assert out["package"] == "missing"


# --- cli --check -----------------------------------------------------------


def test_check_needs_no_goal():
    args = parse_args(["--check"])
    assert args.check is True
    assert args.goal is None


def test_goal_is_still_required_without_check():
    with pytest.raises(SystemExit) as exc:
        parse_args([])
    assert exc.value.code == 2


def test_goal_still_required_when_blank():
    with pytest.raises(SystemExit) as exc:
        parse_args(["--goal", "   "])
    assert exc.value.code == 2


def test_check_prints_preflight_json_and_exits_zero(capsys, monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "sk-check")
    assert main(["--check"]) == 0
    out = capsys.readouterr().out
    body = json.loads(out)
    assert body["decision_key"] == "ok"
    assert set(body) == {"decision_key", "terminal_browser", "package", "ready", "missing", "fixes"}
    assert "sk-check" not in out


def test_check_exits_zero_even_when_nothing_is_installed(capsys, monkeypatch):
    monkeypatch.setenv("PATH", str(Path("/nonexistent")))
    monkeypatch.setenv("WWWDRIVE_HOME", str(Path("/nonexistent")))
    assert main(["--check"]) == 0
    body = json.loads(capsys.readouterr().out)
    assert body["ready"] is False
    assert body["missing"]


def test_check_subprocess_is_zero_without_a_goal():
    """End to end through the console entry point: exit 0, one line of JSON."""
    proc = subprocess.run(
        [sys.executable, "-m", "jev_driver.cli", "--check"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    assert len(lines) == 1
    body = json.loads(lines[0])
    assert body["package"] == "ok"
    assert body["ready"] is (not body["missing"])


def test_check_does_not_launch_a_browser(monkeypatch):
    """No spawn, no CDP: --check must not touch the subprocess machinery."""
    import subprocess as sp

    def boom(*a, **kw):  # pragma: no cover - must never run
        raise AssertionError("--check spawned a subprocess")

    monkeypatch.setattr(sp, "Popen", boom)
    monkeypatch.setattr(pf.shutil, "which", lambda name: None)
    assert main(["--check"]) == 0


def test_preflight_env_is_read_at_call_time(monkeypatch):
    """No import-time caching: the same process must see a key appear and vanish."""
    before = dict(os.environ)
    assert pf.preflight()["decision_key"] == "missing"
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-late")
    assert pf.preflight()["decision_key"] == "ok"
    assert pf.KEY_VARS == ("DECISION_GATE_API_KEY", "TYPESAFE_API_KEY", "OPENROUTER_API_KEY")
    monkeypatch.delenv("OPENROUTER_API_KEY")
    assert pf.preflight()["decision_key"] == "missing"  # removal is observed too
    # Reading env must not be a write: a check is safe to run mid-session, and
    # must not normalise, default, or reorder anything the caller set.
    assert set(os.environ) == set(before)
    for var, value in before.items():
        assert os.environ[var] == value, var
