# Known issues

Open faults and durable gotchas. Process/fleet seating details are omitted —
only rules that still affect the product or how you test it.

## Product

| ID | Issue | Status |
|---|---|---|
| P1 | Two agents in one cmux workspace share a browser and take turns on its tab. | By design; use one workspace per agent |
| P2 | Stray background browsers; no idle TTL / reaping | Open — do not half-wire a reaper |
| P3 | Stale pane titles mislead operators | Cosmetic / open |
| P4 | Icon buttons without a label (CoinMarketCap search in a narrow pane) cannot be chosen by `drive`. | Open; open the address instead |
| P5 | Enter-submit form-field half declined (searchbox shipped). Do not revive silently | Declined |
| P8 | A read of a document that never renders text still costs one full settle (~10s) and still returns `success: true` with nothing in it. | Open — surface proposal: an `empty` field |
| P9 | `drive` "open the first story" on Hacker News reaches the story and the model says BLOCKED; the end-state rescue cannot evidence the goal's source site ("Hacker News"). | Open — needs a goal-evidence design call, not a drive-by edit |
| P10 | "Done when it shows" makes the gate look for the word "when" on the page. | Open; gate policy, needs live evidence |
| S1 | Large BLOCKED-unjustified cluster (GitHub search/trending, Kalshi, Polymarket, …) | Open sev-2 |
| S2 | FALSE-DONE exhibits; gates #23/#26 + mid-band evidence shipped — next window must add **zero** new sev-1 | Watch |
| S3 | Many automated page loads on X in a few minutes trigger its bot check. | Do not test in bulk with a real account |
| S4 | Flaky N=10s winners; H4 token experiment still open | Open |

## Gotchas (will bite you)

1. **Model DONE is a claim** — check `url` and `page_text`.
2. **Short loading pages** omit `scroll_down` until taller than the viewport;
   BLOCKED must **wait/hydrate**, not rescue immediately (Kalshi / Polymarket / X).
3. Agents that run MCP servers in a shared background process must be restarted after an update.
4. **Never `Target.closeTarget`** on terminal-browser Electron (TUI PageHost crash).
