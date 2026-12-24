"""Read the page without clicking: its text and links, or a caller's script.

Scrolling samples at every step and merges. Feeds like X drop off-screen posts from the
page, so scrolling first and reading once at the end returns only the last screenful.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from .browser import Browser
from .readiness import page_is_shell

MAX_SCROLLS = 60
MAX_CHARS = 60_000  # what one result may put in the caller's context
MAX_LINKS = 80
READ_BUDGET_S = 120
# A field that names its row, such as url, tweet_url, postId or permalink: a post read twice
# has new like counts but one link. Not author_url: many rows share one.
ROW_KEY = re.compile(r"^(?:(?:tweet|post|item|status|story|article|product|perma)[_-]?)?(?:url|href|link|id)$", re.I)

OUTLINE_JS = r"""(() => {
  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim().slice(0, 160);
  const links = [];
  const seen = new Set();
  for (const a of document.querySelectorAll('a[href]')) {
    if (a.closest('[aria-hidden="true"],[data-jev-hud]') || !a.checkVisibility()) continue;
    const text = clean(a.innerText || a.getAttribute('aria-label'));
    if (!text || seen.has(a.href)) continue;
    seen.add(a.href);
    links.push({ text, href: a.href });
  }
  return links;
})()"""
# Two pages only the user can get past. Small models do not notice either: they take the
# signed-out page for the real one, and reload a bot check until the site blocks the account.
USER_NEEDED_JS = r"""(() => {
  const text = document.body?.innerText || '';
  if (text.length < 1500 && /(not a|for) (ro)?bots?\b|you are (a )?human|unusual traffic/i.test(text))
    return 'bot_check';
  const seen = (el) => el.checkVisibility() && !el.closest('[data-jev-hud]');
  if ([...document.querySelectorAll('input[type=password]')].some(seen) ||
      /\/(log-?in|sign-?in)\b/i.test(location.pathname) ||
      [...document.querySelectorAll('a,button')].some((el) =>
        /^(log|sign) ?in$/i.test((el.innerText || '').trim()) && seen(el))) return 'signed_out';
  return null;
})()"""
USER_NEEDED = {
    "bot_check": "The site is checking for bots. Stop here: do not reload it or try another address. Ask the user to "
    "pass the check in this browser, wait for them, then call read without url.",
    "signed_out": "Signed out on this site. Only if the task needs the user's account: ask them to sign in in this "
    "browser, then call read again.",
}
TEXT_JS = "document.body ? document.body.innerText : ''"

# One step down whatever scrolls: the document, or the app's own scroll container. The
# step waits for lazy content, longer at the bottom, where a feed fetches its next page.
SCROLL_JS = r"""(async () => {
  const page = document.scrollingElement || document.documentElement;
  let box = page;
  if (page.scrollHeight <= innerHeight + 40) {
    for (const el of document.querySelectorAll('main,section,div,ul,ol')) {
      if (el.scrollHeight > el.clientHeight + 40 && el.clientHeight > innerHeight / 3 &&
          /auto|scroll/.test(getComputedStyle(el).overflowY) &&
          (box === page || el.scrollHeight > box.scrollHeight)) box = el;
    }
  }
  const before = box.scrollTop, height = box.scrollHeight;
  box.scrollBy({ top: Math.round(box.clientHeight * 0.85), behavior: 'instant' });
  const bottom = () => box.scrollTop + box.clientHeight >= box.scrollHeight - 4;
  const started = performance.now();
  do { await new Promise((r) => setTimeout(r, 350)); }
  while (bottom() && box.scrollHeight === height && performance.now() - started < 2500);
  return box.scrollTop > before + 1 || box.scrollHeight > height;
})()"""

STILL_WORKING_JS = """(async () => {
  const sample = () => [document.readyState,
    document.body ? document.body.textContent.length : 0,
    performance.getEntriesByType('resource').length].join('|');
  const before = sample();
  await new Promise((resolve) => setTimeout(resolve, 200));
  return document.readyState !== 'complete' || before !== sample();
})()"""


class ScriptError(ValueError):
    """The caller's script failed; the message is the page's own."""


def _evaluate(browser, expression: str):
    response = browser.call("Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=True)
    details = response.get("exceptionDetails")
    if details:
        text = (details.get("exception") or {}).get("description") or details.get("text") or "script failed"
        raise ScriptError(str(text)[:500])
    return response.get("result", {}).get("value")


def script_expression(script: str, *, body: bool = False) -> str:
    """The caller's expression, function, or (``body``) statements with a return, as JSON text."""
    script = script.strip().rstrip(";")
    run = f"await (async () => {{ {script}\n }})()" if body else f"await ({script}\n)"
    return (
        f"(async () => {{ let value = {run}; if (typeof value === 'function') value = await value();"
        " return JSON.stringify(value === undefined ? null : value); })()"
    )


def _run_script(browser, script: str):
    try:
        raw = _evaluate(browser, script_expression(script))
    except ScriptError as exc:
        if not str(exc).startswith("SyntaxError"):
            raise
        raw = _evaluate(browser, script_expression(script, body=True))
    return json.loads(raw) if isinstance(raw, str) else None


def _row_key(row) -> str:
    if isinstance(row, dict):
        for name, value in row.items():
            if ROW_KEY.match(name) and isinstance(value, (str, int)) and value:
                return f"{name}:{value}"
    return json.dumps(row, sort_keys=True)


def _is_empty(value) -> bool:
    if isinstance(value, dict):
        return all(item in (None, "", [], {}, 0, False) for item in value.values())
    return value in (None, "", [])


def _unfinished(browser, value) -> bool:
    """True when the sample looks early and the page is still changing."""
    try:
        early = _is_empty(value) or page_is_shell(_evaluate(browser, TEXT_JS))
        return early and _evaluate(browser, STILL_WORKING_JS) is True
    except ValueError:
        return False


def collect(browser, sample, scrolls: int):
    """Sample, scroll, sample again. Lists merge without repeats; anything else, last wins.

    Returns (value, steps scrolled, reached the end).
    """
    value = sample()
    for _attempt in range(2):
        if not _unfinished(browser, value):
            break
        browser._settle()
        value = sample()
    rows = {_row_key(row): row for row in value} if isinstance(value, list) else {}
    deadline = time.monotonic() + READ_BUDGET_S
    steps, at_end = 0, False
    while steps < scrolls and time.monotonic() < deadline:
        if not _evaluate(browser, SCROLL_JS):
            at_end = True
            break
        steps += 1
        value = sample()
        if isinstance(value, list):
            for row in value:
                rows.setdefault(_row_key(row), row)
    return (list(rows.values()) if isinstance(value, list) else value), steps, at_end


def _hud(status: str, tab, script, scrolls: int, detail: str | None = None) -> dict:
    """Overlay payload: a read reports the page it touched, never a decision."""
    what = f"{'script' if script else 'page'}{f', {scrolls} scrolls' if scrolls else ''}"
    return {
        "goal": f"Read the page ({what})", "status": status, "reason": "", "operation": "READ", "confidence": None,
        "why": "A read makes no decision.", "url": tab.url[:180], "step": 1,
        "steps": [{"n": 1, "op": "read", "label": tab.url[:60], "changed": None, "text": detail}],
    }


def _save(path: str, data) -> str:
    """Write the full result where the caller asked. Returns the path."""
    target = Path(path).expanduser()
    if not target.is_absolute() or target.suffix != ".json":
        raise ValueError("save_to must be an absolute path ending in .json")
    if not target.parent.is_dir():
        raise ValueError(f"save_to: the folder {target.parent} does not exist")
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(target)


def read_tab(tab, script: str | None, scrolls: int, *, save_to: str | None = None, debug: bool = False) -> dict:
    """Read one tab and return the caller's result."""
    script = (script or "").strip()
    browser = Browser(tab)
    browser.debug = debug
    try:
        browser.paint_hud(_hud("reading", tab, script, scrolls))
        result = _read(browser, script, scrolls, save_to)
        browser.paint_hud(_hud("read", tab, script, scrolls, str(result.get("count") or "")))
        return result
    finally:
        browser.close()


def _read(browser, script: str, scrolls: int, save_to: str | None) -> dict:
    try:
        sample = (lambda: _run_script(browser, script)) if script else (lambda: _evaluate(browser, OUTLINE_JS) or [])
        value, steps, at_end = collect(browser, sample, scrolls)
    except ScriptError as exc:
        return {"status": "error", "error": f"Your script failed: {exc}"}
    page = json.loads(_evaluate(browser, "JSON.stringify({url: location.href, title: document.title})"))
    result = {"status": "ok", **page}
    if note := USER_NEEDED.get(_evaluate(browser, USER_NEEDED_JS)):
        result["note"] = note
    if scrolls:
        result.update(scrolled=steps, at_end=at_end)
    if script:
        data = value
    else:
        text = _evaluate(browser, TEXT_JS) or ""
        data = {"text": text[: MAX_CHARS // 4], "links": value[:MAX_LINKS]}
        if len(text) > MAX_CHARS // 4:
            result["text_cut_from"] = len(text)
    if isinstance(data, list):
        result["count"] = len(data)
    if save_to:
        result["saved_to"] = _save(save_to, data)
        if isinstance(data, list):
            result["sample"] = data[:2]
        return result
    size = len(json.dumps(data, ensure_ascii=False))
    if size > MAX_CHARS:
        return {
            **result, "status": "error",
            "error": f"The result is {size:,} characters, over the {MAX_CHARS:,} limit. "
            "Pass save_to to write it to a file, or return fewer fields.",
        }
    return {**result, **data} if not script else {**result, "data": data}
