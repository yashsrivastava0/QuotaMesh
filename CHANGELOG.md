# Changelog

## 0.4.0

The first release of the key manager on PyPI. Version 0.1.0 there is the earlier AI gateway.

### Dashboard

- A new design that works like a Mac app: a sidebar with smart lists, translucent toolbars and
  sheets, light and dark themes, six accent colours and a "Reduce transparency" switch. It follows
  the system's motion, transparency and contrast settings.
- Command palette (Cmd+K or Ctrl+K) that understands plain words, and keyboard shortcuts.
- Home shows a one-line verdict, a bar of which keys work, the setup steps, what needs you,
  14 days of use and recent changes.
- Keys and Projects show a list beside the chosen item, so nothing is lost behind a dialog.
- A spending limit shows how much of it is used, and says what happens when it is reached.
- New Activity page: requests and cost by day, project and key, and the latest calls.
- Keys can be pinned, sorted, shown as a grid, and copied as `NAME=value`.

### Desktop apps

- The Mac app has a unified title bar and native translucency.
- Both apps have a new icon that matches the dashboard.

### Your other devices

- New Devices page. **Connect a computer** pairs a Windows computer and a Mac by comparing six
  digits; on the same network both then keep the same keys. A typed code is the fallback.
- **Show QR code** opens a page on a phone to copy a key or send one to the computer. The phone can
  stay connected.
- An encrypted share file (`.qms`) for AirDrop, Bluetooth or a USB stick. The apps open it with a
  double-click. In the terminal: `quotamesh share` and `quotamesh receive`.
- All of it is off until it is used. Sharing opens a separate, encrypted port (8790) on the local
  network; the dashboard and the proxy stay on this computer only. See `docs/devices.md`.

### Terminal

- New commands: `status`, `check`, `add`, `projects`, `owner`, `connect`, `undo`, `doctor`.
- `quotamesh` on its own shows an overview. `list` and `status` can print JSON.

### Security

- The command line sends the local key, and anything pasted into it, only to a server that proves
  it holds that key, and asks for that proof again just before each request. Before, another
  program on the same port could receive them. A server started by an older version cannot prove
  it, so restart QuotaMesh after upgrading.
- `add`, `connect` and `undo` look for a running server again after their prompt, so they do not
  write behind one that started while they waited.

### Upgrading

Keys, projects and connected files are kept. Sharing adds columns and tables of its own to the
database; its format is otherwise the one of 0.3.0, which can still open it.
From 0.2 and earlier, read "Upgrading from 0.2" in the README first.

## Publishing a release

Publishing is done by the repository owner, from `main`:

1. Merge the release branch into `main`.
2. Tag that commit `v<version>` (the version in `pyproject.toml`) and push the tag.
3. Run the **Release** workflow with that tag. Leave **publish** off for a dry run, then run it
   again with **publish** on. PyPI needs the repository set up as a Trusted Publisher for the
   `pypi` environment.
