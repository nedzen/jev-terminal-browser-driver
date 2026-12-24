# Roadmap

Shipped work: [CHANGELOG.md](../CHANGELOG.md).

## Open product work

| Item | Notes |
|---|---|
| H4 delta snapshots | Largest remaining token lever; needs A/B + conditional sign-off (7 conditions). See also H3/H5–H8 below |
| BLOCKED-unjustified cluster | Per-site cycles; re-verify not_actionable + live premises before new gates |
| X-cluster | Re-scope or defer — not more retries |
| Stray-browser TTL | Open; do not ship an unwired reaper |
| Decision replay set | Save real decisions (page, scores, right answer) and run `verdict()` over them, before changing any stop rule |

## Token hypotheses (status)

| ID | Idea | Status |
|---|---|---|
| H3 | History trim | Open |
| H4 | Delta snapshots | Open — biggest; feed re-rank costs dominate failed X likes |
| H5 | Goal-scoped page text | Open |
| H6 | Unchanged-page marker | Open |
| H7 | LABEL/VALUE sweep | Open |
| H8 | Outline density | Open |

**Hard rules:** gate on caller payload B/c + suite + decision-sequence
equivalence; do not optimize raw Jev spend; any sequence/end-state delta = revert.

## Accepted direction / parked

- [x] One MCP server and one CLI for every agent; Hermes plugin and skill removed (D15).
- [x] One plain drive loop, whole-run tests, checks in the real browser (D18).
- Parallel multi-drive MCP: **parked**.
- Step-session API, candidate paging, UPLOAD_FILE: deferred.
- In-process MCP, Ego backend, removing cloud-env: **rejected**.
