"""fresh(): the read-only target probe, its settle retries, and the reason taxonomy.

The probe's JavaScript is executed under node against a stub DOM, so a hit-test that quietly
stops being a hit-test fails here instead of in a live browser. The Python verdict is exercised
against recorded probe payloads, so the retry counts and the taxonomy are exact.
"""


import pytest

from jev_driver import browser as browser_module
from jev_driver.browser import MARKER, Browser, StalePage
from jev_driver.probe import PROBE_REASONS, PROBE_RETRIES, _probe_expression, _probe_reason, _same_target

KEY = [1.0, "https://x.com/home", 0, 0, 1200, 800, [[4, ""]]]
GUARD = [7, "button", "8933 Likes. Like", None, None, None, None, False, None, None, None, None, "/p/1", "@a · 2m"]
# [id, role, name, value, ...] — guard[0] is the per-document node id, guard[3] the field's value.
EMPTY_FIELD = [4, "textbox", "Search query", "", None, None, False, ""]
TYPED_FIELD = [4, "textbox", "Search query", "jev browser", None, None, False, ""]


def probe(key=KEY, guard=GUARD, *, attached=True, live=True, in_view=True, hit=True, writable=True):
    """One probe answer, shaped exactly as _probe_expression's JS returns it."""
    return [key, guard, [attached, live, in_view, hit, writable]]


def page(key=KEY, guards=None, marker="marker-1"):
    return {"page_key": key, "guards": guards if guards is not None else {"7": GUARD}, "marker": marker}


def other_control(guard=GUARD):
    return [guard[0], guard[1], "8934 Likes. Liked", *guard[3:]]


class FakeBrowser(Browser):
    """A Browser with no CDP: evaluate() answers a queue, and an extra call is a failure."""

    def __init__(self, answers=()):
        self.answers = list(answers)
        self.expressions = []
        self.slept = []

    def evaluate(self, expression):
        self.expressions.append(expression)
        if not self.answers:
            raise AssertionError(f"unexpected extra evaluate: {expression[:80]}")
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def sleep(self, seconds):
        self.slept.append(seconds)


@pytest.fixture(autouse=True)
def no_cdp(monkeypatch):
    """Any full re-snapshot or input dispatch while probing is a bug, not a slow test."""

    def tripwire(*args, **kwargs):
        raise AssertionError("fresh() must not re-snapshot or dispatch input")

    monkeypatch.setattr(browser_module, "browser_operation", tripwire)
    monkeypatch.setattr(Browser, "_read_page", tripwire)
    monkeypatch.setattr(Browser, "observe", tripwire)


def capture_events(monkeypatch):
    events = []
    monkeypatch.setattr(browser_module, "write_event", events.append)
    return events


def test_hit_test_failure_blocks_a_click_single_shot_allowed():
    """The guard still matches; only the centre of the button is covered. Old code clicked it."""
    covered = probe(hit=False)
    assert _same_target(page(), 7, covered) is True

    browser = FakeBrowser([covered] * 4)
    assert browser.fresh(page(), {"kind": "click", "node": 7}) is False
    assert browser._fresh_reason == "not_actionable"


def test_stale_click_never_dispatches_input(monkeypatch):
    events = capture_events(monkeypatch)
    browser = FakeBrowser([probe(hit=False)] * 4)
    action = {"id": "e8", "kind": "click", "node": 7, "label": "8933 Likes. Like"}
    with pytest.raises(StalePage):
        browser.act(action, page())
    assert [event["event"] for event in events] == ["stale"]
    assert events[0]["reason"] == "field_changed"
    assert events[0]["probe_reason"] == "not_actionable"


def test_a_detached_node_is_never_retried():
    """Ids come from a per-document counter, so a detached node cannot re-attach: stop at once."""
    browser = FakeBrowser([probe(attached=False, live=False)])
    assert browser.fresh(page(), {"kind": "click", "node": 7}) is False
    assert browser._fresh_reason == "target_detached"
    assert len(browser.expressions) == 1  # no settle window spent on an impossible recovery
    assert browser.slept == []


def test_a_detached_node_is_final_even_when_a_later_probe_would_have_been_ok():
    """The first verdict stands; the answers behind it are never read."""
    browser = FakeBrowser([probe(attached=False, live=False), probe()])
    assert browser.fresh(page(), {"kind": "click", "node": 7}) is False
    assert browser._fresh_reason == "target_detached"
    assert len(browser.expressions) == 1


def test_a_control_that_is_mid_render_still_gets_the_settle_window():
    """Only detachment is final. A control that is disabled or covered for two frames is a re-render."""
    browser = FakeBrowser([probe(live=False), probe(hit=False), probe()])
    assert browser.fresh(page(), {"kind": "click", "node": 7}) is True
    assert browser._fresh_reason == "ok"
    assert len(browser.expressions) == 3
    assert browser.slept == [0.1, 0.2]


def test_a_field_that_refuses_text_for_a_frame_is_typed_into_after_settling():
    """The same tolerance applies to a fill, and the value guard still governs it."""
    typed = [4, "textbox", "Search query", "", None, None, False, ""]
    stored = {"4": typed}
    browser = FakeBrowser([probe(key=KEY, guard=typed, writable=False), probe(key=KEY, guard=typed)])
    assert browser.fresh(page(guards=stored), {"kind": "fill", "node": 4}) is True
    assert browser._fresh_reason == "ok"
    assert browser.slept == [0.1]


def test_three_settles_then_stale():
    browser = FakeBrowser([probe(hit=False)] * 4)
    assert browser.fresh(page(), {"kind": "click", "node": 7}) is False
    assert browser._fresh_reason == "not_actionable"
    assert len(browser.expressions) == 4  # one probe plus PROBE_RETRIES
    assert browser.slept == list(PROBE_RETRIES) == [0.1, 0.2, 0.3]


def test_a_covered_control_is_scrolled_clear_on_the_retry_only():
    """No re-snapshot, no action-list rebuild, and the first look never moves the page."""
    browser = FakeBrowser([probe(hit=False), probe()])
    assert browser.fresh(page(), {"kind": "click", "node": 7}) is True
    assert browser.expressions == [_probe_expression(7), _probe_expression(7, uncover=True)]
    for expression in browser.expressions:
        assert "__jevFast" in expression
        assert "TreeWalker" not in expression  # snapshot.js only
        assert "omitted_actions" not in expression
        assert "querySelectorAll" not in expression


REASONS = [
    # (expected reason, kind, probe answer)
    ("target_detached", "click", probe(attached=False, live=False)),
    ("target_detached", "fill", probe(attached=False, live=False)),
    ("target_detached", "click", [KEY, None, [False, False, False, False, False]]),
    ("target_changed", "click", probe(key=[2.0, *KEY[1:]])),
    ("target_changed", "click", probe(key=[1.0, "https://x.com/explore", *KEY[2:]])),
    ("target_changed", "click", probe(guard=other_control())),
    ("target_changed", "fill", probe(key=[1.0, "https://x.com/explore", *KEY[2:]])),
    ("target_changed", "click", probe(guard=[99, *GUARD[1:]])),
    ("target_changed", "click", None),  # the document that produced the observation is gone
    ("target_changed", "click", [KEY, GUARD]),  # a probe that reported no flags
    ("target_changed", "click", probe(guard=None)),
    ("not_actionable", "click", probe(hit=False)),
    ("not_actionable", "click", probe(in_view=False, hit=False)),
    ("not_actionable", "click", probe(live=False)),
    ("not_actionable", "select", probe(live=False)),
    ("not_actionable", "fill", probe(live=False, writable=False)),
    ("not_writable", "fill", probe(writable=False)),
    ("ok", "click", probe()),
    ("ok", "click", probe(in_view=False)),  # the executor scrolls an off-screen node into view first
    ("ok", "select", probe()),
    ("ok", "fill", probe()),
]


CASE_IDS = [f"{case[0]}-{index}" for index, case in enumerate(REASONS)]


@pytest.mark.parametrize(("expected", "kind", "current"), REASONS, ids=CASE_IDS)
def test_reason_for_each_cause(expected, kind, current):
    assert _probe_reason(kind, page(), 7, current) == expected
    assert _probe_reason(kind, page(), 7, current) in PROBE_REASONS


def test_the_taxonomy_is_exactly_five_words():
    assert PROBE_REASONS == ("target_detached", "target_changed", "not_actionable", "not_writable", "ok")


def test_fresh_returns_true_only_for_ok():
    browser = FakeBrowser([probe(), *([probe(hit=False)] * 4)])
    assert browser.fresh(page(), {"kind": "click", "node": 7}) is True
    assert browser.fresh(page(), {"kind": "click", "node": 7}) is False


def test_a_changed_document_outranks_a_detached_node():
    """A route change leaves the old node gone; the page is what changed."""
    answer = probe(key=[2.0, *KEY[1:]], attached=False, live=False)
    assert _probe_reason("click", page(), 7, answer) == "target_changed"


def test_a_covered_control_is_still_the_control_that_was_chosen():
    """State (disabled, covered) is reported as not actionable, not as a different control."""
    answer = probe(guard=other_control(), live=False, hit=False)
    assert _probe_reason("click", page(), 7, answer) == "not_actionable"
    assert _probe_reason("click", page(), 7, probe(guard=other_control())) == "target_changed"


def test_an_off_screen_click_is_not_a_stale_field():
    """A self-scrolling feed leaves the chosen node below the fold; the executor scrolls it in."""
    browser = FakeBrowser([probe(in_view=False)])
    assert browser.fresh(page(), {"kind": "click", "node": 7}) is True
    assert browser._fresh_reason == "ok"
    assert browser.slept == []


def test_a_fill_survives_a_same_url_document_swap():
    """Only a field that still holds text can be recognised across two documents."""
    swapped = [2.0, *KEY[1:]]
    seen = page(guards={"4": TYPED_FIELD})
    assert _probe_reason("fill", seen, 4, probe(key=swapped, guard=TYPED_FIELD)) == "ok"
    assert _probe_reason("click", seen, 4, probe(key=swapped, guard=TYPED_FIELD)) == "target_changed"


def test_a_colliding_node_id_does_not_survive_a_same_url_document_swap():
    """Id 4 in a fresh document is whatever that document observed fourth, so the value decides."""
    swapped = [2.0, *KEY[1:]]
    empty = page(guards={"4": EMPTY_FIELD})
    # Same id, same URL, but the field holds nothing to match the swap on: refuse and re-observe.
    assert _probe_reason("fill", empty, 4, probe(key=swapped, guard=EMPTY_FIELD)) == "target_changed"
    # Same id and a non-empty value that differs: a different field wearing the same id.
    other = [*TYPED_FIELD]
    other[3] = "a different search"
    colliding = page(guards={"4": TYPED_FIELD})
    assert _probe_reason("fill", colliding, 4, probe(key=swapped, guard=other)) == "target_changed"
    # The same rule does not apply inside one document: an empty field is still itself.
    assert _probe_reason("fill", empty, 4, probe(key=KEY, guard=EMPTY_FIELD)) == "ok"


def test_a_fill_follows_its_field_not_the_feed():
    """Ticking counts around the box must not cancel typing."""
    ticked = [4, "textbox", "Search query", "", None, None, False, "12 replies · 3m · 14 replies"]
    assert _probe_reason("fill", page(guards={"4": ticked}), 4, probe(key=KEY, guard=ticked)) == "ok"
    typed = [*ticked[:3], "jev", *ticked[4:]]
    assert _probe_reason("fill", page(guards={"4": ticked}), 4, probe(key=KEY, guard=typed)) == "target_changed"


def test_a_covered_field_is_still_typed_into():
    """A field covered by its own label needs focus, not a pointer: _focus_covered_field does it."""
    browser = FakeBrowser([probe(hit=False)])
    assert browser.fresh(page(), {"kind": "fill", "node": 7}) is True
    assert browser._fresh_reason == "ok"


@pytest.mark.parametrize("kind", ["scroll", "wait", "done"])
def test_non_targeted_actions_keep_the_document_check_only(kind):
    browser = FakeBrowser([[1.0, "https://x.com/home"]])
    assert browser.fresh(page(), {"kind": kind}) is True
    assert len(browser.expressions) == 1
    assert browser.slept == []
    assert "performance.timeOrigin, location.href" in browser.expressions[0]
    assert "__jevFast" not in browser.expressions[0]


def test_a_navigated_page_stops_a_non_targeted_action():
    browser = FakeBrowser([[1.0, "https://x.com/explore"]])
    assert browser.fresh(page(), {"kind": "wait"}) is False
    assert browser._fresh_reason == "target_changed"
    assert len(browser.expressions) == 1
    assert browser.slept == []


def test_the_marker_check_is_untouched():
    seen = FakeBrowser([page()["marker"]])
    assert seen.fresh(page()) is True
    assert seen.expressions == [MARKER]
    assert seen.slept == []
    moved = FakeBrowser(["marker-2"])
    assert moved.fresh(page()) is False
    assert moved._fresh_reason == "target_changed"
    assert len(moved.expressions) == 1
    assert moved.slept == []


def test_stale_record_keeps_its_event_name_and_gains_the_reason(monkeypatch):
    events = capture_events(monkeypatch)
    browser = FakeBrowser([[1.0, "https://x.com/explore"]])
    with pytest.raises(StalePage):
        browser.act({"id": "scroll_down", "kind": "scroll", "delta": 560, "label": "Scroll down"}, page())
    assert events[0]["reason"] == "page_changed"
    assert events[0]["probe_reason"] == "target_changed"
    assert events[0]["event"] == "stale"


def test_a_node_that_was_never_observed_is_detached_without_a_probe():
    browser = FakeBrowser([])
    assert browser.fresh(page(), {"kind": "click", "node": "7"}) is False
    assert browser._fresh_reason == "target_detached"
    assert browser.expressions == []


def test_a_probe_that_cannot_be_evaluated_still_propagates():
    """Only verdicts are retried; a document that vanished mid-evaluate is a real StalePage."""
    browser = FakeBrowser([StalePage("Document changed during evaluation")])
    with pytest.raises(StalePage):
        browser.fresh(page(), {"kind": "click", "node": 7})
    assert browser.slept == []


def test_the_probe_names_only_the_node_it_was_asked_about():
    assert "nodes.get(7)" in _probe_expression(7)
    assert "nodes.get(7)" not in _probe_expression(9)


