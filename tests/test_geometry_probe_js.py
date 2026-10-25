"""The probe expression, executed in node against a stub DOM.

The Python-side verdict and telemetry live in test_geometry_probe.py. Running the
driver's own expression is what proves the hit-test is still a hit-test and that
it exempts only the driver's own overlay layer.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from jev_driver.browser import _probe_expression

# The frozen probe answer these tests were written against (same shape as
# test_geometry_probe.py): pageKey, guard, and the five verdict flags.
KEY = [1234.5, "https://example.test/", 0, 0, 1280, 720]
GUARD = [{"role": "link", "checked": None}]


# --------------------------------------------------------------------------
# The probe JS itself, run for real in node
# --------------------------------------------------------------------------


node_only = pytest.mark.skipif(shutil.which("node") is None, reason="node is needed to execute the probe JS")


def _harness(tmp_path, spec):
    node = shutil.which("node")
    probe = tmp_path / "probe.js"
    probe.write_text(_probe_expression(7))
    run = tmp_path / "run.js"
    run.write_text(
        "const fs=require('fs');"
        "global.window=global;global.document={};global.innerWidth=1280;global.innerHeight=720;"
        "const spec=JSON.parse(process.argv[2]);"
        "const c={pageKey:()=>%s,guard:()=>%s,nodes:new Map()};"
        "const e=spec.element;"
        "e.isConnected=true;"
        "e.checkVisibility=o=>(o&&o.checkOpacity)?spec.visibleStrict:spec.visible;"
        "e.matches=()=>!!spec.disabled;"
        "e.closest=()=>null;e.readOnly=!!spec.readOnly;e.getAttribute=()=>spec.readonly||null;"
        "e.getBoundingClientRect=()=>({x:100,y:200,width:80,height:30});"
        "e.contains=(n)=>n===e;e.tagName='A';"
        # The hit stack, topmost first: the driver's overlay, then a page overlay, then
        # the target. `topAt` mirrors snapshot.js: the first node outside the HUD.
        "const hud={closest:(s)=>(s==='[data-jev-hud]'?hud:null)};"
        "const cover={closest:()=>null};"
        "const stack=[];if(spec.hud)stack.push(hud);if(spec.cover)stack.push(cover);stack.push(e);"
        "document.elementsFromPoint=()=>stack;"
        "document.elementFromPoint=()=>stack[0];"
        "c.topAt=(x,y)=>{const s=document.elementsFromPoint(x,y)||[];"
        "return s.find(n=>n&&!(n.closest&&n.closest('[data-jev-hud]')))||null;};"
        "window.__jevFast=c;c.nodes.set(7,e);"
        "const out=eval(fs.readFileSync(process.argv[3],'utf8'));"
        "process.stdout.write(JSON.stringify(out));"
        % (json.dumps(KEY), json.dumps(GUARD))
    )
    proc = subprocess.run([node, str(run), json.dumps(spec), str(probe)], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@node_only
def test_the_probe_reports_its_visibility_halves_in_a_real_js_engine(tmp_path):
    """Runs the driver's own expression, so the telemetry is verified as JS and
    not merely as a Python string that happens to contain the right words.

    The element is plainly visible but its opacity-sensitive check disagrees:
    exactly the disagreement behind the recorded flake, and exactly the case
    where `live` goes false while the box and the hit-test stay clean.
    """
    spec = {"element": {"label": "Learn more"}, "visible": True, "visibleStrict": False}
    got = _harness(tmp_path, spec)
    # live false (the blip), in view, hit true (the box and hit-test are clean).
    # `writable` follows `live`, which is why it is false here and why a click is
    # judged on the telemetry rather than on it.
    assert got[2] == [True, False, True, True, False]
    assert got[3]["enabled"] is True
    assert got[3]["visible"] is False  # the half that went false
    assert got[3]["visiblePlain"] is True  # the half that did not
    assert got[3]["boxed"] is True


@node_only
def test_the_probe_reports_no_opacity_where_the_engine_cannot(tmp_path):
    """`getComputedStyle` is absent in the bare harness. The field must degrade to
    null rather than take the whole probe down — a probe that raises tells us
    nothing about the target."""
    spec = {"element": {"label": "Learn more"}, "visible": True, "visibleStrict": True}
    got = _harness(tmp_path, spec)
    assert got[2] == [True, True, True, True, True]
    assert got[3]["opacity"] is None


@node_only
def test_the_overlay_exemption_is_only_for_the_drivers_own_layer(tmp_path):
    """books.toscrape's 'next' link, scrolled into view, lands under the debug panel:
    `elementFromPoint` returned the panel and the probe refused the click with
    `not_actionable` while `enabled`, `visible` and `boxed` were all true.

    The exception is narrow: a page modal over the target must still read `hit: false`,
    or the click would be sent to the overlay instead of the page."""
    over_hud = {"element": {"label": "next"}, "visible": True, "visibleStrict": True, "hud": True}
    assert _harness(tmp_path, over_hud)[2] == [True, True, True, True, True]
    over_page = {"element": {"label": "next"}, "visible": True, "visibleStrict": True, "cover": True}
    assert _harness(tmp_path, over_page)[2][3] is False


def test_the_page_side_hit_stack_ignores_the_overlay():
    """`c.topAt` is the one place the exemption lives; hud.js marks the layer with
    `data-jev-hud`, which is what it filters on."""

    source = Path("jev_driver/snapshot.js").read_text()
    assert "cache.topAt" in source
    assert "elementsFromPoint" in source
    assert "'[data-jev-hud]'" in source
