"""The page a phone opens from a QR code, once or for longer. Synthetic keys only."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from test_recognize import CLAUDE, GOOGLE, HEX, fake

from quotamesh import phone as phone_module
from quotamesh.library import Library, LibraryError, NotFound
from quotamesh.phone import COOKIE, KEPT_DAYS, MAX_BODY, MAX_PHONES, MAX_WRONG, Phone, days_ago
from quotamesh.scan import read_pasted
from quotamesh.store import Store, utc_now

SITE = "https://testserver"
SERPER = fake("", 40, HEX)


class Feed:
    def __init__(self):
        self.count = 0

    def changed(self):
        self.count += 1


@pytest.fixture
def library(tmp_path):
    saved = Library(Store(tmp_path / "data"))
    saved.add_pasted(read_pasted(f"ANTHROPIC_API_KEY={CLAUDE}\nSERPER_API_KEY={SERPER}\n"), "Yash")
    return saved


@pytest.fixture
def phone(library):
    state = SimpleNamespace(library=library, activity=Feed(), demo_folder=None)
    return Phone(SimpleNamespace(app=SimpleNamespace(state=state)))


def browser(phone):
    door = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    door.include_router(phone.router)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=door), base_url=SITE)


def link(phone, **options):
    return phone.open("testserver", 443, **options)["url"].replace(":443", "")


IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_6 like Mac OS X) AppleWebKit/605.1.15 Safari/604.1"
YEAR = 365


@pytest.fixture
async def safari(phone):
    """A phone that has just scanned the code."""
    async with browser(phone) as client:
        assert (await client.get(link(phone))).status_code == 303
        yield client


async def test_the_link_opens_the_page_once(phone):
    url = link(phone)
    assert phone.view()["opened"] is False and phone.view()["url"]
    async with browser(phone) as client, browser(phone) as other:
        reply = await client.get(url)
        assert (reply.status_code, reply.headers["location"]) == (303, "/phone")
        cookie = reply.headers["set-cookie"]
        for part in ("HttpOnly", "Secure", "SameSite=lax", "Path=/", f"{COOKIE}="):
            assert part in cookie
        assert url.split("t=")[1] not in cookie
        assert (await client.get("/phone")).status_code == 200
        assert (await client.get(url)).headers["location"] == "/phone"  # the same phone again
        for path in (url, "/phone"):
            late = await other.get(path)
            assert late.status_code == 401 and "make a new code" in late.text
            assert "set-cookie" not in late.headers
    seen = phone.view()
    assert seen["opened"] is True and seen["url"] is None
    assert phone.sharing.app.state.activity.count == 1


async def test_two_phones_at_the_same_moment_get_one_page(phone):
    token = link(phone).split("t=")[1]
    results, start = [], threading.Barrier(8)

    def scan():
        start.wait()
        results.append(phone._spend(token))

    threads = [threading.Thread(target=scan) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(result is not None for result in results) == 1


async def test_everything_needs_the_phone_that_scanned(phone):
    link(phone)
    async with browser(phone) as stranger:
        stranger.cookies.set(COOKIE, "guess", domain="testserver.local")
        for method, path in (
            ("GET", "/phone/keys"),
            ("POST", "/phone/keys/1/value"),
            ("POST", "/phone/send"),
        ):
            reply = await stranger.request(method, path, json={"text": GOOGLE})
            assert reply.status_code == 401 and "error" in reply.json(), path
        assert (await stranger.get("/phone")).status_code == 401
    assert len(phone.sharing.app.state.library.all_keys()) == 2


async def test_the_list_has_no_values_and_one_tap_gives_one(safari, library):
    library.store.set_setting("device_name", "Studio")
    reply = await safari.get("/phone/keys")
    data = reply.json()
    assert CLAUDE not in reply.text and SERPER not in reply.text
    assert set(data["keys"][0]) == set(phone_module.SHOWN)
    assert data["owners"] == ["Yash"] and data["computer"] == "Studio"
    assert 590 <= data["seconds_left"] <= 600
    claude = next(k["id"] for k in data["keys"] if k["service_name"].startswith("Claude"))
    value = await safari.post(f"/phone/keys/{claude}/value")
    assert value.json() == {"value": CLAUDE}
    assert value.headers["cache-control"] == "no-store"
    assert (await safari.get(f"/phone/keys/{claude}/value")).status_code == 405
    assert (await safari.post("/phone/keys/999/value")).status_code == 404
    assert (await safari.post(f"/phone/keys/{2**70}/value")).status_code == 400


async def test_sending_a_key_saves_it_on_the_computer(safari, phone, library):
    before = phone.sharing.app.state.activity.count
    reply = await safari.post("/phone/send", json={"text": GOOGLE, "owner": "Aadesh"})
    assert reply.status_code == 201 and len(reply.json()["added"]) == 1
    saved = library.key(reply.json()["added"][0])
    assert library.reveal(saved["id"]) == GOOGLE and saved["owner"] == "Aadesh"
    assert phone.sharing.app.state.activity.count == before + 1
    again = await safari.post("/phone/send", json={"text": GOOGLE})
    assert again.json() == {"added": [], "existing": [saved["id"]]}


async def test_errors_never_repeat_what_was_sent(safari, caplog):
    caplog.set_level(logging.DEBUG)
    for body in (
        {"text": GOOGLE, "extra": GOOGLE},
        {"text": [GOOGLE]},
        {"text": GOOGLE, "owner": GOOGLE * 10},
        {"text": f"# {GOOGLE}x\n# nothing\n"},
    ):
        reply = await safari.post("/phone/send", json=body)
        assert reply.status_code == 400 and reply.json()["error"]["message"]
        assert GOOGLE not in reply.text
    broken = await safari.post("/phone/send", content='{"text": "' + GOOGLE)
    assert broken.status_code == 400 and GOOGLE not in broken.text
    word = await safari.post(f"/phone/keys/{GOOGLE}/value")
    assert word.status_code == 400 and GOOGLE not in word.text
    huge = await safari.post("/phone/send", content=b"x" * (MAX_BODY + 1))
    assert huge.status_code == 400 and "too long" in huge.text
    assert "quotamesh" not in {record.name.split(".")[0] for record in caplog.records}


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example"},
        {"Origin": "http://testserver"},
        {"Origin": "null"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},
    ],
)
async def test_other_sites_cannot_use_the_open_page(safari, headers):
    for path in ("/phone/keys/1/value", "/phone/send"):
        reply = await safari.post(path, json={"text": GOOGLE}, headers=headers)
        assert reply.status_code == 403
    own = {"Origin": SITE, "Sec-Fetch-Site": "same-origin"}
    assert (await safari.post("/phone/keys/1/value", headers=own)).status_code == 200


async def test_guessing_the_link_closes_it(phone):
    url = link(phone)
    async with browser(phone) as client:
        for _ in range(MAX_WRONG - 1):
            assert (await client.get("/phone/open?t=wröng")).status_code == 401
        assert phone.view() is not None
        assert (await client.get("/phone/open")).status_code == 401  # no guess at all
        assert phone.view() is not None
        await client.get("/phone/open?t=wrong")
        assert phone.view() is None
        assert (await client.get(url)).status_code == 401


async def test_old_links_do_not_close_an_open_page(safari, phone):
    async with browser(phone) as other:
        for _ in range(MAX_WRONG + 2):
            await other.get("/phone/open?t=old")
    assert (await safari.get("/phone/keys")).status_code == 200


@pytest.mark.parametrize("clock", ["steady", "wall"])
async def test_the_page_ends_on_time(safari, phone, clock):
    assert (await safari.get("/phone/keys")).status_code == 200
    if clock == "steady":
        phone._deadline -= 601
    else:  # The laptop slept, so only the wall clock moved.
        phone._expires_at = datetime.now(UTC) - timedelta(seconds=1)
    assert (await safari.get("/phone")).status_code == 401
    assert (await safari.post("/phone/keys/1/value")).status_code == 401
    assert phone.view() is None


async def test_closing_or_a_new_code_ends_the_old_page(safari, phone):
    old = phone.open("testserver", 443)["url"]
    assert (await safari.get("/phone/keys")).status_code == 401
    phone.open("testserver", 443)
    async with browser(phone) as client:
        assert (await client.get(old)).status_code == 401
    phone.close()
    assert phone.view() is None
    with pytest.raises(NotFound):
        phone.qr_svg()


def test_the_qr_code_shows_the_waiting_link(phone):
    import segno

    opened = phone.open("192.168.1.20", 8790)
    assert opened["url"].startswith("https://192.168.1.20:8790/phone/open?t=")
    assert datetime.fromisoformat(opened["expires_at"]) > datetime.now(UTC)
    image = phone.qr_svg()
    assert "<svg" in image and "http://www.w3.org/2000/svg" in image
    path = re.search(r'stroke="#000[^>]*d="([^"]+)"|d="([^"]+)"[^>]*stroke="#000', image)
    expected = segno.make(opened["url"], error="m", micro=False).svg_inline(scale=6)
    assert (path.group(1) or path.group(2)) in expected
    assert opened["url"] not in image


def test_the_demo_shares_nothing(phone, tmp_path):
    phone.sharing.app.state.demo_folder = tmp_path
    with pytest.raises(LibraryError):
        phone.open("127.0.0.1", 8790)


async def test_the_page_is_static_and_strict(safari):
    page = await safari.get("/phone")
    for path in ("/phone", "/phone/static/phone.css", "/phone/static/phone.js", "/phone/keys"):
        reply = await safari.get(path)
        assert reply.status_code == 200
        assert reply.headers["cache-control"] == "no-store"
        assert reply.headers["referrer-policy"] == "no-referrer"
        assert reply.headers["x-content-type-options"] == "nosniff"
        policy = reply.headers["content-security-policy"]
        assert "default-src 'none'" in policy and "unsafe" not in policy
    assert CLAUDE not in page.text and "Yash" not in page.text
    assert " style=" not in page.text and "<script>" not in page.text
    for name in ("phone.html", "../../phone.py", "..%2F..%2Fphone.py", "nothing.js"):
        assert (await safari.get(f"/phone/static/{name}")).status_code == 404
    ui = Path(phone_module.__file__).parent / "ui" / "phone"
    script = (ui / "phone.js").read_text("utf-8")
    for unsafe in ("innerHTML", "outerHTML", "insertAdjacentHTML", "localStorage", "eval("):
        assert unsafe not in script


# --- A phone that stays connected -----------------------------------------------------------


@pytest.fixture
async def kept(safari):
    """A phone that scanned the code and asked to stay connected."""
    reply = await safari.post("/phone/keep", json={}, headers={"User-Agent": IPHONE})
    assert reply.status_code == 200 and reply.json() == {"kept": True}
    yield safari


def rows(phone):
    with phone.sharing.app.state.library.store.connection() as conn:
        return [dict(row) for row in conn.execute("SELECT * FROM paired_phones ORDER BY id")]


def seen(phone, days):
    """As if every phone was kept long ago and last used this many days ago."""
    with phone.sharing.app.state.library.store.connection() as conn:
        conn.execute("UPDATE paired_phones SET paired_at=?,seen_at=?", (days_ago(YEAR), days))


async def test_a_kept_phone_stays_when_the_code_is_gone(safari, phone, library):
    token = safari.cookies[COOKIE]
    before = phone.sharing.app.state.activity.count
    reply = await safari.post("/phone/keep", headers={"User-Agent": IPHONE})
    cookie = reply.headers["set-cookie"]
    for part in ("HttpOnly", "Secure", "SameSite=lax", "Path=/", f"Max-Age={90 * 86400}"):
        assert part in cookie
    assert phone.view() is None  # The visit and its code are over.
    assert phone.sharing.app.state.activity.count == before + 1
    [saved] = phone.phones()
    assert set(saved) == {"id", "name", "paired_at", "seen_at"} and saved["name"] == "iPhone"
    assert token not in str(rows(phone)) and token not in reply.text
    files = library.store.path.parent.glob("quotamesh.db*")
    assert not any(token.encode() in file.read_bytes() for file in files)

    phone.open("testserver", 443)
    phone.close()
    data = (await safari.get("/phone/keys")).json()
    assert data["seconds_left"] is None and len(data["keys"]) == 2
    assert (await safari.get("/phone")).status_code == 200
    assert (await safari.post("/phone/keys/1/value")).json()["value"] in {CLAUDE, SERPER}
    assert (await safari.post("/phone/send", json={"text": GOOGLE})).status_code == 201


async def test_a_kept_phone_leaves_a_new_code_for_another_phone(kept, phone):
    url = link(phone)
    again = await kept.get(url)
    assert (again.status_code, again.headers["location"]) == (303, "/phone")
    assert "set-cookie" not in again.headers
    assert (await kept.get("/phone/keys")).json()["seconds_left"] is None
    assert len(rows(phone)) == 1 and phone.view()["opened"] is False
    async with browser(phone) as other:
        assert (await other.get(url)).status_code == 303
        assert (await other.get("/phone/keys")).json()["seconds_left"] > 0
        assert (await kept.post("/phone/keep")).status_code == 200  # Not a second row,
        assert phone.view()["opened"] is True  # and the other visit goes on.
        assert (await kept.post("/phone/leave")).status_code == 200
        assert (await other.get("/phone/keys")).status_code == 200
    assert rows(phone) == []


async def test_a_lost_answer_does_not_matter(safari, phone):
    """The computer saved the phone, but the phone still has its short cookie."""
    short = safari.cookies[COOKIE]
    await safari.post("/phone/keep")
    async with browser(phone) as same:
        same.cookies.set(COOKIE, short, domain="testserver.local")
        first = await same.get("/phone/keys")
        assert f"Max-Age={90 * 86400}" in first.headers["set-cookie"]
        assert "set-cookie" not in (await same.get("/phone/keys")).headers
        assert f"Max-Age={90 * 86400}" in (await same.post("/phone/keep")).headers["set-cookie"]
    assert len(rows(phone)) == 1


@pytest.mark.parametrize("path", ["/phone/keep", "/phone/leave"])
async def test_only_the_page_itself_keeps_or_disconnects(safari, phone, path):
    for headers in ({"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "same-site"}):
        assert (await safari.post(path, headers=headers)).status_code == 403
    assert (await safari.get(path)).status_code == 405
    async with browser(phone) as stranger:
        assert (await stranger.post(path)).status_code == 401
        stranger.cookies.set(COOKIE, "guess", domain="testserver.local")
        assert (await stranger.post(path)).status_code == 401
    assert rows(phone) == [] and phone.view()["opened"] is True


async def test_a_phone_removed_on_the_computer_is_out_at_once(kept, phone):
    [saved] = phone.phones()
    phone.forget(saved["id"])
    assert phone.phones() == []
    with pytest.raises(NotFound):
        phone.forget(saved["id"])
    for method, path in (
        ("GET", "/phone"),
        ("GET", "/phone/keys"),
        ("POST", "/phone/keys/1/value"),
        ("POST", "/phone/send"),
        ("POST", "/phone/keep"),
        ("POST", "/phone/leave"),
    ):
        reply = await kept.request(method, path, json={"text": GOOGLE})
        assert reply.status_code == 401 and "set-cookie" not in reply.headers, path
    assert rows(phone) == []
    assert (await kept.get(link(phone))).status_code == 303  # A new code brings it back.
    assert (await kept.get("/phone/keys")).json()["seconds_left"] > 0


async def test_disconnecting_on_the_phone(kept, phone):
    before = phone.sharing.app.state.activity.count
    reply = await kept.post("/phone/leave")
    assert reply.status_code == 200 and "Max-Age=0" in reply.headers["set-cookie"]
    assert rows(phone) == [] and phone.sharing.app.state.activity.count == before + 1
    assert (await kept.get("/phone/keys")).status_code == 401


async def test_leaving_without_keeping_ends_the_visit(safari, phone):
    assert (await safari.post("/phone/leave")).status_code == 200
    assert phone.view() is None


async def test_the_cookie_is_renewed_once_a_day(kept, phone):
    await kept.get("/phone/keys")
    changes = phone.sharing.app.state.activity.count
    for days, renewed in ((0.9, False), (1.1, True), (KEPT_DAYS - 1, True)):
        seen(phone, days_ago(days))
        old = phone.phones()[0]["seen_at"]
        reply = await kept.get("/phone/keys")
        assert reply.status_code == 200
        assert (f"Max-Age={90 * 86400}" in reply.headers.get("set-cookie", "")) is renewed
        assert (phone.phones()[0]["seen_at"] > old) is renewed
        assert "set-cookie" not in (await kept.get("/phone/keys")).headers
    assert phone.sharing.app.state.activity.count == changes + 2


async def test_a_phone_not_used_for_long_is_disconnected(kept, phone):
    seen(phone, days_ago(KEPT_DAYS + 0.01))
    assert (await kept.get("/phone/keys")).status_code == 401
    assert phone.phones() == [] and rows(phone) == []


async def test_a_clock_that_was_ahead_keeps_nobody_longer(kept, phone):
    seen(phone, days_ago(-YEAR))
    assert phone.phones()[0]["seen_at"] <= utc_now()
    seen(phone, days_ago(-YEAR))
    assert "set-cookie" in (await kept.get("/phone/keys")).headers
    assert rows(phone)[0]["seen_at"] <= utc_now()


@pytest.mark.parametrize(
    ("agent", "name"),
    [
        (IPHONE, "iPhone"),
        ("Mozilla/5.0 (iPad; CPU OS 12_5 like Mac OS X)", "iPad"),
        ("Mozilla/5.0 (Linux; Android 16; Pixel 9) Chrome/140 Mobile", "Android phone"),
        ("<b>Something else</b>", "Phone"),
        ("", "Phone"),
    ],
)
async def test_the_name_comes_from_a_short_list(safari, phone, agent, name):
    await safari.post("/phone/keep", headers={"User-Agent": agent})
    assert phone.phones()[0]["name"] == name


async def test_only_so_many_phones(safari, phone, library):
    with library.store.connection() as conn:
        for number in range(MAX_PHONES):
            conn.execute(
                "INSERT INTO paired_phones(name,token,paired_at,seen_at) VALUES('iPhone',?,?,?)",
                (str(number), days_ago(YEAR), days_ago(5)),
            )
    full = await safari.post("/phone/keep")
    assert full.status_code == 400 and "Remove one" in full.json()["error"]["message"]
    assert (await safari.get("/phone/keys")).json()["seconds_left"] > 0  # The visit goes on.
    with library.store.connection() as conn:
        conn.execute("UPDATE paired_phones SET seen_at=? WHERE token='3'", (days_ago(100),))
    assert (await safari.post("/phone/keep")).status_code == 200  # In place of the unused one.
    assert len(phone.phones()) == MAX_PHONES


async def test_keeping_and_closing_at_the_same_moment(phone):
    """Either the phone is kept, or the page closed. Never both, never neither."""
    for _ in range(25):
        token = phone._spend(link(phone).split("t=")[1])[0]
        start = threading.Barrier(4)

        def together(action, start=start):
            start.wait()
            action()

        actions = [lambda token=token: phone._save_phone(token, "iPhone")] * 3 + [phone.close]
        threads = [threading.Thread(target=together, args=(action,)) for action in actions]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert phone.view() is None and len(rows(phone)) <= 1
        async with browser(phone) as client:
            client.cookies.set(COOKIE, token, domain="testserver.local")
            answer = await client.get("/phone/keys")
        assert answer.status_code == (200 if rows(phone) else 401)
        for row in rows(phone):
            phone.forget(row["id"])


async def test_a_phone_removed_while_it_sends_saves_nothing(kept, phone, library):
    async def slowly():
        yield b'{"text": '
        phone.forget(phone.phones()[0]["id"])
        yield json.dumps(f"GEMINI_API_KEY={GOOGLE}").encode() + b"}"

    before = len(library.all_keys())
    reply = await kept.post(
        "/phone/send", content=slowly(), headers={"Content-Type": "application/json"}
    )
    assert reply.status_code == 401 and len(library.all_keys()) == before


async def test_a_database_problem_leaves_the_visit_open(safari, phone, monkeypatch):
    def broken(conn):
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(phone, "_drop_old", broken)
    with pytest.raises(sqlite3.OperationalError):
        await safari.post("/phone/keep")
    monkeypatch.undo()
    assert (await safari.get("/phone/keys")).json()["seconds_left"] > 0
    assert (await safari.post("/phone/keep")).status_code == 200


async def test_a_wrong_cookie_costs_one_digest_and_one_lookup(kept, phone, library, monkeypatch):
    digests, queries = [], []
    real = phone._digest
    monkeypatch.setattr(phone, "_digest", lambda token: digests.append(token) or real(token))
    with library.store.connection() as conn:
        plan = conn.execute("EXPLAIN QUERY PLAN SELECT id FROM paired_phones WHERE token=?", ("x",))
        assert "USING" in plan.fetchone()["detail"]
        conn.set_trace_callback(queries.append)
        request = SimpleNamespace(cookies={COOKIE: "x" * 5000})
        assert phone._visitor(request) is None
        assert phone._visitor(SimpleNamespace(cookies={})) is None
        conn.set_trace_callback(None)
    assert len(digests) == 1 and len(queries) == 1


async def test_the_demo_keeps_no_phone(phone, tmp_path):
    phone.sharing.app.state.demo_folder = tmp_path
    async with browser(phone) as client:
        assert (await client.post("/phone/keep")).status_code == 401
    assert phone.phones() == []
