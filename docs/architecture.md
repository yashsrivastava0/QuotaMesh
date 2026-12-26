# Architecture

QuotaMesh is one local Python process (FastAPI and Uvicorn) on `127.0.0.1`, plus an optional second
listener for the person's own devices (see [Sharing](#sharing)). It holds the dashboard, the proxy for connected projects, the background checks and one SQLite database. The
dashboard is plain HTML, CSS and JavaScript with no build step and no third-party assets.

When this document and the code differ, the code is right.

## Code map

| File in `src/quotamesh/` | Job |
| --- | --- |
| `scan.py`, `recognize.py`, `envfile.py`, `services.py`, `registry/services.toml` | Find files, read them, recognise about 55 services from data |
| `vault.py`, `recovery.py` | Encryption, the master key, the recovery file |
| `store.py` | SQLite schema (version 6), migrations, attempts and usage totals |
| `library.py` | Keys, projects, owners, folders, credit, events: what the dashboard shows |
| `check.py`, `monitor.py` | One check per service, balances, and when to repeat them |
| `routes/proxy.py`, `metering.py`, `registry/prices.toml` | Connected projects: choose, switch, forward, count tokens and dollars |
| `wiring.py`, `envwrite.py`, `autostart.py` | Connect, Undo, Use another key, start with Windows |
| `routes/library.py`, `routes/dashboard.py`, `routes/session.py`, `security.py`, `ui/` | Dashboard API, page shell, sign-in |
| `routes/gateway.py`, `routing.py`, `engine/` | The older `/v1/chat/completions` with `qm/<name>` models |
| `desktop.py`, `macos.py`, `windows.py`, `instance.py`, `routes/desktop.py` | The [Mac](mac-app.md) and [Windows](windows-app.md) apps: window, native dialogs and clipboard |
| `share.py`, `devices.py`, `phone.py`, `routes/share.py`, `ui/phone/` | The same keys on a person's own [devices](devices.md): merge rules and share files, pairing and sync, the phone page |
| `cli.py`, `demo.py` | Commands; sample projects with made-up keys and stand-in services |

`engine/classify.py` is shared: both the checks and the proxy use it to read what a refusal means.

## Finding keys

- Only inside folders the user added, or that a desktop app added on its first start. A whole drive is refused, and folders cannot overlap.
- Read: `.env`, `.env.*`, `*.env`, `.envrc`, `.dev.vars`, `.streamlit/secrets.toml` and JSON files
  named like service accounts. Files over 64 KiB are skipped.
- Skipped: templates (`.env.example` and similar), links, `node_modules`, `.git`, virtual
  environments and build folders. The walk goes 10 levels deep.
- A file belongs to its Git repository, or else to the topmost project-like folder, so
  `frontend/.env` and `backend/.env` are one project.
- Recognition order: the value's own pattern, the variable name, a neighbouring address such as
  `LLM_BASE_URL`, then general words such as SECRET or PASSWORD. Ordinary settings such as `PORT`
  and placeholders are ignored.
- An address found in a file only helps to name a service. A key is never sent to it.
- Claude subscription sign-in tokens (`sk-ant-oat…` and similar) are ignored on purpose.
- The same value in several files is one key with several places. A key that disappears from a
  file is marked as gone, not deleted. A removed key is not added again by the next scan.
- While QuotaMesh runs, known files are looked at every 10 seconds and folders are scanned again
  every 10 minutes.

## Vault

- Each saved value is sealed with AES-256-GCM under one random master key. Values are compared by
  a keyed digest, so the database holds nothing that can be matched against a known key.
- The master key is in the operating system's credential store, or in a file only the current user
  can read. `QUOTAMESH_KEYCHAIN=off` forces the file.
- A master key is never regenerated for an existing vault. If it is missing, opening fails and
  asks for the recovery file.
- The recovery file holds the master key and every saved key, plus what connected projects need,
  encrypted with a key derived from a passphrase (scrypt).

## Checking keys

- 18 services have a check, described as data in `services.toml` with a documentation link and a
  date. Redirects are never followed with a key.
- Claude and OpenAI show an empty balance only when asked to generate, so QuotaMesh asks for one
  token: for new keys, for keys that are not working and when the user presses Check. The daily
  look at a working key is free. Settings can turn the paid request, or all checks, off.
- A reply that is not clear changes nothing about the key.

| State | Shown as | Next check |
| --- | --- | --- |
| `working` | Working | 24 hours, or 6 hours if the service reports a balance |
| `no_credit` | No credit | 30 minutes |
| `limited` | Rate limited | 30 minutes |
| `rejected`, `blocked` | Rejected, Blocked | 24 hours |
| unclear reply | (unchanged) | 15 minutes |

Passwords and other secrets without a service are "Saved" and never checked.

## Switching keys

A connected project calls `/px/<service>/<path>`.

1. Its token is read from `Authorization: Bearer`, `x-api-key`, `x-goog-api-key`, `api-key` or
   `?key=`.
2. The candidates are the project's own keys, then other keys of the same owner. Never another
   owner's key. A project without an owner gets none.
3. The request is forwarded with the same method, path, query and body. Only the key changes.
   Cookies, `Origin` and `Referer` are not sent on. Requests are limited to 64 MB.
4. The next key is tried only for a key problem: rejected, no credit, wrong location, rate limit,
   daily quota or no access to the model. A bad request goes back as it is. An unreachable service
   gives 502 without trying other keys.
5. It switches only before any part of the answer has been passed on. For a stream, the first
   event is read before anything is sent.
6. A key known to be blocked is tried again at most once a minute, two per request, so a recharge
   or early reset is noticed by the next call. A project's only key is always tried.
7. Rate limits are remembered per key and model.
8. When no key can answer, the error has the shape the service's SDK expects: 429 with
   `retry-after`, 402 (no credit or spending limit) or 401. The header `x-quotamesh-key` names the
   key that answered.

Home reports a switch only when it lasts (empty, rejected, blocked or daily quota), not for a
short rate limit.

One change is made to a request on purpose: a streamed OpenAI chat call without `stream_options`
gets `"stream_options":{"include_usage":true}`, and the extra usage-only event is removed from the
reply.

## Tokens and dollars

`metering.py` reads only counts, the model name and a reported cost from each reply. Prices come
from `registry/prices.toml`, dated 2026-12-23. A model that is not listed, or a call billed by
other rules, has no dollar amount. Entered credit counts down from these amounts. A project's daily
and monthly limits (UTC) are checked before each call; calls already running can go over.

## Connecting

- Every change is planned and shown first. Applying it needs the version of the shown plan, so a
  file that changed in between is never edited blindly. All files are written, or none.
- A file is replaced in one step, and only the edited lines change.
- Undo restores the saved lines, newest change first. Lines changed by hand are left and named.
- Connect refuses until a recovery file exists that contains the keys.
- Only Claude, OpenAI and Gemini have a standard address variable. Other switchable services need
  an address line that is already in the file.
- Left alone, with the reason shown: files for deployed versions, variables that end up in the
  browser, files other than `.env`, and Gemini packages without an address setting.
- Undo keeps the project token valid, so programs that are still running keep working.

## Storage

Schema version 6, in `quotamesh.db` in the data folder.

| Table | Holds |
| --- | --- |
| `credentials` | Every kind of secret: service, owner, state, credit |
| `secrets` | The encrypted value, or a variable name |
| `project_profiles` | Projects (path, owner, token) and the older `qm/` profiles |
| `folders`, `sightings` | Watched folders; which key is in which file and line |
| `connections` | The encrypted original lines, for Undo |
| `paired_computers` | Paired computers: name, certificate, encrypted token, last address |
| `paired_phones` | Phones that stay connected: name, a keyed digest of the token, last use |
| `events` | Found, empty, recharged, switched, connected |
| `attempts`, `usage_rollups`, `daily_usage` | One row per upstream call (no content), and totals |
| `quota_state`, `settings` | Rate limits; user settings |

Older databases upgrade in one step at start. Plain-text keys are encrypted, checked, then
overwritten on disk. Detailed call rows are kept for 30 days or 50,000 rows; totals are kept.
SQLite runs in WAL mode with `synchronous=NORMAL`. One running QuotaMesh owns a data folder.

## Sharing

`share.py` makes one payload (keys with values, and removals since pairing) and merges one. A share
file, `POST /sync` and nothing else use it. Two computers never have the same vault key, so a key is
recognised by its value; for a removed key an encrypted digest of the value stays behind. Each
detail has its own time in `share_edits`, which only a person's change sets, never a check, and the latest
one wins. `share_edited_at` is the newest of them.
These columns and the `paired_` tables are added wherever they are missing, without a new schema
version, so older versions still open the database.
`share_first_seen_at` keeps the original moment, so a late copy cannot bring a removed key back, while
`created_at` stays local, because Connect uses it to ask for a new recovery file.

`devices.py` runs the second listener ("the door") in the same process and event loop: its own
FastAPI application over TLS on port 8790, with `/pair`, `/sync` and the phone page only. The
dashboard's routes do not exist there.

The usual pairing compares six digits (`/pair/ask`, `/pair/show`, `/pair/finish`). The asking computer
first commits to a random number, the other one answers with its own, and only then the first shows
its number. The digits are a hash of both, of both certificates and of both names, so nobody in between can steer them.
Each side saves the other only after its own person has confirmed. The typed code is the fallback: the joining computer pins the certificate it sees,
then sends an HMAC over both certificates, keyed by scrypt of the code. The other side checks it
against its own certificate and answers with its own proof and a random token. Later calls accept only
that certificate and that token. UDP broadcasts on the same port only suggest addresses. The door
accepts connections itself, to limit how many are open before TLS starts: they share the process's
open files with the dashboard.

`phone.py` opens one session at a time from a single-use link, shown as a QR code (`segno`). A phone
that asks to stay connected gets a long-lived cookie, of which only a keyed digest is saved.

## Dashboard API

All on `127.0.0.1`, with the browser session or the local key (`quotamesh key`) as bearer token.

Before the command line sends that key, or anything typed into it, the server has to prove it holds
the same key: `GET /health?challenge=` returns a signature over the challenge and the port the
server listens on. A different program on that port gets nothing.

| Address | Purpose |
| --- | --- |
| `GET /api/state`, `GET /events` | Everything the pages show; a signal when something changed |
| `GET /api/activity?days=` | Requests and cost by day, project and key, and the latest requests (metadata only) |
| `POST /api/folders`, `DELETE /api/folders/{id}`, `POST /api/scan`, `GET /api/browse` | Folders and scanning |
| `POST /api/keys`, `POST /api/secrets`, `PATCH` and `DELETE /api/keys/{id}` | Paste keys, save a password, change, remove |
| `POST /api/keys/{id}/check`, `POST /api/check` | Check one or all |
| `POST /api/keys/{id}/reveal`, `POST /api/recovery` | Browser session only |
| `GET` and `POST /api/keys/{id}/replace` | Show, then write another key |
| `PATCH /api/projects/{id}`, `POST /api/projects/owner` | Owner and spending limits |
| `GET` and `POST /api/projects/{id}/connect`, `POST /api/projects/{id}/disconnect` | Show, connect, undo |
| `POST /api/share/file`, `POST /api/share/receive` | Browser session only: make and open a share file |
| `POST /api/sharing`, and `/pairing`, `/meet`, `/join`, `/sync`, `/devices/{id}`, `/phone`, `/phones/{id}` below it | Browser session only: paired computers and the phone page |
| `POST /api/settings`, `POST /api/session/link` | Settings, including theme, accent and list layout; a one-time link for `quotamesh open` |

## Older `qm/<name>` routes

`POST /v1/chat/completions` and `GET /v1/models` still work with the profiles saved by version 0.2.
They can no longer be edited. Profiles without a fixed key use only keys that were added by hand or
restored, never scanned ones, so adding a folder cannot change what an old app spends. If a paid
call cannot be recorded, paid use pauses.

## Trust boundaries

- The dashboard and the proxy are loopback only. Other `Host` names, foreign `Origin` and cross-site writes are refused.
- The dashboard needs a session from a one-time link. The session cookie is `HttpOnly`,
  `SameSite=Strict`, named per port and lasts 180 days. Pages have a strict content policy.
- Secret values reach a page only when the user presses Reveal or Copy.
- The sharing listener is off by default, refuses addresses outside private networks, and trusts only
  pinned certificates with a token per pair. A paired computer is trusted with every key.
- The phone page cannot prove the computer's identity to the phone: its certificate is self-made. An
  attacker already on the same network could imitate it, so the guide says to use it at home.
- Logs and history never hold secrets, prompts, replies or authorization headers.
- Anyone who can act as the same operating-system user can read the vault. This is not a defence
  against that.
- No telemetry. The only outside calls are key checks, the calls of connected projects, and paired
  computers on the local network.
