"""The tool as an agent gets it: `wwwdrive-mcp` on stdin, the visible browser, the real model."""

import json
import subprocess
import sys

import pytest
from conftest import PAGES

from jev_driver.model import load_decision_key, load_text_key


@pytest.fixture()
def tool():
    server = subprocess.Popen([sys.executable, "-m", "jev_driver.mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              text=True)

    def call(name, **arguments):
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
        server.stdin.write(json.dumps(request) + "\n")
        server.stdin.flush()
        return json.loads(json.loads(server.stdout.readline())["result"]["content"][0]["text"])

    yield call
    server.stdin.close()
    server.wait(timeout=10)


@pytest.mark.skipif(not (load_decision_key() and load_text_key()), reason="needs both model keys")
def test_a_search_and_a_link_in_a_new_tab_then_a_read(tool, website, tab):
    PAGES["/shop"] = """<h1>Garden shop</h1><p>Search our catalogue of tools for the garden and the yard.</p>
      <label>Search <input id=q type=search></label><button onclick="find()">Find</button><ul id=out></ul>
      <script>const find=()=>out.innerHTML=/trimmer/i.test(q.value)
        ? '<li><a href="/trimmer" target=_blank>String trimmer T200</a><li><a href="/hose">Garden hose</a>'
        : '<li>Nothing found'</script>"""
    PAGES["/trimmer"] = "<h1>String trimmer T200</h1><p>Cuts grass with a spinning line. Price: 129 euros.</p>"
    goal = "Search for 'trimmer' and open the String trimmer T200 page; done when its price shows"
    ended = tool("drive", url=f"{website}/shop", goal=goal)
    assert (ended["status"], ended["url"]) == ("done", f"{website}/trimmer"), ended
    page = tool("read")
    assert page["url"] == f"{website}/trimmer" and "129 euros" in page["text"]


def test_a_dead_address_is_an_error_not_an_empty_page(tool, tab):
    result = tool("read", url="http://127.0.0.1:9/")
    assert result["status"] == "error" and "ERR_" in result["error"]
