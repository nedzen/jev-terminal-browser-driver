# Agent working agreement

Applies to human and agent contributors alike.

## The gate

```
uv run pytest && uv run ruff check .   # offline, a few seconds
uv run pytest verify                   # a real visible browser, about a minute
```

Run `verify` after touching `snapshot.js`, or JavaScript in `browser.py`, `ops.py`, `probe.py` or
`read.py`. The offline tests cannot see a mistake there. See [verify/README.md](verify/README.md).

## Rules, and what enforces them

| Rule | Enforced by |
|---|---|
| Line length 120, imports sorted, no unused names | `ruff` |
| Tests never wait and never mock our own functions with `unittest.mock` | `ruff` (TID251 in `pyproject.toml`) |
| Tests never open a real terminal or browser, or write to the user's log | `tests/conftest.py` |
| Secrets never reach the log or a model | `test_runlog.py`, `test_model.py`, `test_drive.py` |
| Logging never raises | `test_runlog.py` |
| When a run may end (`readiness.verdict`) | `test_drive.py`, with scores from real runs |

If you break the same rule twice, or correct someone on it twice, turn it into a check and add a row.

## Tests

- Test what a caller sees: `wwwdrive drive` rows, a tool result, the page. Fake only the outside
  world: the website, the model's HTTP answer, CDP.
- A test must fail when the behaviour breaks and pass when only the code changes. Break the code
  once to see it fail. If nothing fails when you delete a line, delete the line or add the test.
- One behaviour per test, named for the behaviour.

## Changes

- Fix the assigned item. Subtract before you add. No compatibility layers for old internals.
- No new dependency, tool, schema field or result field unless the task says so: every agent
  reads that surface.
- Changed behaviour? Update the doc that owns the claim: [architecture](docs/architecture.md),
  [decisions](docs/decisions.md), [known-issues](docs/known-issues.md), [roadmap](docs/roadmap.md).
- Parallel work: one writer per git worktree.
