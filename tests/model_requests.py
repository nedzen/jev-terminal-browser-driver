"""Decision-request fixtures: one page builder and one well-formed answer.

Not a test module. Shared by test_model_provenance.py (provenance and parsing)
and test_model_endpoints.py (validation, keys, endpoints).
"""

from jev_driver.browser import fingerprint

URL = "https://example.test/"
GOAL = "Find a book"

FILL = {"id": "e1", "kind": "fill", "label": "Search", "role": "textbox", "value": "", "node": 10}
CLICK_ONE = {"id": "e2", "kind": "click", "label": "Open Search", "role": "button", "value": "", "node": 10}
CLICK_TWO = {"id": "e3", "kind": "click", "label": "Go", "role": "button", "value": "", "node": 20}
WAIT = {"id": "wait", "kind": "wait", "label": "Wait"}


def page(*actions):
    state = {
        "url": URL,
        "title": "Search",
        "text": "Search",
        "scroll": {"y": 0},
        "actions": list(actions),
    }
    state["fingerprint"] = fingerprint(state)
    return state


# TYPE_TEXT has one candidate, CLICK has two: the mixed decision_source case.
MIXED_PAGE = page(FILL, CLICK_ONE, CLICK_TWO, WAIT)
# Every head has one candidate, yet the operation head always calls the model.
SOLE_PAGE = page(FILL)


def choice(ids, selected, confidence=0.9):
    """A well-formed answer the way the backend returns one."""
    return {"choice": selected, "confidence": confidence, "probabilities": {i: float(i == selected) for i in ids}}
