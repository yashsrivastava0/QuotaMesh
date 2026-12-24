# Handoff: QuotaMesh key manager rebuild

> **Status, 23 December 2026 (later the same day, on macOS): section 4 is finished.** The rest of this file is
> as it was written before that work, so sections 4, 7 and 12 are history. `AGENTS.md`, `README.md` and `docs/` now
> describe the key manager.
>
> **Checked:** 453 tests and ruff on Python 3.11 and 3.12, the JavaScript check, the built wheel with
> `release_smoke.py`, `browser_smoke.py`, `integration_smoke.py` (official SDKs), `record_demo.py`, the testing-guide
> PDF, both examples in a connected project against a stand-in, the demo in Google Chrome, and an upgrade of the
> version 5 test database. With a real Gemini key: both Gemini live tests, and a scan and check of this folder.
>
> **Not checked:**
> - The changed CI workflow has never run on GitHub, because CI runs only for `main` or a pull request.
> - OpenAI and Claude were not contacted for real. Claude's empty and recharged states rest on stand-ins.
> - Nothing was re-run on Windows, including "Start with Windows".
> - The upgrade of the real database is still to happen, on the first computer. Copy its data folder first.
> - Version 0.3.0 is not published to PyPI.

**Written:** 23 December 2026
**Branch:** `chore/combine-branches` (the user asked for this branch, not `main`; `main` has none of this work)
**Why this file exists:** the user stopped the work on one computer and continues it in Claude Code on
another device with another account. Nothing outside this repository came along, so everything needed is here.

**State in one line:** the new product is built, tested and committed (steps 1 to 5 of 6, and the code
part of step 6). What is left is the opt-in live tests, CI, the examples, all documentation and the final checks.

Read this file first, then [the approved plan](docs/key-manager-plan.md). Section 4 is the to-do list, section 9 explains the exact
behaviour, and section 12 has the message to start the next session with. **`AGENTS.md`, `README.md`,
`ROADMAP.md` and most of `docs/` still describe the old product**; see "Old rules that changed" below.

---

## 1. What the user asked for

The user built QuotaMesh about a month ago and felt it had drifted from the original idea. In one long
dictated message they asked to understand the idea again, research, plan and rebuild ("It can be a major
overhaul"). In their words:

- "First, it is a API manager and, for example, secrets manager."
- "It should auto scrape from the env file and uh, the get us the API key."
- "the user can give him the project location … front end there is a one root env or front end env or back
  end env. From that scrape the API credits and save it … based on the pattern data, and also test it, like
  which one is recharged, which one is available, and if the user want to add the how much credits is
  available, so it can track it."
- "it can manage its API credits per project, per secret, per project, per thing, per requirement."
- "the user flow. I have find it's completely complicated. We have to completely drop it, and completely
  change it."
- "everything can be managed. For example, secrets or something like or credential or something, whatever
  it is, password even … managing them locally."
- "You do not worry about the privacy, security, or any kind of stuff much. So it should be doing the
  things, scanning the things, and getting the things automatically … not complicating it in a beautiful manner."
- "the front end should be user friendly and working, and that is a thing and fast."

Typical situations: several company Claude keys that are recharged only sometimes, mixed with personal
keys; many free Gemini keys from different Google accounts that should switch automatically; knowing which
project uses which key.

**Answers to the three questions asked before planning**

| Question | Answer |
| --- | --- |
| When may QuotaMesh switch to another key? | Same owner only |
| How may it change a project's `.env`? | Connect once |
| Use an AI helper to identify keys? | No AI |

The user then approved the plan. **Not in this round:** access from other devices on the network, Vercel or
cloud sync, browser password autofill, running apps on a Claude subscription, AI identification.

---

## 2. How the product works now

Three ideas: **key** (any secret), **project** (a folder), **owner** (who pays).

1. Choose project folders. QuotaMesh reads their `.env` files and similar, recognises each key by its
   pattern or name, and stores it encrypted.
2. It checks which keys work, have credit, are limited or rejected, and keeps checking.
3. Say who pays for each project (Company, Mine or any name).
4. **Connect** a project once: its key in `.env` becomes a local project token (`sk-qm-…`) and the
   service's address variable points to QuotaMesh. From then on calls go through `/px/<service>/…`, which picks a
   working key of the same owner. **Undo** gives back the identical file. **Use another key** writes a different real key.

Pages: Home, Keys, Projects, Settings. Commands: `start`, `open`, `scan`, `list`, `backup`, `restore`,
`key`, `demo`. `quotamesh demo` shows everything with made-up keys and contacts no service.

### Code map

| File in `src/quotamesh/` | Job |
| --- | --- |
| `vault.py`, `recovery.py` | AES-256-GCM encryption, master key in the OS credential store (file fallback, `QUOTAMESH_KEYCHAIN=off` forces the file), recovery file |
| `store.py` | SQLite, schema v6 and all migrations, usage totals, old routes |
| `scan.py`, `recognize.py`, `envfile.py`, `services.py`, `registry/services.toml` | Find files, read them, recognise about 55 services from data |
| `library.py` | Keys, projects, owners, folders, credit, events: what the dashboard shows |
| `check.py`, `monitor.py` | One check per service, balances, and when to repeat them in the background |
| `routes/proxy.py`, `metering.py`, `registry/prices.toml` | Connected projects: choose, switch, forward, count usage and dollars |
| `wiring.py`, `envwrite.py`, `autostart.py` | Connect, Undo, Use another key, start with Windows |
| `routes/library.py`, `routes/dashboard.py`, `ui/` | Dashboard API, page shell, plain JavaScript without a build step |
| `routes/gateway.py`, `routing.py`, `engine/` | Old `/v1/chat/completions` with `qm/<name>`: kept working for apps that use it |
| `demo.py` | Sample projects, made-up keys, stand-in services |

---

## 3. What is done

| Step | Commit | Content |
| --- | --- | --- |
| 1 | `705d9ee` | Encrypted vault, recovery file, upgrade to schema v6 |
| 2 | `2e4defd` | Service catalogue, recognition, folder scan, `scan` and `list` |
| 3 | `d94af13` | New dashboard with four pages |
| 4 | `d66859f` | Checks, balances, recharge detection, credit tracking |
| 5 | `00f194f` | Proxy, switching, Connect, Undo, Use another key, start with Windows |
| 6, part 1 | `fdae616` | Old flow removed (pages, endpoints, commands), new demo, tests moved |
| 6, part 2 | the commit that adds this file | Scripts rewritten, and the three fixes below |

**Fixes in part 2**

- `routes/proxy.py`, `note_switch`: the first call after Connect now also reports a switch when the
  project's own key was already empty. Before, Home said nothing in that case.
- `cli.py`, `demo`: a stop by a signal other than Ctrl+C left the temporary demo folder behind.
- `cli.py`, `scan`: the result line no longer wraps when piped, and says "1 file" instead of "1 files".

**Scripts rewritten in part 2** (all use made-up keys and stand-in services)

| Script | What it proves |
| --- | --- |
| `scripts/browser_smoke.py` | A new user's whole path in a real browser, plus dark, desktop and phone layouts. `--screenshots <folder>` |
| `scripts/release_smoke.py` | An installed package with real processes: scan, list, start, lock, restart, no key in logs or data, demo. `--wheel <file>` |
| `scripts/integration_smoke.py` | Official OpenAI, Anthropic and Gemini Python SDKs, unchanged, in a connected project whose first keys are all empty. `--python <interpreter with the SDKs>` |
| `scripts/bench_gateway.py` | Time QuotaMesh adds to a connected project's calls |
| `scripts/record_demo.py` | Video of the browser walk-through. **Rewritten but not run yet** |

---

## 4. What is pending

### 4.1 Live tests (`tests/live/`): still written for the old flow, will fail

`conftest.py`, `helpers.py` and `test_live_user_stories.py` call endpoints that no longer exist. They are opt-in
(`-m live`), so the ordinary suite does not run them. Planned design, not started:

- Put a **made-up** key in a temporary project's `.env` and paste the **real** key into the vault for the same
  owner. The service rejects the first and QuotaMesh must switch, so no real key is ever written to a file.
- For Gemini (`/px/gemini/v1beta/models/<model>:generateContent`) and OpenAI
  (`/px/openai/v1/chat/completions`): check, connect, one plain and one streamed call, usage recorded, Undo identical.
- Assert that the real key is in no response, log or data file.
- Keep from `helpers.py`: `LiveBudget`, `CountingTransport`, token caps, `parse_sse`, `files_contain`,
  `find_env_file`, `live_data_dir`, model choice. `CountingTransport` must also recognise Gemini's own paths
  (cap: `generationConfig.maxOutputTokens`) and OpenAI's one-token check. Drop the old profile and credential helpers.

### 4.2 CI and pull request template

- `.github/workflows/ci.yml`, job `clients`: remove Node and the npm install; install the built wheel plus
  `openai anthropic google-genai python-dotenv`, then run `python scripts/integration_smoke.py`.
- Jobs `verify` and `browser` call the rewritten scripts with the same arguments and should need no change.
- `.github/pull_request_template.md` has an outdated "No Phase 2+ behavior" line.

### 4.3 Examples (`examples/`)

`chat_cli.py`, `support_desk.py`, `local_key.py` and its README use `qm/<profile>`, which new users can no longer
create. Turn the two apps into ordinary SDK apps that load a `.env` and know nothing about QuotaMesh.
`local_key.py` then has no use.

### 4.4 Documentation

Section 11 says what each one should contain.

- `README.md`: rewrite for the new flow, commands, data and privacy, limits (section 6).
- `AGENTS.md`: project map, changed rules, commands. It currently has only a pointer to this file at the top.
- `ROADMAP.md`, `docs/architecture.md`, `docs/frontend-experience.md`, `docs/user-stories.md`,
  `docs/live-testing.md`, `docs/final-testing-guide.md`: update.
- `docs/live-provider-notes.md`: mentions the removed registry flags `token_param` and `model_list_prefix`.
- `docs/live-readiness-contracts.md`, `docs/release-evidence.md`, `docs/phase-*-plan.md`: history. A note at the
  top that they describe version 0.2 is enough.
- `.env.example` mentions `quotamesh import-env` and `CONTRIBUTING.md` mentions `quotamesh fake-upstream`. Both are gone.
- `scripts/build_testing_guide.py` still prints "0.1.0" in its title and file name.

### 4.5 Package details (`pyproject.toml`)

- The description still says "Local AI API capacity gateway".
- `python-multipart` looks unused now (no form parsing found in `src/`). Confirm, then remove it.
- The version is still 0.2.0. This is a breaking change and code comments already say "versions 0.2 and
  earlier", so 0.3.0 would fit. The user has not been asked. It is in `pyproject.toml`, `__init__.py` and `tests/test_cli.py`.

### 4.6 Tests worth adding

- `tests/test_proxy.py`: the first call after Connect with an empty own key records `switched`. Only
  `integration_smoke.py` covers this now.
- `scan` output for one file, and the demo deleting its folder when stopped by a signal (only `release_smoke.py` covers it).

### 4.7 Final checks from the plan

- [ ] Whole suite, ruff and the JavaScript check after the remaining changes
- [ ] Build the package and run `release_smoke.py --wheel`. So far it ran against the development install
      only. Check that `services.toml`, `prices.toml`, `providers.toml`, the template and static files are in the wheel
- [ ] Upgrade a **copy** of an existing database once more, since the migration was trimmed in step 6
- [ ] Live: scan this repository and check its Gemini key (needs `.env` on that computer)
- [ ] A last look at the pages in Chrome
- [ ] Tell the user about the limits in section 6, above all the first one

---

## 5. Test results on 23 December 2026 (Windows 11, Python 3.12)

| Check | Result |
| --- | --- |
| `pytest -q` | 449 passed in 23 files, also from a fresh clone of this branch |
| `ruff check .` | Clean |
| `scripts/check_javascript.py` | 7 files passed |
| `scripts/browser_smoke.py` | Passed after all fixes (78 s), no console problems. One earlier run timed out on a click in the demo part while the laptop paused and was short of memory; alone it passed |
| `scripts/release_smoke.py` (development install) | Passed after all fixes |
| `scripts/integration_smoke.py` | Passed after all fixes: 9 kinds of call, switching, usage and Undo |
| `scripts/bench_gateway.py` (300 requests, 20 at once, busy laptop) | Plain 156 requests/s, streamed 62/s. With 9,000 old rows: 109/s and 74/s |
| Live check of the repository's Gemini key (step 4) | Found, "working" |
| Upgrade of a copy of the user's real database (earlier step) | Worked. The original is untouched at schema v5 and upgrades on the first `quotamesh start` |

Claude's empty and recharged states were proven only with stand-in services, because no such real key was available.

---

## 6. Known limits (belong in the README and in the final message)

1. **One deliberate change to a request:** for a streamed OpenAI chat call where the app did not ask for usage,
   QuotaMesh adds `"stream_options":{"include_usage":true}` and removes the extra usage event from the
   reply. Without it the cost of that call would be unknown. Everything else is forwarded unchanged apart from the key.
2. A connected project fails while QuotaMesh is closed. A changed port also breaks connected files.
3. Apps that set their own address in code, or run in Docker, need a manual change. Vercel's AI SDK for Google has
   no address variable.
4. Usage counts connected projects only. What a colleague spends on the same key is invisible unless the service
   reports a balance.
5. Dollar amounts use a dated price list (read 2026-12-23). Models not in it show tokens only.
6. Serper has no check that could be confirmed, so it stays "Not checked".
7. Switching to a key of another Claude organization can break an open Claude Code session. Start a new one.
8. Files and batches belong to one account's key. Realtime WebSockets are not forwarded.
9. Apps using pydantic-settings with `extra=forbid` may reject the added address line.
10. Undo keeps the project token valid, so programs that are still running keep working. A browser stays signed in for 180 days.
11. OpenRouter, Groq, Mistral, DeepSeek, Moonshot, NVIDIA NIM, xAI and Cerebras can be connected only when the file already has an
    address line for them.
12. Old `qm/<name>` routes keep their saved rules but can no longer be edited. Deleting a key removes it from them.

---

## 7. Old rules that changed

The approved plan replaced these older rules in `AGENTS.md` and `docs/architecture.md`:

- The server reads files, but only inside folders the user added.
- Background checks run while QuotaMesh is open. Claude and OpenAI keys get a one-token paid request to prove credit.
  Settings can turn this off.
- Paid keys work without a separate permission, within the same owner. Spending limits per project are optional.
- `.env` files are edited only by Connect, Undo and Use another key.
- Two new dependencies: `cryptography` and `keyring`.

The other engineering constraints in `AGENTS.md` still describe the code: loopback only, one process, no prompts or
replies stored, no secrets in logs, redirects off, no real service in ordinary tests, live tests opt-in and
within budget, no secrets in commits, no force-push.

---

## 8. Continue on another computer

```sh
git clone https://github.com/yashsrivastava0/QuotaMesh.git
cd QuotaMesh
git switch chore/combine-branches
python -m venv .venv
```

```powershell
# Windows
.venv\Scripts\python.exe -m pip install -e ".[dev,browser]"
.venv\Scripts\python.exe -m playwright install chromium
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe -m ruff check .
.venv\Scripts\python.exe scripts\check_javascript.py
.venv\Scripts\python.exe scripts\browser_smoke.py --screenshots output\browser
.venv\Scripts\quotamesh.exe demo
```

```sh
# macOS / Linux: the same with .venv/bin/python and .venv/bin/quotamesh
```

**Not in the repository, on purpose:** `.env` with the Gemini key, the saved keys in the local database, and the
vault's master key. The ordinary tests need none of them. To move saved keys, use `quotamesh backup <file>` on the old
computer and `quotamesh restore <file>` on the new one.

**Things that cost time before**

- `tests/qm_routes.py` writes old `qm/` routes straight into the database. Tests of the old gateway start there.
- The page has a strict Content Security Policy: Playwright's `wait_for_function` with a string is blocked. Use locators.
- `CHROMIUM_PATH` points `browser_smoke.py` at another Chromium.
- Importing the three SDKs can take a minute on a busy computer. That is not QuotaMesh being slow.
- Start scripts that open a vault with `QUOTAMESH_KEYCHAIN=off`, so they leave the computer's credential store alone.
- Tests must not turn on "Start with Windows" for real; replace `autostart.enabled` and `autostart.switch`.
- The suite splits well: five pytest processes with different files finished in about 50 seconds.
- "LF will be replaced by CRLF" from Git on Windows is harmless.

**Commits** follow `CONTRIBUTING.md`: Conventional Commits, scope `key-manager`, last line `Task: key-manager step 6`.

**Sources used:** [Claude prices](https://platform.claude.com/docs/en/about-claude/pricing),
[OpenAI prices](https://developers.openai.com/api/docs/pricing),
[Gemini prices](https://aistudio.google.com/docs/pricing). Every check in `services.toml` carries its own link and date.
The Python SDKs read `OPENAI_BASE_URL`, `ANTHROPIC_BASE_URL` and `GOOGLE_GEMINI_BASE_URL`; google-genai prefers
`GOOGLE_API_KEY` over `GEMINI_API_KEY`.

---

## 9. How it behaves exactly

Read from the code on 23 December 2026. When this and the code differ, the code is right.

### Finding keys (`scan.py`, `recognize.py`)

- Reads `.env`, `.env.*`, `*.env`, `.envrc`, `.dev.vars`, `.streamlit/secrets.toml` and JSON files named like service accounts.
- Skips templates (`.env.example` and similar), links, `node_modules`, `.git`, virtual environments and build folders. Goes 10 levels deep.
- Order of recognition: the value's own pattern, the variable name, a neighbouring address such as `LLM_BASE_URL`,
  then general words such as SECRET or PASSWORD. Ordinary settings like `PORT` are ignored. Placeholders are ignored.
- An address found in a file only helps to name the service. A key is **never sent** to an address from a scanned file.
- Sign-in tokens of a Claude subscription (`sk-ant-oat…`, `ort`, `sid`) are ignored on purpose, because Anthropic does not allow
  other tools to collect them.
- The same value in several files is one key with several places. A key that disappears from a file is marked, not deleted.
- Known files are looked at every 10 seconds, folders are scanned again every 10 minutes.

### Checking keys (`check.py`, `monitor.py`)

- 18 services have a check: Claude, OpenAI, Gemini, OpenRouter, Groq, Mistral, DeepSeek, Moonshot, Hugging Face, Replicate,
  ElevenLabs, Tavily, SerpApi, Firecrawl, AWS, SendGrid, Resend, GitHub.
- 8 report a real balance: OpenRouter, DeepSeek, Moonshot, ElevenLabs, Tavily, SerpApi, Firecrawl, SendGrid.
- Only Claude and OpenAI need the paid one-token request. It is sent for new keys, for keys that are not working, and
  when the user presses Check. The daily look at a working key is free. The setting `paid_checks` turns it off.

| State | Shown as | Next check |
| --- | --- | --- |
| `working` | Working | 24 hours, or 6 hours if the service reports a balance |
| `no_credit` | No credit | 30 minutes |
| `limited` | Rate limited | 30 minutes |
| `rejected`, `blocked` | Rejected, Blocked (wrong location) | 24 hours |
| (unclear reply) | Nothing changes | 15 minutes |
| `unchecked`, `off`, `stored` | Not checked, Turned off, Saved (passwords) | None |

### Switching keys (`routes/proxy.py`)

- The project's token is accepted as `Authorization: Bearer`, `x-api-key`, `x-goog-api-key`, `api-key` or `?key=`.
- Order: the project's own keys, then other keys of the same owner. Never another owner's, and never any without an owner.
- The next key is tried only for key problems: rejected, no credit, wrong location, rate limit, daily quota, no access
  to the model. A bad request goes back as it is. An unreachable service gives 502 without trying other keys.
- It switches only before any part of the answer was passed on. For streams the first event is read first.
- A key known to be blocked is tried again at most once a minute, two per request, so a recharge is noticed by the next
  call. A project's only key is always tried.
- Rate limits are remembered per key and model.
- When nothing works, the error has the shape the service's own SDK expects: 429 with `retry-after`, 402 (no credit or
  spending limit) or 401. The reply header `x-quotamesh-key` names the key that answered.
- Home reports a switch only when it lasts (empty, rejected, blocked, daily quota), not for a short rate limit.

### Connecting (`wiring.py`, `envwrite.py`)

- Every change is planned and shown first. Applying it needs the version of the shown plan, so a file that changed in
  between is never edited blindly. All files are written, or none.
- Undo restores the saved lines, newest change first. Lines the user changed by hand are left alone and named.
- Connect refuses until a recovery file exists that contains the keys, because the real key then exists only in the vault.
- **Only Claude, OpenAI and Gemini have a standard address variable.** OpenRouter, Groq, Mistral, DeepSeek, Moonshot, NVIDIA NIM, xAI and
  Cerebras can be connected only if the file already has an address line for them.
- Left alone, with the reason shown: files for deployed versions (`.env.production` and similar), variables that end up in
  the browser (`VITE_…`, `NEXT_PUBLIC_…`), files other than `.env`, and Gemini packages without an address setting.

### Storage (`store.py`, schema version 6)

- `credentials` (every kind of secret; state, owner, credit), `secrets` (encrypted value or variable name), `project_profiles` (projects and old
  routes in one table; path, owner, token), `folders`, `sightings` (key, project, file, line, variable), `connections` (encrypted
  original lines for Undo), `events`, `attempts` (one row per upstream call, no content), `usage_rollups` and
  `daily_usage` (totals), `quota_state` (rate limits), `settings`.
- `profile_targets` belongs to old routes. `credential_checks` and `rate_observations` are written by nobody now and kept only for old databases.
- Older databases upgrade in one step when the program starts. Plain-text keys are encrypted, checked, then overwritten on disk.
- Data folder: `%LOCALAPPDATA%\QuotaMesh` on Windows, `~/.local/share/quotamesh` elsewhere, or `QUOTAMESH_DATA_DIR`.

### Dashboard API

All on `127.0.0.1`, with the browser session or the local key (`quotamesh key`) as bearer token.

| Address | Purpose |
| --- | --- |
| `GET /api/state`, `GET /events` | Everything the pages show; a signal when something changed |
| `POST /api/folders`, `DELETE /api/folders/{id}`, `POST /api/scan`, `GET /api/browse` | Folders and scanning |
| `POST /api/keys`, `POST /api/secrets`, `PATCH` and `DELETE /api/keys/{id}` | Paste keys, save a password, change, remove |
| `POST /api/keys/{id}/check`, `POST /api/check` | Check one or all |
| `POST /api/keys/{id}/reveal`, `POST /api/recovery` | Browser session only |
| `GET` and `POST /api/keys/{id}/replace` | Show, then write another key |
| `PATCH /api/projects/{id}`, `POST /api/projects/owner` | Owner and spending limits |
| `GET` and `POST /api/projects/{id}/connect`, `POST /api/projects/{id}/disconnect` | Show, connect, undo |
| `POST /api/settings`, `POST /api/session/link` | Settings; one-time link for `quotamesh open` |

### Old `qm/<name>` routes

- `POST /v1/chat/completions` and `GET /v1/models` still work with the saved routes and limits.
- Old routes without a fixed key use only keys that were added by hand or restored, never scanned ones. Adding a folder
  therefore cannot change what an old app spends.
- If a paid call could not be recorded, paid use pauses. After a restart the amount counts as unknown for that day, so only
  routes with a spending limit wait.

---

## 10. Recipe: a connected project in a test or script

No real service is contacted: `MockTransport` answers every request. This example was run before it was written down here.

```python
import asyncio, os
from pathlib import Path
from tempfile import TemporaryDirectory

os.environ["QUOTAMESH_KEYCHAIN"] = "off"  # before the first vault opens

import httpx
from quotamesh import wiring
from quotamesh.app import create_app
from quotamesh.demo import made_up
from quotamesh.scan import read_pasted
from quotamesh.store import utc_now

empty, funded = (made_up("sk-ant-" + "api03-", 93) + "AA" for _ in range(2))
NO_CREDIT = {"error": {"type": "invalid_request_error", "message": "credit balance is too low"}}


def service(request):
    if request.headers["x-api-key"] == empty:
        return httpx.Response(400, json=NO_CREDIT)
    return httpx.Response(200, json={"usage": {"input_tokens": 10, "output_tokens": 5}})


async def main(root):
    env = root / "work/shop/.env"
    env.parent.mkdir(parents=True)
    env.write_text(f"ANTHROPIC_API_KEY={empty}\n")
    app = create_app(root / "data", httpx.MockTransport(service), allow_test_host=True)
    library, site = app.state.library, "http://testserver"
    library.scan_folder(library.add_folder(str(root / "work"))["id"])
    project = library.projects()[0]["id"]
    library.update_project(project, {"owner": "Company"})
    library.add_pasted(read_pasted(funded), "Company")
    library.store.set_setting("recovery_saved_at", utc_now())
    plan = wiring.plan_connect(library, project, site)
    wiring.connect(library, project, site, plan.version(library))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=site) as client:
        reply = await client.post(
            "/px/anthropic/v1/messages",
            headers={"x-api-key": library.project_token(project)},
            json={"model": "claude-haiku-4-5", "max_tokens": 9, "messages": []},
        )
    print(reply.status_code, reply.headers["x-quotamesh-key"])
    print(sorted(key["state"] for key in library.all_keys()))
    print([event["kind"] for event in library.events()])
    wiring.disconnect(library, project)
    print(env.read_text() == f"ANTHROPIC_API_KEY={empty}\n")
    app.state.store.close()


with TemporaryDirectory(ignore_cleanup_errors=True) as directory:
    asyncio.run(main(Path(directory).resolve()))
```

It prints:

```text
200 Claude (2)
['no_credit', 'working']
['switched', 'empty', 'connected', 'added', 'scanned']
True
```

For a real server on a port, copy `serve()` from `scripts/browser_smoke.py`. For ready-made sample projects use
`write_projects()` and `StandIns` from `demo.py`. In tests, `fake()` in `tests/test_recognize.py` makes keys, and
`tests/test_proxy.py` has fixtures for a project with a stand-in service.

---

## 11. What each remaining document should say

Write for someone who has never seen QuotaMesh, in short plain sentences. The user wants it simple.

- **`README.md`**: what it does in four lines; install and `quotamesh start`; the four steps of section 2 with a screenshot
  from `browser_smoke.py`; `quotamesh demo`; what Connect changes in a file, and Undo; how switching and owners work; which services
  are checked and which report a balance; commands; data and privacy (encryption, recovery file, what is sent where, one-token
  checks); limits (section 6); troubleshooting; development commands (section 8). Keep the banner and links, and check that the
  banner's text still fits.
- **`AGENTS.md`**: replace the project context, the project map (use the code map in section 2) and the rules (section 7).
  Remove the pointer to this file once the work is finished.
- **`ROADMAP.md`**: add the key manager as the current state, keep the phases as history, list "Not in this round" as open ideas.
- **`docs/architecture.md`**: rewrite from section 9: scan, recognise, vault, check, switch, connect, storage, trust boundaries, old routes.
- **`docs/frontend-experience.md`**: four pages, first run, dialogs, live updates, focus and phone layout, how to run the browser check.
- **`docs/user-stories.md`**: the situations in section 1 and in the plan's table, each with the test that proves it.
- **`docs/live-testing.md`**: the new live suite (4.1), budgets, how the real key stays out of files.
- **`docs/final-testing-guide.md`**: a manual walk through the demo and one real project. `scripts/build_testing_guide.py` turns it into a PDF.
- **`CONTRIBUTING.md`**: mentions `quotamesh fake-upstream`, which is gone. Its advice to start a new branch from `main` does not fit
  this task: the user asked to stay on `chore/combine-branches`.

**Suggested order:** 4.6 and 4.1 (tests), 4.2, 4.3, 4.5, then the documents, then 4.7.

---

## 12. First message for the next session

> Read HANDOFF.md completely and docs/key-manager-plan.md on the branch chore/combine-branches. Then continue with
> section 4, "What is pending". Stay on this branch.

If the work ever comes back to the first computer, run `git pull` there before changing anything.
