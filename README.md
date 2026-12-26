<div align="center">

# QuotaMesh

<img src="https://raw.githubusercontent.com/yashsrivastava0/QuotaMesh/main/docs/assets/quotamesh-banner.svg" alt="QuotaMesh: your keys, kept working" width="100%">

### A local manager for the API keys in your projects

[Quick start](#quick-start) · [How it works](#how-it-works) · [Connect](#connect-a-project) · [Devices](#your-other-devices) · [Commands](#commands) · [Privacy](#data-and-privacy) · [Limits](#limits) · [Troubleshooting](#troubleshooting) · [Development](#development)

</div>

QuotaMesh finds the API keys and other secrets in your project folders.
It checks which keys work, which are out of credit and which are rate limited.
It keeps a connected project on a working key, using only keys paid by the same owner.
It runs on your computer. No account, no cloud, no telemetry.

<img src="https://raw.githubusercontent.com/yashsrivastava0/QuotaMesh/main/docs/assets/home.png" alt="The Home page: a bar showing which keys work, the setup steps, three things that need attention and recent changes. All keys are made up." width="100%">

## Quick start

**On a Mac or a Windows PC** there is an app with its own window that finds your keys by itself:
see [the Mac app](https://github.com/yashsrivastava0/QuotaMesh/blob/main/docs/mac-app.md) and [the Windows app](https://github.com/yashsrivastava0/QuotaMesh/blob/main/docs/windows-app.md). The rest of this
section is for the command-line version, which needs Python 3.11 or newer.

Try it without installing anything:

```sh
uvx quotamesh demo
```

Install it:

```sh
pipx install quotamesh
quotamesh start
```

`pip install quotamesh` inside a virtual environment works too, and so does
`python -m quotamesh start`. Upgrade later with `pipx upgrade quotamesh`.

> Versions before 0.4.0 on PyPI are an older product (an AI gateway) without what is described here.
> Check with `quotamesh --version`.

To run from a copy of this repository instead:

```sh
git clone https://github.com/yashsrivastava0/QuotaMesh.git
cd QuotaMesh
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/quotamesh start
```

On Windows use `py -3 -m venv .venv`, then `.venv\Scripts\python.exe -m pip install .` and
`.venv\Scripts\quotamesh.exe start`.

`quotamesh start` prints a one-time sign-in link and opens it in your browser. Leave the program
running. If you need a new link later, run `quotamesh open`.

To look around first, run `quotamesh demo`. It shows sample projects with made-up keys and contacts
no service.

## How it works

There are three ideas: a **key** (any secret), a **project** (a folder) and an **owner** (who pays).

1. **Choose your project folders.** QuotaMesh reads `.env` files and similar, works out what each
   key is, and saves it encrypted. The same value in five projects is one key with five places.
2. **It checks the keys.** Each key shows as Working, No credit, Rate limited, Rejected or
   Not checked. It keeps checking while it runs, so a recharged key comes back by itself.
3. **Say who pays** for each project: Company, Mine or any name. The project's keys take that owner.
4. **Connect** the projects that should switch keys by themselves.

The dashboard has six pages: **Home** (what needs you, and recent changes), **Keys** (search,
pin, reveal, copy, check, credit), **Projects** (which key each one uses, Connect and Undo),
**Activity** (requests and cost of connected projects), **Devices** (your other computers and phone)
and **Settings** (folders, checks, recovery file, theme and colour). Press Cmd+K or Ctrl+K anywhere
and type what you want, such as `no credit` or `connect shop`.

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

- **Undo Connect** puts the file back exactly as it was. Lines you edited yourself are left alone
  and named.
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
with them needs no code change. The [examples](https://github.com/yashsrivastava0/QuotaMesh/blob/main/examples/README.md) show this.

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
- A connected project can have a daily and a monthly dollar limit (UTC). When it is reached, paid
  keys stop answering that project. These are local limits, not your provider's billing limits.

Dollar amounts come from a dated price list (read on 23 December 2026). A model that is not in
it shows tokens only.

## What gets checked

About 55 services are recognised. A service QuotaMesh cannot name is saved as Unknown, and you
can choose it yourself. These have a check:

| Check | Services |
| --- | --- |
| Works, and reports a balance | OpenRouter, DeepSeek, Moonshot, ElevenLabs, Tavily, SerpApi, Firecrawl, SendGrid |
| Works | Gemini, Groq, Mistral, Hugging Face, Replicate, AWS, Resend, GitHub |
| Works and has credit | Claude, OpenAI (one-token request, see below) |

Everything else (Stripe, databases, passwords, Serper and so on) is found, named, searchable and
copyable, but not checked.

## Your other devices

The **Devices** page keeps your own computers on the same keys, Windows and Mac alike:

- **Connect a computer** once: press its name, compare six digits, done. On the same network both then
  stay the same by themselves.
- **Send a share file** with AirDrop, Bluetooth, a USB stick or anything else. It is encrypted with a
  passphrase.
- **Scan a QR code** with a phone to copy a key, or to send one to the computer. No app needed. The
  phone can stay connected, so one scan is enough.

All of it is off until you use it. [How it works, and what is not shared](docs/devices.md).

## Commands

`quotamesh` on its own shows an overview: whether it is running and what needs you.

| Command | What it does |
| --- | --- |
| `quotamesh start [--port 8787] [--no-browser]` | Run QuotaMesh and open the dashboard |
| `quotamesh open [--port 8787] [--print]` | A new one-time link to a running QuotaMesh (valid for 2 minutes) |
| `quotamesh demo [--port 8788]` | Sample projects and made-up keys, deleted when you stop it |
| `quotamesh scan [FOLDER]` | Add a folder and find the keys in it. Without a folder, scan the saved ones |
| `quotamesh add [--owner NAME]` | Save a key, a `NAME=value` line or `.env` text, typed hidden or piped in |
| `quotamesh list [TEXT] [--state S] [--owner O] [--json]` | Saved keys, their state and where they are used. Values are never shown |
| `quotamesh check [KEY]` | Check one key, or all of them, now |
| `quotamesh projects [--json]` | Projects, who pays and whether they are connected |
| `quotamesh owner PROJECT NAME` | Say who pays for a project |
| `quotamesh connect PROJECT [--yes]` | Show the lines that change, then connect the project |
| `quotamesh undo PROJECT [--yes]` | Give the project's files their own lines back |
| `quotamesh status [--json]` | Running or not, counts and what needs attention |
| `quotamesh doctor` | Check that this computer is set up well |
| `quotamesh backup FILE` | Write a recovery file, protected by a passphrase |
| `quotamesh restore FILE` | Unlock or rebuild your keys from a recovery file (stop QuotaMesh first) |
| `quotamesh share FILE [TEXT]` | Write a share file for another computer: all keys, or those whose name has TEXT |
| `quotamesh receive FILE` | Add the keys of a share file |
| `quotamesh key` | The local key for apps that still use `qm/<name>` models |

Commands that talk to a running QuotaMesh or name its address take `--port` when it is not 8787.
Set `QUOTAMESH_DATA_DIR` to use another data folder.

## Data and privacy

**Where it is kept:** `%LOCALAPPDATA%\QuotaMesh` on Windows, `~/.local/share/quotamesh` elsewhere,
or `QUOTAMESH_DATA_DIR`.

**Encryption:** every saved value is encrypted (AES-256-GCM). The master key is kept in your
operating system's credential store, or in a file only your user can read when there is no store.
`QUOTAMESH_KEYCHAIN=off` forces the file. A copied database is useless without it.

**Recovery file:** one encrypted file with all your keys. Keep it somewhere other than this
computer. Without its passphrase nobody can open it.

**What leaves your computer:**

- Checking a key sends it to that key's own service, and nowhere else. An address found in a
  scanned file is used to name a service, never to send a key to.
- For Claude and OpenAI, only asking for text shows an empty balance. QuotaMesh asks for one
  token when it finds a key, when it retries an empty one and when you press Check. That costs a
  tiny fraction of a cent. You can turn this off in Settings.
- Calls from a connected project go to the service they were meant for.
- If you pair a computer or open the phone page, your keys go to that device, encrypted, over your
  own network. Nothing passes through a server.

**What is stored about calls:** time, project, key label, model, status, tokens and cost. Never
prompts, replies or authorization headers.

**Local only:** the dashboard and the proxy listen on `127.0.0.1` and refuse other hosts and other web
pages. Sharing with your own devices uses a separate encrypted listener, which is
[off until you turn it on](docs/devices.md#how-it-is-protected).
Anyone who can use your user account on this computer can read your keys.

## Limits

1. **One change to a request:** for a streamed OpenAI chat call where your app did not ask for
   usage, QuotaMesh adds `"stream_options":{"include_usage":true}` and removes the extra usage
   event from the reply. Without it the cost of that call would be unknown.
2. A connected project fails while QuotaMesh is closed. Running it on another port also breaks
   connected files. On Windows and in the Mac app, Settings can start QuotaMesh when you sign in.
   Otherwise you start it yourself.
3. Apps that set their own API address in code, or run in Docker, need a manual change. Vercel's
   AI SDK for Google and older Gemini packages have no address setting.
4. Usage counts connected projects only. What a colleague spends on the same key is invisible
   unless the service reports a balance.
5. Dollar amounts use a dated price list. Models not in it show tokens only.
6. Serper has no check that could be confirmed, so it stays "Not checked".
7. Switching to a key of another Claude organization can break an open Claude Code session. Start
   a new one.
8. Files and batches belong to one account's key. Realtime WebSockets are not forwarded.
9. Apps using pydantic-settings with `extra=forbid` may reject the added address line.
10. After Undo the project token stays valid, so programs that are still running keep working.
    A browser stays signed in for 180 days.
11. Sign-in tokens of a Claude subscription are ignored on purpose. Use an API key.
12. Paired computers compare keys only while both run on the same network. A phone gets a page on
    your own network, not a synced copy.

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

Ordinary tests reach no real service. The [live tests](https://github.com/yashsrivastava0/QuotaMesh/blob/main/docs/live-testing.md) do, and are opt-in.

More: [Mac app](https://github.com/yashsrivastava0/QuotaMesh/blob/main/docs/mac-app.md), [Windows app](https://github.com/yashsrivastava0/QuotaMesh/blob/main/docs/windows-app.md), [architecture](https://github.com/yashsrivastava0/QuotaMesh/blob/main/docs/architecture.md), [dashboard](https://github.com/yashsrivastava0/QuotaMesh/blob/main/docs/frontend-experience.md),
[user stories](https://github.com/yashsrivastava0/QuotaMesh/blob/main/docs/user-stories.md), [testing guide](https://github.com/yashsrivastava0/QuotaMesh/blob/main/docs/final-testing-guide.md),
[roadmap](https://github.com/yashsrivastava0/QuotaMesh/blob/main/ROADMAP.md), [contributing](https://github.com/yashsrivastava0/QuotaMesh/blob/main/CONTRIBUTING.md), [agent guide](https://github.com/yashsrivastava0/QuotaMesh/blob/main/AGENTS.md).
Licensed under MIT.
