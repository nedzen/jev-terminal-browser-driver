"""CDP helper contract: unwrap result, strip Target sessionId, raise RuntimeError."""

from unittest.mock import Mock

import pytest

from jev_driver import cdp as cdp_mod
from jev_driver.browser import browser_operation


def test_target_methods_do_not_carry_session_id(monkeypatch):
    sent = []

    def fake_recv_until(ws, message_id):
        return {"id": message_id, "result": {"targetInfos": []}}

    ws = Mock()
    ws.send = lambda payload: sent.append(payload)
    monkeypatch.setattr(cdp_mod, "_ws", ws)
    monkeypatch.setattr(cdp_mod, "_recv_until", fake_recv_until)
    monkeypatch.setattr(cdp_mod, "_next_id", 0)
    cdp_mod.cdp("Target.getTargets", session_id="should-drop")
    body = __import__("json").loads(sent[0])
    assert "sessionId" not in body
    assert body["method"] == "Target.getTargets"


def test_runtime_methods_keep_session_id(monkeypatch):
    sent = []

    def fake_recv_until(ws, message_id):
        return {"id": message_id, "result": {"result": {"value": "ok"}}}

    ws = Mock()
    ws.send = lambda payload: sent.append(payload)
    monkeypatch.setattr(cdp_mod, "_ws", ws)
    monkeypatch.setattr(cdp_mod, "_recv_until", fake_recv_until)
    monkeypatch.setattr(cdp_mod, "_next_id", 0)
    result = cdp_mod.cdp("Runtime.evaluate", session_id="sess-1", expression="1")
    body = __import__("json").loads(sent[0])
    assert body["sessionId"] == "sess-1"
    assert result == {"result": {"value": "ok"}}


def test_cdp_error_raises_runtime_error(monkeypatch):
    def fake_recv_until(ws, message_id):
        return {"id": message_id, "error": {"message": "Inspect before retrying"}}

    monkeypatch.setattr(cdp_mod, "_ws", Mock(send=Mock()))
    monkeypatch.setattr(cdp_mod, "_recv_until", fake_recv_until)
    monkeypatch.setattr(cdp_mod, "_next_id", 0)
    with pytest.raises(RuntimeError, match="Inspect before retrying"):
        cdp_mod.cdp("Runtime.evaluate", session_id="s", expression="1")


def test_a_closed_socket_is_a_runtime_error_not_a_websocket_exception(monkeypatch):
    """Killing the browser mid-run closed the socket under `_ws.send`. The raw
    WebSocketConnectionClosedException escaped the driver's catch list, so the run
    printed a traceback and the caller saw `status: blocked, error: null`."""
    import websocket

    dead = Mock()
    dead.send = Mock(side_effect=websocket.WebSocketConnectionClosedException("socket is already closed."))
    monkeypatch.setattr(cdp_mod, "_ws", dead)
    monkeypatch.setattr(cdp_mod, "_next_id", 0)

    with pytest.raises(RuntimeError, match="CDP connection lost during Runtime.evaluate"):
        cdp_mod.cdp("Runtime.evaluate", session_id="s", expression="1")


def test_a_dead_socket_on_recv_is_the_same_runtime_error(monkeypatch):
    import websocket

    dead = Mock()
    dead.send = Mock()
    dead.recv = Mock(side_effect=websocket.WebSocketConnectionClosedException("socket is already closed."))
    monkeypatch.setattr(cdp_mod, "_ws", dead)
    monkeypatch.setattr(cdp_mod, "_next_id", 0)

    with pytest.raises(RuntimeError, match="CDP connection lost during recv"):
        cdp_mod.cdp("Runtime.evaluate", session_id="s", expression="1")


def test_select_interrupt_is_runtime_error_not_stale(monkeypatch):
    import jev_driver.ops as ops

    monkeypatch.setattr(
        ops,
        "cdp",
        Mock(return_value={"exceptionDetails": {"text": "Execution context destroyed"}}),
    )
    with pytest.raises(RuntimeError, match="Dropdown execution"):
        browser_operation(
            {
                "operation": "act",
                "session": "test",
                "action": {"id": "e1", "kind": "select", "node": 1, "value": "Design"},
            }
        )


def test_pointer_input_takes_the_overlay_out_of_the_hit_test(monkeypatch):
    """Synthesized input is routed by hit-testing too: a panel left on top would
    swallow the click the driver just decided to send. Turn it off for the dispatch,
    then back on."""
    sent = []

    def fake_cdp(method, session_id=None, **params):
        sent.append((method, params))
        if method == "Runtime.evaluate":
            expression = str(params.get("expression") or "")
            if "jev-debug-hud" in expression:
                return {"result": {"value": True}}
            return {"result": {"value": {"x": 10, "y": 20}}}
        return {}

    monkeypatch.setattr("jev_driver.ops.cdp", fake_cdp)

    result = browser_operation(
        {"operation": "act", "session": "s", "action": {"id": "e1", "kind": "click", "node": 4, "label": "next"}}
    )

    assert result == {"executed": "e1", "via": "pointer"}
    marks = [
        (i, str(params.get("expression") or ""))
        for i, (method, params) in enumerate(sent)
        if method == "Runtime.evaluate"
    ]
    off = next(i for i, expr in marks if "classList.add('jx')" in expr)
    on = next(i for i, expr in marks if "classList.remove('jx')" in expr)
    clicks = [i for i, (method, _params) in enumerate(sent) if method == "Input.dispatchMouseEvent"]
    assert off < clicks[0] and on > clicks[-1], "input was dispatched with the overlay still on top"


def test_a_broken_pipe_is_the_same_runtime_error(monkeypatch):
    """Observed: SIGKILL on the browser made `_ws.send` raise BrokenPipeError, an
    OSError outside the websocket-exception catch. Same traceback, same silent
    `blocked, error: null`."""
    dead = Mock()
    dead.send = Mock(side_effect=BrokenPipeError(32, "Broken pipe"))
    monkeypatch.setattr(cdp_mod, "_ws", dead)
    monkeypatch.setattr(cdp_mod, "_next_id", 0)

    with pytest.raises(RuntimeError, match="CDP connection lost during Runtime.evaluate"):
        cdp_mod.cdp("Runtime.evaluate", session_id="s", expression="1")
