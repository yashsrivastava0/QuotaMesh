# Handoff: QuotaMesh key manager rebuild

**Written:** 23 December 2026
**Branch:** `chore/combine-branches` (the user asked for this branch, not `main`; `main` has none of this work)
**Why this file exists:** the user stopped the work on one computer and continues it in Claude Code on
another device with another account. Nothing outside this repository came along, so everything needed is here.

**State in one line:** the new product is built, tested and committed (steps 1 to 5 of 6, and the code
part of step 6). What is left is the opt-in live tests, CI, the examples, all documentation and the final checks.

Read this file first, then [the approved plan](docs/key-manager-plan.md). **`AGENTS.md`, `README.md`,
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

- `README.md`: rewrite for the new flow, commands, data and privacy, limits (section 6).
- `AGENTS.md`: project map, changed rules, commands. It currently has only a pointer to this file at the top.
- `ROADMAP.md`, `docs/architecture.md`, `docs/frontend-experience.md`, `docs/user-stories.md`,
  `docs/live-testing.md`, `docs/final-testing-guide.md`: update.
- `docs/live-provider-notes.md`: mentions the removed registry flags `token_param` and `model_list_prefix`.
- `docs/live-readiness-contracts.md`, `docs/release-evidence.md`, `docs/phase-*-plan.md`: history. A note at the
  top that they describe version 0.2 is enough.
- `.env.example` mentions `quotamesh import-env`, which is gone. Check `CONTRIBUTING.md` too.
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
| `pytest -q` | 449 passed in 23 files |
| `ruff check .` | Clean |
| `scripts/check_javascript.py` | 7 files passed |
| `scripts/browser_smoke.py` | Passed, no console problems. Run before the `note_switch` fix |
| `scripts/release_smoke.py` (development install) | Passed. Run before the `note_switch` fix |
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
11. Old `qm/<name>` routes keep their saved rules but can no longer be edited. Deleting a key removes it from them.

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

## 9. First message for the next session

> Read HANDOFF.md and docs/key-manager-plan.md on the branch chore/combine-branches, then continue with
> section 4, "What is pending", from 4.1 to 4.7. Stay on this branch.
