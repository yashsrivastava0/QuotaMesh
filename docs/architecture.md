# Architecture

QuotaMesh is one local Python process (FastAPI and Uvicorn) on `127.0.0.1`. It holds the
dashboard, the proxy for connected projects, the background checks and one SQLite database. The
dashboard is plain HTML, CSS and JavaScript with no build step and no third-party assets.

When this document and the code differ, the code is right.

## Code map

| File in `src/quotamesh/` | Job |
| --- | --- |
| `scan.py`, `formats.py`, `recognize.py`, `envfile.py`, `services.py`, `registry/services.toml`, `registry/pages.toml` | Find files, read each format, recognise 355 services, IDs, accounts and end dates from data |
| `tools.py`, `gitinfo.py` | Settings of this computer's tools; a repository's address and tracked files |
| `vault.py` | Encryption, the master key, codes |
| `exchange.py`, `sync.py`, `recovery.py` | Saved keys as one package; the shared folder and one-time shares; the recovery file |
| `checkup.py`, `care.py`, `fill.py`, `routes/care.py` | The check-up of a project's files, and the changes it offers |
| `leftovers.py` | Copies of saved keys in chats, command histories and old commits, after a press |
| `lists.py`, `routes/lists.py` | The calendar, the list of accounts and keys, and the export of everything |
| `review.py`, `launch.py` | `quotamesh check` and `quotamesh run` |
| `store.py` | SQLite schema (version 8), migrations, attempts and usage totals |
| `library.py` | Keys, projects, owners, folders, credit, events: what the dashboard shows |
| `check.py`, `monitor.py` | One check per service, balances, and when to repeat them |
| `routes/proxy.py`, `metering.py`, `registry/prices.toml` | Connected projects: choose, switch, forward, count tokens and dollars |
| `wiring.py`, `envwrite.py`, `autostart.py` | Connect, Undo, Change this key, start at sign-in and in the background |
| `cli_agent.py`, `assist.py` | The commands for people and coding agents: `keys`, `add`, `why`, `connect`, `status`, `owner`, `service`, `agent` |
| `agents.py`, `hooks.py`, `routes/setup.py` | The `keys` skill and hooks for Claude Code and Codex, and their setup from the dashboard |
| `routes/library.py`, `routes/dashboard.py`, `routes/session.py`, `security.py`, `ui/` | Dashboard API, page shell, sign-in |
| `routes/gateway.py`, `routing.py`, `engine/` | The older `/v1/chat/completions` with `qm/<name>` models |
| `desktop.py`, `macos.py`, `windows.py`, `instance.py`, `routes/desktop.py` | The [Mac](mac-app.md) and [Windows](windows-app.md) apps: window, native dialogs and clipboard |
| `cli.py`, `demo.py` | Commands; sample projects with made-up keys and stand-in services |

`engine/classify.py` is shared: both the checks and the proxy use it to read what a refusal means.

## Finding keys

- Only inside folders the user added, or that a desktop app added on its first start. A whole drive is refused, and folders cannot overlap.
- Read: `.env`, `.env.*`, `*.env`, `.envrc`, `.dev.vars`; settings files of common frameworks by
  name (YAML, TOML, INI, JSON, plist, PEM); JSON files named like service accounts; and files that
  link a folder to a project, such as `.vercel/project.json`. `.env` files over 64 KiB and other
  files over 1 MiB are skipped.
- Code is searched for values whose own format proves what they are; a name such as `password` is
  not enough there. After the first scan only code that changed is read again. Settings can turn
  it off.
- `tools.py` lists the places in the home folder where command-line tools, AI programs and shells
  keep keys. They are read only when the setting `tool_files` is on, which Home asks once. Their
  keys belong to a project called "This computer".
- Skipped: templates (`.env.example` and similar), links, `node_modules`, `.git`, virtual
  environments and build folders. The walk goes 10 levels deep.
- A file belongs to its Git repository, or else to the topmost project-like folder, so
  `frontend/.env` and `backend/.env` are one project.
- A file that cannot be read never ends a scan. It is listed with the reason in `folders.unread`.
  Only ordinary files are opened, because a named pipe would keep the scan waiting. What a folder
  holds that cannot be opened right now stays as it was. A `.env` file in UTF-16 or an old Windows
  encoding is read, but never kept or changed.
- A project whose folder was moved or renamed keeps its owner, limits, kept files and connection:
  the new folder has its token, the same Git address, or else the same kept `.env` text.
- Recognition order: the value's own pattern, the variable name, a neighbouring address such as
  `LLM_BASE_URL`, then general words such as SECRET or PASSWORD. Ordinary settings such as `PORT`
  and placeholders are ignored.
- An address found in a file only helps to name a service. A key is never sent to it.
- Sign-in tokens of Claude (`sk-ant-oat…`) and ChatGPT subscriptions are ignored on purpose.
- IDs and public keys have the kind `id`: saved with their full value in view, never counted,
  announced, checked or used for switching.
- The account of a key comes from a comment beside it, from a line such as `CLOUDFLARE_EMAIL`, from
  the service's own reply to the check, or from the user, who always wins.
- Two logins may share a password, so a password is the same entry only with the same user name and
  website. For everything else the value decides. An entry that somebody corrected stays with its
  place in the file.
- Every `.env` file of a project is kept, sealed, with its last ten versions. A connected file is
  kept with its real lines. **Put it back** creates the file only when it is missing, and ends
  Connect for it, because the file no longer goes through QuotaMesh.
- The same value in several files is one key with several places. A key that disappears from a
  file is marked as gone, not deleted. A removed key is not added again by the next scan.
- While QuotaMesh runs, known files are looked at every 10 seconds and folders are scanned again
  every 10 minutes.

## Looking after files

`checkup.py` holds pure functions about `.env` files. Their results name files, lines and variables,
never a value. `care.py` runs the cheap ones after every scan and saves the result with the project,
so the dashboard shows it without reading files again:

- **Missing:** an example file (`.env.example` and its many other names) asks for a variable that no
  `.env` file beside or above it sets. A gap is news only when the example is newer than the file.
- **Odd:** values that will not work, such as curly quotes, a hidden character, or a quote that is
  never closed.
- **Lost:** variables that one of the last ten kept versions had, and that no file here has now. Half
  of a file at once counts as an accident and is told on the screen; a single line does not.
- **Open** and **baked:** files that the next `git add` or `docker build` would take along. The rules
  of `.gitignore` were compared with Git itself on 15,000 random cases.
- **Overridden:** the shell or Windows sets the same variable to something else, which most programs
  prefer to the file.
- **Deployed:** where the project also runs, told by its own files (Vercel, Netlify, GitHub Actions
  and others), so nobody forgets to change a key there.
- **Source:** another copy of the same repository that has `.env` files, for a fresh clone or worktree.

Reading the code for variables that no file sets, and comparing files, happens only when somebody
opens the check-up. It stops after 6 seconds or 6,000 files and says so.

`fill.py` prepares every change: fill, bring back, repair, keep out of Git or Docker, make an example
file, copy from another copy. `POST /api/projects/{id}/checkup` returns the lines first; the same
request with the shown version makes the change. A saved key is offered beforehand only when it is
paid by the project's owner and is not known to be broken.

## Changing a key

1. `add_successor` saves the new key with the service, owner, account and tags of the old one. It is
   checked at once, so a rejected key never reaches a file.
2. `wiring.plan_replace` shows the lines, and `replace` writes them in every file that has the old key.
   A connected file holds a token instead, so there the key changes in the saved lines that Undo
   puts back, and in the kept copy.
3. With `retire`, the old key is marked as replaced. It keeps being tested. Until its service refuses
   it, Home says that it still works. The refusal is then good news, not an alarm.
4. The page lists what only a person can do: other devices, servers, files in unusual formats, and
   deleting the old key.

## Forgotten copies

`leftovers.py` looks only for values that are saved already, so it needs no guessing. It reads the
places where AI assistants, shells and database consoles keep what was typed (each with its source in
the file) for at most 20 seconds, newest first, and streams `git log` of one project for at most 60.
Values shorter than 12 characters and common words are left out, because they also appear by chance.
No key is on a command line, the settings of a repository cannot start a program, nothing is fetched,
and a reply names the key, the tool and the file, never a value or the text around it. Files over
200 MB are named as not read. Windsurf encrypts its chats and Zed compresses them, so both are missing.

## Vault

- Each saved value is sealed with AES-256-GCM under one random master key. Values are compared by
  a keyed digest, so the database holds nothing that can be matched against a known key.
- The master key is in the operating system's credential store, or in a file only the current user
  can read. `QUOTAMESH_KEYCHAIN=off` forces the file.
- A master key is never regenerated for an existing vault. If it is missing, opening fails and
  asks for the recovery file.
- The recovery file holds the master key, every saved key with its account and tags, the `.env`
  files, and what connected projects need, encrypted with a key derived from a passphrase (scrypt).

## Other devices

QuotaMesh stays on `127.0.0.1`. Devices exchange files through a folder that something else
carries: OneDrive, iCloud Drive, Dropbox, a network folder or a USB stick.

- The folder `QuotaMesh Sync` has one header and one file per device, `<device id>.qms`. A device
  writes only its own file, so there are no conflicts to merge.
- The first device makes a code of 20 letters and digits (about 99 bits). The key of the files is
  derived from it with scrypt and a salt in the header. Each file is sealed with AES-256-GCM
  together with the device id, so it cannot pass as another device's. On each device the key and
  the code are sealed in its own vault.
- A file holds everything the device knows: keys, tags, accounts, places, `.env` files and what was
  removed. Every ten seconds a device reads the files that changed and writes its own when needed.
- Entries are the same when their identity is the same, or their `uid`. The latest change made by a
  person (`edited_at`) wins. Every change is written as later than what it changes, so clocks that
  differ do no harm. A value that a project here still uses is never replaced or removed
  from outside; it stays as an entry of its own.
- A project of another device is one here by its Git address, or by its name together with a key or
  file that both have. Otherwise the person chooses the folder.
- When a device stops sharing, or its file is gone, the others forget where it used the keys. The
  keys and its `.env` copies stay, as those copies may be the only ones left.
- What arrives is checked like typed input. An address to send a key to is never taken from it.
- A **one-time share** is the same package for chosen keys, without notes, credit and the password of the account,
  sealed with a fresh code of 16 letters and digits, as text that starts with `quotamesh-share:`.

## Checking keys

- 108 services have a check, described as data in `services.toml` with a documentation link and a
  date. Redirects are never followed with a key. The header of that file explains every field.
- A check also reads the account and the end date where the reply has them. `only` keeps values away
  from a check that cannot judge them, such as a webhook secret of a service with an API.
- A service with several regions is asked in each. A key counts as rejected only when all refuse.
- `library.note_endings` records once that a key in use ends within a week, and that it has ended.
  The desktop apps show these and new refusals as a notification.
- Claude and OpenAI show an empty balance only when asked to generate, so QuotaMesh asks for one
  token: for new keys, for keys that are not working and when the user presses Check. The daily
  look at a working key is free. Settings can turn the paid request, or all checks, off.
- A reply that is not clear changes nothing about the key.
- `recognize.own_address`: a key beside an address variable of its own (`OPENAI_BASE_URL` naming a
  company's gateway) is saved with `testable=0` and `status_reason='own_address'`, so nothing sends
  it or switches to it. A value whose format proves its service is exempt, except for services that
  are also self-hosted. A scan lifts it once no file says so any more.
- `destination.py`: before a saved key is written (`keys`, `add`, the check-up, Change this key),
  the address variables that can apply to it are read, also those an example would bring. One that
  leads neither to the key's service nor to QuotaMesh keeps the key and the address out. Trusted
  are the pairs that already stand together in the files copied from and, for a key that QuotaMesh
  sends nowhere itself, in your own files. Passwords and database secrets have no service of their
  own, so only a public address that an example names counts.

| State | Shown as | Next check |
| --- | --- | --- |
| `working` | Working | 24 hours, or 6 hours if the service reports a balance |
| `no_credit` | No credit | 30 minutes |
| `limited` | Rate limited | 30 minutes |
| `rejected`, `blocked` | Rejected, Blocked | 24 hours |
| past its end date | Expired | never, until the date or value changes |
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
   event is read before anything is sent. A reply that sends nothing for 10 minutes is given up.
6. A key known to be blocked is tried again at most once a minute, two per request, so a recharge
   or early reset is noticed by the next call. A project's only key is always tried.
7. Rate limits are remembered per key and model. Calls refused together count as one refusal
   when the wait has to be guessed.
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
other rules, has no dollar amount. Entered credit counts down from these amounts.

A project's daily and monthly limits (UTC) are checked before each call with a paid key. While the
call runs, an estimate from its size and its longest allowed answer is set aside, so calls made
together see each other; a call that finds the rest of a limit set aside gets 429. One call can
still end above a limit. Under a limit, a call with no listed price counts at the service's dearest
listed price. A service without a price list counts nothing, and neither does a call that stops
before the service says what it used.

## Connecting

- Every change is planned and shown first. Applying it needs the version of the shown plan, so a
  file that changed in between is never edited blindly. All files are written, or none.
- A file is replaced in one step, and only the edited lines change.
- Undo restores the saved lines, newest change first. A line is found by its content, else by its
  variable and value, also when the file or the variable was renamed. A key and its address go back
  together or not at all. What cannot be put back is named (`left`) and stays saved, so Undo works
  again later; `{"leave": true}` gives it up.
- Use another key changes only the variables that hold the key and its user name.
- Connect refuses until a recovery file exists that contains the keys. It counts only once it is
  complete on disk; for a browser download the person confirms that it arrived.
- Only Claude, OpenAI and Gemini have a standard address variable. Other switchable services need
  an address line that is already in the file.
- Left alone, with the reason shown: files for deployed versions, variables that end up in the
  browser, files other than `.env`, and Gemini packages without an address setting.
- Undo keeps the project token valid, so programs that are still running keep working.

## Storage

Schema version 8, in `quotamesh.db` in the data folder.

| Table | Holds |
| --- | --- |
| `credentials` | Every kind of secret: service, owner, account, tags, end date, state, credit |
| `secrets` | The encrypted value, or a variable name |
| `project_profiles` | Projects (path, owner, token) and the older `qm/` profiles |
| `folders`, `sightings` | Watched folders; which key is in which file and line |
| `env_files` | Sealed copies of `.env` files, with versions; also those of other devices |
| `devices`, `remote_places` | The person's other devices, and where they use each key |
| `connections` | The encrypted original lines, for Undo |
| `events` | Found, empty, recharged, switched, connected |
| `attempts`, `usage_rollups`, `daily_usage` | One row per upstream call (no content), and totals |
| `quota_state`, `settings` | Rate limits; user settings |

Older databases upgrade in one step at start. Plain-text keys are encrypted, checked, then
overwritten on disk. Detailed call rows are kept for 30 days or 50,000 rows; totals are kept.
SQLite runs in WAL mode with `synchronous=NORMAL`. One running QuotaMesh owns a data folder.

## Dashboard API

All on `127.0.0.1`, with the browser session or, for the command line, the `cli-key` file of the
data folder as bearer token. No command prints that key. The key that `quotamesh key` prints works
for `/v1` only.

| Address | Purpose |
| --- | --- |
| `GET /api/state`, `GET /events` | Everything the pages show; a signal when something changed |
| `POST /api/folders`, `DELETE /api/folders/{id}`, `POST /api/scan`, `GET /api/browse` | Folders and scanning |
| `POST /api/keys`, `POST /api/secrets`, `PATCH` and `DELETE /api/keys/{id}` | Paste keys, save a password, change, remove |
| `POST /api/keys/change`, `POST /api/keys/remove` | The same for several keys |
| `POST /api/keys/{id}/check`, `POST /api/check` | Check one or all |
| `POST /api/keys/{id}/reveal`, `/api/keys/env`, `/api/keys/share`, `/api/files/{id}/reveal`, `/api/recovery`, `/api/recovery/saved` | Values and shares. Browser session only |
| `GET /api/files/{id}/versions`, `POST /api/files/{id}/create` | Kept `.env` files |
| `GET /api/devices/places`, `POST` and `DELETE /api/devices`, `POST /api/devices/sync`, `code`, `name` | Other devices. Starting and the code need the browser session |
| `GET` and `POST /api/keys/{id}/replace` | Show, then write another key |
| `PATCH` and `DELETE /api/projects/{id}`, `POST /api/projects/owner` | Owner and spending limits; take a project off the list whose folder is gone; its keys stay |
| `POST /api/projects/{id}/checkup` | The check-up; with a change, its lines, then the change |
| `POST /api/leftovers`, `POST /api/projects/{id}/history` | Copies of saved keys: tool or file, and which key. Browser session only |
| `GET /api/calendar`, `GET /api/handover` | End dates as a calendar file; the list of accounts and keys, without values |
| `POST /api/passwords` | Everything as readable CSV. Browser session and a clear yes only |
| `GET` and `POST /api/projects/{id}/connect`, `POST /api/projects/{id}/disconnect` | Show, connect, undo |
| `POST /api/settings`, `POST /api/session/link` | Settings; a one-time link for `quotamesh open` |

## Older `qm/<name>` routes

`POST /v1/chat/completions` and `GET /v1/models` still work with the profiles saved by version 0.2.
They can no longer be edited. Profiles without a fixed key use only keys that were added by hand or
restored, never scanned ones, so adding a folder cannot change what an old app spends. If a paid
call cannot be recorded, paid use pauses.

## Trust boundaries

- Loopback only. Other `Host` names, foreign `Origin` and cross-site writes are refused.
- The dashboard needs a session from a one-time link. The session cookie is `HttpOnly`,
  `SameSite=Strict`, named per port and lasts 180 days. Pages have a strict content policy.
- Secret values reach a page only when the user asks for them: Reveal, Copy, Copy as .env, or Show
  for a kept file.
- Logs and history never hold secrets, prompts, replies or authorization headers.
- Anyone who can act as the same operating-system user can read the vault. This is not a defence
  against that.
- No telemetry. The only outside calls are key checks and the calls of connected projects.
- Whoever has both the shared folder and the devices' code has the keys. One without the other is
  not enough.

## Coding agents

`quotamesh agent on` writes one skill and three hooks into each agent's own settings. Both agents
run the same commands.

- The skill tells the agent to run `keys --check --json`, fill with `keys --yes`, ask `why` after a
  401, 402 or 429, and leave typing a key to the person (`add`).
- `hook session-start` adds one short note when the project lacks a key. `hook plan` names the
  services a finished plan needs. `hook commit` stops a commit that would take a key along. A file
  that the last commit has already counts only for the secrets that the change writes into it;
  `quotamesh check` still reports the file.
- The hooks read the database directly, need no server, add nothing to it, and stay silent on any
  error.
- The first answer to "who pays" covers the whole computer, because the keys to copy sit in other
  projects. A project never gets another owner's key.
