"""The short-lived page a phone opens from a QR code. Synthetic keys only."""

from __future__ import annotations

import logging
import re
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
from quotamesh.phone import COOKIE, MAX_BODY, MAX_WRONG, Phone
from quotamesh.scan import read_pasted
from quotamesh.store import Store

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
        for part in ("HttpOnly", "Secure", "SameSite=strict", "Path=/", f"{COOKIE}="):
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
