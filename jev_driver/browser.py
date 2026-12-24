"""One attached tab: observe it, check a decision is still current, act on it.

`probe.py` owns fingerprints and the freshness probe, `ops.py` the CDP-level read and
input, `settle.py` navigation and waiting, `hud.py` the overlay.
"""

import json
import time
from pathlib import Path

from .cdp import cdp
from .discover import list_browsers
from .hud import HudPaint
from .ops import _offer_enter, browser_operation
from .probe import PROBE_RETRIES, _probe_expression, _probe_reason, _probe_telemetry, _same_document
from .readiness import page_is_shell
from .runlog import write_event
from .settle import PageSettle, StalePage
from .tabs import remember_owned

READ_STATE = Path(__file__).with_name("snapshot.js").read_text()
MARKER = f"(() => {{ const state={READ_STATE}; return state?.marker ?? null; }})()"


NEW_TAB_WAIT_S = 2.0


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


class Browser(HudPaint, PageSettle):
    HYDRATE_MIN_ACTIONS = 8
    HYDRATE_MAX_ROUNDS = 3
    HYDRATE_SHELL_ROUNDS = 8
    HYDRATE_SLEEP_S = 0.4
    sleep = staticmethod(time.sleep)
    _short_page: str | None = None
    # Why the last fresh() call said no. Written by fresh(), read by act() for telemetry.
    _fresh_reason = None
    # The same call's diagnostic half. Last attempt wins: a probe that ends on
    # "not_actionable" is the one whose numbers explain it.
    _probe_detail: dict = {}

    def __init__(self, tab):
        """Attach to a `tabs.Tab`, and navigate it when the tab says so."""
        self.debug = False
        self._needs_hydrate = True
        self._attach(tab.target_id)
        # A page that failed to load keeps its address in the tab list, so it looks open.
        if tab.navigate or str(self.evaluate("location.href")).startswith("chrome-error:"):
            self._keep_hud_toggle()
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
        self._hud_installed = False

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
                self._needs_hydrate = True
                _detach(old)
                return
            if time.monotonic() >= deadline:
                return
            time.sleep(0.05)

    def call(self, method, **params):
        return cdp(method, session_id=self.session, **params)

    def evaluate(self, expression):
        response = self.call("Runtime.evaluate", expression=expression, returnByValue=True)
        if response.get("exceptionDetails"):
            raise StalePage("Document changed during evaluation")
        return response.get("result", {}).get("value")

    def _read_page(self, screenshot=True):
        if getattr(self, "after_input", None):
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
                return browser_operation(
                    {"operation": "observe", "session": self.session, "screenshot": screenshot}
                )
            except StalePage:
                attempt += 1
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.02 if attempt < 10 else 0.15)

    def _observe_once(self, screenshot=True):
        page = self._read_page(screenshot)
        _offer_enter(page)
        return page

    def _settle_observe(self, screenshot=True):
        prev_len = -1
        page = None
        limit = max(1, int(self.HYDRATE_MAX_ROUNDS))
        rounds = 0
        while rounds < limit:
            rounds += 1
            page = self._observe_once(screenshot)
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

    def observe(self, screenshot=True):
        if getattr(self, "_needs_hydrate", False) and self.HYDRATE_MAX_ROUNDS > 1:
            page = self._settle_observe(screenshot)
            self._needs_hydrate = False
            return page
        return self._observe_once(screenshot)

    def fresh(self, page, action=None, *, reprobe=True):
        kind = (action or {}).get("kind")
        if kind in {"click", "select", "fill"}:
            node = action["node"]
            if type(node) is not int:
                self._fresh_reason = "target_detached"
                return False
            self._fresh_reason = self._probe_target(kind, page, node, reprobe=reprobe)
            return self._fresh_reason == "ok"
        if kind in {"scroll", "wait", "done"}:
            current = self.evaluate("(() => [performance.timeOrigin, location.href])()")
            self._fresh_reason = "ok" if _same_document(page, current) else "target_changed"
            return self._fresh_reason == "ok"
        self._fresh_reason = "ok" if page["marker"] == self.evaluate(MARKER) else "target_changed"
        return self._fresh_reason == "ok"

    def _probe_target(self, kind, page, node, *, reprobe=True) -> str:
        """Probe until actionable (or detached). ``reprobe=False`` skips the settle window."""
        reason = "target_changed"
        attempts = len(PROBE_RETRIES) if reprobe else 0
        for attempt in range(attempts + 1):
            if attempt:
                self.sleep(PROBE_RETRIES[attempt - 1])
            covered = reason == "not_actionable" and kind != "fill"
            current = self.evaluate(_probe_expression(node, uncover=covered))
            self._probe_detail = _probe_telemetry(current)
            reason = _probe_reason(kind, page, node, current)
            if reason in {"ok", "target_detached"}:
                break
        return reason

    def act(self, action, page, text=None, *, reprobe=True):
        """Execute one action after the freshness probe. ``reprobe=False`` probes once."""
        if not self.fresh(page, action, reprobe=reprobe):
            kind = action.get("kind")
            reason = "field_changed" if kind in {"click", "select", "fill"} else "page_changed"
            write_event(
                {
                    "event": "stale",
                    "kind": kind,
                    "label": action.get("label"),
                    "reason": reason,
                    # field_changed/page_changed says which guard failed; this says why the
                    # target was not usable, which is the part worth fixing.
                    "probe_reason": self._fresh_reason,
                    # Which half of `live` went false, so a not_actionable is
                    # attributable (disabled vs. opacity-0 vs. unboxed) instead of
                    # being one opaque word. Absent when the probe carried none.
                    "probe": dict(self._probe_detail) or None,
                    "why": (
                        "The target changed before input."
                        if reason == "field_changed"
                        else "The page changed before input."
                    ),
                }
            )
            message = (
                "Field changed since this decision. Observe again."
                if reason == "field_changed"
                else "Page changed since this decision. Observe again."
            )
            raise StalePage(message)
        if action["kind"] == "wait":
            time.sleep(0.1)
        if action["kind"] == "click":
            self._tabs_before_click = _page_targets()
        result = browser_operation({"operation": "act", "session": self.session, "action": action, "text": text})
        write_event(
            {
                "event": "act",
                "kind": action.get("kind"),
                "label": action.get("label"),
                "via": (result or {}).get("via") if isinstance(result, dict) else action.get("kind"),
                "typed": (text or "")[:80] or None,
                # Coordinates and the hit-test result at dispatch time. A click that
                # reports "page unchanged" is otherwise unattributable: this says
                # where it went and what the page had under that point.
                "dispatch": (result or {}).get("dispatch") if isinstance(result, dict) else None,
            }
        )
        dispatch = result.get("dispatch") if isinstance(result, dict) else None
        self._click_opens_tab = bool(dispatch and dispatch.get("newTab"))
        self.after_input = action if action["kind"] != "wait" else None
        if action["kind"] in {"click", "select", "fill"}:
            self._needs_hydrate = True
        return result

    def close(self):
        # Detach only — closing a TUI tab destroys Electron webContents under PageHost.
        if self.session:
            _detach(self.session)
        self.target = None
        self.session = None
