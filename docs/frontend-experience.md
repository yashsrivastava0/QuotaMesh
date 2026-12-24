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
| **Home** `/` | Counts by state (each opens Keys filtered), "Who pays for these projects?", "Needs attention" with the fitting actions (Connect, Use another key, Add credit, Details, Name it), and recent changes |
| **Keys** `/keys` | Search, filters for status, owner and type, keys grouped by type, Copy on each row, **Check all** and **Add key** |
| **Projects** `/projects` | Each project's files and keys, who pays, the key in use now, requests and dollars in 30 days, **Connect**, **Undo Connect** and **Limit** |
| **Settings** `/settings` | Folders (scan now, add, stop watching), automatic checks, the paid one-token check, the recovery file (the apps can also restore one), and Start with Windows (Windows) or Open at login (Mac app) |

## Dialogs

- **Key** (a side panel): state and last check, Reveal and Copy, credit, every place it is used,
  name, owner, service, user name, note, Turn off and Remove.
- **Add**: paste a key, a line or a whole `.env` file (or choose a file), or save a password.
- **Connect** and **Use another key**: the exact lines before and after, with secrets masked, and
  the keys that stay as they are with the reason.
- **Recovery file**: two passphrase fields; the file downloads.
- Removing a key, undoing a connection and leaving a folder ask first.

## Behaviour

- **Live:** the page listens on `/events` and reloads its data when something changes. The note
  under the menu says "Only on this computer", or "QuotaMesh is not running".
- **No lost typing:** an area is not redrawn while you type or choose in it, and keyboard focus
  returns to the same control after a redraw.
- **Keyboard:** `/` jumps to search. Dialogs close with Escape. Buttons and fields have labels.
- **Phone width** (860 px and less): the menu moves to the top and rows show name and status only.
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
search, reveal, set credit and save a password. It then checks every page at desktop and phone
width, and the demo in dark mode. It fails on any console error it did not expect.

`scripts/record_demo.py` records a video of the same walk-through. `quotamesh demo` is the manual
way to look around.
