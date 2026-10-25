"""The probe's JavaScript, executed against a stub DOM under node.

The Python verdict over recorded probe payloads lives in test_freshness.py. These
run the driver's own expression, so a hit-test that quietly stops being a hit-test
fails here instead of in a live browser.
"""

import json
import shutil
import subprocess

import pytest

from jev_driver.browser import _probe_expression

KEY = [1.0, "https://x.com/home", 0, 0, 1200, 800, [[4, ""]]]
GUARD = [7, "button", "8933 Likes. Like", None, None, None, None, False, None, None, None, None, "/p/1", "@a · 2m"]


# --- the probe JS, executed against a stub DOM ---------------------------------------------


HARNESS = """
const fs = require('fs');
const expression = fs.readFileSync(process.argv[2], 'utf8');
const spec = JSON.parse(process.argv[3]);
function makeElement(s, children) {
  const self = {
    isConnected: s.connected !== false,
    matches: (sel) => sel === ':disabled' && !!s.disabled,
    closest: (sel) => {
      const blocked = (sel.includes('inert') && s.inert) || (sel.includes('aria-disabled') && s.ariaDisabled);
      return blocked ? {} : null;
    },
    checkVisibility: () => s.visible !== false,
    readOnly: !!s.readOnly,
    getAttribute: (name) => (s.attributes || {})[name] !== undefined ? s.attributes[name] : null,
    contains: (other) => other === self || (children || []).includes(other),
    getBoundingClientRect: () => s.rect || {x: 0, y: 0, width: 0, height: 0},
  };
  return self;
}
// elementsFromPoint answers the hit stack at the point, topmost first: normally the node
// itself or something inside it (an icon or an svg inside the button the driver clicked),
// a page overlay when the target is covered, and the debug panel when it floats over it.
const child = spec.hitChild ? makeElement(spec.hitChild, null) : null;
const el = spec.omitNode ? null : makeElement(spec.element || {}, child ? [child] : null);
const hud = {tagName: 'JEV-DEBUG-HUD', closest: (sel) => (sel === '[data-jev-hud]' ? hud : null)};
const stack = [];
if (spec.hud) stack.push(hud);
if (spec.covered) stack.push({tagName: 'OVERLAY'});
if (child || el) stack.push(child || el);
globalThis.innerWidth = 1200;
globalThis.innerHeight = 800;
globalThis.document = {
  elementsFromPoint: () => stack,
  elementFromPoint: () => stack[0] || null,
};
globalThis.window = spec.noCache ? {} : {
  __jevFast: {
    nodes: new Map([[spec.node === undefined ? 7 : spec.node, el]]),
    guard: (e) => (e && e.isConnected && e.checkVisibility() ? spec.guard : null),
    pageKey: () => spec.pageKey,
    topAt: (x, y) => stack.find((n) => n && !(n.closest && n.closest('[data-jev-hud]'))) || null,
  },
};
process.stdout.write(JSON.stringify(eval(expression)));
"""


def run_probe(tmp_path, spec):
    node = shutil.which("node")
    probe_path = tmp_path / "probe.js"
    probe_path.write_text(_probe_expression(7))
    harness_path = tmp_path / "harness.js"
    harness_path.write_text(HARNESS)
    proc = subprocess.run(
        [node, str(harness_path), str(probe_path), json.dumps(spec)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


node_only = pytest.mark.skipif(shutil.which("node") is None, reason="node is needed to execute the probe JS")

LIVE = {"element": {"rect": {"x": 100, "y": 200, "width": 80, "height": 30}}, "guard": GUARD, "pageKey": KEY}


def flags_of(answer):
    # [pageKey, guard, [five flags], telemetry]. The verdict is answer[2] and the
    # telemetry after it is diagnostic only, so the assertion pins the flag list
    # and the presence of both halves rather than an exact arity.
    assert isinstance(answer, list) and len(answer) >= 3, answer
    assert isinstance(answer[2], list), answer
    return answer[2]


@node_only
def test_probe_js_reports_five_boolean_flags(tmp_path):
    answer = run_probe(tmp_path, LIVE)
    assert answer[0] == KEY
    assert answer[1] == GUARD
    assert flags_of(answer) == [True, True, True, True, True]


@node_only
def test_probe_js_hit_test_follows_element_from_point(tmp_path):
    assert flags_of(run_probe(tmp_path, {**LIVE, "covered": True})) == [True, True, True, False, True]


@node_only
def test_probe_js_counts_a_descendant_hit_as_a_hit(tmp_path):
    """The real shape: elementFromPoint returns the icon or svg inside the button, not the button."""
    spec = {**LIVE, "hitChild": {"tagName": "svg", "rect": {"x": 100, "y": 200, "width": 80, "height": 30}}}
    assert flags_of(run_probe(tmp_path, spec)) == [True, True, True, True, True]
    # Containment is what decides it: the same page with an overlay on top is still not a hit.
    assert flags_of(run_probe(tmp_path, {**spec, "covered": True})) == [True, True, True, False, True]


@node_only
def test_probe_js_calls_a_boxless_centre_not_actionable(tmp_path):
    """Zero width or height: the executor's own hit-test refuses those before scrolling."""
    boxless = {**LIVE, "element": {"rect": {"x": 100, "y": 200, "width": 0, "height": 0}}}
    assert flags_of(run_probe(tmp_path, boxless)) == [True, True, False, False, True]
    zero_height = {**LIVE, "element": {"rect": {"x": 100, "y": 200, "width": 80, "height": 0}}}
    assert flags_of(run_probe(tmp_path, zero_height)) == [True, True, False, False, True]


@node_only
def test_probe_js_reports_an_off_screen_node_as_actionable(tmp_path):
    """Below the fold is not covered: the executor scrollIntoViews and hit-tests again."""
    spec = {**LIVE, "element": {"rect": {"x": 100, "y": 2000, "width": 80, "height": 30}}}
    assert flags_of(run_probe(tmp_path, spec)) == [True, True, False, True, True]


@node_only
@pytest.mark.parametrize(
    "element",
    [
        {"disabled": True},
        {"ariaDisabled": True},
        {"inert": True},
        {"visible": False},
    ],
    ids=["disabled", "aria-disabled", "inert", "hidden"],
)
def test_probe_js_live_needs_enabled_and_visible(tmp_path, element):
    rect = {"x": 100, "y": 200, "width": 80, "height": 30}
    flags = flags_of(run_probe(tmp_path, {**LIVE, "element": {**element, "rect": rect}}))
    assert flags[0] is True  # still connected: detached is reported separately
    assert flags[1] is False
    assert flags[4] is False


@node_only
@pytest.mark.parametrize(
    "element",
    [{"readOnly": True}, {"attributes": {"aria-readonly": "true"}}],
    ids=["readOnly", "aria-readonly"],
)
def test_probe_js_writable_needs_a_field_that_takes_text(tmp_path, element):
    rect = {"x": 100, "y": 200, "width": 80, "height": 30}
    spec = {**LIVE, "element": {**element, "rect": rect}}
    assert flags_of(run_probe(tmp_path, spec))[4] is False
    assert flags_of(run_probe(tmp_path, {**LIVE, "element": {"rect": rect}}))[4] is True


@node_only
def test_probe_js_reports_a_detached_node_and_a_hidden_guard_separately(tmp_path):
    detached = flags_of(run_probe(tmp_path, {**LIVE, "element": {"connected": False, "rect": {}}}))
    assert detached == [False, False, False, False, False]
    hidden_spec = {**LIVE, "element": {"visible": False, "rect": {"x": 0, "y": 0, "width": 5, "height": 5}}}
    hidden = run_probe(tmp_path, hidden_spec)
    assert hidden[1] is None  # guard() refuses a hidden node
    assert hidden[2][0] is True  # but the probe still knows it is connected


@node_only
def test_probe_js_answers_null_when_the_observed_document_is_gone(tmp_path):
    assert run_probe(tmp_path, {**LIVE, "noCache": True}) is None


def test_probe_js_never_snapshots_the_page():
    """The probe asks one question about one node; it does not rebuild the action list."""
    expression = _probe_expression(7)
    assert "nodes.get(7)" in expression
    for forbidden in ("querySelectorAll", "TreeWalker", "omitted_actions", "identity("):
        assert forbidden not in expression
    # Every flag the Python verdict reads is measured here. The hit-test goes through
    # `topAt` so the driver's own overlay cannot veto a target it floats over.
    for required in ("attached", "live", "inView", "hit", "writable", "topAt(", "checkVisibility"):
        assert required in expression
