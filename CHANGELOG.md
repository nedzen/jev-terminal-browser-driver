# Changelog

All notable user-facing changes, newest first. Version numbers follow
[semver](https://semver.org); the project was published as `jev-driver` at
0.1.0 and is published as `wwwdrive` from 1.0.0.

## 1.2.0 — unreleased

### Added

- **`wwwdrive-mcp` console script.** The MCP server now ships in the wheel, so
  `pipx`/`uv tool install` is enough: `{"command": "wwwdrive-mcp"}`. No
  checkout, no `uv run --directory`.
- **`wwwdrive-read`** for the read CLI; `wwwdrive` stays the drive CLI.

### Changed

- Adapters run `python -m jev_driver.cli` / `jev_driver.read_cli`. The repo's
  `scripts/drive.py`, `scripts/read.py`, and `scripts/mcp.py` are shims, so
  client configs registered against them keep working.
- `status` reports `package` (installed wheel or an explicit checkout) in place
  of the checkout-only `driver_home` and `python_env` checks.
- The server version comes from distribution metadata instead of a hard-coded
  string.
- **A read lands on a rendered page.** `read` fired as soon as `Page.navigate`
  returned, so on x.com it sampled the app shell: zero articles, zero trends, no
  error. Navigation now waits for the page to stop changing (bounded, 8s cap), and
  a read that comes back empty settles and looks once more.
- **A restarted browser's tab is adopted, not duplicated.** After a relaunch the
  driver had nothing remembered, so a read opened a second tab beside the restored
  one and a url-less drive blocked with "No page to reuse". Both entry paths now
  adopt the single page that is already open, and only when it is unambiguous.
- **A shell is never accepted as the answer.** Cold launches hold the shell still
  for longer than the settle wait, so `read` also refuses a page that still looks
  like one (`page_is_shell`, the drive loop's own test) and looks again.
- **A read paints the overlay.** The panel only ever moved during a drive, so it
  sat frozen on the last decision while reads ran behind it — honest, with the age
  stamp, but useless as a monitor. Reads now publish a `READ` state with the page
  they touched, and the panel is expanded by default instead of starting collapsed.
- **The debug overlay says how old it is.** Only the drive loop paints it, and
  every later read re-installs it from `sessionStorage`, so the panel used to sit
  on an old decision looking current. It now stamps `painted_at` on each paint,
  ages that stamp in the header (refreshing while it sits there), and marks a
  panel that came back from storage as `restored · 12m ago`.

### Fixed

- A wheel built from a working tree no longer packages `plugin/.crush` agent
  state, `.cursor`, tests, docs, or the live harness.

### Removed

- **Product metrics and process forensics.** `~/.cache/wwwdrive/metrics.json` is
  no longer written; the pid/zombie/orphan/spawn/impl-hash/version-manifest
  evidence lines are gone from `drive.jsonl`. No tool result read them, and the
  live harness measures itself caller-side. The run event keeps a `run_id` (the
  pane-idle signal) and the package `version`.
- `docs/test-catalog.md` (a 950-line stale index of pytest names; use
  `pytest --collect-only`).

## 1.1.0

### Changed

- **Insights trace explicit-only on MCP** (~1.8KB/call saved by default): the
  ranked operations/targets trace needs `WWWDRIVE_DEBUG=1`; the debug overlay
  default is unchanged.
- **`WWWDRIVE_REQUEST_DEDUP` opt-in**: request-assembly de-duplication (bench
  −17.5/−21.4% input, accuracy flat), env-gated, default off.

### Internal

- `plugin/core/` stdlib-only leaf (env, budgets, result builder, trace fields).
- One result field table shared by tick rows and compact results.
- Run-log record shape declared once in `plugin/core/trace.py`.

## 1.0.0

### Renamed

- Product is **wwwdrive** (MCP server name, Hermes plugin id, settings key).
- Tools are bare: `drive`, `read`, `status` (hosts may show
  `mcp__wwwdrive__drive`).
- `JEV_DRIVER_HOME` → `WWWDRIVE_HOME`, `JEV_DEBUG` → `WWWDRIVE_DEBUG` (old names
  still read as fallbacks).
- Cache moves to `~/.cache/wwwdrive` (`~/.cache/jev-driver` is orphaned).
- Clean break for tool names and plugin directory — re-register MCP and plugin
  settings once.

### Added

- MCP stdio server for every host (`scripts/mcp.py`); schemas from `plugin/`.
- **`status`** preflight (no browser, no spend).
- Honest results: `verified: null`, stop taxonomy, capped `page_text`.
- Strict budgets (`max_steps`, `time_budget_s`, `timeout_s`) — reject, never clamp.
- Inner `time_budget_s` from first decision; outer `timeout_s` remains the kill.
- Final-view re-observe after DONE; freshness probe retries with reasons.
- Run metrics, spawn/orphan evidence, version manifest, decision provenance.
- Hardened redacted log; `read` background attach (never launches hidden browser).

### Changed

- Debug overlay on by default (`WWWDRIVE_DEBUG=0` to opt out).
- MCP error bifurcation: bad client args vs internal error (class only logged).

### Fixed

- Process-group kill for detached drives; cancelled ≠ timeout.
- Stale fill cache no longer crosses same-labeled fields (upstream #191).

### Removed

- OpenCode TypeScript plugin (MCP is the single adapter).

### Migration

1. Re-register the MCP server as `wwwdrive`.
2. Hermes: delete old `jev-driver` plugin link, re-run `scripts/install_plugin.sh`,
   re-enter **Plugins → wwwdrive**.
3. Call `drive` / `read` / `status`.
4. Optionally delete `~/.cache/jev-driver`.
