"""MCP stdio server: `drive` and `read` for any agent that speaks MCP.

One call runs at a time, on a worker thread. The main thread keeps reading stdin, so a
ping is answered, a cancel stops the clicking at once, and a client that goes away takes
its running call with it.
"""

import json
import os
import queue
import sys
import threading

from . import __version__
from .read import MAX_SCROLLS
from .runlog import write_event
from .runner import DEFAULT_STEPS, MAX_DRIVE_STEPS, Call

SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05", "2024-10-07")
PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL_ERROR = -32700, -32600, -32601, -32602, -32603
PROGRESS_EVERY_S = 10

INSTRUCTIONS = (
    "wwwdrive controls a real browser the user can see next to you, signed in with their accounts. "
    "Use it for any website task. It opens by itself in the right place: do not open a browser, a pane or a "
    "terminal yourself, and do not check whether the terminal is supported. "
    "To look at or collect anything, call read. To click or type, call drive. "
    "If a site needs a login, a captcha or a payment, ask the user to do it in that browser, wait for them, "
    "then call again without url."
)

URL = {"type": "string", "description": "Page to open. Omit to use the page that is showing now."}
TOOLS = [
    {
        "name": "drive",
        "description": (
            "Click, type, select and scroll in the visible browser until a goal is done. "
            "Give the whole task in one goal, with how to tell it is finished, for example "
            "'Search for \\'string trimmer\\' and open that article; done when the article shows'. "
            "Put text to type in quotes. Do not call it once per click. It does not return data: use read for that. "
            "The result has status, page_text, and next, which says what to do now."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["goal"],
            "properties": {
                "goal": {"type": "string", "description": "The whole task, and how to tell it is done."},
                "url": URL,
                "max_steps": {
                    "type": "integer", "default": DEFAULT_STEPS, "minimum": 1, "maximum": MAX_DRIVE_STEPS,
                    "description": "Most actions to take.",
                },
            },
        },
    },
    {
        "name": "read",
        "description": (
            "Read the visible browser without clicking. With only url, returns the page's text and links. "
            "To collect structured data, pass script: JavaScript that returns a list, for example "
            "[...document.querySelectorAll('li')].map(a => ({url: a.querySelector('a')?.href, text: a.innerText})). "
            "For long or endless pages also pass scrolls: the script runs again after each scroll and the lists are "
            "merged without repeats (rows are matched by their url or id field). "
            "at_end false means there is more: call again without url to continue from there. "
            "Pass save_to to write the full result to a file instead of returning it."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": URL,
                "script": {"type": "string", "description": "JavaScript expression or function. Omit for text."},
                "scrolls": {
                    "type": "integer", "default": 0, "minimum": 0, "maximum": MAX_SCROLLS,
                    "description": "Screens to scroll down while reading.",
                },
                "save_to": {"type": "string", "description": "Absolute path of a .json file to write the result to."},
            },
        },
    },
]


def debug_default() -> bool:
    """The status label is on unless WWWDRIVE_DEBUG=0."""
    return os.environ.get("WWWDRIVE_DEBUG", "").strip().lower() not in {"0", "false", "no"}


def _error(msg_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _result(msg_id, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


class Server:
    def __init__(self, stdin=None, stdout=None, call_factory=Call):
        self._in = stdin or sys.stdin
        self._out = stdout or sys.stdout
        self._new_call = call_factory
        self._write = threading.Lock()
        self._jobs: queue.Queue = queue.Queue()
        self._calls: dict = {}  # request id -> Call, queued or running

    def send(self, message: dict) -> None:
        line = json.dumps(message, ensure_ascii=False)
        with self._write:
            try:
                self._out.write(line + "\n")
                self._out.flush()
            except (OSError, ValueError):
                return  # the client is gone; stdin will say so too

    def handle(self, msg) -> dict | None:
        """Answer one message, or queue it. None means there is nothing to send yet."""
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return _error(None, INVALID_REQUEST, "invalid request")
        method, msg_id = msg.get("method"), msg.get("id")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        if msg_id is None:
            if method == "notifications/cancelled" and (call := self._calls.get(params.get("requestId"))):
                call.cancel()
            return None
        if method == "initialize":
            asked = params.get("protocolVersion")
            return _result(msg_id, {
                "protocolVersion": asked if asked in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "wwwdrive", "version": __version__},
                "instructions": INSTRUCTIONS,
            })
        if method == "ping":
            return _result(msg_id, {})
        if method == "tools/list":
            return _result(msg_id, {"tools": TOOLS})
        if method != "tools/call":
            return _error(msg_id, METHOD_NOT_FOUND, f"unknown method: {method}")
        name, arguments = params.get("name"), params.get("arguments") or {}
        if name not in {tool["name"] for tool in TOOLS}:
            return _error(msg_id, INVALID_PARAMS, f"unknown tool: {name}")
        if not isinstance(arguments, dict):
            return _error(msg_id, INVALID_PARAMS, "arguments must be an object")
        call = self._calls[msg_id] = self._new_call(debug_default())
        meta = params.get("_meta")
        self._jobs.put((msg_id, call, name, arguments, meta.get("progressToken") if isinstance(meta, dict) else None))
        return None

    def _run_job(self, msg_id, call, name: str, arguments: dict, token) -> None:
        finished = threading.Event()
        if token is not None:
            threading.Thread(target=self._progress, args=(token, finished), daemon=True).start()
        try:
            if call.cancelled:
                return
            result = getattr(call, name)(arguments)
            text = json.dumps(result, ensure_ascii=False)
            reply = _result(
                msg_id, {"content": [{"type": "text", "text": text}], "isError": result.get("status") == "error"}
            )
        except Exception as exc:  # a fault of ours must not take the server down
            # The class only: a message can carry a URL with a key in it.
            write_event({"event": "handler", "tool": name, "error": f"unhandled {type(exc).__name__}"})
            reply = _error(msg_id, INTERNAL_ERROR, "internal error")
        finally:
            finished.set()
            self._calls.pop(msg_id, None)
        if not call.cancelled:  # MCP: a cancelled request gets no response
            self.send(reply)

    def _progress(self, token, finished: threading.Event) -> None:
        """Keep clients that time out on silence waiting while a long call works."""
        count = 0
        while not finished.wait(PROGRESS_EVERY_S):
            count += 1
            params = {"progressToken": token, "progress": count, "message": "working in the browser"}
            self.send({"jsonrpc": "2.0", "method": "notifications/progress", "params": params})

    def _work(self) -> None:
        while (job := self._jobs.get()) is not None:
            self._run_job(*job)

    def serve(self) -> int:
        worker = threading.Thread(target=self._work, daemon=True)
        worker.start()
        try:
            for line in self._in:
                if not line.strip():
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    self.send(_error(None, PARSE_ERROR, "parse error"))
                    continue
                reply = self.handle(msg)
                if reply is not None:
                    self.send(reply)
        except KeyboardInterrupt:
            return 130
        finally:
            for call in list(self._calls.values()):
                call.cancel()
            self._jobs.put(None)
            worker.join(timeout=5)
        return 0


def main() -> int:
    return Server().serve()


if __name__ == "__main__":
    sys.exit(main())
