"""Minimal websocket CDP client: one connection per process."""

from __future__ import annotations

import json
import threading

import websocket

_lock = threading.Lock()
_ws = None
_next_id = 0


def _send_locked(method, session_id=None, **params) -> dict:
    global _next_id
    if method.startswith("Target."):
        session_id = None
    _next_id += 1
    message_id = _next_id
    payload = {"id": message_id, "method": method, "params": params}
    if session_id:
        payload["sessionId"] = session_id
    try:
        _ws.send(json.dumps(payload))
    except (websocket.WebSocketException, OSError) as exc:
        # A killed browser surfaces as either: a closed websocket or a broken pipe
        # (BrokenPipeError is an OSError, and escaped the narrower catch).
        raise _connection_fault(method, exc) from None
    return _recv_until(_ws, message_id)


def _connection_fault(method: str, exc: BaseException) -> RuntimeError:
    """The browser went away. One error type, so the driver reports instead of crashing.

    `drive` and `read` catch (ValueError, RuntimeError, TimeoutError) and answer with a
    blocked result. A raw websocket exception is outside that contract: killing the
    browser mid-run used to print a traceback and leave the caller with
    `status: blocked, error: null`, which read like the goal had simply failed.
    """
    return RuntimeError(f"CDP connection lost during {method} ({type(exc).__name__})")


def connect(url: str) -> None:
    """Open this process's one CDP connection. A second call is a no-op."""
    global _ws
    with _lock:
        if _ws is None:
            try:
                _ws = websocket.create_connection(url, timeout=30, suppress_origin=True)
            except (websocket.WebSocketException, OSError) as exc:
                raise _connection_fault("connect", exc) from None


def _recv_until(ws, message_id: int) -> dict:
    while True:
        try:
            raw = ws.recv()
        except (websocket.WebSocketException, OSError) as exc:
            raise _connection_fault("recv", exc) from None
        msg = json.loads(raw)
        if msg.get("id") == message_id:
            return msg


def cdp(method, session_id=None, **params):
    """Raw CDP. Returns the unwrapped result dict. Target.* never carries sessionId."""
    if _ws is None:
        raise RuntimeError("CDP is not connected")
    with _lock:
        reply = _send_locked(method, session_id=session_id, **params)
    if reply.get("error"):
        err = reply["error"]
        message = err.get("message", err) if isinstance(err, dict) else err
        raise RuntimeError(f"CDP {method} failed: {message}") from None
    return reply.get("result", {})
