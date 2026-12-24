"""read: collect while scrolling, survive hostile scripts, never flood the caller."""

import json
import shutil
import subprocess

import pytest

from jev_driver import read


class Page:
    """Answers read's own expressions; `screens` is what the caller's script sees at each step."""

    def __init__(self, screens, text="A long enough sentence to count as a rendered page. And another one here."):
        self.screens, self.text, self.at, self.settles, self.user_needed = screens, text, 0, 0, None

    def call(self, method, *, expression, **_):
        def value(result):
            return {"result": {"value": result}}

        if expression == read.SCROLL_JS:
            self.at += 1
            return value(self.at < len(self.screens))
        if expression == read.STILL_WORKING_JS:
            return value(True)
        if expression == read.USER_NEEDED_JS:
            return value(self.user_needed)
        if expression == read.TEXT_JS:
            return value(self.text)
        if expression == read.OUTLINE_JS:
            return value(self.screens[self.at])
        if "location.href" in expression:
            return value(json.dumps({"url": "https://a.test/", "title": "A"}))
        screen = self.screens[min(self.at, len(self.screens) - 1)]
        if isinstance(screen, Exception):
            return {"exceptionDetails": {"exception": {"description": str(screen)}}}
        return value(json.dumps(screen))

    def _settle(self):
        self.settles += 1
        if len(self.screens) > 1:
            self.screens.pop(0)


def _posts(*ids, likes=0):
    return [{"url": f"https://x.com/p/{i}", "likes": likes} for i in ids]


def test_posts_dropped_from_the_page_while_scrolling_are_kept():
    """X removes off-screen posts, so reading once after scrolling returned the last screen only."""
    page = Page([_posts(1, 2), _posts(2, 3, likes=9), _posts(4)])
    result = read._read(page, "posts()", 10, None)
    assert [row["url"][-1] for row in result["data"]] == ["1", "2", "3", "4"]
    assert (result["scrolled"], result["at_end"], result["count"]) == (2, True, 4)


@pytest.mark.parametrize(("field", "count"), [("tweet_url", 1), ("postId", 1), ("permalink", 1), ("author_url", 2)])
def test_a_row_is_recognised_by_its_own_link_and_not_its_authors(field, count):
    page = Page([[{field: "https://x.com/1", "likes": 1}], [{field: "https://x.com/1", "likes": 2}]])
    assert read._read(page, "posts()", 5, None)["count"] == count


def test_running_out_of_scrolls_says_there_is_more():
    result = read._read(Page([_posts(1), _posts(2), _posts(3)]), "posts()", 1, None)
    assert (result["count"], result["at_end"]) == (2, False)


def test_a_page_that_has_not_rendered_yet_is_given_time():
    page = Page([[], _posts(1)])
    assert read._read(page, "posts()", 0, None)["count"] == 1
    assert page.settles == 1


def test_a_failing_script_reports_the_pages_own_error():
    result = read._read(Page([TypeError("x is null")]), "x.y", 0, None)
    assert result["status"] == "error" and "x is null" in result["error"]


def test_a_huge_result_points_at_save_to_instead_of_flooding_the_caller():
    result = read._read(Page([[{"id": i, "t": "x" * 700} for i in range(100)]]), "posts()", 0, None)
    assert result["status"] == "error" and "save_to" in result["error"] and "data" not in result


def test_save_to_writes_everything_and_returns_a_sample(tmp_path):
    path = tmp_path / "posts.json"
    result = read._read(Page([_posts(*range(500))]), "posts()", 0, str(path))
    assert len(json.loads(path.read_text())) == result["count"] == 500
    assert len(result["sample"]) == 2 and "data" not in result


@pytest.mark.parametrize("bad", ["posts.json", "/tmp/posts.sh", "/no/such/folder/posts.json"])
def test_save_to_refuses_paths_it_should_not_write(bad):
    with pytest.raises(ValueError, match="save_to"):
        read._read(Page([_posts(1)]), "posts()", 0, bad)


@pytest.mark.parametrize(("page", "why", "told"), [
    ({"text": "Performing security verification. This website verifies you are not a bot."}, "bot_check", "Stop here"),
    ({"cloudflare": True, "text": "Politics markets"}, None, None),  # Polymarket's normal pages
    ({"text": "Posts", "path": "/i/flow/login"}, "signed_out", "ask them to sign in"),
    ({"text": "Posts", "button": "Sign in"}, "signed_out", "ask them to sign in"),
    ({"text": "How bots work. " * 200 + "Prove you are human."}, None, None),
    ({"text": "Posts", "button": "Sign inside"}, None, None),
])
def test_a_page_only_the_user_can_get_past_says_so(page, why, told):
    """Agents reloaded X's bot check until it let them through, and took signed-out pages for the real ones."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    stub = """const p = JSON.parse(process.argv[1]);
      globalThis.window = {_cf_chl_opt: p.cloudflare}; globalThis.location = {pathname: p.path || '/'};
      const button = {innerText: p.button, checkVisibility: () => true, closest: () => null};
      globalThis.document = {body: {innerText: p.text},
        querySelectorAll: (s) => s === 'a,button' && p.button ? [button] : []};
      process.stdout.write(JSON.stringify(eval(process.argv[2])));"""
    done = subprocess.run(
        [node, "-e", stub, json.dumps(page), read.USER_NEEDED_JS], capture_output=True, text=True, timeout=30,
    )
    assert json.loads(done.stdout) == why, done.stderr
    browser = Page([_posts(1)])
    browser.user_needed = why
    note = read._read(browser, "posts()", 0, None).get("note")
    assert note is None if told is None else told in note


def test_without_a_script_the_text_and_links_come_back():
    result = read._read(Page([[{"text": "Home", "href": "https://a.test/"}]]), "", 0, None)
    assert result["text"].startswith("A long enough") and result["links"][0]["text"] == "Home"
