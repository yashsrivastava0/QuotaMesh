# QuotaMesh product roadmap

## Now: keys for coding agents (0.6.0)

One command in Claude Code or Codex gets a project its keys, and the faults that could leak a key
or switch a working one off are fixed. Done:

1. `quotamesh keys`, `add`, `why`, `connect`, `status`, `owner`, `service` and `agent`.
2. A `keys` skill and hooks for session start, a finished plan and `git commit`.
3. Who pays, set once for a folder.
4. Clearer screens: key names that say something, urgent things first.
5. Faults fixed in the proxy, the recovery file, `run`, the search in code and sharing.

Still open: trying real keys at more services, signed apps, publishing to PyPI, an MCP server and
budgets for single agent runs.

## Before: what goes wrong with keys (0.5.0)

Chosen from what developers report in public (issues, forums, surveys, reports of leaks). The
sources and what was left out on purpose are in [the use cases](docs/use-cases.md). Done:

1. A check-up of every project's files: missing, broken, lost and overridden variables, and files
   that Git or Docker would take along. Each repair shows its lines first.
2. Changing a leaked or old key in every file at once, and telling when the old one is really off.
3. A fresh clone or worktree gets its `.env` files from another copy.
4. Copies of keys in chats with AI assistants, command histories and old commits.
5. Credit that ends by date, "I have just paid", links to pages of keys, credit and limits, and the
   organization of a Claude or OpenAI key.
6. End dates as a calendar file, a list for a client or a successor, and everything as CSV.
7. `quotamesh check` for a commit or a script, and `quotamesh run` without a `.env` file.
8. Faults that testers found in the existing features: odd files, moved projects, Undo, sharing.

## Before: whose key is it, on every device (0.4.0)

What it is for, and the proof of each point: [the use cases](docs/use-cases.md). Done:

1. 355 services recognised, 108 of them checked, with the account and end date where the service
   tells them. Project IDs, team IDs and public keys are kept beside the keys.
2. Settings files of common frameworks, keys written in code, and, after asking, the settings of
   the tools on the computer.
3. Accounts with email and password, tags, end dates, websites, and logins exported as CSV.
4. The last ten versions of every `.env` file, which can be put back.
5. Sharing between devices through a folder, one-time shares, and a fuller recovery file.
6. Keys grouped by type, project, account, owner, tag or device, and changes to several at once.
7. Notifications of the desktop apps when a key stops working or is about to end.

## The key manager (0.3.0)

QuotaMesh changed from an AI gateway into a local key manager. The approved plan is
[docs/key-manager-plan.md](docs/key-manager-plan.md). Done:

1. Encrypted vault, recovery file and the database upgrade.
2. Recognising about 55 services, folder scanning, `scan` and `list`.
3. A dashboard with four pages: Home, Keys, Projects, Settings.
4. Checks, balances, recharge detection and credit tracking.
5. Connected projects: switching between keys of one owner, Undo, Use another key, start with Windows.
6. The old flow removed; new demo, tests, examples and documents.
7. The [Mac app](docs/mac-app.md): native window, menu bar icon, automatic first scan, open at login.
8. The [Windows app](docs/windows-app.md): the same with an icon next to the clock and an installer.

The 0.2 endpoint `/v1/chat/completions` with `qm/<name>` keeps working for apps that use it.

## Open ideas, not planned

- Writing keys into Vercel, Render or GitHub settings, and reading them from there.
- Checks for database addresses and SMTP logins.
- Cleaning old Git commits. QuotaMesh only tells which keys are in them.
- Browser password autofill.
- Running apps on a Claude subscription.
- AI identification of unknown keys.
- A verified check for services that have none yet, such as Serper.
- A start-at-sign-in switch for Linux and the command-line version on macOS.
- Signing the desktop apps: the Mac app needs an Apple Developer ID, the Windows app a
  code-signing certificate.
- Finding projects outside the user folder by itself, such as `C:\dev`, other drives and WSL.

## History: the AI gateway (0.1 and 0.2)

The rest of this page describes the product as it was before 0.3.0.

Source: `QuotaMesh_MVP_Architecture_Product_Spec_v0.3.pdf` (all 65 pages reviewed). The spec's six implementation stages are consolidated into five deliverable phases. Each phase depends on the preceding one; no later phase is needed to run the Phase 1 gateway.

| Phase | Deliverable | Depends on | Exit criterion |
| --- | --- | --- | --- |
| **1. Secure local pass-through** | Python package, versioned SQLite store, dated provider registry, fake upstream, loopback-only FastAPI app, bootstrap session, local gateway bearer key, a setup/status web UI, one `qm/default` target, generic Chat Completions transport (stream and non-stream), metadata-only attempts, CLI and tests. | None. | A new user can configure one authorized credential and model, then make a Chat Completions request through localhost with the standard OpenAI API shape. |
| **2. Deterministic decision engine** | Pure candidate selector shared by traffic and dry runs; ordered target pools; quota-group/model cooldown persistence; body-aware provider classifiers; retry budget/deadlines; expiry and paid-cap enforcement; pre-commit fallback tests. | Phase 1 store, transport, fake upstream. | The spec's failure and paid-safety integration matrix passes. |
| **3. Capacity Wallet and Project Profiles** | Full credential management; FREE/TRIAL/PAID wallet; named ordered profiles; local daily usage rollups, honest truth badges, and activity history. | Phase 2 decisions and accounting. | A mixed-capacity user can understand ownership and allocate sources to projects without reading logs. |
| **4. Explain and connect** | Available Now/Explain Route from the same candidate function; integration snippets; on-demand Doctor; scripted demo; small dated Access Catalog. | Phase 3 profile UI; Phase 2 selector. | A user can inspect policy, understand skips, and connect a project in minutes. |
| **5. Final MVP release** | Complete packaging/release QA, cross-platform uvx smoke, final onboarding/observations, frontend polish, docs/media, and MIT/PyPI release. | MVP acceptance from Phases 1–4. | The complete MVP checklist and Windows/macOS/Linux release checks pass; public distribution is verified after authorized PyPI setup. |

### Why Phase 1 comes first

The gateway is the product's trust boundary. Auth, secret handling, raw request preservation, streaming commitment, and metadata-only persistence must work before the selector or wallet can safely depend on them. A thin setup UI makes this a usable vertical slice rather than an engine without a user path. The fake upstream allows verification without consuming provider quota.

### Phase 1 original assumptions and boundaries

These describe the first milestone; phase two supersedes the single-target/fallback/cap limitations below.

- The repository initially contained only the spec PDF and `.codex/config.toml`; there was no source, README, `AGENTS.md`, or Git repository to preserve or extend.
- Phase 1 supports one default profile target and one configured credential at a time. Its model is entered by the user; no static model catalog or discovery is used. Full profiles, pools, automatic fallback, cooldowns, caps, wallet/accounting views, Doctor, catalog, and protocol translation are later phases.
- OpenAI is the initial preset; a custom OpenAI-compatible HTTPS endpoint (or loopback HTTP endpoint for local testing) uses the same generic transport. Provider-specific quirks and first-class provider claims await tested classifier fixtures.
- Paid and unknown-plan use remain off by default. The setup form requires explicit opt-in if such a credential is to serve requests. Dollar caps are Phase 2, so the UI describes this limit clearly.
- Local attempt metadata covers traffic through QuotaMesh only. No prompt or response bodies are stored. Upstream API secrets are stored in a restricted local SQLite file or referenced from the process environment; native keyring storage is deferred by the spec.
- A first response event is the streaming commitment point. Phase 1 returns pre-commit upstream errors to the client and does not retry another target because target selection is Phase 2.


### Phase two delivered (historical milestone)

The deterministic engine supports one default policy with ordered targets, provider pools
and pinned keys, persisted quota-group/model state, body-aware classification, expiry,
local daily/monthly paid caps, and safe pre-commit fallback. A route lab and isolated demo
are included so the engine can be tested without provider credentials. The small credential
add/enable/disable/reset UI and daily dollar rollups are prerequisites for testing phase two,
not the full wallet/profile milestone. See [the implementation plan](docs/phase-two-plan.md).

Named profiles and wallet statistics were subsequently delivered in phase three.
Model discovery/Doctor, integration generators and the Access Catalog remain phase four. Synthetic tests and a running browser
demo are verified; live-provider smoke checks require authorized keys and models.

### Phase three delivered

FREE/TRIAL/PAID wallet sources group provider/quota ownership once even with multiple
keys, with manual starting credit/expiry, observed per-model state and usage, and explicit
PROVIDER/LOCAL/MANUAL/UNKNOWN badges. Credentials can be added without a model, edited,
rotated, enabled/disabled, reset or safely archived. Named ordered profiles expose
`qm/<slug>`, separate permissions/caps, form-only templates, and dynamic pools or pinned
keys. Usage counts requests separately from attempts; daily rollups survive pruning and
schema upgrades. Expandable request traces contain metadata only. The isolated demo and
real-browser checks cover the mixed wallet and named profiles alongside phase-two failures.
See [the implementation plan](docs/phase-three-plan.md).

### Phase four delivered

Available Now and Explain Route share the live candidate snapshot and show saved order,
skips, paid-cap evidence, unallocated sources and known recovery times. Connect generates
Python/Node SDK, cURL/PowerShell, environment and OpenCode templates for the actual port
and saved profile. Manual Doctor lists models or tests exactly one policy-eligible target,
with explicit generation consent and durable paid accounting. Model-list observations do
not establish remaining quota or generation permissions.

Schema v4 adds sanitized checks/discovery without resetting earlier usage. Environment
import stores references from known server-process variables as UNKNOWN by default. CLI
utilities and bounded metadata activity are integrated. The dated Access Catalog provides
official links only. The existing frontend includes all Phase 4 workflows, async-state
guards, keyboard access, and responsive checks; the fake-provider demo has a recorded
walkthrough. See [Phase 4 implementation and evidence](docs/phase-four-plan.md).

**Phase five is the final MVP delivery.** See [the testing guide](docs/final-testing-guide.md) and [release evidence](docs/release-evidence.md). Deferred protocols, secret-storage extensions, and broader inference endpoints are outside this completed product scope; no Phase 6 is planned.

### Live-provider readiness (post-MVP hardening)

Verified on 2026-10-16 against real OpenAI (`gpt-4.1-nano`) and Gemini
(`gemini-3.5-flash-lite`, new `AQ.` key format) with a budgeted probe and an opt-in live suite.
Evidence and decisions: [live provider notes](docs/live-provider-notes.md); procedure:
[live testing](docs/live-testing.md); stories: [user stories](docs/user-stories.md).

Fixed because real providers behave differently from the original fixtures: Gemini's root-array
error bodies (a bad key now fails over and is marked invalid), billing wording in rate-limit
messages (no longer makes a key permanently unusable), Gemini `retryDelay`/per-day quota ids,
OpenAI spend-limit and region codes, streamed usage accounting, streams that end without
`[DONE]`, SDK disconnects after `[DONE]`, deadline expiry being treated as a network fault, and a
Doctor check that GPT-5 models rejected.

Spec deviations, deliberately:
- Stream usage is injected for registry-verified providers (OpenAI, Gemini), with the extra
  usage-only chunk withheld from clients that did not ask (§10.2 allows registry-flagged hooks).
- New profiles default to a 90 s non-stream deadline and 45 s first-event timeout (spec: 45/30)
  because live Gemini replies took 15–28 s.
- `.env` import (v0.2 in the spec) ships now, with preview, per-key plan choice and no value
  ever displayed: `quotamesh import-env --file .env`, the Get started page and
  `quotamesh start --env-file`.
- The dashboard adds a Playground and a guided Get started page; spend reconcile and accounting
  acknowledge close the unknown-cost and storage-failure loops.

Still deferred: direct `provider/model` targets and discovered models in `/v1/models`, Responses
and Messages protocols, OS keyring storage, and dark mode.
