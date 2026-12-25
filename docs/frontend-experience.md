# Dashboard

The dashboard should be usable by someone who has never seen QuotaMesh: four pages, three words
(key, project, owner) and no settings needed before it works.

Plain HTML, CSS and JavaScript in `src/quotamesh/ui/`, with no build step and no third-party
assets. One page shell serves all four addresses and carries the first data with it.

## First run

"Where are your projects?" lists likely folders to tick, with **Another folder…** and **Paste a
key instead**. **Find my keys** starts the scan, and counts fill in while it runs. Home then asks
who pays for each project.

The [Mac](mac-app.md) and [Windows](windows-app.md) apps skip this question: they add the likely
folders and scan at once.

## Pages

| Page | What is there |
| --- | --- |
| **Home** `/` | Counts by state (each opens Keys filtered), "Needs attention" with the most urgent first, **Add a project folder** while no folder is watched, one question about this computer's tools, "Who pays for these projects?" (**Undo** after setting all of them), "Worth making safer" (in Git, sent to browsers, next in a commit, ignored because the computer sets the same variable, in code, same password twice), and recent changes. Long lists show five rows and **Show all** |
| **Keys** `/keys` | Search, grouping by type, project, account, owner, tag or device, filters with **Clear filters** (also "Not used", "Deployed on" and "Also on" a device), Copy on each row, **Select** (tags, who pays, share, copy as `.env`, remove; it counts ticked keys that a filter hides), **Check all** and **Add key**. "Expires soon" is sorted by date. IDs and public keys are folded away at the end |
| **Projects** `/projects` | Each project's files and keys, its IDs, kept copies of `.env` files, who pays, the key in use now, requests and dollars in 30 days, the spending limit, **Check-up** with the number of things to look at, **Connect**, **Undo Connect** and **Limit**. With more than five projects each one is folded to its name, path, owner, number of keys and state; a search or a deleted file opens it. Below: folders without a `.env` file yet (**Set up**), projects of other devices, and deleted projects whose `.env` files are kept |
| **Settings** `/settings` | Folders (scan now, add, stop watching), where to look (code, tools), copies of your keys in chats and command histories, your devices, automatic checks, the paid one-token check, notifications (apps), the recovery file (the apps can also restore one), Start with Windows (Windows) or Open at login (Mac app), and lists to take along (calendar, accounts and keys, everything as text, hidden notices) |

"Needs attention" is ordered by weight, in `QM.attention` (`core.js`) and `QM.careIssues` (`care.js`):
a missing folder; a key visitors of a website can take; a broken key that no working key can replace;
a file that lost its lines; rejected or expired; no credit; blocked; ending soon (the soonest first);
a problem with the shared folder; credit that ends or runs low; a replaced key that still works; a key
to change today. What can wait has its own list, **When you have time**, and is not in the number of
the menu: unknown services, new variables, copies of a project without a `.env` file. Each row names
the project first and offers one step (Use another key, Bring them back, Add credit, Get a new key,
Name it) and **Details** or **Hide**. What was hidden comes back from Settings, or by itself when it
changes.

## Dialogs

- **Key** (a side panel): state and last check, Reveal and Copy, known credit, every place it is
  used on every device with the ways to repair it, the account with its email, a known end date,
  tags, owner, Share, Turn off and Remove. **More** holds the name, service, end date, note, the
  account's password and the credit to type in.
- **Add**: paste a key, a line, a whole `.env` file, exported passwords or a share (or choose a
  file), or save a password. **Make one** fills in a random secret.
- **Share**: the encrypted text and, separately, its code.
- **Share with your other devices**: choose a folder, then see the code or enter it.
- **Kept copies**: the versions of a `.env` file, shown only on a click.
- **Check-up**: what is wrong in a project's files, each with its repair; comparing files; an example
  file; old commits.
- **Change this key**: open the service's page, paste the new key, see the lines, then what is left
  to do. **Use another key** takes a saved one instead.
- **Connect** and **Change this key**: the exact lines before and after, with secrets masked, and
  the keys that stay as they are with the reason.
- **Recovery file**: two passphrase fields; the file downloads.
- **Still connected**: the lines that Undo Connect could not put back, with **Try again** and **Leave them
  as they are**.
- Removing a key, undoing a connection and leaving a folder ask first.

## Behaviour

- **Live:** the page listens on `/events` and reloads its data when something changes. The note
  under the menu says "Only on this computer", or "QuotaMesh is not running".
- **No lost typing:** an area is not redrawn while you type or choose in it, and a redraw keeps
  text that is not saved yet. A click beside a dialog does not close it while it holds such text, and
  **Back** in a dialog finds the form as it was.
- **Files that change meanwhile:** the lines on the screen are never written then. The new ones are shown.
- **Keyboard:** `/` jumps to search. Dialogs close with Escape. Buttons and fields have labels.
  Focus returns to the same control after a redraw or a closed dialog, or to the row that took its
  place. In a list such as "Who pays" the arrow keys choose, and Enter or leaving it saves.
- **Typed dates** count when the field is left or Enter is pressed, never digit by digit.
- **Back** closes whatever is open above the page.
- **Double clicks** count once: a button rests until its dialog is there.
- **Dates:** `QM.lastDay` gives the last day a key works, for every place that shows or counts it.
- **Phone width** (860 px and less): the menu moves to the top, rows show name and status only, and
  the lists to filter with open with **Filter**.
- **Dark mode** follows the system. Motion is off when the system asks for less motion.
- Errors appear as a short message that says what happened and leave the data as it was.

## Checking it

```sh
.venv/bin/python -m pip install -e ".[dev,browser]"
.venv/bin/python -m playwright install chromium
.venv/bin/python scripts/check_javascript.py
.venv/bin/python scripts/browser_smoke.py --screenshots output/browser
```

`browser_smoke.py` walks through a new user's whole path in a real browser with made-up keys and
stand-in services: find keys, say who pays, use another key, connect, undo, notice a recharge,
search, reveal, set credit, save a password, tag and share several keys, put a deleted `.env` file
back and join a second device. `care_journey` walks through the check-up, a new checkout, a leaked key,
notices, dates, copies, old commits and the lists. `small_mishaps` repeats what once went wrong: lost text, wrong
dates, ticks hidden by a filter, double clicks, Back and lost focus. It then checks every page at desktop and phone width, and the demo
in dark mode. It fails on any console error it did not expect. `--only first-run`, `desktop`,
`demo` or `care` runs one part, so the four can run at the same time.

`scripts/record_demo.py` records a video of the same walk-through. `quotamesh demo` is the manual
way to look around.
