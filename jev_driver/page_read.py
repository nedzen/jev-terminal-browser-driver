"""In-page outline and caller script. Not the Jev click loop."""

from __future__ import annotations

import json

from .readiness import page_is_shell

MAX_SCROLLS = 15
MAX_RESULT = 80_000

OUTLINE_JS = r"""
(() => {
  const skip = (el) => !!el.closest('[aria-hidden="true"],[data-jev-hud]');
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    const s = getComputedStyle(el);
    return s.visibility !== 'hidden' && s.display !== 'none';
  };
  const textOf = (el) => (el.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 180);
  const rows = [];
  for (const el of document.querySelectorAll('article, [role="article"], h1, h2, h3, time, a[href]')) {
    if (skip(el) || !visible(el)) continue;
    const text = textOf(el);
    if (!text) continue;
    const link = el.tagName === 'A' ? el.href : (el.querySelector('a[href]') || {}).href || '';
    rows.push({ tag: el.tagName.toLowerCase(), role: el.getAttribute('role') || '', text, href: link || '' });
    if (rows.length >= 60) break;
  }
  return { url: location.href, title: document.title, outline: rows };
})()
"""


def clamp_scrolls(value) -> int:
    try:
        scrolls = int(value or 0)
    except (TypeError, ValueError):
        scrolls = 0
    return max(0, min(scrolls, MAX_SCROLLS))


READ_HUD_WHY = "A read makes no decision: this panel reports the page a read touched, not a choice."


def read_hud_payload(
    *, url: str = "", script: str | None, scrolls: int, status: str = "reading", detail: str | None = None,
    reason: str | None = None,
) -> dict:
    """Overlay payload for one read: the page it touched, never a decision.

    The panel used to freeze on the last drive while reads ran behind it. A read is
    still not a decision, so the decision fields stay empty and `why` says so — but
    the panel moves, which is what a human watching it needs.
    """
    what = "script" if script else "outline"
    n = clamp_scrolls(scrolls)
    work = f"{what}, {n} scroll{'s' if n != 1 else ''}" if n else what
    return {
        "goal": f"Read the page ({work})",
        "status": status,
        "reason": reason or "",
        "operation": "READ",
        "confidence": None,
        "why": READ_HUD_WHY,
        "steps": [{"n": 1, "op": "read", "label": (url or what)[:60], "changed": None, "text": detail}],
        "url": (url or "")[:180],
        "step": 1,
    }


def read_hud_detail(result: dict) -> str | None:
    """One short line about what the read returned, for the panel's step row."""
    if not isinstance(result, dict):
        return None
    if result.get("error"):
        return str(result["error"])[:40]
    outline = result.get("outline")
    if isinstance(outline, list):
        return f"{len(outline)} rows"
    return "value returned" if result.get("success") else None


def read_expression(script: str | None, scrolls: int, *, as_expression: bool = False) -> str:
    """Page read expression: scroll, then outline or caller script."""
    n = clamp_scrolls(scrolls)
    scroll = (
        f"for (let i = 0; i < {n}; i++) {{"
        " window.scrollBy(0, Math.round((window.innerHeight || 800) * 0.85));"
        " await new Promise((r) => setTimeout(r, 350)); }"
    )
    body = (script or "").strip().rstrip(";")
    if not body:
        return f"(async () => {{ {scroll} return {OUTLINE_JS.strip()}; }})()"
    run = f"await ({body}\n)" if as_expression else f"await (async () => {{ {body}\n }})()"
    return (
        f"(async () => {{ {scroll} let value = {run};"
        " if (typeof value === 'function') value = await value();"
        f" const text = JSON.stringify(value);"
        f" if (text == null) return {{ error: 'script returned undefined' }};"
        f" if (text.length > {MAX_RESULT}) return {{ truncated: true, length: text.length,"
        f" limit: {MAX_RESULT}, json: text.slice(0, {MAX_RESULT}) }};"
        f" return {{ json: text }}; }})()"
    )


def evaluate_async(browser, expression: str):
    response = browser.call(
        "Runtime.evaluate",
        expression=expression,
        returnByValue=True,
        awaitPromise=True,
    )
    details = response.get("exceptionDetails") or {}
    if details:
        text = ((details.get("exception") or {}).get("description")) or details.get("text") or "script failed"
        return {"error": str(text)[:500]}
    return response.get("result", {}).get("value")


def _is_empty_read(result: dict) -> bool:
    """True when a successful read came back with nothing in it.

    Deliberately not applied to errors: a broken script is an answer, and retrying
    it would turn a real fault into a slow one.
    """
    if not result.get("success"):
        return False
    if "outline" in result:
        return not result.get("outline")
    data = result.get("data")
    if data is None or data == "":
        return True
    if isinstance(data, (dict, list)):
        if not data:
            return True
        if isinstance(data, dict):
            return not any(value not in (None, "", [], {}, 0, False) for value in data.values())
    return False


def _page_still_a_shell(browser) -> bool:
    """The drive loop's own shell test, applied to the page a read just sampled."""
    try:
        text = browser.evaluate("document.body ? document.body.innerText : ''") or ""
    except Exception:
        return False
    return page_is_shell(text)


# Two samples 200ms apart: is the document still arriving, or is this the page?
STILL_WORKING_JS = """(async () => {
  // jev-working
  const sample = () => [document.readyState,
    document.body ? document.body.textContent.length : 0,
    (performance.getEntriesByType('resource') || []).length];
  const before = sample();
  await new Promise((resolve) => setTimeout(resolve, 200));
  const after = sample();
  return before[0] !== 'complete' || before.join('|') !== after.join('|');
})()"""


def _page_still_working(browser) -> bool:
    """True when the page is still changing, so one more settle could find content.

    An empty answer from a finished document — a 404 with no body, a PDF viewer, a
    script that found no rows — is not a slow page: settling on it costs the full
    10s cap and returns the same nothing, twice. Look again only when something moved.

    Unknown is not evidence of a finished page, so a probe that fails looks again.
    """
    try:
        response = browser.call(
            "Runtime.evaluate", expression=STILL_WORKING_JS, returnByValue=True, awaitPromise=True
        )
    except Exception:
        return True
    return (response or {}).get("result", {}).get("value") is True


def read_page(browser, script: str | None, scrolls: int) -> dict:
    """Read the page, refusing to accept a shell as the answer.

    Two ways a read lands early: a client-side route change (a click) and a cold
    launch, where the shell can hold still for longer than the settle wait. Both look
    like a successful read that returned nothing, so settle and look again — bounded,
    and only while the page still looks unrendered.
    """
    result = _read_once(browser, script, scrolls)
    settle = getattr(browser, "_settle", None)
    for _attempt in range(2):
        if not callable(settle) or not (_is_empty_read(result) or _page_still_a_shell(browser)):
            break
        if not _page_still_working(browser):
            break
        settle()
        result = _read_once(browser, script, scrolls)
    return result


def _read_once(browser, script: str | None, scrolls: int) -> dict:
    if (script or "").strip():
        value = evaluate_async(browser, read_expression(script, scrolls, as_expression=True))
        if isinstance(value, dict) and str(value.get("error") or "").startswith("SyntaxError"):
            value = evaluate_async(browser, read_expression(script, scrolls))
    else:
        value = evaluate_async(browser, read_expression(script, scrolls))
    url = ""
    try:
        url = browser.evaluate("location.href") or ""
    except Exception:
        url = ""
    if not isinstance(value, dict):
        return {"success": False, "url": url, "error": "page returned no object"}
    if value.get("error"):
        return {"success": False, "url": url, "error": value["error"]}
    if "outline" in value:
        return {
            "success": True,
            "url": value.get("url") or url,
            "title": value.get("title") or "",
            "outline": value.get("outline") or [],
        }
    if value.get("truncated"):
        # The envelope carries a prefix of the JSON text, which cannot be parsed. Say
        # "too big", not "not JSON": the caller's script was fine and the fix is a
        # narrower script. This path used to answer `script result was not JSON`.
        length = value.get("length")
        limit = value.get("limit") or MAX_RESULT
        size = f"{length:,} characters" if isinstance(length, int) else "more than the cap allows"
        return {
            "success": False,
            "url": url,
            "truncated": True,
            "error": (
                f"script returned {size}, over the {limit:,}-character read cap; "
                "narrow the script (the value was cut, so it cannot be parsed)"
            ),
        }
    raw = value.get("json")
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        return {"success": False, "url": url, "error": "script result was not JSON"}
    return {"success": True, "url": url, "data": data}
