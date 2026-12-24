"""One visible browser and one local website for every check. See README.md."""

import os
import signal
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from jev_driver.browser import Browser
from jev_driver.session import page_session
from jev_driver.tabs import Tab

HEAD = "<!doctype html><meta charset=utf-8><style>body{margin:0;font:16px sans-serif}</style>"
PAGES: dict[str, str] = {}


class _Website(BaseHTTPRequestHandler):
    def do_GET(self):
        body = PAGES.get(self.path.split("?")[0])
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write((HEAD + (body or "Not here")).encode())

    def log_message(self, *_args):
        pass


@pytest.fixture(scope="session")
def website():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Website)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture(scope="session")
def tab(website):
    """A tab in the browser beside this terminal. A browser opened for the checks is closed after them."""
    PAGES["/start"] = "<h1>wwwdrive checks</h1>"
    with page_session(f"{website}/start") as (found, tab):
        pass  # give the browser back: test_whole.py's own calls wait for their turn on it
    yield tab
    if found.auto_launched:
        # The browser's parent runs in the pane that was opened; hanging up its shell closes the pane.
        parent = subprocess.run(["ps", "-o", "ppid=", "-p", found.key.split("-")[0]], capture_output=True, text=True)
        shell = os.getsid(int(parent.stdout))
        if shell not in {0, 1, os.getsid(0)}:
            os.kill(shell, signal.SIGHUP)


@pytest.fixture()
def visit(website, tab):
    """Show a page made of `html` and return the driver attached to it."""
    opened = []

    def go(html):
        path = f"/page{len(PAGES)}"
        PAGES[path] = html
        browser = Browser(Tab(tab.target_id, website + path, navigate=True))
        browser.HYDRATE_SLEEP_S = 0.1  # these pages are small and local
        opened.append(browser)
        return browser

    yield go
    for browser in opened:
        browser.close()
