# Checks in the real browser

The offline tests fake the page. These run the same code in a visible terminal-browser, on
small local pages, plus one whole `drive` and `read` through `wwwdrive-mcp` with the real model.

```bash
uv run pytest verify                  # about a minute; run it after touching page-side code
uv run pytest verify -k sticky        # one check
```

- **Launch:** nothing to start. A browser opens beside your terminal, or the one already there is used.
- **Doctor:** `uv run wwwdrive check`. Without model keys the whole-task check is skipped.
- **Evidence:** the assertions, and `~/.cache/wwwdrive/drive.jsonl` for what was decided and clicked.
- **Cleanup:** a pane opened by the checks closes after them. A browser you had open stays, with one more tab.

## What is covered

| Behaviour | Where | Page-side code |
|---|---|---|
| What is offered, popups | `test_page.py` | `snapshot.js` |
| Covered, renamed and ticking controls | `test_page.py` | `probe.py`, `snapshot.js` |
| Click, type, select, check, Enter | `test_page.py` | `ops.py` |
| Waiting for late pages and late results | `test_page.py` | `browser.py` |
| The status label | `test_page.py` | `browser.py` |
| Scripts, feeds, signed-out and bot-check notes | `test_page.py` | `read.py` |
| Search, a link in a new tab, read; a dead address | `test_whole.py` | everything |

## Adding one

Write the page as HTML in the test, call `visit(html)`, act, and assert on the page
(`browser.evaluate(...)`, the title), not on our own functions.

- `LONG` keeps a page from counting as a loading screen. Leave it out only to test waiting.
- Use local pages. Never test in bulk on a site you are signed in to: X answered with a bot check.
