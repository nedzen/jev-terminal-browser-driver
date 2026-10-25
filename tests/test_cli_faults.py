"""A dead CDP endpoint is a blocked result, not a traceback.

`cdp.connect` reports a lost socket as RuntimeError and both CLIs promise to
answer (ValueError, RuntimeError, TimeoutError) with the blocked JSON shape. The
calls to `connect()` used to sit outside that handler, so a browser that died
between discovery and attach, or a `--background --cdp` URL with no /json/version,
escaped as a raw traceback and the caller saw "driver failed with no output".

No browser, no model call: discovery and connect are both doubles.
"""

import json
from types import SimpleNamespace

from jev_driver import cli, read_cli

FOUND = SimpleNamespace(ws_url="ws://127.0.0.1:9/devtools/browser/x", source="explicit", auto_launched=False)


def _dead_connect(_url):
    raise RuntimeError("CDP connection lost during connect (ConnectionRefusedError)")


def test_a_dead_endpoint_in_a_read_is_blocked_json_not_a_traceback(monkeypatch, capsys):
    monkeypatch.setattr(read_cli, "discover", lambda **kw: FOUND)
    monkeypatch.setattr(read_cli, "connect", _dead_connect)

    code = read_cli.main(["--url", "https://example.test/"])

    assert code == 1
    out = json.loads(capsys.readouterr().out.strip())
    assert out["success"] is False
    assert out["status"] == "blocked"
    assert "CDP connection lost" in out["error"]


def test_a_dead_endpoint_in_a_drive_is_blocked_json_not_a_traceback(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_discover_browser", lambda *_a, **_k: FOUND)
    monkeypatch.setattr(cli, "connect", _dead_connect)
    monkeypatch.setattr(cli, "write_event", lambda *_a, **_k: None)

    code = cli.main(["--goal", "Open the page", "--url", "https://example.test/"])

    assert code == 1
    err = json.loads(capsys.readouterr().err.strip())
    assert err["status"] == "blocked"
    assert "CDP connection lost" in err["error"]


def test_an_unroutable_explicit_cdp_url_is_a_refusal_not_a_crash(monkeypatch, capsys):
    """normalize_cdp_url raises RuntimeError before a tab exists; discovery is real."""
    monkeypatch.setattr(cli, "discover", lambda **kw: (_ for _ in ()).throw(RuntimeError("Empty CDP URL")))

    code = cli.main(["--goal", "Open the page", "--background", "--cdp", ""])

    assert code == 1
    assert "Empty CDP URL" in capsys.readouterr().err
