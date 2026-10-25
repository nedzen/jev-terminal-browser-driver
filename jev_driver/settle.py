"""The page's own lifecycle: navigation, settle, and the guarded in-page read.

`Browser` owns the CDP session; this mixin owns waiting for a document to exist and
for an app to finish rendering, plus the one exception type that says a document
changed underneath a decision. `StalePage` lives here so both this module and
`browser` can name it without an import cycle.
"""

import time

SETTLE_JS = """(async () => {
  // jev-settle
  const MIN_DWELL = 1200, QUIET = 700, CAP = 10000, STEP = 100;
  const started = performance.now();
  let last = -1;
  let lastResources = -1;
  let lastChange = started;
  while (performance.now() - started < CAP) {
    const len = document.body ? document.body.innerText.length : 0;
    // Text alone is not enough on a cold launch: the shell can hold still while the
    // app is still fetching, so a resource count that moves also resets the quiet.
    let resources = 0;
    try { resources = performance.getEntriesByType('resource').length; } catch (e) {}
    if (len !== last || resources !== lastResources) {
      last = len;
      lastResources = resources;
      lastChange = performance.now();
    }
    const now = performance.now();
    if (len > 0 && now - started >= MIN_DWELL && now - lastChange >= QUIET) break;
    await new Promise((resolve) => setTimeout(resolve, STEP));
  }
  return Math.round(performance.now() - started);
})()"""


class StalePage(ValueError):
    """A decision no longer refers to the observed page."""


class PageSettle:
    """Navigation and settle, mixed into Browser."""

    def _navigate(self, url, timeout=15):
        """Page.navigate returns before the old document is gone. Wait for the new one.

        Then let it settle: `readyState: complete` says the document exists, not that
        the app rendered, so a read fired on that signal samples the shell.

        A load failure arrives in the navigation result (``errorText``), not as a CDP
        error: the tab lands on chrome-error://chromewebdata/ with no title and no
        text, which used to read as a successful empty page after three full settle
        waits. Report the failure instead of sampling the error document.
        """
        try:
            before, href = self.evaluate("[performance.timeOrigin, location.href]")
        except (RuntimeError, StalePage, TypeError, ValueError):
            before, href = None, ""
        if (href or "").split("#")[0] == url.split("#")[0] and "#" in url:
            before = None
        navigation = self.call("Page.navigate", url=url)
        failure = str((navigation or {}).get("errorText") or "")
        if failure:
            raise RuntimeError(f"Navigation failed: {failure}")
        deadline = time.monotonic() + timeout
        while before is not None and time.monotonic() < deadline:
            try:
                if self.evaluate("performance.timeOrigin") != before:
                    break
            except (RuntimeError, StalePage):
                pass
            time.sleep(0.05)
        self._settle()

    def _value_quietly(self, expression, **params):
        """A best-effort in-page read. A document that changes or closes is normal."""
        try:
            response = self.call("Runtime.evaluate", expression=expression, returnByValue=True, **params)
        except (RuntimeError, StalePage):
            return None
        return (response.get("result") or {}).get("value")

    def _settle(self):
        """Bounded wait for the page to stop rendering. Never raises."""
        self._value_quietly(SETTLE_JS, awaitPromise=True)

