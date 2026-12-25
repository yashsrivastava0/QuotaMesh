# The Mac app

`QuotaMesh.app` is QuotaMesh in a window of its own. It needs no terminal, no browser and no
Python, which is bundled with it. It needs macOS 12 or newer.

## Install

1. Open `QuotaMesh-<version>-arm64.dmg` (Apple silicon) or `-x86_64.dmg` (Intel) and drag
   QuotaMesh to Applications.
2. Open it. The app is not signed with an Apple developer certificate, so macOS refuses the first
   time. Open **System Settings, Privacy & Security**, scroll down and choose **Open Anyway**.
3. macOS asks whether QuotaMesh may look in Desktop and Documents. Allow it, or keys there cannot
   be found.

After an update macOS may ask again for these folders and for the keychain. Choose **Always
Allow** for the keychain: it holds the key that unlocks your saved secrets.

## What it does by itself

On its first start it adds the folders in your home that may hold projects, such as Desktop,
Documents and Developer, and reads the `.env` files in them. It leaves out Library, Downloads,
Pictures, Music, Movies, Public, Applications and a few folders of installed tools. This happens
once, and only when no folder was chosen before. Change the folders in **Settings**.

New keys are then checked as usual: each is sent to its own service only, and Claude and OpenAI
keys use one token. Both can be turned off in **Settings**.

## Window, Dock and menu bar

- Closing the window leaves QuotaMesh running, because connected projects need it. The key icon in
  the menu bar and the Dock icon bring the window back.
- **Quit QuotaMesh** stops it. Connected projects fail until it is open again.
- **Settings, Keep running** can start it in the menu bar, without a window, when you sign in.
- A short notification says when a key runs out of credit, is rejected or is about to end.
  **Settings, Tell me when a key needs me** turns that off.
- **File, Restore Recovery File…**, also in **Settings**, brings your keys to a new Mac.

It uses the same data folder as the command-line version (`~/.local/share/quotamesh`), so only one
of them can run at a time. The app also answers the commands:

```sh
/Applications/QuotaMesh.app/Contents/MacOS/QuotaMesh list
```

## Coding agents

**Settings, Coding agents** sets up Claude Code and Codex with one button. Then type `/keys` in
Claude Code, or `$keys` in Codex, inside any project. The same button adds a `quotamesh` command
for your terminal. **Settings, Who pays** says who pays for each folder, so the agent never has to
stop and ask. See [Claude Code and Codex](../README.md#claude-code-and-codex).

## Build it

On a Mac:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install ".[mac]"
PYTHON=.venv/bin/python packaging/macos/build.sh
.venv/bin/python scripts/mac_app_smoke.py dist/QuotaMesh.app --screenshots output/mac
```

The result is for the kind of Mac it was built on. The **Mac app** workflow on GitHub builds and
tests both kinds and keeps the disk images for 30 days.

The build stops if any bundled file needs a newer macOS than the app says it supports. On Intel it
uses `cryptography` 48, the last version published for those Macs (checked December 2026). The
security problems reported in it since are in certificate checking and PKCS#7, which QuotaMesh does
not use, but it gets no more fixes; keep that in mind before promising Intel support for long.

`desktop.py` runs the local server on a thread and holds what the
[Windows app](windows-app.md) shares, `macos.py` is the Cocoa window, menus and icon,
and `routes/desktop.py` gives the window native dialogs and the clipboard. The page itself is the
same as in the browser. It still talks to `127.0.0.1:8787`, which connected projects use too.

To open without the warning in step 2, the app must be signed with a paid Apple Developer ID
certificate and notarized. That is not set up.
