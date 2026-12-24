"""CDP-level input and page read: `read_page` looks, `perform` clicks, types, scrolls."""

import json
import sys
from pathlib import Path

from .cdp import cdp
from .probe import StalePage, fingerprint

READ_STATE = Path(__file__).with_name("snapshot.js").read_text()


def _offer_enter(page: dict) -> None:
    """Offer Enter when a field holds text, or for a search box, where it can only search."""
    if any(
        a["kind"] == "fill" and (str(a.get("value") or "").strip() or a.get("role") == "searchbox")
        for a in page["actions"]
    ):
        page["actions"].append({"id": "press_enter", "kind": "enter", "label": "Press Enter"})


def _insert_fill(call, text: str) -> None:
    modifier = 4 if sys.platform == "darwin" else 2
    call(
        "Input.dispatchKeyEvent",
        type="keyDown",
        key="a",
        code="KeyA",
        modifiers=modifier,
        commands=["selectAll"],
    )
    call(
        "Input.dispatchKeyEvent",
        type="keyUp",
        key="a",
        code="KeyA",
        modifiers=modifier,
    )
    call("Input.insertText", text=text)


def _focus_covered_field(evaluate, action) -> bool:
    """Focus a fill target the hit-test could not click. The field is often covered by its own label."""
    try:
        focused = evaluate(
            """(action => {
              const e=window.__jevFast?.nodes.get(action.node);
              if (!e?.isConnected || e.matches(':disabled') || e.closest('[aria-disabled="true"],[inert]')) return null;
              if (e.readOnly || e.getAttribute('aria-readonly')==='true') return null;
              e.focus();
              return true;
            })("""
            + json.dumps(action)
            + ")"
        )
    except StalePage:
        return False
    return focused is True


def _calls(session: str, interrupted: Exception):
    def call(method, **params):
        return cdp(method, session_id=session, **params)

    def evaluate(expression):
        result = call("Runtime.evaluate", expression=expression, returnByValue=True)
        if result.get("exceptionDetails"):
            raise interrupted
        return result.get("result", {}).get("value")

    return call, evaluate


def read_page(session: str) -> dict:
    _call, evaluate = _calls(session, StalePage("Document changed during evaluation"))
    page = evaluate(READ_STATE)
    if page is None:
        raise StalePage("Document is navigating")
    page["fingerprint"] = fingerprint(page)
    _offer_enter(page)
    return page


def perform(session: str, action: dict, text: str | None = None) -> dict | None:
    """Carry out one action. For a pointer action, returns where it went (for the run log)."""
    kind = action["kind"]
    interrupted = (
        RuntimeError("Dropdown execution was interrupted; inspect before retrying.")
        if kind == "select" else StalePage("Document changed during evaluation")
    )
    call, evaluate = _calls(session, interrupted)
    if kind == "wait":
        return None
    if kind == "enter":
        for event in ({"type": "keyDown", "text": "\r"}, {"type": "keyUp"}):  # without text a plain form ignores it
            call("Input.dispatchKeyEvent", **event, key="Enter", code="Enter", windowsVirtualKeyCode=13,
                 nativeVirtualKeyCode=13)
        return None
    if kind == "scroll":
        size = evaluate("({h: innerHeight, w: innerWidth, pane: window.__jevFast?.pane?.()?.clientHeight})") or {}
        height, width = size.get("h") or 700, size.get("w") or 1100
        step = int(min(height, size.get("pane") or height) * 0.8)  # never past unseen content
        call("Input.dispatchMouseEvent", type="mouseWheel", x=width / 2, y=height / 2, deltaX=0,
             deltaY=step if action["delta"] > 0 else -step)
        return None
    target = evaluate("""(action => {
      const e=window.__jevFast?.nodes.get(action.node);
      if (!e?.isConnected || e.matches(':disabled') || e.closest('[aria-disabled="true"],[inert]') ||
          !e.checkVisibility({checkOpacity:true,checkVisibilityCSS:true})) return null;
      if (action.kind==='fill' && (e.readOnly || e.getAttribute('aria-readonly')==='true')) return null;
      let x=0, y=0, top=null;
      const hit=()=>{
        const r=e.getBoundingClientRect();
        x=r.x+r.width/2; y=r.y+r.height/2;
        top=window.__jevFast.topAt(x,y);
        return r.width && r.height && x>=0 && y>=0 && x<innerWidth && y<innerHeight &&
          !!top && e.contains(top);
      };
      if (!hit()) {
        e.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'});
        if (!hit()) return null;
      }
      if (action.kind==='select') {
        if (e.tagName!=='SELECT' || ![...e.options].some(o=>o.value===action.value &&
            !o.disabled && !o.closest('optgroup[disabled]'))) return null;
        e.value=action.value;
        e.dispatchEvent(new Event('input',{bubbles:true}));
        e.dispatchEvent(new Event('change',{bubbles:true}));
      }
      // Dispatch-time facts for the run log: the coordinates actually used and
      // what the browser's hit test would route input to at that point. A click
      // reported "page unchanged" cannot be diagnosed without them.
      const anchor=top&&top.closest?top.closest('a'):null;
      return {x,y,dispatch:{x:Math.round(x),y:Math.round(y),
        scroll:{x:Math.round(scrollX),y:Math.round(scrollY)},
        top:top?{tag:top.tagName,label:(top.innerText||'').replace(/\\s+/g,' ').trim().slice(0,60),
          href:anchor?anchor.href:null}:null,
        newTab:!!anchor&&anchor.target==='_blank'}};
    })(""" + json.dumps(action) + ")")
    if target is None:
        if kind == "select":
            raise RuntimeError("Dropdown execution was not confirmed; inspect before retrying.")
        if kind == "fill" and _focus_covered_field(evaluate, action):
            _insert_fill(call, text or "")
            return None
        raise StalePage("Target changed or is covered. Observe again.", covered=True)
    if kind != "select":
        for event in ("mousePressed", "mouseReleased"):
            call("Input.dispatchMouseEvent", type=event, x=target["x"], y=target["y"], button="left", clickCount=1)
        if kind == "fill":
            _insert_fill(call, text or "")
    return target["dispatch"]
