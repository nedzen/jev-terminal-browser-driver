"""Tab lease and shared-browser safety. No live Chromium."""

import json

import pytest

from jev_driver import browser, lease
from jev_driver.browser import Browser, set_lease
from jev_driver.cli import choose_lease, no_page_error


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


# --------------------------------------------------------------------------
# Provenance on disk: was this browser opened by the driver, or by the owner?
# --------------------------------------------------------------------------

def _remember(monkeypatch, tmp_path, *, spawned):
    """Run `remember_page` for a browser this run either opened or merely attached to."""

    from jev_driver import discover as disc
    from jev_driver import lease

    path = tmp_path / "last-page.json"
    monkeypatch.setattr(lease, "LAST_PAGE_PATH", path)
    monkeypatch.setattr(
        disc, "LAST",
        disc.Discovery("ws://127.0.0.1:5000/a", "http://127.0.0.1:5000", "terminal-browser", auto_launched=spawned),
    )
    monkeypatch.setitem(browser.LEASE, "tab", "new")
    browser.remember_page("T1", "https://example.test/")
    return json.loads(path.read_text())


def test_a_browser_this_run_opened_is_recorded_as_driver_spawned(tmp_path, monkeypatch):
    """Without this, after the process exits a browser the driver opened looks exactly
    like one the human opened."""
    assert _remember(monkeypatch, tmp_path, spawned=True)["auto_launched"] is True


def test_a_browser_this_run_attached_to_is_recorded_as_owner_opened(tmp_path, monkeypatch):
    assert _remember(monkeypatch, tmp_path, spawned=False)["auto_launched"] is False


def test_the_provenance_flag_is_not_made_a_required_key():
    """`LAST_PAGE_KEYS` is a presence test, so requiring the flag would make every
    record written before it existed read as no record at all -- silently voiding
    continuity for every existing install on upgrade. Extra keys are tolerated."""
    from jev_driver.browser import LAST_PAGE_KEYS, PROVENANCE_KEY

    assert PROVENANCE_KEY not in LAST_PAGE_KEYS


def test_a_record_written_before_the_flag_still_loads(tmp_path, monkeypatch):
    """The migration, as a test: an existing install's continuity record must survive
    the upgrade rather than read as absent."""

    from jev_driver import lease

    path = tmp_path / "last-page.json"
    path.write_text(json.dumps({
        "targetId": "T1", "url": "https://example.test/", "source": "terminal-browser",
        "browser_id": "127.0.0.1:5000", "ts": 1.0,
    }))
    monkeypatch.setattr(lease, "LAST_PAGE_PATH", path)
    assert browser._load_last_page()["targetId"] == "T1"


def test_a_pre_flag_record_has_no_provenance_key(tmp_path, monkeypatch):
    """An absent flag must not be invented as False on load — unknown is not owner-opened."""

    from jev_driver import lease
    from jev_driver.browser import PROVENANCE_KEY

    path = tmp_path / "last-page.json"
    path.write_text(json.dumps({
        "targetId": "T1", "url": "https://example.test/", "source": "terminal-browser",
        "browser_id": "127.0.0.1:5000", "ts": 1.0,
    }))
    monkeypatch.setattr(lease, "LAST_PAGE_PATH", path)
    assert PROVENANCE_KEY not in browser._load_last_page()


# --------------------------------------------------------------------------
# Lease planning: which tab a drive takes, and when it refuses.
# --------------------------------------------------------------------------

def test_url_navigates_the_existing_driver_tab():
    plan = choose_lease(
        url="https://example.test/next",
        target_id=None,
        continuable=("T1", "https://example.test/now"),
        default_url="file:///fixture",
    )
    assert plan["tab"] == "target"
    assert plan["target_id"] == "T1"
    assert plan["navigate"] is True
    assert plan["agent_url"] == "https://example.test/next"
    assert plan["continuity"] == "re-attach"


def test_missing_tab_is_the_only_new_tab():
    plan = choose_lease(
        url="https://example.test/next",
        target_id=None,
        continuable=(None, None),
        default_url="file:///fixture",
        dropped="dropped:stale-id",
    )
    assert plan["tab"] == "new"
    assert plan["navigate"] is True
    assert plan["agent_url"] == "https://example.test/next"


def test_same_url_does_not_reload_the_existing_tab():
    plan = choose_lease(
        url="https://x.com/i/history/likes",
        target_id=None,
        continuable=("T1", "https://x.com/i/history/likes/"),
        default_url="file:///fixture",
    )
    assert plan["navigate"] is False
    assert plan["continuity"] == "re-attach"
    assert plan["agent_url"] == "https://x.com/i/history/likes"


def test_omit_url_stays_on_the_same_tab_without_navigating():
    plan = choose_lease(
        url=None,
        target_id=None,
        continuable=("T1", "https://example.test/now"),
        default_url="file:///fixture",
    )
    assert plan["tab"] == "target"
    assert plan["navigate"] is False
    assert plan["agent_url"] == "https://example.test/now"


def test_explicit_target_is_not_replaced_by_the_remembered_tab():
    plan = choose_lease(
        url="https://example.test/next",
        target_id="EXPLICIT",
        continuable=("T1", "https://example.test/now"),
        default_url="file:///fixture",
        navigate_explicit=False,
    )
    assert plan["target_id"] == "EXPLICIT"
    assert plan["navigate"] is False


def test_no_url_and_no_tab_blocks_instead_of_opening_the_fixture():
    plan = choose_lease(
        url=None,
        target_id=None,
        continuable=(None, None),
        default_url="file:///fixture",
        dropped="dropped:stale-id",
    )
    error = no_page_error(plan, None)
    assert error and "dropped:stale-id" in error
    assert no_page_error(plan, "https://example.test/") is None

