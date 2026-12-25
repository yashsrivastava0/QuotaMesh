<div align="center">

# QuotaMesh

<img src="docs/assets/quotamesh-banner.svg" alt="QuotaMesh: your keys, kept working" width="100%">

### A local manager for the API keys in your projects

[Quick start](#quick-start) · [Claude Code and Codex](#claude-code-and-codex) · [How it works](#how-it-works) · [Check-up](#check-up-of-a-project) · [Connect](#connect-a-project) · [Commands](#commands) · [Privacy](#data-and-privacy) · [Limits](#limits) · [Troubleshooting](#troubleshooting) · [Development](#development)

</div>

QuotaMesh finds the API keys, IDs and other secrets in your project folders by itself.
It says which service and account each one belongs to, and whether it works, is empty or expires.
It names what is wrong in your `.env` files and repairs it, and changes a leaked key everywhere.
It keeps a connected project on a working key, using only keys paid by the same owner.
It shares everything with your other computers, encrypted, through a folder you already have.
In Claude Code or Codex, one command gets a project its keys.
It runs on your computer. No account, no server, no telemetry.

<img src="docs/assets/home.png" alt="The Home page: a Gemini key that visitors of a website can take, files that the next commit would take along, a file that lost three lines, a Claude key without credit and a GitHub key that expires in five days. All keys are made up." width="100%">

## Quick start

**On a Mac or a Windows PC** there is an app with its own window that finds your keys by itself:
see [the Mac app](docs/mac-app.md) and [the Windows app](docs/windows-app.md). The rest of this
section is for the command-line version.

You need Python 3.11 or newer. The version on PyPI is older and does not have what is described
here. With [uv](https://docs.astral.sh/uv/), one line installs from this repository:

```sh
uv tool install git+https://github.com/yashsrivastava0/QuotaMesh
```

Or install from a copy of it:

```sh
git clone https://github.com/yashsrivastava0/QuotaMesh.git
cd QuotaMesh
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/quotamesh start
```

On Windows:

```powershell
py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install .
.venv\Scripts\quotamesh.exe start
```

`quotamesh start` prints a one-time sign-in link and opens it in your browser. Leave the program
running. If you need a new link later, run `quotamesh open`.

To look around first, run `quotamesh demo`. It shows sample projects with made-up keys and contacts
no service.

## Claude Code and Codex

```sh
quotamesh scan ~/code     # once: read the keys you already have
quotamesh agent on        # once: teach Claude Code and Codex
```

Then, in any project, type **`/keys`** in Claude Code or **`$keys`** in Codex. The agent asks
QuotaMesh what the project needs, fills what it can from your saved keys, makes new random values
for app secrets, and lists what is missing with the page to get it. You type a missing key in your
own terminal (`quotamesh add NAME`), never into the chat.

`agent on` also adds three checks that run by themselves:

| When | What happens |
| --- | --- |
| A session starts | One short note if a key is missing or has no credit |
| A plan is finished | Which services the plan needs, and which of them you have a key for |
| `git commit` | Stopped when a key would go into Git |

- The first time, QuotaMesh asks who pays. A saved key is only copied between projects of the same
  payer.
- Codex asks you to trust new hooks: open `/hooks` in Codex once.
- With the plan hook, Claude Code's `/plan` opens plan mode instead of its side panel.
- Filled keys are written into `.env`, which the agent can read. For Claude, OpenAI and Gemini,
  `quotamesh connect` puts a stand-in there instead of the real key.
- Agents that run in the cloud cannot reach your computer.
- `quotamesh agent off` removes everything it added.

The Mac and Windows apps do the same from **Settings, Coding agents**.

## How it works

There are three ideas: a **key** (any secret), a **project** (a folder) and an **owner** (who pays).

1. **Choose your project folders.** QuotaMesh reads `.env` files, settings files and code, works
   out what each key is, and saves it encrypted. The same value in five projects is one key with
   five places. Project IDs, team IDs and public keys are kept beside the keys.
2. **It checks the keys.** Each key shows as Working, No credit, Rate limited, Rejected, Expired
   or Not checked. It keeps checking while it runs, so a recharged key comes back by itself.
3. **Say who pays** for each project: Company, Mine or any name. The project's keys take that owner.
4. **Connect** the projects that should switch keys by themselves.

The dashboard has four pages: **Home** (what needs you, what can wait, and recent changes), **Keys** (search,
reveal, copy, check, tag, share), **Projects** (which key each one uses, kept `.env` files, Connect
and Undo) and **Settings** (folders, who pays, coding agents, your devices, checks, recovery file).

About 150 situations it was built for, with the state of each and the reports of developers behind
them, are in [the use cases](docs/use-cases.md).

## Whose key is it?

- **Account:** 59 services say which account or email a key belongs to when it is checked. A
  comment such as `# team@example.com password: …` beside a key is read too, and you can type the
  email and password yourself. Claude and OpenAI tell only the ID of the organization: type the
  email at one key, and it holds for all keys of that organization. Gemini tells nothing.
- **Tags:** Public, Office, Personal, Client or any word of yours. Live, Test and Public are set
  by themselves when the key says so.
- **End date:** read from the key, reported by the service, or typed by you. Home warns two weeks
  before.
- **Passwords:** add one by hand, or export them from Chrome, Edge, Firefox, 1Password, Bitwarden
  or LastPass as CSV and paste the file into **Add key**. Delete the CSV file afterwards.
  Notes with keys can be pasted the same way. One-time codes and card numbers are never saved.
- **This computer's tools:** if you allow it, QuotaMesh also reads the keys that AWS, npm, Docker,
  Git, Vercel, Cursor and about 40 other tools keep in your home folder. It never changes them.

## Lost a `.env` file?

QuotaMesh keeps the last ten versions of every `.env` file, encrypted. When one is deleted, its
project shows **Put it back**. An existing file is never overwritten.

## Check-up of a project

**Projects** shows when something in a project's files will not work. **Check-up** opens the details
and fixes them, after showing the exact lines:

- variables that `.env.example` or the code asks for and no file sets, filled from your saved keys;
- a fresh clone or worktree without `.env`: take the files of the other copy, or start from the example;
- lines that vanished when a program or an AI agent overwrote the file: bring them back;
- curly quotes, hidden characters and unclosed quotes that make a good key fail;
- a variable of your shell or of Windows that wins over the file;
- a `.env` file that Git or Docker would take along: one line keeps it out;
- live and test keys in the wrong file, and what differs between local and production;
- certificates that end soon.

It can also make a `.env.example` with names only, safe to share.

## Change a key

Open a key and choose **Change this key**, for example because it leaked or somebody left:

1. QuotaMesh opens the service's page of keys. Make a new one there.
2. Paste it. It is checked first, so a wrong copy never reaches your files.
3. See the lines and change every file at once.
4. A short list says what is left: other computers, Vercel or GitHub Actions, and deleting the old
   key. QuotaMesh keeps testing the old key and tells you when it is really off.

QuotaMesh never deletes a key at its service by itself.

## Lists to take along

In **Settings**:

- **End dates for your calendar:** a file with every key, credit, certificate and AI model that ends,
  with reminders 30 days, a week and a day before. It reminds you while QuotaMesh is closed. Import
  it again when dates change; entries are updated, not doubled.
- **List of accounts and keys:** for a client, a colleague who takes over, or yourself in a year:
  which services a project or an owner uses, whose account it is, how to sign in and what ends when.
  A page to print or a table, without any key or password.
- **Everything as readable text:** keys and passwords as a CSV file for another password manager.
  Anyone who opens that file can read them, so QuotaMesh asks first. Delete it after the import.

## Copies you forgot

- **Settings**, **Look for copies:** Claude Code, Cursor, Codex, Copilot Chat and other assistants, and
  your terminal, keep what was typed or shown. QuotaMesh looks there for the keys it knows and names the
  tool, the file and the key. It looks only when you press, only on this computer, and changes nothing.
- **Check-up**, **Look in old commits:** tells which of your keys are in the history of a repository.
  Taking a line out does not remove it from old commits; changing the key is what helps.

## Your other computers

In **Settings**, choose **Share with my devices** and pick a folder that reaches them: OneDrive,
iCloud Drive, Dropbox, Google Drive or a USB stick. You get a code. On the other computer, choose
the same folder and enter the code.

- Keys, tags, accounts, end dates, passwords and `.env` files then travel both ways. The latest
  change wins. A key you remove is removed everywhere, except where a project still uses it.
- Every device writes one encrypted file into a `QuotaMesh Sync` folder. Without the code nobody
  can read them, and QuotaMesh itself never opens a network connection for this.
- **Projects** shows what the other computer has and creates its `.env` files here, one click each.

To give somebody a few keys once, select them under **Keys** and choose **Share…**. They get an
encrypted text, and the code from you in another way.

## Connect a project

QuotaMesh shows the exact lines before it changes them. Only the key line changes, and one address
line is added:

```diff
- ANTHROPIC_API_KEY=sk-ant-…
+ ANTHROPIC_BASE_URL=http://127.0.0.1:8787/px/anthropic
+ ANTHROPIC_API_KEY=sk-qm-…
```

`sk-qm-…` is a token for this one project. It works only with your QuotaMesh. Restart the app so
it reads its settings again. From then on each call goes through your computer to the same
service, with a real key swapped in. Nothing else in the request changes (one exception is listed
under [Limits](#limits)).

- **Undo Connect** puts the file back exactly as it was, also after you renamed it or moved the
  project. When a line cannot be found, QuotaMesh names it and keeps the original for later.
- **Recovery file:** the first Connect asks you to save one, because the real key then exists only
  inside QuotaMesh.
- **Use another key** is the other way: QuotaMesh writes a different real key into the files. It
  works for services that cannot be connected.

QuotaMesh leaves these alone and says why: files for deployed versions (such as
`.env.production`), variables that end up in the browser (`VITE_…`, `NEXT_PUBLIC_…`) and files
that are not `.env` files.

### Which services can switch

| Service | Address variable added by Connect |
| --- | --- |
| Claude | `ANTHROPIC_BASE_URL` |
| OpenAI | `OPENAI_BASE_URL` |
| Gemini | `GOOGLE_GEMINI_BASE_URL` |

OpenRouter, Groq, Mistral, DeepSeek, Moonshot, NVIDIA NIM, xAI and Cerebras can switch too, but
only if your file already has an address line for them.

The official Python SDKs for Claude, OpenAI and Gemini read these variables, so an app written
with them needs no code change. The [examples](examples/README.md) show this.

### How switching decides

- The project's own keys are tried first, then other keys of the same owner. Never another
  owner's key, and a project without an owner gets no key.
- It moves to the next key only for a problem with the key: rejected, no credit, wrong location,
  rate limit, daily quota or no access to the model. A mistake in the request is returned as it is.
- It switches only before any part of the answer has reached your app.
- When no key works, your app gets a clear error in the shape its SDK expects: 429 with
  `retry-after`, 402 (no credit or spending limit) or 401.
- The reply header `x-quotamesh-key` names the key that answered.

## Credit and spending

- Some services report a balance. QuotaMesh shows that number.
- For the others you can type in what you loaded, for example $20. It counts down from the calls
  of connected projects.
- Bought credit often ends by date: after a year at Claude and OpenAI. Type the date in, and Home
  warns a month before. It also warns when less than a tenth is left.
- After paying, press **I have just paid**. QuotaMesh then looks every two minutes for an hour.
- A connected project can have a daily and a monthly dollar limit (UTC). When it is reached, paid
  keys stop answering that project. Calls that are still running count too, so calls made at the
  same time cannot all slip past. These are local limits, not your provider's billing limits.

Dollar amounts come from a dated price list (read on 23 December 2026). A model that is not in
it shows tokens only. Under a spending limit it counts at the service's dearest listed price
instead. A service with no prices in the list, such as Groq or Mistral, counts nothing.

## What gets checked

355 services are recognised. A service QuotaMesh cannot name is saved as Unknown, and you can
choose it yourself. 108 of them have a check, which is one small request to the service itself:

| Check | Services |
| --- | --- |
| Works and has credit | Claude, OpenAI (one-token request, see below) |
| Works, and reports a balance or quota | OpenRouter, DeepSeek, Moonshot, ElevenLabs, Tavily, SerpApi, Firecrawl, SendGrid, Vercel AI Gateway, Stability AI, Runway, Telnyx and others |
| Works, for AI | Gemini, Meta AI, Groq, Mistral, xAI, Cohere, Perplexity, Together, Hugging Face, Replicate, Deepgram and others |
| Works, for hosting | AWS, Vercel, Render, Netlify, Railway, Heroku, DigitalOcean, Hetzner, Cloudflare, Supabase, Neon and others |
| Works, for the rest | GitHub, GitLab, npm, Stripe, Razorpay, Slack, Telegram, Discord, Twilio, Resend, Notion, Linear, Figma, Sentry and others |

Everything else (databases, passwords, Serper, Google service accounts and so on) is found, named,
searchable and copyable, but not checked. The checks were tried with made-up keys on 24 December
2026; what they say about a valid key follows each service's documentation, see
[the notes](docs/live-provider-notes.md).

## Commands

| Command | What it does |
| --- | --- |
| `quotamesh keys [FOLDER] [--check] [--yes] [--json]` | What a project needs, then fill it. Adds missing lines and fills empty ones |
| `quotamesh add NAME` | Add a missing key. You type it, and it is never shown |
| `quotamesh why [--json]` | Why a project's AI calls fail, and what to do |
| `quotamesh connect [--yes]` / `quotamesh undo` | Put a stand-in in place of the real AI key, or take it back |
| `quotamesh status [--json]` | Everything at a glance |
| `quotamesh owner [FOLDER NAME]` | Who pays for every project under a folder |
| `quotamesh service on`, `off`, `status` | Start at sign-in and keep running |
| `quotamesh agent on`, `off`, `status` | Set up Claude Code and Codex |
| `quotamesh start [--port 8787] [--no-browser]` | Run QuotaMesh and open the dashboard |
| `quotamesh open [--port 8787] [--print]` | A new one-time link to a running QuotaMesh (valid for 2 minutes) |
| `quotamesh scan [FOLDER]` | Add a folder and find the keys in it. Without a folder, scan the saved ones |
| `quotamesh list [TEXT] [--ids]` | Saved keys, their account, state and where they are used. Values are never shown |
| `quotamesh check [FOLDER] [--staged] [--code]` | What would leak or not work in a project. See below |
| `quotamesh run -- npm run dev` | Start a program with the `.env` values QuotaMesh keeps. See below |
| `quotamesh backup FILE` | Write a recovery file, protected by a passphrase |
| `quotamesh restore FILE` | Unlock or rebuild your keys from a recovery file (stop QuotaMesh first) |
| `quotamesh demo [--port 8788]` | Sample projects and made-up keys, deleted when you stop it |
| `quotamesh key` | The local key for apps that still use `qm/<name>` models. It works for `/v1` only |

Set `QUOTAMESH_DATA_DIR` to use another data folder.

### `quotamesh check`

Names `.env` files that are in Git or would get there, keys written in code, missing variables and
values that will not work. It saves nothing and never shows a value. `--code` adds variables that
the code reads and no file sets. The exit code is 0 when all is fine, 1 when something would leak
or not work, and 2 when the folder cannot be read.

To have Git ask it before every commit, run this in the project. It replaces a hook that is
already there:

```sh
printf '#!/bin/sh\nexec quotamesh check --staged\n' > .git/hooks/pre-commit && chmod +x .git/hooks/pre-commit
```

### `quotamesh run`

Starts a program with the values of the project's `.env` files. A file that is in the folder is
read as it is now; for one that is not there, QuotaMesh uses the encrypted copy it keeps, so the
file need not be there. Of `.env`, `.env.development`, `.env.local` and `.env.development.local`
the later one wins.
`--file .env.production` picks another file and `--folder` another project. Variables your shell
already has win, unless you add `--override`. The program can read the values.

## Data and privacy

**Where it is kept:** `%LOCALAPPDATA%\QuotaMesh` on Windows, `~/.local/share/quotamesh` elsewhere,
or `QUOTAMESH_DATA_DIR`.

**Encryption:** every saved value is encrypted (AES-256-GCM). The master key is kept in your
operating system's credential store, or in a file only your user can read when there is no store.
`QUOTAMESH_KEYCHAIN=off` forces the file. A copied database is useless without it.

**Recovery file:** one encrypted file with all your keys. Keep it somewhere other than this
computer. Without its passphrase nobody can open it.

**What is read:** files in the folders you added, and never through links out of them. The
settings of this computer's tools only after you say yes. Chats of AI assistants and command
histories only while you look for copies; nothing of them is kept. Sign-in tokens of Claude and ChatGPT
subscriptions are left out.

**What leaves your computer:**

- Checking a key sends it to that key's own service, and nowhere else. An address found in a
  scanned file is used to name a service, never to send a key to.
- Filling a project never writes a saved key beside an address that would send it to somebody
  else, such as an `OPENAI_BASE_URL` in an example file that names another server. Neither line is
  written, and QuotaMesh names the server.
- A key whose file gives it an address of its own, such as a company's AI gateway, is not checked,
  switched to or sent anywhere. A key in a service's own format is still checked there, unless
  companies also run that service themselves, such as GitLab or GitHub.
- For Claude and OpenAI, only asking for text shows an empty balance. QuotaMesh asks for one
  token when it finds a key, when it retries an empty one and when you press Check. That costs a
  tiny fraction of a cent. You can turn this off in Settings.
- Calls from a connected project go to the service they were meant for.
- If you share with your devices, encrypted files in the folder you chose. Your cloud drive carries
  them like any other file.

**What is stored about calls:** time, project, key label, model, status, tokens and cost. Never
prompts, replies or authorization headers.

**Local only:** QuotaMesh listens on `127.0.0.1` and refuses other hosts and other web pages.
Anyone who can use your user account on this computer can read your keys.

## Limits

1. **One change to a request:** for a streamed OpenAI chat call where your app did not ask for
   usage, QuotaMesh adds `"stream_options":{"include_usage":true}` and removes the extra usage
   event from the reply. Without it the cost of that call would be unknown.
2. A connected project fails while QuotaMesh is closed. Running it on another port also breaks
   connected files. `quotamesh service on`, or **Settings**, **Keep running**, starts it when you
   sign in.
3. Apps that set their own API address in code, or run in Docker, need a manual change. Vercel's
   AI SDK for Google and older Gemini packages have no address setting.
4. Usage counts connected projects only. What a colleague spends on the same key is invisible
   unless the service reports a balance.
5. Dollar amounts use a dated price list. Models not in it show tokens only, except under a
   spending limit, where they count at the highest listed price of the service.
6. Some services have no check that could be confirmed, such as Serper and NVIDIA. Their keys stay
   "Not checked".
7. Switching to a key of another Claude organization can break an open Claude Code session. Start
   a new one.
8. Files and batches belong to one account's key. Realtime WebSockets are not forwarded.
9. Apps using pydantic-settings with `extra=forbid` may reject the added address line.
10. After Undo the project token stays valid, so programs that are still running keep working.
    A browser stays signed in for 180 days.
11. Sign-in tokens of a Claude or ChatGPT subscription are ignored on purpose. Use an API key.
12. Whoever has the shared folder **and** the code of your devices has your keys. If the code got
    out, stop sharing on every device, delete the `QuotaMesh Sync` folder and start again.

13. Spending limits count Claude, OpenAI and Gemini only. While calls are still running their cost
    is an estimate, so a limit can be passed by a little, or by more for very long answers.
14. A key that a file sends to an address of its own, such as a company gateway, is not checked and
    never sent anywhere by QuotaMesh.

## Upgrading from 0.5

The database stays as it is. If QuotaMesh is running, restart it once, so `quotamesh open` works.
The key printed by `quotamesh key` now works for `/v1` only.

## Upgrading from 0.4

The database upgrades itself on the first start. The first scan then also looks at example files,
`.gitignore` and certificates of the projects. Older versions cannot open the new database.

## Upgrading from 0.3

The database upgrades itself on the first start. Keys, projects and connections stay as they are.
The first scan then finds more than before: settings files, keys in code and IDs. You can turn the
search in code off in Settings. Older versions cannot open the new database, so copy the data
folder first if you may want to go back.

## Upgrading from 0.2

The database upgrades itself on the first start, and saved keys are encrypted. Copy the data
folder first: older versions cannot open the new database.

The old profiles, pages and commands are gone. Apps that call `/v1/chat/completions` with a
`qm/<name>` model keep working with their saved rules (`quotamesh key` prints their local key),
but the rules can no longer be edited. Keys saved as a variable name need
`quotamesh start --env-file .env`.

## Troubleshooting

| What you see | What to do |
| --- | --- |
| "This login link was already used or has expired", or the browser is not signed in | Run `quotamesh open` |
| Port 8787 is busy | QuotaMesh may already be running (`quotamesh open`), or use `--port` |
| Your app cannot connect to `127.0.0.1` | Start QuotaMesh, or Undo Connect for that project |
| A connected project shows "No request yet" after you used it | The app sets its own address in code, or did not restart |
| Your app gets 401 "not a project token" | It is sending another key. Check its `.env` and restart it |
| Your app gets 402 or 429 from QuotaMesh | No key of that owner can answer. The message says why |
| "The key that unlocks your saved secrets is missing" | `quotamesh restore <recovery file>` |

## Development

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev,browser]"
.venv/bin/ruff check .
.venv/bin/pytest -q
.venv/bin/python scripts/check_javascript.py
.venv/bin/python -m playwright install chromium
.venv/bin/python scripts/browser_smoke.py --screenshots output/browser
.venv/bin/python -m build
```

On Windows use `.venv\Scripts\python.exe -m ruff`, `-m pytest` and so on.

Ordinary tests reach no real service. The [live tests](docs/live-testing.md) do, and are opt-in.

More: [Mac app](docs/mac-app.md), [Windows app](docs/windows-app.md), [architecture](docs/architecture.md), [dashboard](docs/frontend-experience.md),
[user stories](docs/user-stories.md), [testing guide](docs/final-testing-guide.md),
[roadmap](ROADMAP.md), [contributing](CONTRIBUTING.md), [agent guide](AGENTS.md).
Licensed under MIT.
