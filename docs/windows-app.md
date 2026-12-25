# The Windows app

QuotaMesh for Windows is QuotaMesh in a window of its own. It needs no terminal, no browser and no
Python, which is bundled with it. It needs Windows 10 (version 1809) or 11. On ARM computers it
needs Windows 11.

## Install

1. Open `QuotaMesh-<version>-setup.exe`. The installer is not signed with a certificate, so Windows
   may say it protected your PC. Choose **More info**, then **Run anyway**. A computer with Smart
   App Control turned on, or managed by a company, can refuse unsigned programs altogether.
2. Follow the steps. It installs for your user only and asks for no administrator password.

An update is the same: open the newer installer. It stops the running QuotaMesh by itself.

The window uses Microsoft Edge WebView2, which is part of Windows 11 and of an up-to-date Windows
10. When it is missing, QuotaMesh says so and offers Microsoft's download.

## What it does by itself

On its first start it adds the folders in your user folder that may hold projects, such as
Desktop, Documents and Projects, also when Windows keeps them inside OneDrive, and reads the
`.env` files in them. It leaves out AppData, Downloads, Pictures, Music, Videos and a few folders
of installed tools. This happens once, and only when no folder was chosen before. Projects
elsewhere, such as `C:\dev`, another drive or WSL, are not found by themselves: add those folders
in **Settings**. OneDrive downloads a `.env` file that is only online when QuotaMesh reads it.

New keys are then checked as usual: each is sent to its own service only, and Claude and OpenAI
keys use one token. Both can be turned off in **Settings**.

## Window and the icon next to the clock

- Closing the window leaves QuotaMesh running, because connected projects need it. Its icon next
  to the clock, perhaps behind the small arrow there, or the Start menu brings the window back.
- To stop it, right-click that icon and choose **Quit QuotaMesh**. Connected projects fail until
  it is open again.
- **Settings, Keep running** can start it next to the clock, without a window, when you sign in.
- A short notification says when a key runs out of credit, is rejected or is about to end. A click
  opens the window. **Settings, Tell me when a key needs me** turns it off.
- **Settings, Restore from a file** brings your keys to a new computer.
- A key you copy is kept out of the Windows clipboard history and off your other devices.

It uses the same data folder as the command-line version (`%LOCALAPPDATA%\QuotaMesh`), so only one
of them can run at a time. The commands come with the app:

```powershell
& "$env:LOCALAPPDATA\Programs\QuotaMesh\quotamesh-cli.exe" list
```

## Coding agents

**Settings, Coding agents** sets up Claude Code and Codex with one button. Then type `/keys` in
Claude Code, or `$keys` in Codex, inside any project. The same button adds a `quotamesh` command
for your terminal. **Settings, Who pays** says who pays for each folder, so the agent never has to
stop and ask. See [Claude Code and Codex](../README.md#claude-code-and-codex).

## Remove

Choose **Undo Connect** for connected projects first, or they stop working. Then remove QuotaMesh
in **Settings, Apps**. That also takes QuotaMesh out of your coding agents. Your saved keys stay in the data folder.

## Build it

On Windows, with [Inno Setup 6](https://jrsoftware.org/isinfo.php) installed:

```powershell
py -3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install ".[windows]"
packaging\windows\build.ps1 -Python .venv\Scripts\python.exe
```

The **Windows app** workflow on GitHub builds it, then installs and drives it with
`scripts/windows_app_smoke.py` on two kinds of Windows, and keeps the installer for 30 days. That
script changes the computer it runs on, so use it only on a throwaway one.

`desktop.py` runs the local server on a thread and holds what the Mac app shares. `windows.py` is
the window and the icon, made with Windows Forms and WebView2 through Python.NET, `instance.py`
keeps it to one at a time, and `routes/desktop.py` gives the window native dialogs and the clipboard. `build.ps1` downloads the
WebView2 libraries from Microsoft's package at a fixed version and checks them. The page itself is
the same as in the browser. It still talks to `127.0.0.1:8787`, which connected projects use too.

To install without the warning in step 1, the installer must be signed with a paid code-signing
certificate. That is not set up.
