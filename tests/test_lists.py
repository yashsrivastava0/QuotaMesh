"""Lists to take along: end dates, handover pages, and moving in and out. Synthetic values only."""

from __future__ import annotations

import csv
import io

import pytest
from test_library import by_service, library  # noqa: F401 - fixture
from test_recognize import CLAUDE, HEX, OPENAI, fake

from quotamesh.library import LibraryError
from quotamesh.scan import read_pasted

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
    texts = ["PIN: 1234", f"old one was {PASSWORD}", CARD, OTP, "ask Anna first", "a" * 501]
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
