# Dashboard

The dashboard should be usable by someone who has never seen QuotaMesh: six pages, three words
(key, project, owner) and no settings needed before it works. It should behave like a Mac app:
a sidebar, a list beside the chosen item, one primary button per view, and colour only where it
says something.

Plain HTML, CSS and JavaScript in `src/quotamesh/ui/`, with no build step and no third-party
assets. One page shell serves all five addresses and carries the first data with it.
`static/app.css` holds the design tokens and shared parts; each page adds only its own layout.

## First run

"Where are your projects?" lists likely folders to switch on, with **Another folder…** and **Paste a
key instead**. **Find my keys** starts the scan, and counts fill in while it runs. Home then asks
who pays for each project.

The [Mac](mac-app.md) and [Windows](windows-app.md) apps skip this question: they add the likely
folders and scan at once.

## Around every page

The sidebar has **Search or run**, the six pages, and smart lists that open Keys already filtered:
needs attention, working, pinned and each owner. On a phone-width window it becomes a tab bar at
the bottom.

## Pages

| Page | What is there |
| --- | --- |
| **Home** `/` | A one-line verdict, a bar of keys by state (each part opens Keys filtered), the four setup steps while unfinished, "Needs attention" with the fitting actions (Connect, Use another key, Add credit, Details, Name it, who pays), 14 days of use and recent changes |
| **Keys** `/keys` | A list grouped by type, pinned first, with search, filters and sorting; the chosen key beside it; or a grid. **Check all** and **Add key** |
| **Projects** `/projects` | A list of projects; the chosen one beside it with who pays, how Connect works or the key in use now, requests and dollars in 30 days, spending limits, and the keys in each file |
| **Activity** `/activity` | Requests, cost and tokens of connected projects over 7, 30 or 90 days, a bar per day, shares by project and by key, and the latest calls |
| **Devices** `/devices` | Your computers (Connect a computer, Sync now, Remove), your phone (QR code, phones that stay connected), one encrypted file to send or open, and the network switch with this computer's name. How it works: [`devices.md`](devices.md) |
| **Settings** `/settings` | Folders (scan now, add, stop watching), automatic checks, the paid one-token check, theme, accent and transparency, the recovery file (the apps can also restore one), and Start with Windows (Windows) or Open at login (Mac app) |

## Panels and sheets

- **Key** (beside the list, or a side panel elsewhere and in narrow windows): state and what to do
  about it, Copy and Copy as `NAME=value`, Reveal, who pays, service, every place it is used,
  credit, details, Turn off and Remove.
- **Add**: paste a key, a line or a whole `.env` file (or choose or drop a file), or save a password.
- **Connect** and **Use another key**: the steps, the exact lines before and after with secrets
  masked, and the keys that stay as they are with the reason.
- **Recovery file**: two passphrase fields; the file downloads.
- Removing a key, undoing a connection and leaving a folder ask first.

## Behaviour

- **Live:** the page listens on `/events` and reloads its data when something changes. The note
  at the foot of the sidebar says "Only on this computer", or "QuotaMesh is not running".
- **Nothing moves by itself:** new data never replays an animation, an area is not redrawn while
  you type or choose in it, and keyboard focus returns to the same control after a redraw.
- **Keyboard:** Cmd+K or Ctrl+K searches and runs commands in plain words, `/` jumps to search,
  `g` then `h` `k` `p` `a` `d` `s` changes page, `?` lists the shortcuts, Escape closes.
- **Narrow windows** (980 px and less): the list takes the page and the chosen item opens as a panel.
- **Appearance:** follows the system unless Light or Dark is chosen. Motion and transparency are
  off when the system asks for less, and lines are stronger when it asks for more contrast.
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
