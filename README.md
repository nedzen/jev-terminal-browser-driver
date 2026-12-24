# wwwdrive

https://github.com/user-attachments/assets/f2273688-e330-4390-8287-baf96705ad40

*Real run: Google Flights, Zürich to London, one-way, Oct 15 2026. 14
autonomous ticks, 8.4 s, about $0.0025 in Jev spend, zero screenshots.*

**wwwdrive drives a real, visible browser tab for any agent that speaks MCP**
— Hermes, OpenCode, omp, Grok, Claude Code/Crush, anything with an MCP client.
One stdio server, zero per-host code: register one command and the tools are
there.

The browser is [terminal-browser](https://terminal-browser.dev) (Chromium in
your terminal). Decisions come from
[Jev](https://docs.typesafe.ai/introduction) (TypeSafe): cheap typed choices
instead of screenshots or huge a11y dumps in the agent context.

## Tools

- **`drive`**: click, type, select and scroll until a goal is done. Returns `status`,
  `page_text`, and `next`, which says what to do now.
- **`read`**: the same tab, without clicks. Text and links, or JSON from your own script.
  `scrolls` collects long or endless pages in one call; `save_to` writes a file.

No skill is needed: the tool descriptions and results carry the instructions.

The browser opens by itself beside the agent: a cmux pane, or a split or window of the
terminal the agent runs in. An agent inside herdr gets it in the terminal around herdr,
never in a herdr pane. It is always visible, so you can log in or take over.

## Install

Needs macOS or Linux, Python 3.12+, [uv](https://astral.sh/uv/) (or pipx),
`terminal-browser` on PATH, a terminal with kitty graphics (cmux, Ghostty, kitty,
WezTerm), and `TYPESAFE_API_KEY`. An OpenRouter key is optional (typing only).

```bash
uv tool install git+https://github.com/nedzen/jev-terminal-browser-driver
wwwdrive check   # says what is missing
```

Register `wwwdrive-mcp` as a stdio MCP server and **set a 300 s tool timeout**: some
clients give up after 5 to 30 s.

| Client | How |
|---|---|
| Claude Code | `claude mcp add -s user wwwdrive -- wwwdrive-mcp` |
| Hermes | `hermes mcp add wwwdrive --command wwwdrive-mcp`, then `timeout: 300` |
| OpenCode | `"wwwdrive": {"type": "local", "command": ["wwwdrive-mcp"], "timeout": 300000}` |
| omp | `"wwwdrive": {"command": "wwwdrive-mcp", "timeout": 300000, "env": {"WWWDRIVE_SURFACE": "${CMUX_SURFACE_ID:-}"}}` |

From a checkout: `uv sync`, then use `<repo>/.venv/bin/wwwdrive-mcp`.
`WWWDRIVE_DEBUG=0` hides the status label in the corner of the page.

## CLI

The same two verbs, for agents without MCP:

```bash
wwwdrive drive --url https://en.wikipedia.org/ \
  --goal "Search for 'string trimmer' and open that article. Done when it is showing."
wwwdrive read --script "document.title"
```

Model DONE is a claim: check `page_text`.

## Logs

`~/.cache/wwwdrive/drive.jsonl`, one JSON line per decision, action and read.

## Docs

| Doc | Role |
|---|---|
| [docs/architecture.md](docs/architecture.md) | Layout, tick loop, gates |
| [docs/decisions.md](docs/decisions.md) | Why the gates and boundaries look like this |
| [verify/README.md](verify/README.md) | Checks in the real browser |
| [docs/known-issues.md](docs/known-issues.md) | Open faults and gotchas |
| [docs/roadmap.md](docs/roadmap.md) | Open work |
| [CHANGELOG.md](CHANGELOG.md) | User-facing versions |
| [AGENTS.md](AGENTS.md) | Contributor agreement |

```bash
uv run pytest              # offline, a few seconds
uv run pytest verify       # in a real visible browser, about a minute
uv run ruff check .
```

## Safety

Shares your browser profile and cookies. Drives only its own tab. Skips
`chrome://`, `devtools://`, extensions, workers. Visible credentials are
redacted before they leave the machine.

## Credits / license

Built on [browser-use/jev-ultrafast](https://github.com/browser-use/jev-ultrafast)
(© 2026 Browser Use, MIT). See [NOTICE](NOTICE). wwwdrive is under MITNC-1.0: [LICENSE](LICENSE).
