"""Lists to take along: end dates, handover pages, and moving in and out. Synthetic values only."""

from __future__ import annotations

import csv
import io
import os
import re
import stat
from datetime import UTC, datetime, timedelta

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from test_library import by_service, library, write  # noqa: F401 - fixture
from test_library_api import app, browser, client_for  # noqa: F401 - fixtures
from test_recognize import CLAUDE, HEX, OPENAI, fake

from quotamesh import lists
from quotamesh.desktop import SAVED_FILES
from quotamesh.library import Library, LibraryError, NotFound
from quotamesh.scan import read_pasted
from quotamesh.services import Notice
from quotamesh.store import Store

GITHUB = fake("gh" + "p_", 36)
SERPER = fake("", 40, HEX)
PASSWORD = "Tr0ub4dor" + "&3"
SEED = "JBSWY3DP" + "EHPK3PXP"
OTP = f"otpauth://totp/GitHub:me@example.com?secret={SEED}"
CARD = "4111 1111 " + "1111 1111"


def table(*rows: list[str], quoted: bool = False, end: str = "\n") -> str:
    text = io.StringIO()
    csv.writer(
        text, quoting=csv.QUOTE_ALL if quoted else csv.QUOTE_MINIMAL, lineterminator=end
    ).writerows(rows)
    return text.getvalue()


# --- Moving in ---------------------------------------------------------------------------------

SITE = "https://github.com/login"
ME = "me@example.com"
ENV = f"For the shop\nOPENAI_API_KEY={OPENAI}\nAsk Anna first"
# The column layouts these programs write, each with one login. The others also have a note with a
# key, a card, or a one-time password.
EXPORTS = {
    "chrome": table(
        ["name", "url", "username", "password", "note"],
        ["GitHub", SITE, ME, PASSWORD, "second floor"],
    ),
    "edge": table(["name", "url", "username", "password"], ["GitHub", SITE, ME, PASSWORD]),
    "safari": table(
        ["Title", "URL", "Username", "Password", "Notes", "OTPAuth"],
        ["GitHub", SITE, ME, PASSWORD, "", OTP],
        ["Shop", "", "", "", ENV, ""],
    ),
    "firefox": table(
        ["url", "username", "password", "httpRealm", "formActionOrigin", "guid"]
        + ["timeCreated", "timeLastUsed", "timePasswordChanged"],
        ["https://github.com", ME, PASSWORD, "", "https://github.com", "{a}", "1", "1", "1"],
        ["chrome://FirefoxAccounts", "abc", '{"version":1}', "Firefox Accounts credentials"]
        + ["", "{b}", "1", "1", "1"],
        quoted=True,
        end="\r\n",
    ),
    "bitwarden": table(
        ["folder", "favorite", "type", "name", "notes", "fields", "reprompt"]
        + ["login_uri", "login_username", "login_password", "login_totp"],
        ["Work", "1", "login", "GitHub", "", "", "0", f"{SITE},https://a.example", ME, PASSWORD]
        + [SEED],
        ["", "", "note", "Shop", ENV, "", "0", "", "", "", ""],
    ),
    "1password": table(
        ["Title", "Url", "Username", "Password", "OTPAuth", "Favorite", "Archived", "Tags"]
        + ["Notes"],
        ["GitHub", SITE, ME, PASSWORD, OTP, "false", "false", "", ""],
        ["Shop", "", "", "", "", "false", "false", "Work", ENV],
    ),
    "lastpass": table(
        ["url", "username", "password", "totp", "extra", "name", "grouping", "fav"],
        [SITE, ME, PASSWORD, SEED, "", "GitHub", "Work", "0"],
        ["http://sn", "", "", "", ENV, "Shop", "", "0"],
        ["http://sn", "", "", "", f"NoteType:Credit Card\nNumber:{CARD}\nPIN:1234", "Visa", "", ""],
    ),
    "proton": table(
        ["type", "name", "url", "autofillUrls", "email", "username", "password", "note", "totp"]
        + ["createTime", "modifyTime", "vault"],
        ["login", "GitHub", f"{SITE}, https://a.example", "[]", ME, "", PASSWORD, "", OTP]
        + ["1", "1", "Personal"],
        ["note", "Shop", "", "", "", "", "", ENV, "", "1", "1", "Personal"],
        ["creditCard", "Visa", "", "", "", "", "", '{"number":"4111","pin":"1234"}', ""]
        + ["1", "1", "Personal"],
    ),
    "keepassxc": table(
        ["Group", "Title", "Username", "Password", "URL", "Notes", "TOTP", "Icon"]
        + ["Last Modified", "Created"],
        ["Root/Work", "GitHub", ME, PASSWORD, SITE, "", OTP, "0", "", ""],
        ["Root", "Shop", "", "", "", ENV, "", "0", "", ""],
        quoted=True,
    ),
    "keepass": table(
        ["Account", "Login Name", "Password", "Web Site", "Comments"],
        ["GitHub", ME, PASSWORD, SITE, ""],
        quoted=True,
    ),
}
LEFT_OUT = {"firefox": 1, "lastpass": 1, "proton": 1}


@pytest.mark.parametrize("program", EXPORTS)
def test_exports_are_taken_over(library, program):  # noqa: F811
    result = library.add_pasted(read_pasted("\ufeff" + EXPORTS[program]), "Mine")
    keys = {key["service"]: key for key in library.all_keys()}
    login = keys["password"]
    assert (login["username"], login["email"], login["owner"]) == (ME, ME, "Mine")
    assert login["site"] == "https://github.com" and login["label"] in {"GitHub", "github.com"}
    assert library.reveal(login["id"]) == PASSWORD
    assert login["note"] == ("second floor" if program == "chrome" else None)
    if ENV.splitlines()[0] in EXPORTS[program]:
        assert (keys["openai"]["label"], library.reveal(keys["openai"]["id"])) == ("Shop", OPENAI)
        assert keys["openai"]["note"] == "For the shop\nAsk Anna first"
    codes = int(SEED in EXPORTS[program])
    rows = LEFT_OUT.get(program, 0)
    assert result["left_out"] == {"rows": rows, "notes": 0, "codes": codes}
    assert len(keys) == len(result["added"]) == 1 + ("openai" in keys)
    everything = "".join(library.reveal(k["id"]) + str(k) for k in library.all_keys())
    assert SEED not in everything and "4111" not in everything
    again = library.add_pasted(read_pasted(EXPORTS[program]))
    assert not again["added"] and len(again["existing"]) == len(keys)


def notes(*rows: tuple[str, str]) -> str:
    return table(["type", "name", "password", "note"], *(["note", name, "", n] for name, n in rows))


def test_keys_are_found_in_notes_the_way_people_write_them():
    pem = "-----BEGIN PRIVATE KEY-----\n" + fake("", 64) + "\n-----END PRIVATE KEY-----"
    text = notes(
        ("Server", f"Host: db.example.com\nUser name: root\nPassword: {PASSWORD}"),
        ("Tokens", f'- GitHub token: "{GITHUB}"\nused by CI, see {CLAUDE}.'),
        ("Serper API key", SERPER),
        ("Deploy", pem),
        ("Shop database", f"postgresql://shop:{PASSWORD}@db.example.com/shop"),
        ("Shopping", "Milk\nPassword reset: Anna\nToken ring"),
    )
    scan = read_pasted(text)
    found = {f.label: (f.match.service, f.value.reveal()) for f in scan.found}
    assert found == {
        "Server": ("password", PASSWORD),
        "GitHub": ("github", GITHUB),
        "Claude": ("anthropic", CLAUDE),
        "Serper API key": ("serper", SERPER),
        "Deploy": ("private_key", pem),
        "Shop database": ("database", f"postgresql://shop:{PASSWORD}@db.example.com/shop"),
    }
    assert scan.left_out == {"rows": 1, "notes": 0, "codes": 0}


def test_codes_and_cards_in_notes_are_never_saved():
    text = notes(
        ("GitHub 2FA", f"Secret: {SEED}"),
        ("GitHub", f"Secret: {SEED}\n2FA secret: {fake('', 20)}"),
        ("Token", SEED),
        ("GitHub recovery codes", "ab12c-de34f\ngh56i-jk78l"),
        ("Bank", f"{CARD}\nPassword: {PASSWORD}"),
    )
    assert read_pasted(text).problem == "No password or key was found in this CSV file."


def test_notes_that_may_hold_a_secret_are_not_kept_as_readable_text(library):  # noqa: F811
    head = ["name", "url", "username", "password", "note"]
    texts = ["door code 1234", f"old one was {PASSWORD}", CARD, OTP, "ask Anna first", "a" * 501]
    rows = [[f"s{n}", "", "me", f"{PASSWORD}{n}", text] for n, text in enumerate(texts)]
    # A password is kept to the letter, also with spaces around it.
    rows.append(["spaces", "", "me", f" {PASSWORD} ", ""])
    result = library.add_pasted(read_pasted(table(head, *rows)))
    kept = {key["label"]: key["note"] for key in library.all_keys()}
    assert [kept[f"s{n}"] for n in range(6)] == [None] * 4 + ["ask Anna first", "a" * 500]
    assert result["left_out"] == {"rows": 0, "notes": 5, "codes": 0}
    assert library.reveal(result["added"][-1]) == f" {PASSWORD} "


def test_an_imported_login_is_shown_beside_the_keys_of_its_account(library):  # noqa: F811
    library.add_pasted(read_pasted(f"OPENAI_API_KEY={OPENAI}\nANTHROPIC_API_KEY={CLAUDE}\n"))
    keys = by_service(library)
    library.update_key(keys["openai"]["id"], {"email": "ME@example.com"})
    library.update_key(keys["anthropic"]["id"], {"email": "other@example.com"})
    rows = [["", "https://auth.openai.com/log-in", ME, PASSWORD, f"token: {GITHUB}"]]
    rows += [["Claude", "https://claude.ai", ME, PASSWORD, ""], ["GitHub", "", ME, PASSWORD, ""]]
    library.add_pasted(read_pasted(table(["name", "url", "username", "password", "note"], *rows)))
    keys = by_service(library)
    assert keys["openai"]["login"]["label"] == "auth.openai.com"
    assert keys["github"]["login"]["label"] == "GitHub (2)"
    assert keys["anthropic"]["login"] is None  # another account


def test_a_csv_file_without_logins_says_so(library):  # noqa: F811
    with pytest.raises(LibraryError, match="No password or key"):
        library.add_pasted(read_pasted("name,url,username,password\nA,https://a.example,me,\n"))
    assert library.add_pasted(read_pasted(OPENAI))["left_out"] is None


# --- End dates -----------------------------------------------------------------------------------

NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)
AWS_ID = "AKIA" + "ABCDEFGH23456723"
AWS_SECRET = fake("", 40)


def certificate(ends: datetime) -> str:
    key, name = (
        ec.generate_private_key(ec.SECP256R1()),
        x509.NameAttribute(NameOID.COMMON_NAME, "a"),
    )
    built = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([name]))
        .issuer_name(x509.Name([name]))
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(ends - timedelta(days=90))
        .not_valid_after(ends)
        .sign(key, hashes.SHA256())
    )
    return built.public_bytes(serialization.Encoding.PEM).decode()


@pytest.fixture
def shop(library, tmp_path):  # noqa: F811
    """Two clients: a shop with everything a project can have, and another one it may not name."""
    root = tmp_path / "work/shop"
    write(root / ".git/config", '[remote "origin"]\n\turl = git@github.com:acme/shop.git\n')
    write(
        root / ".env",
        f"ANTHROPIC_API_KEY={CLAUDE}\nVERCEL_PROJECT_ID={fake('prj_', 28)}\n"
        f"DATABASE_URL=postgresql://shop:{PASSWORD}@db.example.com/shop\n"
        f"AWS_ACCESS_KEY_ID={AWS_ID}\nAWS_SECRET_ACCESS_KEY={AWS_SECRET}\n",
    )
    write(root / "certs/site.pem", certificate(datetime(2031, 3, 1, 12, tzinfo=UTC)))
    write(tmp_path / "work/zebra/.env", f"ANTHROPIC_KEY={CLAUDE}\nOPENAI_API_KEY={OPENAI}\n")
    library.scan_folder(library.add_folder(str(tmp_path / "work"))["id"])
    projects = {p["name"]: p["id"] for p in library.projects()}
    library.update_project(projects["shop"], {"owner": "Acme"})
    library.update_project(projects["zebra"], {"owner": "Zebra Ltd"})
    return projects


def parse(content: bytes) -> dict:
    """A strict reader for iCalendar: RFC 5545, sections 3.1, 3.3.11, 3.4 and 3.6."""
    assert content.endswith(b"\r\n") and not re.search(rb"(?<!\r)\n|\r(?!\n)", content)
    lines = content[:-2].split(b"\r\n")
    for line in lines:
        assert 0 < len(line) <= 75 and line.decode("utf-8").strip()
    root = {"name": None, "parts": [], "values": {}}
    open_parts = [root]
    for line in content.replace(b"\r\n ", b"").decode("utf-8").split("\r\n")[:-1]:
        name, parameters, value = re.fullmatch(
            r"([A-Z-]+)((?:;[A-Z-]+=[\w-]+)*):(.*)", line
        ).groups()
        if name == "BEGIN":
            part = {"name": value, "parts": [], "values": {}}
            open_parts[-1]["parts"].append(part)
            open_parts.append(part)
        elif name == "END":
            assert open_parts.pop()["name"] == value
        else:
            if name in {"SUMMARY", "DESCRIPTION"}:
                assert not re.search(r"(?<!\\)(?:\\\\)*(?:[;,]|\\[^\\;,nN])", value), value
                value = re.sub(r"\\(.)", lambda m: "\n" if m[1] in "nN" else m[1], value)
            assert name not in open_parts[-1]["values"]
            open_parts[-1]["values"][name] = value
            assert (parameters == ";VALUE=DATE") == (name in {"DTSTART", "DTEND"})
    assert open_parts == [root] and len(root["parts"]) == 1
    calendar = root["parts"][0]
    assert calendar["name"] == "VCALENDAR" and calendar["values"]["VERSION"] == "2.0"
    assert calendar["values"].keys() == {"VERSION", "PRODID"} and calendar["parts"]
    for event in calendar["parts"]:
        values = event["values"]
        assert event["name"] == "VEVENT" and re.fullmatch(r"\d{8}T\d{6}Z", values["DTSTAMP"])
        first, last = (datetime.strptime(values[n], "%Y%m%d") for n in ("DTSTART", "DTEND"))
        assert last - first == timedelta(days=1) and values["UID"]
        for alarm in event["parts"]:
            assert alarm["name"] == "VALARM" and alarm["values"]["ACTION"] == "DISPLAY"
            assert alarm["values"].keys() == {"ACTION", "DESCRIPTION", "TRIGGER"}
    uids = [event["values"]["UID"] for event in calendar["parts"]]
    assert len(set(uids)) == len(uids)
    return {event["values"]["SUMMARY"]: event for event in calendar["parts"]}


def test_end_dates_reach_the_calendar(library, shop, monkeypatch):  # noqa: F811
    keys, today = by_service(library), datetime.now(UTC).date().isoformat()
    label = "Müller; Söhne, 東京 \\ " + "🔑" * 20
    dates = {"expires": "2027-01-31", "renew": "2027-01-10", "credit_ends": "2027-06-30"}
    library.update_key(keys["anthropic"]["id"], {"label": label, **dates})
    library.update_key(keys["openai"]["id"], {"expires": "2026-12-23"})  # over
    library.update_key(keys["aws"]["id"], {"expires": "2027-02-01", "enabled": False})
    notice = Notice(
        "openai", "https://example.com/models", "", models=("gpt-4o",), ends="2027-01-14"
    )
    monkeypatch.setattr("quotamesh.library.notices", lambda: (notice,))
    with library.store.connection() as conn:
        for project in shop.values():
            row = (today, project, keys["openai"]["id"], "openai", "gpt-4o", "PAID", today)
            conn.execute(
                "INSERT INTO usage_rollups(day,profile_id,credential_id,provider_id,model,plan_type,"
                "last_seen_at,attempts,routed_requests,failures,input_tokens,output_tokens,"
                "input_missing,output_missing,provider_cost_usd,estimated_cost_usd,"
                "provider_cost_count,estimated_cost_count,unknown_cost) "
                "VALUES(?,?,?,?,?,?,?,1,1,0,0,0,0,0,0,0,0,0,0)",
                row,
            )
    file = lists.calendar(library, NOW)
    events = parse(file.content)
    assert {title: event["values"]["DTSTART"] for title, event in events.items()} == {
        f"Planned change: {label}": "20270110",
        "gpt-4o is switched off": "20270114",
        f"Last day: {label}": "20270131",  # the day that was typed, not the moment after it
        f"Last day of the credit: {label}": "20270630",
        "Last day of a certificate: certs/site.pem (shop)": "20310301",
    }
    last = events[f"Last day: {label}"]
    assert last["values"]["DESCRIPTION"].split("\n") == [
        "Service: Claude",
        "Project: shop, zebra",
        f"Paid by: {keys['anthropic']['owner']}",
        f"Page: {keys['anthropic']['manage_url']}",
    ]
    assert "Project: shop, zebra" in events["gpt-4o is switched off"]["values"]["DESCRIPTION"]
    # In the morning of the 30th, 7th and last day before.
    assert [a["values"]["TRIGGER"] for a in last["parts"]] == ["-P29DT15H", "-P6DT15H", "-PT15H"]
    text = file.content.replace(b"\r\n ", b"").decode()
    for key in library.all_keys():
        assert library.reveal(key["id"]) not in text and key["hint"] not in text


def test_a_second_import_updates_the_same_entries(library, shop):  # noqa: F811
    key = by_service(library)["anthropic"]["id"]

    def event(now):
        found = parse(lists.calendar(library, now).content)
        return next(e["values"] for title, e in found.items() if "certificate" not in title)

    library.update_key(key, {"expires": "2027-01-31"})
    first = event(NOW)
    library.update_key(key, {"expires": "2027-03-31", "label": "Another name"})
    second = event(NOW + timedelta(days=1))
    assert first["UID"] == second["UID"] and second["DTSTART"] == "20270331"
    assert int(second["SEQUENCE"]) > int(first["SEQUENCE"])


def test_a_calendar_without_dates_is_not_made(library):  # noqa: F811
    library.add_pasted(read_pasted(OPENAI))
    with pytest.raises(LibraryError, match="end date"):
        lists.calendar(library)


# --- Lists for a client or a successor -----------------------------------------------------------


def rows_of(file: lists.File) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(file.content.decode("utf-8-sig"), newline="")))


def test_a_project_list_says_everything_but_the_secrets(library, shop):  # noqa: F811
    keys = by_service(library)
    changes = {"email": "dev@acme.example", "sign_in": "Google", "expires": "2031-01-31"}
    library.update_key(keys["anthropic"]["id"], changes | {"note": "For the chat"})
    library.update_key(keys["database"]["id"], {"note": f"root has {PASSWORD}"})
    page, table = (lists.handover(library, shop["shop"], table=t) for t in (False, True))
    assert (page.name, table.name) == ("accounts-shop.html", "accounts-shop.csv")
    rows = {row["Service"] or row["Type"]: row for row in rows_of(table)}
    claude = rows["Claude"]
    assert claude["Used for"] == "ANTHROPIC_API_KEY" and claude["Note"] == "For the chat"
    assert (claude["Account"], claude["Sign in with"]) == ("dev@acme.example", "Google")
    assert (claude["Ends"], claude["Where"]) == ("2031-01-31", ".env")
    assert claude["Page"] == keys["anthropic"]["manage_url"] and claude["Works"] == "Not tested yet"
    assert rows["Database"]["Note"] == lists.NOTE_LEFT_OUT
    assert rows["Vercel"]["ID or address"] == fake("prj_", 28)
    assert rows["Git address"]["ID or address"] == "github.com/acme/shop"
    assert (rows["Certificate"]["Name"], rows["Certificate"]["Ends"]) == (
        "certs/site.pem",
        "2031-03-01",
    )
    html = page.content.decode()
    for text in ("31 January 2031", "dev@acme.example", "github.com/acme/shop", "not entered"):
        assert text in html
    assert "<script" not in html and "src=" not in html
    for text in (html, table.content.decode()):
        # Nothing of another client, and no part of a secret, also not the public half of a pair.
        assert not re.search(rf"zebra|Tr0ub|{AWS_ID}|•", text, re.IGNORECASE)
        for key in library.all_keys():
            if key["kind"] != "id":
                assert library.reveal(key["id"]) not in text and key["hint"] not in text


def test_an_owner_list_holds_what_they_pay_and_what_their_projects_use(library, shop):  # noqa: F811
    keys = by_service(library)
    library.update_key(keys["anthropic"]["id"], {"owner": "Mine"})
    library.update_key(keys["openai"]["id"], {"owner": "Acme"})
    typed = {"name": "Hosting", "value": PASSWORD, "username": "admin", "note": None}
    library.add_secret(**typed, owner="Acme", site="host.example.com")
    rows = {
        row["Service"] or row["Type"]: row
        for row in rows_of(lists.handover(library, owner="Acme", table=True))
    }
    assert (rows["Claude"]["Paid by"], rows["Claude"]["Where"]) == ("Mine", "shop: .env")
    assert rows["OpenAI"]["Where"] == "zebra: .env"  # paid by them, used somewhere else
    login = rows["Password"]
    assert (login["Name"], login["Account"], login["Page"]) == (
        "Hosting",
        "admin",
        "https://host.example.com",
    )
    with pytest.raises(NotFound):
        lists.handover(library, owner="Nobody")
    with pytest.raises(NotFound):
        lists.handover(library, 999)
    for wrong in ({}, {"project": shop["shop"], "owner": "Acme"}):
        with pytest.raises(LibraryError, match="Choose"):
            lists.handover(library, **wrong)


def test_names_become_neither_formulas_nor_markup(library, shop):  # noqa: F811
    names = ["=HYPERLINK(1)", "+1", "-1", "@SUM(1)", "<script>alert(1)</script>"]
    for number, name in enumerate(names):
        value = f"{PASSWORD}{number}"
        library.add_secret(name=name, value=value, username=None, note=None, owner="Acme")
    page, table = (lists.handover(library, owner="Acme", table=t) for t in (False, True))
    found = {row["Name"] for row in rows_of(table)}
    assert {"'=HYPERLINK(1)", "'+1", "'-1", "'@SUM(1)", names[4]} <= found
    assert b"<script" not in page.content and b"&lt;script&gt;" in page.content
    library.update_project(shop["shop"], {"name": "Größe\r\nX: 1", "owner": "Acme"})
    assert lists.handover(library, shop["shop"]).name == "accounts-groex-1.html"


# --- Leaving -------------------------------------------------------------------------------------


def test_everything_leaves_and_comes_back_unchanged(library, shop, tmp_path):  # noqa: F811
    pem = "-----BEGIN PRIVATE KEY-----\n" + fake("", 64) + "\n-----END PRIVATE KEY-----"
    library.add_pasted(read_pasted(pem))
    values = ["=1+1", ' "a", b; c ', "ключ: 🔑", f"{PASSWORD}\nsecond line", "@home"]
    for number, value in enumerate(values):
        library.add_secret(
            name=f"Site: {number}",
            value=value,
            username="me" if number % 2 else ME,
            note="Ask: Anna, pin 7",
            owner="Mine",
            site=f"https://s{number}.example.com:8443/x",
        )
    library.update_key(by_service(library)["openai"]["id"], {"service": "deepseek", "email": ME})
    file = lists.passwords(library)
    text = file.content.decode()
    head = "folder,favorite,type,name,notes,fields,reprompt,login_uri,login_username,login_password"
    assert text.startswith(head + ",login_totp\r\n")
    rows = {row["name"]: row for row in csv.DictReader(io.StringIO(text, newline=""))}
    assert len(rows) == len(library.all_keys())
    assert {row["type"] for row in rows.values()} == {"login", "note"}
    assert [
        rows[f"Site: {n}"]["login_password"] or rows[f"Site: {n}"]["notes"] for n in range(5)
    ] == (values)
    assert rows["Site: 0"]["login_uri"] == "https://s0.example.com:8443"
    assert rows["Site: 0"]["folder"] == "Mine"
    for row in rows.values():
        assert all(re.fullmatch(r"[A-Z][\w ]+: .+", line) for line in row["fields"].splitlines())

    def facts(where):
        names = ("label", "service", "kind", "username", "email", "site", "note", "hint")
        found = {}
        for key in where.all_keys():
            row = where.key(key["id"])
            found[where.reveal(key["id"])] = [
                *(key[n] for n in names),
                row["variable"],
                row["testable"],
            ]
        return found

    other = Library(Store(tmp_path / "other"))
    result = other.add_pasted(read_pasted(text))
    assert facts(other) == facts(library)
    assert result["left_out"] == {"rows": 0, "notes": 0, "codes": 0}
    again = library.add_pasted(read_pasted(text))
    assert again["added"] == [] and len(again["existing"]) == len(rows)


# --- Routes --------------------------------------------------------------------------------------


@pytest.fixture
async def filled(app, browser):  # noqa: F811
    await browser.post("/api/keys", json={"text": f"OPENAI_API_KEY={OPENAI}", "owner": "Acme"})
    key = app.state.library.all_keys()[0]["id"]
    app.state.library.update_key(key, {"expires": "2090-01-31"})
    return browser


async def test_files_are_downloads_that_nothing_keeps(app, filled):  # noqa: F811
    for path, name, kind in (
        ("/api/calendar", "quotamesh-end-dates.ics", "text/calendar"),
        ("/api/handover?owner=Acme", "accounts-acme.html", "text/html"),
        ("/api/handover?owner=Acme&csv=true", "accounts-acme.csv", "text/csv"),
    ):
        reply = await filled.get(path)
        assert reply.status_code == 200 and OPENAI not in reply.text
        assert reply.headers["content-disposition"] == f'attachment; filename="{name}"'
        assert reply.headers["cache-control"] == "no-store"
        assert reply.headers["content-type"].startswith(kind)
    shown = await filled.get("/api/handover?owner=Acme&show=true")
    assert "content-disposition" not in shown.headers
    assert shown.headers["content-security-policy"].startswith("default-src 'none'")
    missing = await filled.get("/api/handover?project=7")
    assert missing.status_code == 404 and missing.json()["error"]["message"] == "Project not found"
    assert (await filled.get("/api/handover")).status_code == 400


async def test_readable_values_need_the_browser_and_a_clear_yes(app, filled):  # noqa: F811
    for body in ({}, {"understood": False}, {"understood": "true"}, {"understood": 1}):
        reply = await filled.post("/api/passwords", json=body)
        assert reply.status_code == 400 and OPENAI not in reply.text
    reply = await filled.post("/api/passwords", json={"understood": True})
    assert OPENAI in reply.text and reply.headers["cache-control"] == "no-store"
    assert reply.headers["content-disposition"].endswith('"quotamesh-passwords.csv"')
    async with client_for(app) as program:
        program.headers["Authorization"] = f"Bearer {app.state.local_key}"
        assert (await program.get("/api/calendar")).status_code == 200
        refused = await program.post("/api/passwords", json={"understood": True})
        assert refused.status_code == 401 and OPENAI not in refused.text


async def test_the_desktop_app_saves_the_files_itself(app, filled, tmp_path):  # noqa: F811
    class Shell:
        system, save, asked = "mac", None, []

        def choose_save_file(self, name):
            self.asked.append(name)
            return self.save

    path = "/api/desktop/passwords"
    assert (await filled.post(path, json={"understood": True})).status_code == 404
    shell = app.state.desktop = Shell()
    assert (await filled.post(path, json={})).status_code == 400 and not shell.asked
    assert (await filled.post(path, json={"understood": True})).json() == {"saved": False}
    shell.save = tmp_path / "absent/file"
    refused = await filled.post("/api/desktop/calendar")
    assert refused.json()["error"]["message"] == "The file could not be saved there."
    for name, body in {
        "calendar": None,
        "handover": {"owner": "Acme"},
        "passwords": {"understood": True},
    }.items():
        shell.save = write(tmp_path / name, "much longer than the new one" * 999)
        os.chmod(shell.save, 0o644)
        reply = await filled.post(f"/api/desktop/{name}", json=body)
        assert reply.json() == {"saved": True} and OPENAI not in reply.text
        content = shell.save.read_bytes()
        assert (OPENAI.encode() in content) == (name == "passwords")
        assert b"longer" not in content
        if os.name != "nt":
            assert stat.S_IMODE(shell.save.stat().st_mode) == 0o600
    assert {os.path.splitext(name)[1] for name in shell.asked} <= SAVED_FILES.keys()
    async with client_for(app) as program:
        program.headers["Authorization"] = f"Bearer {app.state.local_key}"
        assert (await program.post(path, json={"understood": True})).status_code == 401
