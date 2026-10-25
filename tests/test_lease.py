"""Tab lease and shared-browser safety. No live Chromium."""

import pytest

from jev_driver import browser, lease
from jev_driver.browser import Browser, set_lease


@pytest.fixture(autouse=True)
def reset_lease():
    set_lease(tab="new")
    yield
    set_lease(tab="new")


def test_close_owned_tui_tab_detaches_and_does_not_destroy(monkeypatch):
    calls = []

    def fake_cdp(method, session_id=None, **params):
        calls.append(method)
        return {}

    monkeypatch.setattr(browser, "cdp", fake_cdp)
    b = Browser.__new__(Browser)
    b.target = "OWNED"
    b.session = "sess"
    b.owned = True
    b.close()
    assert "Target.closeTarget" not in calls
    assert "Target.detachFromTarget" in calls
    assert b.target is None


def test_close_unowned_target_detaches_only(monkeypatch):
    calls = []

    def fake_cdp(method, session_id=None, **params):
        calls.append(method)
        return {}

    monkeypatch.setattr(browser, "cdp", fake_cdp)
    b = Browser.__new__(Browser)
    b.target = "USER"
    b.session = "sess"
    b.owned = False
    b.close()
    assert "Target.closeTarget" not in calls
    assert "Target.detachFromTarget" in calls


def test_target_ok_skips_workers_and_chrome_urls():
    assert not browser._target_ok({"type": "worker", "url": "https://example.test/"}, allow_denylist=False)
    assert not browser._target_ok({"type": "page", "url": "chrome://newtab"}, allow_denylist=False)
    assert not browser._target_ok(
        {"type": "page", "url": "https://hindsight.vectorize.io/x"}, allow_denylist=False
    )
    assert browser._target_ok(
        {"type": "page", "url": "https://hindsight.vectorize.io/x"}, allow_denylist=True
    )
    assert browser._target_ok({"type": "page", "url": "https://en.wikipedia.org/wiki/X"}, allow_denylist=False)


def test_init_does_not_set_device_metrics(monkeypatch):
    methods = []

    def fake_cdp(method, session_id=None, **params):
        methods.append(method)
        if method == "Target.getTargets":
            return {"targetInfos": [{"targetId": "T1", "type": "page", "url": "https://example.test/"}]}
        if method == "Target.attachToTarget":
            return {"sessionId": "S1"}
        if method == "Runtime.evaluate":
            return {"result": {"value": "complete"}}
        return {}

    monkeypatch.setattr(browser, "cdp", fake_cdp)  # Browser.call / self.evaluate
    monkeypatch.setattr(lease, "cdp", fake_cdp)  # _attach, called from lease.py's own namespace
    monkeypatch.setattr(browser, "connect", lambda: None)
    monkeypatch.setattr(browser, "list_browsers", lambda: {"browsers": [{"key": "1-1", "cdpPort": 1}]})
    monkeypatch.setattr(browser, "_open_owned_tab", lambda url: ("T1", True))
    set_lease(tab="new")
    Browser("https://example.test/")
    assert "Emulation.setDeviceMetricsOverride" not in methods
    assert "Emulation.setFocusEmulationEnabled" in methods
    assert "Target.activateTarget" not in methods


def test_set_lease_target_requires_id(monkeypatch):
    set_lease(tab="target", target_id=None)
    monkeypatch.setattr(browser, "connect", lambda: None)
    with pytest.raises(ValueError, match="target_id"):
        Browser("https://example.test/")


def test_a_restored_tab_is_adopted_instead_of_duplicated(monkeypatch):
    """A relaunched browser restores its own tab; opening a second one leaves the
    reader with two tabs they did not ask for."""
    pages = [{"id": "t1", "type": "page", "url": "https://x.com/home"}]
    monkeypatch.setattr(lease, "_json_pages", lambda: pages)

    assert lease.adoptable_page() == ("t1", "https://x.com/home")


def test_a_browser_with_several_tabs_is_not_guessed_at(monkeypatch):
    """Several tabs are the user's arrangement; picking one is not the driver's call."""
    pages = [
        {"id": "t1", "type": "page", "url": "https://x.com/home"},
        {"id": "t2", "type": "page", "url": "https://example.test/"},
    ]
    monkeypatch.setattr(lease, "_json_pages", lambda: pages)

    assert lease.adoptable_page() == (None, None)


def test_a_denied_or_ephemeral_tab_is_never_adopted(monkeypatch):
    """Adoption must not bypass the denylist that stops the driver attaching anywhere."""
    monkeypatch.setattr(lease, "_json_pages", lambda: [{"id": "t1", "type": "page", "url": "chrome://settings"}])
    assert lease.adoptable_page() == (None, None)

    monkeypatch.setattr(lease, "_json_pages", lambda: [{"id": "t1", "type": "page", "url": "about:blank"}])
    assert lease.adoptable_page() == (None, None)


def test_the_remembered_page_wins_over_adoption(monkeypatch):
    """Continuity is deliberate memory; adoption is only the fallback."""
    from jev_driver import cli

    monkeypatch.setattr(cli, "find_continuable_page", lambda: ("remembered", "https://a.test/"))
    monkeypatch.setattr(cli, "adoptable_page", lambda: ("adopted", "https://b.test/"))

    assert cli.continuable_or_adopted() == ("remembered", "https://a.test/")


def test_adoption_covers_a_drive_after_the_browser_restarted(monkeypatch):
    """No memory after a restart used to block a url-less drive with "No page to reuse"."""
    from jev_driver import cli

    monkeypatch.setattr(cli, "find_continuable_page", lambda: (None, None))
    monkeypatch.setattr(cli, "adoptable_page", lambda: ("adopted", "https://b.test/"))

    assert cli.continuable_or_adopted() == ("adopted", "https://b.test/")


def test_nothing_to_adopt_is_still_a_new_tab(monkeypatch):
    from jev_driver import cli

    monkeypatch.setattr(cli, "find_continuable_page", lambda: (None, None))
    monkeypatch.setattr(cli, "adoptable_page", lambda: (None, None))

    assert cli.continuable_or_adopted() == (None, None)
