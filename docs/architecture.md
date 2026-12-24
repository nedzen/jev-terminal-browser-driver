# Architecture

wwwdrive drives a visible [terminal-browser](https://terminal-browser.dev) tab
with [Jev](https://docs.typesafe.ai/introduction) decisions. Agents speak MCP or
use the CLI; they never import the driver.

## Layout

```
jev_driver/
  mcp.py          stdio MCP server (wwwdrive-mcp): two tools, cancel, progress
  runner.py       runs one CLI call per tool call, with the hard time limit
  result.py       tick rows -> the caller's small result, with `next`
  cli.py          `wwwdrive drive | read | check`
  session.py      one page, one user of it at a time
  discover.py     find the browser that belongs to this agent, or open one
  terminal.py     which terminal the user is looking at, and how to open a pane there
  tabs.py         which tab to use: remembered, showing, or new
  read.py         read: outline or script, scrolling, saving, notes for the agent
  drive_agent.py  one tick (observe, decide, act)
  gates.py        the finish/stop gate and its side effects
  readiness.py    thresholds, goal evidence, verdict()
  act_retry.py    stale-page retries, click undo guards
  browser.py      Browser: attach, observe, act, follow a new tab
  settle.py       navigation and waiting
  probe.py        fingerprinting and the freshness probe
  ops.py          CDP input executor
  hud.py          overlay
  model.py, model_wire.py, questions.py   request, HTTP, decision protocol
scripts/mcp.py    shim for old checkout registrations
```

## Finding the user's terminal

`terminal.py` answers one question: where is the person who is talking to this agent?

1. Hosts such as Hermes strip the environment, so the variables are read from our
   ancestor processes.
2. Inside herdr they describe the terminal that started the herdr server. The herdr
   client showing our pane is used instead, so the browser opens around herdr.
3. omp and OpenCode serve every session from one background process. The agent's own UI
   process is looked up: the surface its config names (`WWWDRIVE_SURFACE`), then the one
   in our folder, then the terminal drawn to last.
4. No terminal at all (a gateway daemon): the browser gets its own window.

Only our ancestors, our agent's UI and the herdr client are read, never another shell.

## One drive tick

1. **Page**: attach to the remembered or showing tab, or open a visible browser. No
   `url`, no open page and no site in the goal: `reason: no_page`.
2. **Observe** — `snapshot.js` in-page: interactive elements + ≤6K viewport text.
3. **Decide** — Jev returns one operation + target (DONE / BLOCKED / click / …).
4. **Act** — real CDP input; stale-page retry once; a control under a
   sticky bar is scrolled clear; controls behind a full-window popup are not offered; denylist skips consequential
   labels.
5. **Finish gates** (`readiness.verdict` + `gates.FinishGates` I/O):
   - two consecutive degenerate spreads → `low_confidence`
   - weak / zero-action DONE → reject; driver may auto-scroll (`history.auto`)
   - BLOCKED → look further (≤3 scrolls) or `end_state_reached` rescue
6. **Result** — `result.drive_result` folds the tick rows and picks `next`.

The code follows the same split: `drive_agent.DriveAgent` runs the tick and
dispatches commands, `gates.FinishGates` is the one place a status becomes done or
blocked, `act_retry.RetryMethods` owns stale-page recovery, `hud.HudPaint` owns the
overlay, and `settle.PageSettle` owns navigation and waiting.

## Finish / stop gates

| Gate | Rule |
|---|---|
| `DONE_MIN` | 0.6 |
| `ZERO_ACTION_DONE_MIN` | 0.95 when `model_action_count == 0` (auto-scrolls excluded) |
| Mid-band acted DONE | `[0.6, 0.8)` needs `goal_evidenced` |
| Nav / rescue | `end_state_reached`: moved_on, non-shell, whole-word goal tokens in title/text/URL-**path**/history (host excluded), progressed ≥ steps |
| Low confidence | 2 consecutive degenerate ticks |

Calibrated from live sev-1 rows — see [live-testing.md](live-testing.md) and
[decisions.md](decisions.md). Do not retune from one run.

## Continuity and time

- One browser per terminal location; a follow-up call without `url` stays on its page.
- Every call ends inside 300 s, the longest tool timeout we rely on: drive 180 s, read
  120 s, 60 s waiting for another call on the same page, hard stop at 285 s.
- CDP: `new-tab` and detach only; never `Target.closeTarget` (TUI PageHost crash);
  websocket `suppress_origin=True`.

## Safety

- Shares the user’s logged-in profile; only drives its own tab.
- Skips `chrome://`, `devtools://`, extensions, workers.
- Credentials in visible text are redacted before the model request
  (`runlog.redact_for_wire`).
- A sign-in or a bot check is the user's to pass: `read` returns a `note` saying so.
- Never launches a hidden browser.

## Envelope

Drive is a **one-viewport click-path actor**. Aggregation / extraction over tall
multi-viewport pages is out of envelope — use `read` with `scrolls`, or an API.
Desktop Hermes preview webview is not driveable; the product is TUI-visible only.

## Logs

- `~/.cache/wwwdrive/drive.log` / `drive.jsonl` — events, never raw secrets.

## Where to go next

| Doc | Role |
|---|---|
| [live-testing.md](live-testing.md) | How to run tests + distilled live lessons |
| [decisions.md](decisions.md) | Why the gates and layout look like this |
| [known-issues.md](known-issues.md) | Open faults and gotchas |
| [roadmap.md](roadmap.md) | Open work and parked ideas |
| [../CHANGELOG.md](../CHANGELOG.md) | User-facing version history |
| [../AGENTS.md](../AGENTS.md) | Contributor working agreement |
