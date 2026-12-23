# QuotaMesh: from AI request router to automatic key manager

> The plan the user approved, copied on 23 December 2026. Progress and what is left: [HANDOFF.md](../HANDOFF.md).

## Context

QuotaMesh was meant to find, check and manage every API key and secret on your laptop by itself. It turned into an AI request router with 11 pages, where you must understand profiles, plans, quota groups and targets before anything works. It recognises only 10 AI provider names in `.env` files.

This plan replaces the user flow and the dashboard. It keeps the engine underneath, which already detects rejected, empty and rate-limited keys, and it adds folder scanning, a vault for any secret, automatic checks and one-click project connection.

**Result:** you choose your project folders once. QuotaMesh finds the keys, knows what each one is, shows which ones work and have credit, and keeps connected projects on a working key.

Your choices: switch only between keys of the same owner; connect a project once by editing its `.env`; no AI helper. Work stays on `chore/combine-branches`.

## The new flow

1. **Choose folders**, for example your Desktop projects folder.
2. **See the results:** projects, keys, services and status fill in as the scan runs. There are no plans or models to pick.
3. **Say who pays**, once per project: Company, Mine, or any name. Its keys take that owner.
4. **Connect** the projects that should switch keys automatically.

There are only three ideas to learn: **key** (any secret), **project** (a folder) and **owner**.

| Your situation | What QuotaMesh does |
| --- | --- |
| Several company Claude keys, recharged at random | Marks empty keys "No credit" and retries them every 30 minutes. When one is recharged it goes back into use and Home says so. |
| Company and personal keys mixed | Never crosses owners by itself. If no company key works, the request fails with a clear message and Home asks you. |
| Gemini keys from several Google accounts | Uses one until its limit, moves to the next, and returns after the reset. |
| Root, frontend and backend `.env` in one repo | Shown as one project, listing which file each key is in. |
| Same key in five projects | One key with five places, so you know what to update when it changes. |
| "I loaded $20 on this key" | Enter the amount; it counts down from tracked usage. Services that report a balance show the real one. |
| Serper, AWS, Stripe, databases, passwords | Found, named, categorised, searchable and copyable. Checked where the service allows it. |
| New key from anywhere | One paste box takes a key, a `NAME=value` line or a whole `.env`. |

## Existing rules this changes

`AGENTS.md` and `docs/architecture.md` currently forbid these, so approving the plan approves the change:

- **Folder reading:** the server reads files, only inside folders you add.
- **Background checks:** they run while QuotaMesh is open. Most are free. Claude and OpenAI keys need a one-token paid request to prove credit, sent when a key is found and when an empty key is retried. Settings can turn this off.
- **Paid keys** work without a separate permission, limited to the same owner. Optional spending limits per project stay.
- **Editing `.env`:** only when you click Connect, Undo or Replace key.
- **Two new dependencies:** `cryptography` and `keyring`, so secrets are encrypted instead of plain text.

It stays on this computer only (loopback), with no telemetry and no stored prompts or replies.

## Design

**Storage (`store.py`, new `vault.py`), schema v6**
- Extend the `credentials` table to hold any secret (kind, service, owner, hint, credit entered and used), rather than adding a second table. Usage, routing and status keep one source of truth.
- Extend `project_profiles` with folder, owner and local token, so existing usage history and spending limits become per project.
- Add `sightings` (key, project, file, line, variable name) and `events` (found, empty, recharged, switched, connected).
- Encrypt values with AES-GCM. The master key lives in the OS keychain, with a restricted key file as fallback where no keychain exists. Existing plain-text keys are encrypted during the upgrade and verified before it commits.
- Add a passphrase-protected recovery file. Connect asks for it the first time, because connected projects' real keys then exist only in the vault.

**Finding keys (new `scan.py`, `recognize.py`, `registry/services.toml`)**
- Reads `.env*`, `.envrc`, `.dev.vars`, Streamlit `secrets.toml` and Google service-account JSON. Skips `node_modules`, `.git`, virtual environments, build folders, links and `.env.example` templates.
- Reuses `envfile.parse_env`, extended for multi-line private keys.
- Identifies by value pattern first, then variable name, then a neighbouring `*_BASE_URL`, then generic secret names. Ordinary settings such as `PORT` are ignored.
- `services.toml` describes about 35 services as data: patterns, category, check, balance fields and billing link. Each check carries its documentation link and date. Some patterns come from Gitleaks (MIT, credited).
- Watches known files every 10 seconds and rescans folders every 10 minutes. Keys that disappear are marked, never deleted.

**Checking (new `check.py`, reusing `engine/classify.py`)**
- Status is Working, No credit, Rate limited, Rejected or Not checked, with the time and reason.
- Real balances: OpenRouter, DeepSeek, Moonshot, Firecrawl, Tavily, SerpApi, ElevenLabs, SendGrid. AWS uses a signed identity call.
- `classify.py` learns Anthropic's `enforced_spend_limit_reached` code. It already handles "credit balance is too low".
- Serper has no check I could confirm, so it shows "Not checked" until one is verified.

**Switching (new `routes/proxy.py`)**
- `/px/<service>/<path>` accepts the project's token, picks a working key of the same owner, and forwards the request unchanged apart from the key. It retries with the next key only before any reply has been sent.
- Because nothing is translated, it covers native Claude, OpenAI (including Responses) and Gemini calls. Claude Code with an API key works too.
- Token usage goes through the existing `record_attempt`. A small dated price list turns it into dollars; unknown models show tokens only.

**Connecting (new `envwrite.py`)**
- Replaces the key with the project token and sets `ANTHROPIC_BASE_URL`, `OPENAI_BASE_URL` or `GOOGLE_GEMINI_BASE_URL`. I confirmed in source that the official Python SDKs read these, and the Node SDKs for OpenAI and Gemini.
- Shows the exact lines first, keeps comments and formatting, writes atomically, and stores an encrypted backup for Undo.
- Services without such a setting, such as Serper, keep their real key. When it fails, one click writes a working replacement.
- Adds a "Start with Windows" switch, because connected projects need QuotaMesh running.

**Dashboard (`ui/`), rewritten as four pages, still without a build step**
- **Home:** what needs attention, then recent changes.
- **Keys:** search, filters, status, credit, owner and where each key is used; reveal, copy, check and add credit.
- **Projects:** the key in use now, usage, owner, Connect and Undo.
- **Settings:** folders, checks, recovery file, start with Windows.

**Removed:** the old pages plus the endpoints and commands that only served them. `/v1/chat/completions` with `qm/<name>` keeps working for apps that already use it.

## Build order

Each step is committed separately with its tests and leaves the app usable.

1. Encrypted vault and database upgrade.
2. Service catalogue, recognition and folder scan, plus `quotamesh scan` and `quotamesh list`.
3. New dashboard with Home, Keys, Projects and Settings.
4. Checks, balances, recharge detection and credit tracking.
5. Proxy, switching, Connect, Undo and start with Windows.
6. Remove the old flow; update the demo, README, `AGENTS.md`, ROADMAP and docs.

## Limits to know

- Usage is counted only for connected projects. Credit a colleague spends on the same company key is invisible unless the service reports a balance.
- A connected project fails while QuotaMesh is closed. Apps that set their own API address in code, or run in Docker, may need a manual change.
- Switching to a key from a different Claude organization can break an open Claude Code session (403); start a new session. Ordinary API calls continue.

**Not in this round:** access from other devices on your network, Vercel or cloud sync, browser password autofill, running apps on a Claude subscription, and AI identification.

## Verification

- **Automated:** `ruff` and `pytest`, with new tests for recognition, scanning a fake multi-folder repo, upgrade from v5, connect and undo giving back the identical file, owner limits, switching on empty and limited keys, and recharge detection. No test reaches a real provider.
- **Real SDKs:** run the official OpenAI, Anthropic and Gemini SDKs unmodified through a connected sample project against a fake provider, streaming and non-streaming.
- **Dashboard:** `scripts/browser_smoke.py` rewritten for the new flow, plus a manual run in Chrome with screenshots.
- **Live:** scan this repo and check its one Gemini key. Claude's empty and recharged states can be tested live only if you supply such a key; otherwise they are proven with a fake provider.
- **Your data:** test the upgrade on a copy of your existing QuotaMesh database first.
