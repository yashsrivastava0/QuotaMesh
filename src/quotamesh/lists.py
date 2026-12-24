"""Lists to take along: end dates for a calendar, a list for a client or a successor, and a file
for another password manager.

The first two hold names, dates and addresses, never a value or a part of one. The last one is
readable by its nature, so only the signed-in window gets it, after it was asked for.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from html import escape
from typing import Any

from quotamesh.library import Library, LibraryError, NotFound, last_day
from quotamesh.recognize import EMAIL, holds_secret


@dataclass(frozen=True)
class File:
    name: str
    media_type: str
    content: bytes


def _file_name(start: str, name: str, ending: str) -> str:
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return "-".join(filter(None, [start, *re.findall(r"[a-z0-9]+", plain)]))[:60] + ending


def _table(rows: Iterable[Iterable[str]]) -> str:
    text = io.StringIO()
    csv.writer(text, lineterminator="\r\n").writerows(rows)
    return text.getvalue()


def _live(places: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [place for place in places if not place["gone"]]


# --- End dates for a calendar --------------------------------------------------------------------

# Nine in the morning, 30, 7 and 1 days before: a reminder at midnight helps nobody.
REMINDERS = ("-P29DT15H", "-P6DT15H", "-PT15H")


@dataclass(frozen=True)
class Ending:
    identity: tuple[str, ...]  # stays the same, so a second import updates instead of doubling
    day: date
    title: str
    about: list[str]
    page: str


def endings(library: Library, now: datetime | None = None) -> list[Ending]:
    """Everything with an end date that has not passed yet, the next one first."""
    now = now or datetime.now(UTC)
    keys, found = library.all_keys(now), []
    projects = library.projects(keys)
    with library.store.connection() as conn:
        uids = {row["id"]: row["uid"] for row in conn.execute("SELECT id,uid FROM credentials")}

    def add(identity, day, title, page="", service="", used=(), owners=()):
        about = {
            "Service": service,
            "Project": ", ".join(sorted(set(used))),
            "Paid by": ", ".join(sorted({owner for owner in owners if owner})),
            "Page": page,
        }
        lines = [f"{name}: {text}" for name, text in about.items() if text]
        found.append(Ending(identity, date.fromisoformat(day), title, lines, page))

    for key in keys:
        used = {p["project"] for p in _live(key["places"]) if not p["commented"]}
        dead = key["replaced_at"] or key["state"] in {"off", "rejected"}
        for name, title, page in (
            ("expires_at", "Last day: {}", key["manage_url"]),
            ("renew_at", "Planned change: {}", key["manage_url"]),
            ("credit_ends_at", "Last day of the credit: {}", key["billing_url"]),
        ):
            ends = key[name]
            if not ends or datetime.fromisoformat(ends) <= now:
                continue
            if dead and name != "credit_ends_at":
                continue
            page = page or key["manage_url"] or key["site"] or ""
            service = key["service_name"] if key["manage_url"] else ""
            identity, title = (uids[key["id"]], name), title.format(key["label"])
            add(identity, last_day(ends), title, page, service, used, [key["owner"]])
    models = defaultdict(list)
    for project in projects:
        for row in (project["checkup"] or {}).get("certificates", []):
            if datetime.fromisoformat(row["ends"]) > now:
                title = f"Last day of a certificate: {row['file']} ({project['name']})"
                identity = ("certificate", project["slug"], row["file"])
                used, owners = [project["name"]], [project["owner"]]
                add(identity, last_day(row["ends"]), title, used=used, owners=owners)
        for row in project["ending_models"]:
            if row["ends"] >= now.date().isoformat():
                models[row["model"], row["ends"], row["source"]].append(project)
    for (model, day, source), using in models.items():
        used, owners = [p["name"] for p in using], [p["owner"] for p in using]
        title = f"{model} is switched off"
        add(("model", model), day, title, source, used=used, owners=owners)
    return sorted(found, key=lambda ending: (ending.day, ending.title))


def _text(text: str) -> str:
    """Text as RFC 5545 wants it: marks escaped, and nothing that could start another line."""
    text = re.sub(r"[\\;,]", r"\\\g<0>", text.encode("utf-8", "replace").decode())
    return "".join(c for c in text.replace("\n", "\\n") if c.isprintable())


def _fold(line: str) -> str:
    """At most 75 bytes in a line, without cutting a letter of several bytes."""
    result, size = [], 0
    for char in line:
        width = len(char.encode())
        if size + width > 75:
            result.append("\r\n ")
            size = 1
        result.append(char)
        size += width
    return "".join(result)


def calendar(library: Library, now: datetime | None = None) -> File:
    """An iCalendar file (RFC 5545) that any calendar can import."""
    now, found = now or datetime.now(UTC), endings(library, now)
    if not found:
        raise LibraryError("Nothing you saved has an end date in the future.")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//QuotaMesh//End dates//EN"]
    for ending in found:
        title = _text(ending.title)
        lines += [
            "BEGIN:VEVENT",
            f"UID:{hashlib.sha256(chr(0).join(ending.identity).encode()).hexdigest()[:32]}@quotamesh",
            f"DTSTAMP:{now.astimezone(UTC):%Y%m%dT%H%M%SZ}",
            # Grows with time: a calendar refuses a file that is older than its own copy.
            f"SEQUENCE:{int(now.timestamp()) // 60}",
            f"DTSTART;VALUE=DATE:{ending.day:%Y%m%d}",
            f"DTEND;VALUE=DATE:{ending.day + timedelta(days=1):%Y%m%d}",
            f"SUMMARY:{title}",
            *([f"DESCRIPTION:{_text(chr(10).join(ending.about))}"] if ending.about else []),
            *([f"URL:{ending.page}"] if ending.page else []),
            "TRANSP:TRANSPARENT",
        ]
        for before in REMINDERS:
            lines += ["BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{title}"]
            lines += [f"TRIGGER:{before}", "END:VALARM"]
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    content = "".join(_fold(line) + "\r\n" for line in lines).encode()
    return File("quotamesh-end-dates.ics", "text/calendar; charset=utf-8", content)


# --- A list for a client or a successor ------------------------------------------------------------

COLUMNS = (
    "Type",
    "Service",
    "Name",
    "ID or address",
    "Used for",
    "Note",
    "Account",
    "Sign in with",
    "Paid by",
    "Ends",
    "Where",
    "Page",
    "Works",
)
KEY, IDENTIFIER, GIT, CERTIFICATE = "Account or key", "ID", "Git address", "Certificate"
WORKS = {
    "working": "Yes",
    "limited": "Yes, but its limit is reached at the moment",
    "no_credit": "No, it has no credit",
    "rejected": "No, the service rejects it",
    "expired": "No, it has ended",
    "blocked": "No, it is blocked",
    "off": "Not used, it is turned off",
    "unchecked": "Not tested yet",
    "stored": "Cannot be tested",
}
NOTE_LEFT_OUT = "Left out, because it may hold a password."


def _account(key: dict[str, Any], keys: dict[int, dict[str, Any]]) -> str:
    """Whose it is. The user name of a key may be half of the key, so it counts only for logins."""
    reported, user = key["account"] or {}, key["username"] or ""
    login = keys.get((key["login"] or {}).get("id"), {})
    user = user if key["kind"] == "password" or EMAIL.fullmatch(user) else ""
    known = (key["email"], reported.get("email"), user, login.get("username"), reported.get("name"))
    return next(filter(None, known), "")


def _where(places: list[dict[str, Any]], elsewhere: list[dict[str, Any]], one: bool) -> str:
    files = defaultdict(list)
    for place in places:
        file = place["file"] + (" (in a comment)" if place["commented"] else "")
        if file not in files[place["project"]]:
            files[place["project"]].append(file)
    for place in elsewhere:
        files[f"{place['project']} on {place['device']}"] = []
    if one:
        return ", ".join(file for names in files.values() for file in names)
    return "; ".join(p + (f": {', '.join(names)}" if names else "") for p, names in files.items())


def _rows(library: Library, project: int | None, owner: str | None) -> tuple[str, list[dict]]:
    """The name of the list and its rows. A project's list names no other project."""
    keys = library.all_keys()
    projects = [
        p
        for p in library.projects(keys)
        if (p["id"] == project if project is not None else p["owner"] == owner)
    ]
    if project is not None and not projects:
        raise NotFound("Project not found")
    shown, by_id, rows = {p["id"] for p in projects}, {key["id"]: key for key in keys}, []
    for key in keys:
        own = project is None and key["owner"] == owner
        places = [p for p in _live(key["places"]) if own or p["project_id"] in shown]
        if not places and (not own or key["replaced_at"]):
            continue
        note, names = key["note"] or "", {p["name"] for p in places} - {"in code"}
        works = WORKS[key["state"]]
        if works.startswith("Yes") and key["checked_at"]:
            works += f", checked on {_day(key['checked_at'][:10])}"
        identifier, login = key["kind"] == "id", key["kind"] == "password"
        rows.append(
            {
                "Type": IDENTIFIER if identifier else KEY,
                "Service": key["service_name"],
                "Name": key["label"],
                "ID or address": key["hint"] if identifier else "",
                "Used for": ", ".join(sorted(names)),
                "Note": NOTE_LEFT_OUT if holds_secret(note) else note,
                "Account": "" if identifier else _account(key, by_id),
                "Sign in with": key["sign_in"] or ("User name and password" if login else ""),
                "Paid by": key["owner"] or "",
                "Ends": last_day(key["expires_at"]) if key["expires_at"] else "",
                "Where": _where(places, key["elsewhere"] if own else [], project is not None),
                "Page": key["manage_url"] or key["site"] or "",
                "Works": "" if identifier else works,
            }
        )
    rows.sort(key=lambda row: (row["Type"], row["Service"].lower(), row["Name"].lower()))
    for p in projects:
        if p["remote"]:
            rows.append({"Type": GIT, "Name": p["name"], "ID or address": p["remote"]})
        for row in (p["checkup"] or {}).get("certificates", []):
            ends = {"Ends": last_day(row["ends"]), "Where": p["name"]}
            rows.append({"Type": CERTIFICATE, "Name": row["file"]} | ends)
    if not rows:
        raise NotFound("Nothing is saved under this name.")
    name = projects[0]["name"] if project is not None else owner
    return name, [dict.fromkeys(COLUMNS, "") | row for row in rows]


def _day(day: str) -> str:
    found = date.fromisoformat(day)
    return f"{found.day} {found:%B %Y}"


POLICY = "default-src 'none'; style-src 'unsafe-inline'"
STYLE = """
:root { color-scheme: light; }
body { font: 11pt/1.45 system-ui, "Segoe UI", sans-serif; color: #111; background: #fff;
  max-width: 46rem; margin: 2rem auto; padding: 0 1rem; overflow-wrap: anywhere; }
h1 { font-size: 1.6rem; line-height: 1.2; margin: 0 0 .3rem; }
h2 { font-size: 1.15rem; margin: 2rem 0 .2rem; break-after: avoid; }
h3 { font-size: 1rem; margin: 0 0 .3rem; }
section > div { border-top: 1px solid #bbb; padding: .7rem 0; break-inside: avoid; }
dl { display: grid; grid-template-columns: 8.5rem 1fr; gap: .1rem 1rem; margin: 0; }
dt, .empty { color: #555; }
dd { margin: 0; white-space: pre-line; }
a { color: inherit; }
@page { margin: 16mm; }
@media print { body { margin: 0; padding: 0; max-width: none; font-size: 10pt; } }
"""
HEADINGS = {
    KEY: "Accounts and keys",
    IDENTIFIER: "IDs and public keys",
    GIT: "Where the code is",
    CERTIFICATE: "Certificates",
}


def _block(row: dict[str, str]) -> str:
    title, lines = row["Name"], []
    asked = {"Account", "Sign in with", "Paid by"} if row["Type"] == KEY and row["Page"] else set()
    for name in COLUMNS[1:]:
        text = row[name]
        if name == "Name" or name == "Service" and title.startswith(text) or text == title:
            continue
        if text or name in asked:
            shown = escape(_day(text) if name == "Ends" else text)
            if name == "Page":
                shown = f'<a href="{shown}">{shown}</a>'
            shown = shown or '<span class="empty">not entered</span>'
            if name == "ID or address":
                name = "ID" if row["Type"] == IDENTIFIER else "Address"
            lines.append(f"<dt>{name}</dt><dd>{shown}</dd>")
    return f"<div><h3>{escape(title)}</h3><dl>{''.join(lines)}</dl></div>"


def _page(title: str, rows: list[dict[str, str]]) -> str:
    today = _day(datetime.now().astimezone().date().isoformat())
    parts = []
    for kind, heading in HEADINGS.items():
        if blocks := [_block(row) for row in rows if row["Type"] == kind]:
            parts.append(f"<section><h2>{heading}</h2>{''.join(blocks)}</section>")
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width">
<meta http-equiv="Content-Security-Policy" content="{POLICY}">
<title>{escape(title)}</title>
<style>{STYLE}</style>
</head>
<body>
<h1>{escape(title)}</h1>
<p>Made with QuotaMesh on {today}. This list holds no passwords and no secret keys. Hand
those over separately.</p>
{"".join(parts)}
</body>
</html>
"""


def handover(
    library: Library, project: int | None = None, owner: str | None = None, *, table: bool = False
) -> File:
    """What one project uses, or what one owner pays for and what their projects use.

    A page to read and print, or the same as a table.
    """
    if (project is None) == (not owner):
        raise LibraryError("Choose a project, or who pays.")
    name, rows = _rows(library, project, owner)
    if not table:
        title = f"Accounts and keys: {name}"
        content = _page(title, rows).encode("utf-8", "replace")
        return File(_file_name("accounts", name, ".html"), "text/html; charset=utf-8", content)
    cells = [[_cell(row[column]) for column in COLUMNS] for row in rows]
    # The mark at the start tells Excel that this is UTF-8.
    content = ("\ufeff" + _table([COLUMNS, *cells])).encode("utf-8", "replace")
    return File(_file_name("accounts", name, ".csv"), "text/csv; charset=utf-8", content)


def _cell(text: str) -> str:
    """Text that a spreadsheet does not run as a formula."""
    return "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r", "\n")) else text


# --- Everything, for another password manager -------------------------------------------------------

# https://bitwarden.com/help/condition-bitwarden-import/ (read 2026-12-24)
BITWARDEN = [
    "folder",
    "favorite",
    "type",
    "name",
    "notes",
    "fields",
    "reprompt",
    "login_uri",
    "login_username",
    "login_password",
    "login_totp",
]
LONGEST_PASSWORD = 3000  # longer values, and those of several lines, only fit into a secure note


def passwords(library: Library) -> File:
    """Every saved value in Bitwarden's import format, which other managers read as well.

    Values stay exactly as they are, so this file has no protection against formulas.
    ``scan.read_logins`` recognises the extra fields, so the file also leads back to QuotaMesh.
    """
    rows = []
    for key in library.all_keys():
        value = library.store.reveal(key["id"])
        if value is None:
            continue
        user, login = key["username"] or key["email"] or "", key["kind"] == "password"
        as_note = key["kind"] == "id" or "\n" in value or len(value) > LONGEST_PASSWORD
        fields = {
            "Service": "" if login else key["service_name"],
            "Kind": key["kind_name"],
            "Variable": library.key(key["id"])["variable"],
            "User name": key["username"] if as_note or not login else "",
            "Address": key["site"] if as_note else "",
            "Email": key["email"],
            "Sign in with": key["sign_in"],
            "Ends": key["expires_at"] and last_day(key["expires_at"]),
            "Projects": ", ".join(sorted({p["project"] for p in _live(key["places"])})),
            "Note": key["note"] if as_note else "",
        }
        # Bitwarden cuts each line at its last ": ", so a text gets another kind of space there.
        plain = {n: " ".join(t.split()).replace(": ", ":\u00a0") for n, t in fields.items() if t}
        row = {
            "folder": key["owner"],
            "type": "note" if as_note else "login",
            "name": key["label"],
            "notes": value if as_note else key["note"],
            "fields": "\n".join(f"{name}: {text}" for name, text in plain.items()),
            "reprompt": "0",
        }
        if not as_note:
            address = key["site"] or key["manage_url"]
            row |= {"login_uri": address, "login_username": user, "login_password": value}
        rows.append([row.get(column) or "" for column in BITWARDEN])
    if not rows:
        raise LibraryError("Nothing is saved yet.")
    content = _table([BITWARDEN, *rows]).encode("utf-8", "replace")
    return File("quotamesh-passwords.csv", "text/csv; charset=utf-8", content)
