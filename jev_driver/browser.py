"""One attached tab: navigate it, look at it, check a decision is still current, act on it.

`probe.py` owns the freshness probe, `ops.py` the CDP-level read and input.
"""

import json
import time

from .cdp import cdp
from .discover import list_browsers
from .ops import READ_STATE, perform, read_page
from .probe import PROBE_RETRIES, StalePage, probe_js, probe_reason
from .readiness import page_is_shell
from .runlog import write_event
from .tabs import remember_owned

MARKER = f"(() => {{ const state={READ_STATE}; return state?.marker ?? null; }})()"
NEW_TAB_WAIT_S = 2.0
SETTLE_JS = """(async () => {
  // jev-settle
  const MIN_DWELL = 1200, QUIET = 700, CAP = 10000, STEP = 100;
  const started = performance.now();
  let last = -1;
  let lastResources = -1;
  let lastChange = started;
  while (performance.now() - started < CAP) {
    const len = document.body ? document.body.innerText.length : 0;
    // Text alone is not enough on a cold launch: the shell can hold still while the
    // app is still fetching, so a resource count that moves also resets the quiet.
    let resources = 0;
    try { resources = performance.getEntriesByType('resource').length; } catch (e) {}
    if (len !== last || resources !== lastResources) {
      last = len;
      lastResources = resources;
      lastChange = performance.now();
    }
    const now = performance.now();
    if (len > 0 && now - started >= MIN_DWELL && now - lastChange >= QUIET) break;
    await new Promise((resolve) => setTimeout(resolve, STEP));
  }
  return Math.round(performance.now() - started);
})()"""

# A label in the corner, so the user can see what the driver is doing. Outside <body> and
# deaf to the pointer: the page reads and clicks as if it were not there.
SHOW_JS = """(text => {
  let label = document.getElementById('wwwdrive-label');
  if (!label) {
    label = document.documentElement.appendChild(document.createElement('div'));
    label.id = 'wwwdrive-label';
    label.setAttribute('aria-hidden', 'true');
    label.style.cssText = 'position:fixed;right:12px;bottom:12px;max-width:60vw;padding:4px 10px;overflow:hidden;' +
      'white-space:nowrap;text-overflow:ellipsis;border-radius:8px;background:#0f1319d9;color:#e8edf2;' +
      'font:12px/1.5 system-ui,sans-serif;pointer-events:none;z-index:2147483647';
  }
  label.textContent = 'wwwdrive · ' + text;
})"""


def _page_targets() -> set:
    return {t["targetId"] for t in cdp("Target.getTargets").get("targetInfos") or [] if t.get("type") == "page"}


def _same_browser(target: str, opened: set) -> set:
    """The tabs of `opened` that sit in `target`'s browser. Every pane shares one CDP
    endpoint, so another agent's new tab shows up here too."""
    for browser in list_browsers():
        ids = {tab.get("targetId") for tab in browser.get("tabs") or []}
        if target in ids:
            return opened & ids
    return opened  # an explicit CDP endpoint, which terminal-browser does not list


def _detach(session):
    try:
        cdp("Target.detachFromTarget", sessionId=session)
    except RuntimeError:
        pass


class Browser:
    HYDRATE_MIN_ACTIONS = 8
    HYDRATE_MAX_ROUNDS = 3
    HYDRATE_SHELL_ROUNDS = 8
    HYDRATE_SLEEP_S = 0.4
    sleep = staticmethod(time.sleep)
    debug = False
    after_input: dict | None = None  # the last action, until the page has reacted to it
    _needs_hydrate = True
    _short_page: str | None = None
    _fresh_reason: str | None = None  # why the last fresh() said no

    def __init__(self, tab):
        """Attach to a `tabs.Tab`, and navigate it when the tab says so."""
        self._attach(tab.target_id)
        # A page that failed to load keeps its address in the tab list, so it looks open.
        if tab.navigate or str(self.evaluate("location.href")).startswith("chrome-error:"):
            self._navigate(tab.url)
        self.call("Emulation.setFocusEmulationEnabled", enabled=True)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if self.evaluate("document.readyState") == "complete":
                break
            time.sleep(0.02)

    def _attach(self, target_id):
        self.target = target_id
        self.session = cdp("Target.attachToTarget", targetId=target_id, flatten=True)["sessionId"]

    def _follow_new_tab(self, before, expected):
        """Move to the tab our own click opened. Only a click calls this, so a tab the
        user opens meanwhile is left to them."""
        deadline = time.monotonic() + (NEW_TAB_WAIT_S if expected else 0)
        while True:
            opened = _page_targets() - before
            opened = opened and _same_browser(self.target, opened)
            if opened:
                old, target = self.session, opened.pop()
                self._attach(target)
                remember_owned(target)
                self.call("Emulation.setFocusEmulationEnabled", enabled=True)
                self._settle()
                _detach(old)
                return
            if time.monotonic() >= deadline:
                return
            time.sleep(0.05)

    def _navigate(self, url, timeout=15):
        """Page.navigate returns before the old document is gone. Wait for the new one.

        Then let it settle: `readyState: complete` says the document exists, not that
        the app rendered, so a read fired on that signal samples the shell.

        A load failure arrives in the navigation result (``errorText``), not as a CDP
        error: the tab lands on chrome-error://chromewebdata/ with no title and no
        text, which used to read as a successful empty page after three full settle
        waits. Report the failure instead of sampling the error document.
        """
        try:
            before, href = self.evaluate("[performance.timeOrigin, location.href]")
        except (RuntimeError, StalePage, TypeError, ValueError):
            before, href = None, ""
        if (href or "").split("#")[0] == url.split("#")[0] and "#" in url:
            before = None
        navigation = self.call("Page.navigate", url=url)
        failure = str((navigation or {}).get("errorText") or "")
        if failure:
            raise RuntimeError(f"Navigation failed: {failure}")
        deadline = time.monotonic() + timeout
        while before is not None and time.monotonic() < deadline:
            try:
                if self.evaluate("performance.timeOrigin") != before:
                    break
            except (RuntimeError, StalePage):
                pass
            time.sleep(0.05)
        self._settle()

    def _value_quietly(self, expression, **params):
        """A best-effort in-page read. A document that changes or closes is normal."""
        try:
            response = self.call("Runtime.evaluate", expression=expression, returnByValue=True, **params)
        except (RuntimeError, StalePage):
            return None
        return (response.get("result") or {}).get("value")

    def _settle(self):
        """Bounded wait for the page to stop rendering. Never raises."""
        self._value_quietly(SETTLE_JS, awaitPromise=True)

    def call(self, method, **params):
        return cdp(method, session_id=self.session, **params)

    def evaluate(self, expression):
        response = self.call("Runtime.evaluate", expression=expression, returnByValue=True)
        if response.get("exceptionDetails"):
            raise StalePage("Document changed during evaluation")
        return response.get("result", {}).get("value")

    def _observe_once(self):
        if self.after_input:
            action, self.after_input = self.after_input, None
            try:
                self.call(
                    "Runtime.evaluate",
                    expression="""(action => new Promise(resolve => {
                      const field=window.__jevFast?.nodes.get(action.node);
                      const autocomplete=action.kind==='fill' && field?.getAttribute('role')==='combobox';
                      const overlay=action.kind==='click' && !!(
                        field?.getAttribute('role')==='combobox' ||
                        field?.getAttribute('aria-haspopup') ||
                        /date|depart|return|calendar|picker|check-in|check-out/i.test(String(action.label||''))
                      );
                      let frames=0, stopped=false;
                      const finish=()=>{stopped=true;resolve()};
                      setTimeout(finish, overlay ? 450 : autocomplete ? 200 : 50);
                      const visible=e=>{
                        const r=e.getBoundingClientRect();
                        return r.width && r.height && r.bottom>0 && r.top<innerHeight &&
                          e.checkVisibility({checkOpacity:true,checkVisibilityCSS:true});
                      };
                      const ready=()=>{
                        if (stopped) return;
                        const ids=(field?.getAttribute('aria-controls')||field?.getAttribute('aria-owns')||'')
                          .split(/\\s+/).filter(Boolean);
                        const roots=ids.length ? ids.map(id=>document.getElementById(id)).filter(Boolean) : [document];
                        const options=roots.flatMap(root=>[...root.querySelectorAll('[role="option"]')]);
                        const popups=[...document.querySelectorAll('[role="dialog"],[role="listbox"],[role="grid"]')];
                        if (++frames>=2 && (
                          (!autocomplete && !overlay) ||
                          (autocomplete && options.some(visible)) ||
                          (overlay && (popups.some(visible) || options.some(visible) || frames>=12))
                        )) finish();
                        else requestAnimationFrame(ready);
                      };
                      requestAnimationFrame(ready);
                    }))(""" + json.dumps(action) + ")",
                    awaitPromise=True,
                    returnByValue=True,
                )
            except RuntimeError:
                pass
            if action["kind"] == "click":
                self._follow_new_tab(self._tabs_before_click, self._click_opens_tab)
        # A click can start a full page load. Give the next document time to exist.
        deadline = time.monotonic() + 10
        attempt = 0
        while True:
            try:
                return read_page(self.session)
            except StalePage:
                attempt += 1
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.02 if attempt < 10 else 0.15)

    def _settle_observe(self):
        prev_len = -1
        page = None
        limit = max(1, int(self.HYDRATE_MAX_ROUNDS))
        rounds = 0
        while rounds < limit:
            rounds += 1
            page = self._observe_once()
            text = page.get("text") or ""
            n_actions = len(page.get("actions") or [])
            if page_is_shell(text) and not (self._short_page and page.get("url") == self._short_page):
                limit = max(limit, int(self.HYDRATE_SHELL_ROUNDS))
                if rounds >= limit:
                    # Still only short labels after the full wait: that is the page, not a
                    # loading shell. Do not wait again after every action on it.
                    self._short_page = page.get("url")
                    return page
                prev_len = len(text)
                if self.HYDRATE_SLEEP_S:
                    self.sleep(self.HYDRATE_SLEEP_S)
                continue
            if n_actions >= self.HYDRATE_MIN_ACTIONS and (prev_len < 0 or len(text) <= prev_len):
                return page
            prev_len = len(text)
            if self.HYDRATE_SLEEP_S:
                self.sleep(self.HYDRATE_SLEEP_S)
        return page

    def observe(self):
        if self._needs_hydrate:
            page = self._settle_observe()
            self._needs_hydrate = False
            return page
        return self._observe_once()

    def fresh(self, page, action=None, *, reprobe=True):
        """Does `page` still hold for this action? A pointer target is probed for up to 0.6 s."""
        kind = (action or {}).get("kind")
        if kind in {"click", "select", "fill"}:
            self._fresh_reason = self._probe(kind, page, action["node"], len(PROBE_RETRIES) if reprobe else 0)
        else:
            if kind in {"scroll", "wait", "done"}:
                same = self.evaluate("[performance.timeOrigin, location.href]") == page["page_key"][:2]
            else:
                same = self.evaluate(MARKER) == page["marker"]
            self._fresh_reason = "ok" if same else "target_changed"
        return self._fresh_reason == "ok"

    def _probe(self, kind, page, node, retries) -> str:
        reason = ""
        for attempt in range(retries + 1):
            if attempt:
                self.sleep(PROBE_RETRIES[attempt - 1])
            uncover = reason == "not_actionable" and kind != "fill"
            reason = probe_reason(kind, page, node, self.evaluate(probe_js(node, uncover=uncover)))
            if reason in {"ok", "target_detached"}:
                break
        return reason

    def act(self, action, page, text=None, *, reprobe=True):
        """Execute one action after the freshness probe. ``reprobe=False`` probes once."""
        event = {"kind": action["kind"], "label": action["label"]}
        if not self.fresh(page, action, reprobe=reprobe):
            write_event({"event": "stale", **event, "reason": self._fresh_reason})
            raise StalePage("The target changed since this decision.", covered=self._fresh_reason == "not_actionable")
        if action["kind"] == "wait":
            self.sleep(0.1)
        if action["kind"] == "click":
            self._tabs_before_click = _page_targets()
        sent_to = perform(self.session, action, text)
        write_event({"event": "act", **event, "typed": (text or "")[:80] or None, "dispatch": sent_to})
        self._click_opens_tab = bool(sent_to and sent_to.get("newTab"))
        self.after_input = action if action["kind"] != "wait" else None
        if action["kind"] in {"click", "select", "fill"}:
            self._needs_hydrate = True

    def show(self, text: str) -> None:
        """Tell the user watching what is happening."""
        if self.debug:
            self._value_quietly(f"{SHOW_JS}({json.dumps(text[:120])})")

    def close(self):
        # Detach only — closing a TUI tab destroys Electron webContents under PageHost.
        if self.session:
            _detach(self.session)
        self.target = None
        self.session = None
