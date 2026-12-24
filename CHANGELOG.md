# Changelog

All notable user-facing changes, newest first. Version numbers follow
[semver](https://semver.org); the project was published as `jev-driver` at
0.1.0 and is published as `wwwdrive` from 1.0.0.

## 1.2.0 — unreleased

### Added

- **`wwwdrive-mcp`** ships in the wheel: `{"command": "wwwdrive-mcp"}` is the whole setup.
- **One CLI:** `wwwdrive drive`, `wwwdrive read`, `wwwdrive check`.
- `read` has `save_to`, keeps rows a feed drops while scrolling, and adds a `note` when the
  site is signed out or checking for bots. Results carry `next`.

### Changed

- **The browser opens in the terminal you are looking at**, also from herdr, and from agents
  that strip the environment or run MCP servers in a shared background process.
- Every call ends inside 300 s.
- `drive` works inside popups that scroll, leaves optional fields blank, and scrolls a control
  out from under a sticky bar instead of giving up.

- `read` waits for the page to stop changing, and looks again when it comes back empty.
- The debug overlay is a one-line status label. `WWWDRIVE_DEBUG=0` hides it.

### Fixed

- **Ctrl-C stops the MCP server quietly.** The stdio loop died inside the
  blocking stdin read, so stopping the server printed a `KeyboardInterrupt`
  traceback on stderr. `main` now returns 130 instead: no traceback, same stop.
- Enter submits plain HTML forms.
- A run the model gave up on says so (`reason: model_blocked`).
- "Row 52" is no longer taken for "Row 51", which ended a run as done.
- An address that fails to load is an error, not an empty page.
- A page that is one JSON value counts as loaded.

### Removed

- The Hermes plugin, the skill, the `status` tool, `wwwdrive-read`, everything in `scripts/`, and
  the live harness. Register `wwwdrive-mcp` instead of `scripts/mcp.py`.
- `drive.log` and `metrics.json`; `drive.jsonl` is the one log. `WWWDRIVE_REQUEST_DEDUP`.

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
