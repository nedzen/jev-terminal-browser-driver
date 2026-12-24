"""The run log, one JSON line per event, and the one place that redacts secrets.

`write_event` never raises. `redact_for_wire` uses the same rules without size caps, for
everything sent to a model.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

LOG_DIR = Path.home() / ".cache" / "wwwdrive"
JSONL_PATH = LOG_DIR / "drive.jsonl"
MAX_STRING, MAX_LIST, MAX_DEPTH = 200, 20, 12
REDACTED = "[redacted]"

# Secret key names (word boundaries keep e.g. input_tokens intact).
_SECRET_KEY_RE = re.compile(
    r"api[-_]?key|private[-_]?key|(?:access|refresh|id|auth|session)[-_]?token|session[-_]?id"
    r"|[a-z0-9]+[-_]?(?:password|secret|token|cookie|credential)\b"
    r"|\b(?:tokens?|pass(?:word|wd)?|pwd|secrets?|auth(?:orization)?|bearers?|cookies?|credentials?)\b",
    re.IGNORECASE,
)
_SECRET_ASSIGN_RE = re.compile(
    r"(?i)\b(?P<k>[\"']?(?:[a-z0-9]+[-_])?"
    r"(?:api[-_]?key|access[-_]?token|refresh[-_]?token|auth[-_]?token|session[-_]?token|session[-_]?id"
    r"|auth(?:orization)?|password|passwd|pwd|secret|token|bearer|cookie)[\"']?)"
    r"\s*[:=]\s*"
    r"(?:\"[^\"]*\"|'[^']*'|(?:bearer|basic|token)\s+)?[^\s,;&)\]}]+"
)
_BEARER_RE = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{6,}")


def _clean(value, key: str = "", depth: int = 0, *, cap: bool):
    """A JSON-safe copy without secrets; `cap` also shortens strings and lists."""
    if _SECRET_KEY_RE.search(key):
        return REDACTED
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if depth >= MAX_DEPTH:
        return "[truncated]"
    if isinstance(value, dict):
        return {str(k): _clean(item, str(k), depth + 1, cap=cap) for k, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_clean(item, key, depth + 1, cap=cap) for item in list(value)[: MAX_LIST if cap else None]]
    text = _SECRET_ASSIGN_RE.sub(lambda m: f"{m.group('k')}={REDACTED}", str(value))
    text = _BEARER_RE.sub(f"\\1 {REDACTED}", text)
    return text[: MAX_STRING - 1] + "…" if cap and len(text) > MAX_STRING else text


def redact_for_wire(value):
    return _clean(value, cap=False)


def write_event(event: dict) -> None:
    try:
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        line = json.dumps({"ts": stamp, **_clean(event, cap=True)}, ensure_ascii=False)
        JSONL_PATH.parent.mkdir(parents=True, exist_ok=True)
        with JSONL_PATH.open("a", encoding="utf-8", errors="replace") as handle:
            handle.write(line + "\n")
    except Exception:  # logging must never cost the user their run
        return
