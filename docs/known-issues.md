# Known issues

Open faults and durable gotchas. Process/fleet seating details are omitted —
only rules that still affect the product or how you test it.

## Product

| ID | Issue | Status |
|---|---|---|
| P1 | Visible provisioning fails from Hermes-TUI-in-cmux (nests in herdr). Rule: **root terminal always**, tabs after first pane, never herdr. | Mitigated by cmux-first + root-terminal blocker; re-verify in live cmux |
| P2 | Stray background browsers; no idle TTL / reaping | Open — do not half-wire a reaper |
| P3 | Stale pane titles mislead operators | Cosmetic / open |
| P4 | CLI `--split-dir=right` fails; correct is `--split right` | Open ergonomics |
| P5 | Enter-submit form-field half declined (searchbox shipped). Do not revive silently | Declined |
| P6 | Debug overlay repainted only during a drive; reads restored the last drive's snapshot. | Fixed — reads paint a `READ` state; age stamp and `restored` label stay |
| P7 | Debug overlay's panel covered page controls: hit-test read "covered", click never sent, and a human could not click a page control under it either. | Fixed — `topAt` hit-tests through `[data-jev-hud]`, the executor clears the overlay for input, panel body is click-through; probe test + executor test |
| P8 | A read of a document that never renders text still costs one full settle (~10s) and still returns `success: true` with nothing in it. | Open — surface proposal: an `empty` field; see `docs/diagnostics-2026-10-25.md` F7 |
| P9 | `drive` "open the first story" on Hacker News reaches the story and the model says BLOCKED; the end-state rescue cannot evidence the goal's source site ("Hacker News"). | Open — needs a goal-evidence design call, not a drive-by edit (F6) |
| S1 | Large BLOCKED-unjustified cluster (GitHub search/trending, Kalshi, Polymarket, …) | Open sev-2 |
| S2 | FALSE-DONE exhibits; gates #23/#26 + mid-band evidence shipped — next window must add **zero** new sev-1 | Watch |
| S3 | X-cluster: no code lever (enumeration + budget-outs) → re-scope or defer | Open |
| S4 | Flaky N=10s winners; H4 token experiment still open | Open |

## Gotchas (will bite you)

1. **Model DONE is a claim** — check `final_url` / `page_text` / `final_view`.
2. **Short loading pages** omit `scroll_down` until taller than the viewport;
   BLOCKED must **wait/hydrate**, not rescue immediately (Kalshi / Polymarket / X).
3. **Live isolation:** quarantine `last-page.json` between tests; harness waits
   for log quiet (~2s) between manifests. Ambient cmux splits pollute leak tests.
   A live surface also refuses `close-surface` without `--force` while its
   provisioned command runs, and cmux re-assigns surface refs as panes go away:
   a cleanup that treats that refusal as final leaks a pane per run, and a batch
   of refs captured up front addresses the wrong panes. Close one surface at a
   time and force-retry only on `confirmation_required`.
4. **Never `Target.closeTarget`** on terminal-browser Electron (TUI PageHost crash).
5. **Do not add exists-checks** on cmux socket detection in unit tests (fake paths).
6. **Env isolation:** tests asserting routing must clear `CMUX_*` / `HERDR_*`.
7. **Ledger-before-gate is forbidden** — record outcomes when the gate closes.
8. **W-tier** owner-held; **X-tier** never automated.
9. **A running terminal-browser poisons the gate.** With an instance up,
   `test_watch` and `test_lifecycle` fail (discovery reuses the live browser
   instead of spawning), and the failures look like regressions. Run
   `terminal-browser shutdown` before `uv run pytest`, or check this first.
10. **The overlay is the driver's own layer, not the page's.** Anything that
    hit-tests a point (`elementFromPoint`, `elementsFromPoint`, CDP input) sees
    the panel; anything that decides whether a target is covered must go through
    `cache.topAt` and the `jx` class. Re-enabling `pointer-events` on the panel
    body, or dropping `topAt`, brings back silent `not_actionable` refusals. A
    document that predates the overlay's current `<style>` block keeps the old
    rules until it navigates (the root, and its style, are created once).

## Reviewer posture

Wire + suite + mutation first. Trivial-page live rituals are retired. Run a
cheaper observe-only check before theorizing. See historical review protocol in
git (`docs/review-protocol.md` pre-synthesis) if you need the HTML verdict markers.
