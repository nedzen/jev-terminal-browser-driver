"""Is the control the model chose still there, unchanged, and reachable? Asked just before acting."""

import hashlib
import json

from .clicks import without_counts

# Pauses before a target counts as gone. Looking at one node again is cheaper than reading the page again.
PROBE_RETRIES = (0.1, 0.2, 0.3)


class StalePage(ValueError):
    """A decision no longer refers to the observed page. `covered`: something lies over its target."""

    def __init__(self, message: str, *, covered: bool = False):
        super().__init__(message)
        self.covered = covered


def fingerprint(state):
    content = {k: state[k] for k in ("url", "text", "actions", "scroll")}
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def probe_js(node: int, *, uncover: bool = False) -> str:
    """Page-side half: [page key, guard, facts about the node], or null in a new document.

    A node outside the window counts as hit: the click scrolls to it and tests again.
    `uncover` first scrolls the node mid-window, out from under a sticky bar.
    """
    move = "e?.scrollIntoView?.({block:'center',inline:'nearest',behavior:'instant'});" if uncover else ""
    return f"""(() => {{
      const c=window.__jevFast, e=c?.nodes.get({node});
      if (!c) return null;
      {move}
      const attached=!!e?.isConnected, r=attached ? e.getBoundingClientRect() : {{width:0,height:0}};
      const x=r.x+r.width/2, y=r.y+r.height/2, boxed=!!(r.width&&r.height);
      const enabled=attached && !e.matches(':disabled') && !e.closest('[aria-disabled="true"],[inert]');
      const inView=x>=0 && y>=0 && x<innerWidth && y<innerHeight;
      return [c.pageKey(), c.guard(e), {{attached, enabled,
        hit:boxed && (!inView || e.contains(c.topAt(x,y))),
        visible:attached && e.checkVisibility({{checkOpacity:true,checkVisibilityCSS:true}}),
        writable:attached && !e.readOnly && e.getAttribute('aria-readonly')!=='true'}}];
    }})()"""


def probe_reason(kind: str, page: dict, node: int, current) -> str:
    """"ok", or why `node` must not be touched: target_changed | target_detached | not_actionable | not_writable."""
    if not current:
        return "target_changed"  # the document that was read is gone
    key, guard, now = current
    typing, stored = kind == "fill", page["page_key"]
    new_document = key[0] != stored[0]
    if key[1] != stored[1] or (new_document and not typing):
        return "target_changed"
    if not now["attached"]:
        return "target_detached"
    # Typing needs a field, not a pointer: one covered by its own label is focused instead.
    # Clicking needs a hit; a control mid-fade is hit-tested again when it is clicked.
    if not now["enabled"] or not (now["visible"] if typing else now["hit"]):
        return "not_actionable"
    if typing and not now["writable"]:
        return "not_writable"
    before = page["guards"].get(str(node))
    if not guard or not before:
        return "target_changed"
    if typing:
        # The same field holding the same text. In a new document the id may be a coincidence,
        # so an empty field proves nothing there.
        same = (guard[0], guard[3]) == (before[0], before[3]) and (not new_document or bool(guard[3]))
    else:
        same = [without_counts(item) for item in guard] == [without_counts(item) for item in before]
    return "ok" if same else "target_changed"
