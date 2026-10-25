# wwwdrive MCP diagnostic battery — 2026-10-25

A 24-case live battery against the `wwwdrive` MCP server (`drive`, `read`, `status`),
triaged and fixed. Every finding below was reproduced before it was believed, and
every fix has a test that was checked to fail with the production hunk reverted.

## Environment

| Fact | Value |
|---|---|
| OS | macOS 26.6.2 (build 25G83) |
| Host Python (`python3`) | 3.12.8 |
| Project interpreter (`uv run`, used by the MCP server) | 3.13.15 (`./.venv`) |
| `terminal-browser` | v0.11.1 |
| `wwwdrive` package (installed metadata) | 1.1.0 (checkout `main`, `1.2.0` unreleased) |
| Decision model | `jev-1.13.0` (default in `jev_driver/model.py`) |
| Browser | one terminal-browser instance, one tab, overlay on (`lease.hud_open()` default true) |
| Credentials | read from the existing env file; no key, token or page body is printed here |

The battery client and its patches live outside the repo, at `/tmp/xscrape`
(`diaglib.py`, `diag_run.py`, `diag_results*.json`). They are not product code and are
not committed; the patches are described under F3/F9.

## Method

- One MCP stdio server process per batch (`diaglib.MCP`), so a 24-case battery costs
  six processes, not 24. Two clients: active (paints the overlay) and passive
  (`WWWDRIVE_DEBUG=0`, reads the panel without repainting it).
- Each case records a verdict, wall time, the page's own URL/title, extracted data,
  and the overlay state as the call left it. `session_state()` records instances,
  tabs and panes so the hygiene half of every run is checkable.
- Findings were reproduced with targeted 5-line probes before any code was read, and
  the suspect function was then read. Timing claims are from the battery JSON.
- Gate: `uv run pytest` and `uv run ruff check .`, run with the browser shut down
  (`docs/known-issues.md` gotcha 9), then the browser restarted. Final gate:
  **708 passed**, `ruff: All checks passed`.
- All fixes are local commits on `main`; nothing was pushed.

## Findings

| ID | Sev | Finding | Status | Commit |
|---|---|---|---|---|
| F1 | High | A navigation that fails to load is reported as a successful empty read | **Fixed** | `54f8b69` |
| F2 | High | Reads look poisoned after F1 (good URLs return `success: true`, `data: null`) | **Rejected** — not reproducible; the `data: null` is the F3 harness bug | — |
| F3 | Medium | The outline path returns `outline: []` on some sites | **Rejected** as a product bug; **harness bug fixed** | — |
| F4 | Medium | `drive` reports `blocked` on a task it completed (raw JSON response page) | **Fixed** | `536fe6d` |
| F5 | Medium | "scroll to reveal, then click" cannot complete (overlay covers the target) | **Fixed** | `a805f02` |
| F6 | Medium | `drive` on Hacker News reaches the story, then the model says BLOCKED | **Open** — model-level, end-state rescue cannot see the source site | — |
| F7 | Low | A read that returns nothing costs three settle waits | **Reduced** (one settle); `empty` marker proposed, not shipped | `3ecf10c` |
| F8 | Low/Unknown | `hud.json` says open while the panel is collapsed | **Rejected** — transient by design; the next call reconciles | `8d64f8f`+ test |
| F9 | Info | Stale GitHub selectors in the harness | **Fixed** (harness only) | — |

### F1 — a failed navigation is a successful empty read (High, fixed)

**Evidence.** `read` on `http://127.0.0.1:9/` returned `success: true`, `error: null`,
`outline: []`, `url: "chrome-error://chromewebdata/"` and took **30.38s** (2/2 runs).
The tab had landed on Chrome's error document.

**Repro.** `read {"url": "http://127.0.0.1:9/"}`.

**Cause.** `Page.navigate` reports a load failure in the navigation *result*
(`errorText`), not as a CDP error. `browser._navigate` ignored it and waited for a
document that never loaded: the wait loop, then `_settle`, then two more settle passes
from `page_read.read_page` (an empty page never satisfies the settle's `len > 0` exit).
The error page is a document with no title and no text, so it looked like a successful
read of an empty page.

**Fix.** `_navigate` raises `RuntimeError("Navigation failed: net::ERR_…")` when the
navigation result carries `errorText`, before any settle. `read` answers
`success: false` with the failure; a drive that cannot open its tab now prints the
blocked JSON shape instead of a traceback the MCP handler reported as "driver failed
with no output".

**After.** 0.22s, `success: false`, `error: "Navigation failed: net::ERR_UNSAFE_PORT"`.
Port 9 is refused by Chrome as an unsafe port before connecting, which is why this
session saw `ERR_UNSAFE_PORT` where the original report saw `ERR_CONNECTION_REFUSED`.
A refused connection on a normal port goes through the same path:
`http://127.0.0.1:65500/` → 0.2s, `success: false`,
`error: "Navigation failed: net::ERR_CONNECTION_REFUSED"`.

**Tests.** `tests/test_navigation_settle.py::test_a_navigation_that_fails_to_load_is_an_error_not_a_page`
and `::test_a_failed_navigation_in_a_drive_reports_blocked_not_a_traceback`. Both fail
with the two production hunks reverted.

**Caveat.** The tab is left on the error document; a failed read does not restore the
previous page. Nothing in the report depends on that, and it is not changed here.

### F2 — "poisoned session" after F1 (High, rejected)

**Evidence claimed.** After F1, reads of good URLs returned `success: true` with
`data: null` (HN, books.toscrape).

**Repro attempt.** Same server process: dead-host read, then script reads of
`news.ycombinator.com` and `books.toscrape.com`. Both returned correct data
(`rows: 30`, `rows: 20`) and correct URLs. The 24-case battery also reads those sites
successfully after its dead-host case, in the same process.

**Cause of the observation.** `data: null` is what a caller sees when it reads
`result["data"]["data"]` on an *outline* read: outline results carry `outline` at the
top level and have no `data` key. That is the harness bug in F3. There is no
session-level poisoning: every call discovers and adopts a page independently, and
F1's error document is a normal document that the next navigation replaces.

**Status.** Rejected as a product defect. The harness now reads result fields where
they actually live.

### F3 — the outline path under-reports (Medium, rejected / harness fixed)

**Evidence claimed.** `outline: []` with a correct title on HN and books.toscrape,
while script reads found 30 rows / 20 products. The big-page outline case recorded
`outline_rows=0`.

**Repro.** Run `OUTLINE_JS` as a caller script, then the outline path, and read the
result keys:

```
read {"url": "https://news.ycombinator.com/"}          -> keys ['outline','title','url','success','browser'], 60 rows
read {"url": "https://books.toscrape.com/catalogue/page-1.html"} -> 60 rows
OUTLINE_JS as a script on the same pages               -> 60 rows (its own filters, unchanged)
```

The outline path is fine on every site tried, including the Wikipedia list page
(60 rows). The battery's own case read `d["data"]["outline"]`; an outline result has
no `data` key, so it always recorded zero. The recorded `title` was correct because
it also comes from the top level.

**Status.** Rejected as a product bug. Harness patched: `diag_run.py` now takes
`outline` from the result when the result has it. The `skip`/`visible` filters in
`OUTLINE_JS` are unchanged — there was nothing to fix.

### F4 — a completed task reported blocked (Medium, fixed)

**Evidence.** `drive` on `https://httpbin.org/forms/post` filled
`custname: "Jev Diag"`, submitted, and the response JSON carries the value — and the
run ended `blocked` with `why: "Stopped: the page was still only short labels, not a
document."`, after rejecting a DONE at p=0.99.

**Repro.** The same drive; then check the served page:
`read {"url": "https://httpbin.org/json", "script": "return document.body.innerText"}`
and apply `page_is_shell` to its text → `True`. The body is 21 lines like
`"custname": "Jev Diag"`, 429 chars: no sentence, no long line, fewer than 40 lines,
so the shell heuristic fires.

**Cause.** `readiness.page_is_shell` defines a page as a shell when there is no
sentence and not enough text. A raw JSON response page is a finished document with
exactly that shape, so the DONE floor (`done_floor_ok`, which refuses a DONE on a
shell) could never accept it.

**Fix.** `page_is_shell` first asks `structured_payload`: text that parses as one JSON
value (object or array) is a document. Page text is capped at 6000 chars upstream, so
a larger document arrives truncated mid-value; the fallback requires every line but the
possibly cut last one to look like a JSON fragment. A brace-y page with prose lines is
still a shell.

**After.** The form drive is `done`, `final_url https://httpbin.org/post`; 11.2–11.7s across runs.

**Tests.** `tests/test_structured_pages.py` (2 tests: whole-body parse, truncated
body). Both fail with the `readiness.py` hunk reverted.

### F5 — the overlay vetoes the click it floats over (Medium, fixed)

**Evidence.** `drive` pagination on `books.toscrape.com`: four `Scroll down`s, then
the model chose `next`, and the run ended `blocked` with
`why: "Stopped: the click was chosen but the page changed before it was sent."`
The run log shows the real refusal:

```
{"event":"stale","kind":"click","label":"next","reason":"field_changed",
 "probe_reason":"not_actionable",
 "probe":{"enabled":true,"visible":true,"visiblePlain":true,"opacity":"1","boxed":true}}
```

Everything the probe measures is true, so the failing bit is the hit-test. Measured on
the page with the overlay painted: `next` link centre `(853, 983)`; the HUD panel rect
`[572, 783, 340, 252]` — the link is under the panel, `elementFromPoint` returns a
`SPAN` inside the overlay, and `e.contains` fails. The panel was
`pointer-events: auto`, so it is also a real input target: a synthesized click there
would toggle the panel instead of following the link. This is not only a driver
problem — the human cannot click a page control under the 340×252 panel either.

**Cause.** `probe._probe_expression` and the executor's own pre-check in
`ops.browser_operation` both hit-test with `document.elementFromPoint`, which knows
nothing about which layer is the driver's own.

**Fix.** Three layers, all needed:

1. `snapshot.js` grows `cache.topAt(x, y)`: the topmost element under a point that is
   not inside `[data-jev-hud]`. Probe and executor use it, so the overlay stops
   counting as coverage. A page overlay over the target still refuses (`hit: false`).
2. The executor adds the `jx` class to the overlay root around the synthesized click
   and removes it after, so the browser's real hit test cannot route the input into the
   driver's own panel (the header remains `pointer-events: auto` by design).
3. The panel body is click-through in CSS; only the header takes input, so the page
   under the panel stays usable for the human. Trade-off, accepted: the panel body
   loses text selection and its own scrollbar. Long panels are capped at 52vh; the
   `why`/steps sections are readable without scrolling in normal use.

**After.** The pagination drive is `done`, `final_url .../page-2.html`, in 2.6–3.6s
across runs (4 scrolls + `next` + DONE in one run, 8 ticks in another — same end
state). Overlay re-checked live: `.jpanel` computed
`pointer-events: none`, header `auto`, the point at the panel centre now resolves to
the page (`OL`), and `next`'s centre resolves to the link itself (`A`).

**Tests.** `tests/test_geometry_probe.py::test_the_overlay_exemption_is_only_for_the_drivers_own_layer`
(runs the real probe JS in node; the page-overlay half is the negative control),
`::test_the_page_side_hit_stack_ignores_the_overlay`, and
`tests/test_cdp.py::test_pointer_input_takes_the_overlay_out_of_the_hit_test`
(asserts `classList.add('jx')` precedes the mouse events and `remove('jx')` follows).
All three fail with the production hunks reverted.

**Known limitation.** A document that has been open since before this change keeps the
`<style>` block it was born with (the overlay's style is created with the root element
and not re-created on later paints). In such a tab the CSS half of the fix and the
`jx` rule are absent until the next document. The probe/executor half (`topAt`) still
applies. All diagnostic documents in this session were navigated after the fix, so the
battery numbers reflect the fixed style.

### F6 — goal reached, reported failed (Medium, open)

**Evidence.** `drive` on HN with goal "open the first story": the click opens
`https://bigwhalehunting.com/workforce/` (the top story's destination), and the model
then chooses `BLOCKED` at p=0.62 (DONE 0.31). Run log: `model_blocked`,
`done_p: 0.31`.

**Cause.** Model-level: after the external article opened, the model judged the goal
not met (the goal's wording names an "article or an item?id= page"). The driver's
end-state rescue (`readiness.end_state_reached`) could not fire: it requires every
goal step to be evidenced by the final page or this run's actions, and the goal's first
step is "On Hacker News" — the destination page and the clicked label carry neither
"hacker" nor "news". QED: the source site is context, but the evidence model treats it
as an end-state requirement.

**Status.** Open; not fixed on purpose. The two candidate fixes both weaken a
false-DONE gate:

- include the run's *starting* URL/title/host in the evidence for the rescue — small
  and principled ("on X" names where the run began), but it touches the goal-evidence
  model that `test_end_state_guard.py` guards;
- exempt the first goal step from end-state evidence — broader, and it would let more
  BLOCKED runs be rescued as done.

Proposal for a separate change: add the start page to `_visible_text` evidence in
`end_state_reached` only (not in the DONE path), with a test that a run starting on X
and ending on Y does not become DONE when Y is unrelated. This needs a design call,
not a drive-by edit.

### F7 — an empty read costs three settles (Low, reduced)

**Evidence.** PDF read: `success: true`, 0 lines, **30.38s**; three consecutive reads
on the PDF page took 67s (~22s each). `httpbin/status/404` (empty body): 30.67s.

**Cause.** `read_page` settles and looks again whenever the answer is empty or the page
looks like a shell — up to two extra passes. On a document that will never render text
(a bodyless 404, the PDF viewer) `SETTLE_JS` cannot exit early (`len > 0` is its exit
condition), so each pass pays the full 10s cap and returns the same nothing.

**Fix.** Before paying for another look, ask the page whether anything is still
moving (`page_read._page_still_working`): two samples 200ms apart of `readyState`, body
text length and completed resource count. A finished document holding still ends the
retry (pay once and return the empty answer); a page still arriving retries exactly as
before. A probe that cannot answer falls back to retrying, so the pre-fix behaviour is
the floor.

**After.** PDF 10.57s, 404 10.77s: one settle instead of three. The dead-host case is
now 0.2s (F1).

**Test.** `tests/test_navigation_settle.py::test_an_empty_read_on_a_finished_page_does_not_settle_again`
fails with the `page_read.py` hunk reverted.

**Still open (proposal, needs a surface decision).** The remaining ~10s is the settle
wait itself, and the result still says `success: true` with nothing in it — a caller
cannot tell "the page is empty" from "the read failed to find anything" without
inspecting the payload. Proposed field: `empty: true` on a successful read whose
payload carries no content, plus the settled duration. That is a result-surface change,
so it is proposed here rather than shipped.

### F8 — two sources of truth for the panel's open state (Low/Unknown, rejected)

**Evidence claimed.** One battery case saw `open: false` in the panel while
`~/.cache/wwwdrive/hud.json` said `{"open": true}`.

**Investigation.** There are indeed two writers: the page (`window.__jevHudOpen`,
mirrored into `sessionStorage.__jevHud`) and the file (`hud.json`, written by Python).
They are reconciled in both directions within one driver call:

- `Browser._hud_eval` reads the value each paint returns and calls `save_hud_open`
  when it differs, so a collapse made in the page is written back;
- `Browser._keep_hud_toggle` reads the page value before a navigation replaces the
  document, so a collapse survives a cross-origin read.

Measured live: collapse the panel with a page-side click on its header while a read is
in flight → after that same call `hud.json` is `{"open": false}`; the next read keeps it
collapsed; re-opening writes `{"open": true}` again. The recorded mismatch is a
snapshot between calls (the page is authoritative and the file catches up on the next
call); with no driver call in between, the file is stale by definition. Not a product
defect, and no fix shipped.

**Test added** (locks the claim, not new behaviour):
`tests/test_hud_staleness.py::test_a_paint_saves_the_panel_state_the_page_ended_up_with`.
It fails when the `save_hud_open` call in `_hud_eval` is removed.

### F9 — stale GitHub selectors in the harness (Info, harness fixed)

**Evidence.** `stars` came back `null` on a page the reader saw as "54.7k stars".

**Investigation.** The battery used `#repo-stars-counter-star`, which the page does not
render for this (signed-out) session: probing the live DOM finds no
`#repo-stars-counter-star`, no `a[href$="/stargazers"]`, no "Star" button — the repo
header GitHub serves here has 276 links and 4.4k characters of text, and no star
control at all. That is a harness expectation, not a product defect.

**Harness patch.** The star read now falls back from the counter to the stargazers
link, and the case's verdict does not depend on it (it asserts the page title). The
recorded row still shows `stars=None` because the DOM has no star control to read —
the number reported is now the DOM fact, not a broken selector.

## Battery re-run — before / after

Same 24 cases, same machine, same browser; `pass` means the case's own assertion.
Full runs after the fixes: **17 PASS / 6 FAIL / 1 INFO before → 22 PASS / 1 FAIL /
1 INFO** (final run). The two runs before it scored 21/2/1: the same HN failure plus
one `github issues tab` flake (see "Still red").

| Case | Before | After | Note |
|---|---|---|---|
| read: wikipedia article | FAIL 3.25s | PASS 1.64s | before: the human had collapsed the panel; `issues: [panel collapsed]` |
| drive: wikipedia search | PASS 8.06s | PASS 5.95s | |
| read: hacker news front | PASS 2.42s | PASS 2.38s | 30 rows |
| drive: HN open first story | FAIL 1.24s | **FAIL 2.55s** | F6, open (model-level; this run chose BLOCKED without clicking) |
| read: github repo | PASS 4.2s | PASS 3.33s | `stars=None` is the page's DOM (F9) |
| drive: github issues tab | PASS 2.89s | PASS 1.86s | flaky; see "Still red" |
| read: duckduckgo html | PASS 2.44s | PASS 2.49s | |
| read: pypi project page | PASS 4.87s | PASS 2.85s | |
| read: raw JSON endpoint | PASS 4.94s | PASS 2.42s | |
| drive: fill + submit form | FAIL 16.05s | PASS 11.65s | F4 |
| read: 3-hop redirect | PASS 5.34s | PASS 3.32s | |
| read: HTTP 404 page | PASS 30.67s | PASS 10.77s | F7 (one settle) |
| read: books page 1 | PASS 3.49s | PASS 1.54s | |
| drive: catalogue pagination | FAIL 3.71s | PASS 3.56s | F5 (8 ticks this run: extra scrolls, same end state) |
| read: books page 2 differs | PASS 2.33s | PASS 0.2s | |
| read: deep scroll x10 | PASS 4.97s | PASS 4.98s | scrollY 4700 this run; page height varies |
| read: react.dev (SPA) | PASS 2.83s | PASS 1.83s | |
| read: chinese wikipedia | PASS 3.59s | PASS 3.55s | |
| read: outline of big page | FAIL 3.0s | PASS 1.56s | F3 harness fix (60 rows) |
| read: invalid url | PASS 0.21s | PASS 0.22s | |
| read: unreachable host | FAIL 30.38s | PASS 0.23s | F1 |
| read: PDF document | INFO 30.38s | INFO 10.58s | F7 (INFO by design: no text to read) |
| read: 3 repeats, no new tab | PASS 67.1s | PASS 3.4s | the 67s was three PDF reads; the panel stayed open/fresh in both runs |
| env: cold start adopts tab | PASS 5.75s | PASS 5.77s | one instance, one tab |

### Still red

- **`drive: HN open first story`** — F6 above. Always red, for two different
  model-level reasons across the runs: the model sometimes opens the story and then
  says BLOCKED (p=0.62), and in the final run it said BLOCKED on the HN front page
  without clicking anything. The goal is reachable; the driver's rescue has no
  evidence for the source site. Not fixable without a design call.
- **`drive: github issues tab`** — flaky: failed in 2 of 3 full-battery runs after the
  fixes, passed the third (and passed before them). Passed 9/9 in targeted runs: 3×
  the standalone case, 3× immediately after the preceding `github_read` case, and 3×
  with the full preceding battery prefix. On the failures the click is reported
  `via: pointer` with the page unchanged, i.e. GitHub's own client-side handling of
  that anchor did not navigate. A/B evidence that the overlay fix is not the cause:
  the identical act path (adopt page → observe → `Browser.act` on the Issues node →
  URL) succeeds in-process, and 3 prefix runs with the `jx` toggle removed pass the
  same way. Not in the F1–F9 list; left open, next step a dispatch-time trace
  (coordinates + `elementsFromPoint` + `scrollY` at the moment of input) inside a full
  battery run.

## Not yet covered / new environments to try

Ideas for the next battery; none of these are covered by the 24 cases above.

- **Background CDP mode.** `drive`/`read` with `background: true` against a separate
  `cdp_url`: no visible pane, and a clicked page may not have a layout at the same
  viewport size. Assert `visibility: background` and that no pane is split.
- **Throttled / offline network.** CDP `Network.emulateNetworkConditions` (slow 3G,
  then offline) across a read and a multi-step drive. What should `_settle` do when
  resources trickle? Does `read` still answer inside its timeout? This is the natural
  stress test for F1/F7.
- **Iframes.** A page whose only content is inside a same-origin and a cross-origin
  iframe (e.g. a checkout form). Currently the outline and the snapshot see only the
  top document; a click inside an iframe cannot be targeted at all. Worth recording as
  a documented limitation before it is reported as a bug.
- **Cookie walls / consent banners.** A page that shows a modal on first load and
  navigates after consent (e.g. a news site). Tests the "covered target" path and the
  overlay interaction (F5) against a *page* overlay, which must still refuse.
- **Auth walls and 401 pages.** A read of a URL that redirects to a login form; and a
  drive whose goal needs an authenticated page. Checks that the error surface is honest
  when the page is a login shell rather than content.
- **Narrow desktop pane.** A terminal split at 400–700px: the overlay is 340px
  wide, so the panel covers most of such a pane and the F5 hit-test exemption
  becomes the common case rather than the corner case. (Desktop only — mobile
  is not a target.)
- **Huge pages / truncation.** A page past 6000 chars of text and past `MAX_RESULT`
  (80k) script output: what `read` returns, whether `truncated: true` is set, and
  whether `page_is_shell`'s JSON fallback survives the cut at scale (F4's fallback is
  only tested to a ~200-char cut).
- **Concurrent servers on one tab.** Two MCP servers (or a drive and a read) against
  the same tab at once: the lease takes `target` both times, and `last-page.json` /
  `hud.json` are shared. This is close to what the active/passive pair already does,
  but concurrent *writes* (two drives) are untested.
- **Long drive budgets.** A goal that needs 20+ ticks (multi-page pagination) with
  `max_steps` 30 and a `time_budget_s` just below the need: does the budget stop land
  as `blocked` + `time_budget`, and is the discarded decision really not executed?
- **A restarted browser mid-drive.** Kill terminal-browser while a drive is between
  ticks: the adopted-tab path (`continuable_or_adopted`) is tested at start, not after
  a failure.

---

# Round 2 — 2026-10-25 (evening)

Round 2 was delegated to the same durable agent and **stopped partway**: three fixes
landed and were accepted, one was finished by the coordinator, and the per-environment
battery was never run to completion. This section records exactly what is settled and
what is still open, so nobody mistakes the table below for full coverage.

## Scope change

The product runs on **desktop only**. Mobile is not a target: `Emulation.setDeviceMetricsOverride`
at phone sizes was dropped, and no mobile-specific fix was shipped. The overlay case that
matters is a **narrow desktop pane** — terminal splits on this machine measure 469 / 589 /
665 / 1450 px — because that is where the 340px panel competes with page content.

## Fixes accepted in round 2

| Commit | Finding | What changed |
|---|---|---|
| `5aa88ac` | Click trace gap | The executor's target evaluation now returns the coordinates it will use, the scroll position and the `topAt` answer (tag, short label, anchor href); `browser_operation` returns it as `dispatch` and `Browser.act` writes it into the act run-log event. Internal only — no tool-result field was added. This is what makes a "page unchanged" click diagnosable from the log instead of by re-measuring the page by hand. |
| `048cbff` | Truncation reported as a malformed script | `read_expression` cuts JSON at `MAX_RESULT` (80k) and returns `{truncated: true, json: prefix}`. The prefix cannot be parsed, so `_read_once` answered `success: false, error: "script result was not JSON"` — blaming the caller's script for a value that was merely large, and the dead `out["truncated"]` line could never run. Now answers `success: false, truncated: true` with the size and the remedy ("narrow the script"). |
| `04d8ec0` | A drive that dies after its first tick looks like a goal failure | When a drive faults after emitting tick rows, its final `{"status":"blocked","error":…}` goes to stderr. The handler only read stderr when stdout had no rows, so the caller got `error: null` and the last action as `why`. Now the drive's own reason is used when it exits non-zero with rows; ordinary blocked runs are unchanged. |
| `65f12e0` | A killed browser escapes as a traceback | `_send_locked`, `connect` and `_recv_until` caught `websocket.WebSocketException` alone; a dead browser raises `BrokenPipeError`, an `OSError` that escaped the catch and reached the caller as a raw traceback instead of the `_connection_fault` shape every other browser-death path produces. Found by round 2 while exercising "restart mid-drive"; committed by the coordinator after gating the working tree. |

Gate after these: **717 passed**, `ruff check .` clean (run with the browser shut down,
then restarted).

## Environment coverage — honest status

| # | Environment | Status | Notes |
|---|---|---|---|
| 1 | Narrow **desktop** pane (400–700px) | **Not run in round 2** | The round-1 geometry work (`a805f02`) was measured against a 340×252 panel over books.toscrape's "next" link centre. Not re-measured at a deliberately narrow pane. |
| 2 | Background CDP mode (`background: true`) | **Not run** | Supervisor only. |
| 3 | Iframes | **Not run** | Expected to be a *documented limitation* (top document only), not a bug — needs confirming before it is reported as a defect. |
| 4 | Cookie / consent wall | **Not run** | Exercised only incidentally on x.com. |
| 5 | Auth wall / 401 | **Not run** | Needed to check the error surface is honest on a login shell. |
| 6 | Slow page (`httpbin.org/delay/5`) | **Not run** | Settle cost on a deliberately slow response is unmeasured. |
| 7 | Huge page / truncation | **Partly covered** | `048cbff` fixes the >80k script path and adds tests for it; the `page_is_shell` JSON fallback past a 6k text cut is still only tested near ~200 chars. |
| 8 | Two servers on one tab | **Not run** | Concurrent *writes* (two drives on one tab) remain untested; the active/passive read pair is exercised throughout. |
| 9 | Browser restart mid-drive | **Partly covered** | `65f12e0` fixes the broken-pipe escape found while setting this up; the full mid-drive kill sequence was not driven end to end. |
| 10 | `time_budget_s` / `max_steps` boundaries | **Not run** | Round-1 usage was well inside the budgets. |

The round-1 battery (`17 PASS / 6 FAIL / 1 INFO` → `22 PASS / 1 FAIL / 1 INFO`) is
unchanged by round 2; the two remaining red cases are the ones listed under F6 and the
github-issues flake.

## Still open

- **F6 (design call, unchanged).** A drive can reach the destination and still report
  `blocked` because end-state rescue cannot evidence a goal whose words describe the
  *source* ("On Hacker News"). Both candidate fixes weaken the false-DONE gate, so this
  stays a decision for the owner, not a patch.
- **`drive: github issues tab` flake.** 2 of 3 full batteries failed, 9/9 targeted runs
  passed, and A/B showed the round-1 overlay fix is not involved. `5aa88ac` now records
  coordinates, `topAt` and the act result, so the next occurrence can be diagnosed from
  the log instead of by hand.
