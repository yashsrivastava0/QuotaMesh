# QuotaMesh agent guide

## Project context

QuotaMesh is a local manager for the API keys and other secrets in a developer's projects. It
finds keys in project folders, says whose they are, stores them encrypted, checks which work,
keeps connected projects on a working key of the same owner, and shares it all between a person's
own devices. There are three ideas: **key** (any secret), **project** (a folder) and **owner**
(who pays). Keep the user's path simple.

[`README.md`](README.md) describes the behaviour, [`docs/architecture.md`](docs/architecture.md)
how it is built, [`docs/use-cases.md`](docs/use-cases.md) what it is for and what proves it, and
[`docs/key-manager-plan.md`](docs/key-manager-plan.md) the plan of 0.3.
Version 0.3.0 replaced the earlier AI gateway; the PDF spec and the phase plans are history.

Not in scope unless explicitly requested: a server or network access for other devices (they
share through a folder), writing keys to Vercel or other services, browser password autofill,
running apps on a Claude subscription, and AI identification of keys.

## Start each task

1. Read this file and any nearer `AGENTS.md` before editing.
2. Inspect `git status --short --branch`, the current branch, recent commits, and the files related to the task. Preserve existing user changes.
3. Use one task branch per task: `feat/<slug>`, `fix/<slug>`, `docs/<slug>`, or `chore/<slug>`. Keep `main` as the integration branch. Do not force-push or silently rewrite history.
4. Make small, reviewable commits using Conventional Commit subjects. Include an issue or task reference in the commit body when one exists; otherwise use the task slug in the branch and commit scope. Follow [`CONTRIBUTING.md`](CONTRIBUTING.md).

## Project map

- `src/quotamesh/scan.py`, `formats.py`, `recognize.py`, `envfile.py`, `services.py`, `registry/services.toml`: find secret files, read each format safely (values never print) and recognise services, IDs, accounts and end dates from data.
- `src/quotamesh/tools.py`, `gitinfo.py`: the settings of this computer's tools, and what a repository's own files say (address, tracked files).
- `src/quotamesh/vault.py`, `exchange.py`, `sync.py`, `recovery.py`: encryption and the master key; saved keys as one package, and the shared folder, one-time shares and the recovery file that use it.
- `src/quotamesh/store.py`: SQLite schema, migrations, attempts and usage totals.
- `src/quotamesh/library.py`: keys, projects, owners, folders, credit and events.
- `src/quotamesh/check.py`, `monitor.py`: one check per service, balances and background timing.
- `src/quotamesh/routes/proxy.py`, `metering.py`, `registry/prices.toml`: connected projects: choose, switch, forward, count tokens and dollars.
- `src/quotamesh/wiring.py`, `envwrite.py`, `autostart.py`: Connect, Undo, Change this key; start at sign-in (all three systems) and start the server in the background.
- `src/quotamesh/cli_agent.py`, `assist.py`, `routes/setup.py`: the commands made for coding agents (`keys`, `add`, `why`, `connect`, `status`, `owner`, `service`, `agent`), what they work out about a project, and the dashboard's setup API.
- `src/quotamesh/agents.py`, `hooks.py`: the `keys` skill and hooks for Claude Code and Codex. `hooks.py` loads only light modules.
- `src/quotamesh/checkup.py`, `care.py`, `fill.py`, `routes/care.py`: the check-up of a project's files (pure functions, names only), what is remembered of it, and the changes it offers.
- `src/quotamesh/destination.py`: where the address variables beside a key would send it. Every command that writes a saved key asks it first.
- `src/quotamesh/registry/pages.toml`: where the keys and the credit of a service are, how long credit lasts, and what a service is about to switch off.
- `src/quotamesh/leftovers.py`: copies of saved keys in chats with AI assistants, command histories and old commits; looks only after a press, and names places, never values.
- `src/quotamesh/lists.py`, `routes/lists.py`: the calendar file, the list of accounts and keys without secrets, and the readable export of everything.
- `src/quotamesh/review.py`, `launch.py`: the commands `quotamesh check` (names only, saves nothing) and `quotamesh run`.
- `src/quotamesh/routes/library.py`, `routes/dashboard.py`, `routes/session.py`, `security.py`, `ui/`: dashboard API, page shell, local access checks, plain JavaScript.
- `src/quotamesh/routes/gateway.py`, `routing.py`, `engine/`, `registry/`: the older `/v1/chat/completions` with `qm/<name>`, kept working. `engine/classify.py` also reads refusals for checks and the proxy.
- `src/quotamesh/desktop.py`, `macos.py`, `windows.py`, `instance.py`, `routes/desktop.py`, `packaging/`: the Mac and Windows apps: server on a thread, native window and dialogs, builds. See [`docs/mac-app.md`](docs/mac-app.md) and [`docs/windows-app.md`](docs/windows-app.md).
- `src/quotamesh/app.py`, `cli.py`, `demo.py`: application factory, commands, and sample projects with made-up keys and stand-in services.
- `tests/`: behaviour and security tests; `tests/conftest.py` blocks real network; `tests/live/` is the opt-in real-service suite; `tests/fixtures/providers/` holds sanitized real replies.
- `scripts/`: browser, release and SDK smoke checks, live probe, benchmark, demo video, testing-guide PDF.
- `examples/`: ordinary SDK apps used to try Connect.
- `docs/`: architecture, dashboard, user stories, testing.

## Engineering constraints

- Keep the service bound to loopback and single-process. Do not expose it on a network interface.
- Never log or persist prompts, completions, secrets, or authorization headers. Request history is metadata only.
- Saved secrets are always encrypted. A secret value reaches a page only through Reveal or Copy.
- Read files only inside folders the user added. The desktop app adds the home's project folders itself, once, on its first start (`likely_folders` in `scan.py`). `quotamesh keys`, `add` and `connect` add the current project folder (its repository root) themselves, never the home folder or a whole drive. The hooks read the project the agent is in and add nothing. The files listed in `tools.py` are read only after the user said yes, and never written. Those in `leftovers.py` are read only while the user looks for copies, and nothing of them is kept or logged.
- Edit `.env` files only through Connect, Undo, Change this key, the check-up and the commands `quotamesh keys` and `add`, showing the lines first. `keys` adds missing lines and fills empty ones (also a stand-in such as `changeme`), and never changes a line that has a value; `add` may give an empty or stand-in line its typed value. Neither writes a key into a file that is in Git. Besides them only `.gitignore`, `.dockerignore` and `.env.example` are written, in the same way. **Put it back** and **Create it here** only create a file that does not exist.
- What is remembered about a project's files (`project_profiles.checkup`) holds names of files and variables, never a value.
- QuotaMesh never deletes or changes a key at its service. It opens the service's page and keeps testing the old key.
- Every notice has one next step, and can be hidden until its cause changes. Notices about habits never count as a number in the menu.
- Project IDs, team IDs and public keys have the kind `id`. They are saved in full view, and never counted, announced, checked or used for switching.
- Never save the sign-in of a Claude, ChatGPT or similar subscription.
- Other devices get everything through encrypted files in a folder the user chose. QuotaMesh opens no connection for it. Treat a package from another device or a share like typed input: check every field, and never take an address to send a key to from it.
- `quotamesh agent on` writes the `keys` skill and hook entries into the agents' own settings (`~/.claude`, `~/.codex`, `~/.agents`). Only QuotaMesh's own entries are changed or removed; a file that is not valid JSON and a skill somebody else wrote stay as they are. A hook never fails or blocks on an error.
- Switch keys only between keys of the same owner, and only before any part of a reply has been passed on. A project without an owner gets no key.
- Paid keys work without a separate permission, within their owner. Spending limits per project are optional.
- A key is sent only to its own service. An address read from a scanned file is never used to send it.
- A saved key is never written beside an address variable that would send it elsewhere, and such an address is never copied from an example file. QuotaMesh's own `/px/` address is fine.
- Background checks run while QuotaMesh is open. The one-token paid check for Claude and OpenAI can be turned off in Settings.
- Forward requests unchanged apart from the key. The one exception is documented in the README.
- Keep redirects disabled. Validate custom remote endpoints as HTTPS and allow HTTP only for loopback.
- Keep service facts and prices dated in the registry files or tests.
- Add third-party dependencies only when needed; update `pyproject.toml` and explain the reason.
- Ordinary tests must never reach a real service (the autouse guard in `tests/conftest.py`). Real-service tests are opt-in (`-m live`), read keys only from the git-ignored `.env`, stay within their call budgets and never print or store key values.
- New service quirks need live evidence or the service's documentation: capture a sanitized fixture, record it in `docs/live-provider-notes.md`, then add an explicit registry entry.

## Local commands

```powershell
# Windows (PowerShell)
.venv\Scripts\python.exe -m ruff check .
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe scripts\check_javascript.py
.venv\Scripts\python.exe -m build
```

```sh
# macOS / Linux
.venv/bin/ruff check .
.venv/bin/pytest -q
.venv/bin/python scripts/check_javascript.py
.venv/bin/python -m build
```

Opt-in real-service checks (cost-bounded; see [`docs/live-testing.md`](docs/live-testing.md)):

```sh
.venv/bin/python -m pytest -m live tests/live -q --tb=short -p no:cacheprovider
.venv/bin/python scripts/live_probe.py --env-file .env --max-calls 16
```

If the virtual environment has no `pip`, install with `uv pip install --python .venv\Scripts\python.exe -e ".[dev,browser,examples]"`.

Scripts that open a vault for testing set `QUOTAMESH_KEYCHAIN=off` and `QUOTAMESH_DATA_DIR`, so
they leave the computer's credential store and real data alone. Tests must not turn on "Start with
Windows" for real; only `scripts/windows_app_smoke.py` does, on GitHub's throwaway machines.

Python 3.11 or newer is required. Never commit local data, secrets, virtual environments, build output, `.env` files, `.codex/` or `.claude/` settings, or `.DS_Store` files.
