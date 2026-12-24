"""What the page-side JavaScript does in the browser people really use."""

import pytest

from jev_driver import read
from jev_driver.browser import Browser, StalePage

LONG = "<p>One long paragraph of ordinary prose, so the page does not look like a loading screen.</p>" * 6


def labels(browser):
    return [action["label"] for action in browser.observe()["actions"] if "node" in action]


def act(browser, label, text=None, kind=None):
    page = browser.observe()
    action = next(a for a in page["actions"] if a["label"] == label and kind in (None, a["kind"]))
    browser.act(action, page, text)
    return browser.observe()


def test_only_what_a_person_can_use_is_offered(visit):
    browser = visit(LONG + """
      <button>Buy</button> <button disabled>Sold out</button> <button aria-disabled=true>Soon</button>
      <div inert><button>Asleep</button></div> <button style="visibility:hidden">Ghost</button>
      <input type=password aria-label=Password> <label>City <input value=Oslo></label>
      <button style="position:absolute;top:9000px">Far below</button>""")
    assert labels(browser) == ["Buy", "City", "Open City"]


def test_a_control_under_a_sticky_bar_is_uncovered_and_clicked(visit):
    """Kalshi: the button sat under the header, and the run refused it until it gave up."""
    browser = visit("""<div style="position:sticky;top:0;height:120px;background:#ccc;z-index:9">Bar</div>
      <div style="height:1500px"></div><button onclick="document.title='clicked'">2 more</button>
      <div style="height:3000px"></div>
      <script>onload=()=>scrollTo(0,document.querySelector('button').offsetTop-40)</script>""")
    assert act(browser, "2 more")["title"] == "clicked"


def test_a_control_under_a_dialog_is_refused_as_covered(visit):
    browser = visit(LONG + """<button>Pay</button>
      <div style="position:fixed;inset:10% 10% 10% 0;background:#fff">Accept cookies?</div>""")
    page = browser.observe()
    pay = next(a for a in page["actions"] if a["label"] == "Pay")
    with pytest.raises(StalePage) as stale:
        browser.act(pay, page)
    assert stale.value.covered


def test_a_popup_that_fills_the_window_hides_the_page_and_scrolls_itself(visit):
    """X's advanced search: half its fields are below the fold of the popup, not of the page."""
    browser = visit(LONG + """<button>Behind</button>
      <div style="position:fixed;inset:0;overflow-y:auto;background:#fff"><button>In front</button>
      <div style="height:3000px"></div><button>Last field</button></div>""")
    assert labels(browser) == ["In front"]
    for _screen in range(8):
        page = act(browser, "Scroll down") if "Last field" not in labels(browser) else browser.observe()
    assert "Last field" in [a["label"] for a in page["actions"]] and browser.evaluate("scrollY") == 0


def test_typing_replaces_the_text_even_when_a_label_covers_the_field(visit):
    browser = visit(LONG + """<div style="position:relative"><input id=q value=old aria-label=Email>
      <span style="position:absolute;inset:0;background:#eee">Email</span></div>""")
    act(browser, "Email", "a@b.test", kind="fill")
    assert browser.evaluate("q.value") == "a@b.test"


def test_boxes_and_menus_change_and_say_so(visit):
    browser = visit(LONG + """<label><input type=checkbox id=box> Gift</label>
      <select aria-label=Size id=size><option>S<option>L</select>""")
    act(browser, "Gift")
    page = act(browser, "Size → L")
    assert browser.evaluate("[box.checked, size.value]") == [True, "L"]
    assert {a["label"]: a.get("checked") for a in page["actions"]}["Gift"] == "true"


def test_a_ticking_count_is_the_same_control_and_a_renamed_one_is_not(visit):
    browser = visit(LONG + "<button id=b onclick=\"document.title='liked'\">12 Likes</button>")
    page = browser.observe()
    like = next(a for a in page["actions"] if a["label"] == "12 Likes")
    browser.evaluate("b.textContent='Delete'")
    with pytest.raises(StalePage):
        browser.act(like, page)
    browser.evaluate("b.textContent='13 Likes'")
    browser.act(like, page)
    assert browser.observe()["title"] == "liked"


def test_enter_submits_a_filled_field(visit):
    browser = visit(LONG + """<form onsubmit="document.title='sent '+q.value;return false">
      <input id=q aria-label=Search></form>""")
    act(browser, "Search", "string trimmer", kind="fill")
    assert act(browser, "Press Enter")["title"] == "sent string trimmer"


def test_a_page_that_draws_itself_late_is_waited_for(visit):
    browser = visit(f"""<div id=app>Loading</div>
      <script>setTimeout(()=>app.innerHTML=`{LONG}<button>Ready</button>`, 900)</script>""")
    assert labels(browser) == ["Ready"]


def test_the_status_label_is_seen_but_never_read_or_hit(visit):
    browser = visit(LONG + """<button style="position:fixed;right:0;bottom:0;width:300px;height:60px"
      onclick="document.title='clicked'">Send</button>""")
    browser.debug = True
    browser.show("clicking Send")
    assert "clicking Send" in browser.evaluate("document.getElementById('wwwdrive-label').textContent")
    page = act(browser, "Send")
    assert page["title"] == "clicked" and "clicking Send" not in page["text"]


def test_a_feed_that_drops_its_old_rows_is_read_whole(visit):
    """X keeps only the rows near the window in the page."""
    browser = visit("""<div id=feed style="height:6000px;position:relative"></div><script>
      const draw=()=>{ feed.innerHTML=''; const first=Math.floor(scrollY/200);
        for (let i=first; i<Math.min(first+8,30); i++) feed.insertAdjacentHTML('beforeend',
          `<a href="/post/${i}" style="position:absolute;top:${i*200}px">Post ${i}</a>`); };
      addEventListener('scroll',draw); draw();</script>""")
    script = "[...document.querySelectorAll('a')].map(a=>({url:a.href,text:a.innerText}))"
    result = read._read(browser, script, 60, None)
    assert (result["count"], result["at_end"]) == (30, True)


def test_a_page_only_the_user_can_get_past_is_named(visit):
    """Agents reloaded X's bot check until it let them through, and took signed-out pages for the real ones."""
    browser = visit(LONG)
    for html, path, why in [
        ("<p>Performing security verification. This website verifies you are not a bot.</p>", "/", "bot_check"),
        ("<p>How bots work.</p>" * 200 + "<p>Prove you are human.</p>", "/", None),
        (LONG + "<script>_cf_chl_opt={}</script>", "/", None),  # Polymarket's normal pages
        (LONG + "<button>Sign in</button>", "/", "signed_out"),
        (LONG + "<button>Sign inside</button><a href=/out>Log out</a>", "/", None),
        (LONG, "/i/flow/login", "signed_out"),
        (LONG + "<input type=password>", "/", "signed_out"),
    ]:
        browser.evaluate(f"history.replaceState(0,'',{path!r}); document.body.innerHTML={html!r}; 0")
        assert browser.evaluate(read.USER_NEEDED_JS) == why, html[-60:]


def test_what_a_click_draws_late_is_waited_for(visit):
    browser = visit(LONG + """<div id=out></div>
      <button onclick="setTimeout(()=>out.innerHTML='<h1>Order placed</h1>', 500)">Order</button>""")
    browser.HYDRATE_SLEEP_S = Browser.HYDRATE_SLEEP_S
    assert "Order placed" in act(browser, "Order")["text"]


@pytest.mark.parametrize("script", [
    "document.title", "() => document.title", "async () => document.title;", "const t = document.title; return t",
])
def test_a_script_may_be_written_any_way_a_model_writes_it(visit, script):
    browser = visit("<title>Shop</title>" + LONG)
    assert read._read(browser, script, 0, None)["data"] == "Shop"
