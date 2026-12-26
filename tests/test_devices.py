"""Two real computers' worth of QuotaMesh on 127.0.0.1: pairing, sync and refusals."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import ssl
import stat
import time

import httpx
import pytest
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from test_recognize import CLAUDE, GOOGLE

from quotamesh import devices, share
from quotamesh.app import create_app
from quotamesh.devices import Sharing
from quotamesh.library import LibraryError
from quotamesh.scan import read_pasted


def silent(request):
    pytest.fail("Nothing here may contact a provider")


def computer(folder, name):
    app = create_app(folder, httpx.MockTransport(silent), allow_test_host=True)
    app.state.sharing = Sharing(app, host="127.0.0.1", port=0, discovery=False)
    app.state.store.set_setting("device_name", name)
    return app.state.sharing


@pytest.fixture
async def pair_of(tmp_path):
    both = computer(tmp_path / "windows", "Laptop"), computer(tmp_path / "mac", "MacBook")
    yield both
    await asyncio.gather(*(one.close() for one in both))
    for one in both:
        one.store.close()


def add(sharing, text):
    sharing.library.add_pasted(read_pasted(text))


def values(sharing):
    with sharing.store.connection() as conn:
        rows = conn.execute("SELECT id FROM credentials WHERE deleted_at IS NULL").fetchall()
    return {sharing.store.reveal(row["id"]) for row in rows}


def device(sharing):
    (found,) = sharing.view()["devices"]
    return found


async def pair(first, second):
    shown = await first.open_pairing()
    return await second.join(f"127.0.0.1:{first.port}", shown["code"].lower())


async def stranger(sharing, path, **sent):
    """A raw request that skips the certificate check, as an attacker would."""
    async with httpx.AsyncClient(verify=False, trust_env=False) as client:
        return await client.post(f"https://127.0.0.1:{sharing.port}{path}", **sent)


async def test_pairing_brings_both_computers_to_the_same_keys(pair_of):
    laptop, mac = pair_of
    add(laptop, f"ANTHROPIC_API_KEY={CLAUDE}")
    add(mac, f"GEMINI_API_KEY={GOOGLE}")
    result = await pair(laptop, mac)
    assert result == {"name": "Laptop", "added": 1, "updated": 0, "removed": 0}
    assert values(laptop) == values(mac) == {CLAUDE, GOOGLE}
    assert device(laptop)["name"] == "MacBook" and device(mac)["name"] == "Laptop"
    for one in pair_of:
        seen = device(one)
        assert seen["online"] and seen["synced_at"] and seen["problem"] is None
        assert one.view()["pairing"] is None  # The code is spent.


async def test_changes_go_both_ways_and_nothing_repeats(pair_of):
    laptop, mac = pair_of
    await pair(laptop, mac)
    add(laptop, f"ANTHROPIC_API_KEY={CLAUDE}")
    # Either side can start it.
    assert (await laptop.sync())["synced"] == 1
    assert values(mac) == {CLAUDE}
    add(mac, f"GEMINI_API_KEY={GOOGLE}")
    assert (await laptop.sync())["added"] == 1
    assert values(laptop) == {CLAUDE, GOOGLE}
    again = await mac.sync()
    assert again == {"synced": 1, "failed": 0, "added": 0, "updated": 0, "removed": 0}
    # Removing it on one computer removes it on the other.
    with mac.store.connection() as conn:
        (row,) = conn.execute("SELECT id FROM credentials WHERE provider_id='gemini'").fetchall()
    mac.library.remove_key(row["id"])
    await mac.sync()
    assert values(laptop) == values(mac) == {CLAUDE}


async def test_the_background_loop_syncs_by_itself(pair_of, monkeypatch):
    monkeypatch.setattr(devices, "TICK", 0.05)
    laptop, mac = pair_of
    await pair(laptop, mac)
    running = asyncio.create_task(laptop.run())
    try:
        add(laptop, f"ANTHROPIC_API_KEY={CLAUDE}")
        for _ in range(100):
            if values(mac):
                break
            await asyncio.sleep(0.05)
        assert values(mac) == {CLAUDE}
    finally:
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)
    assert not laptop.on  # Stopping QuotaMesh closes the door.


async def test_the_door_opens_again_after_a_restart(pair_of, monkeypatch):
    monkeypatch.setattr(devices, "TICK", 0.05)
    laptop, _ = pair_of
    laptop.store.set_setting("sharing_on", "1")
    running = asyncio.create_task(laptop.run())
    for _ in range(100):
        if laptop.on:
            break
        await asyncio.sleep(0.05)
    assert laptop.on
    running.cancel()
    await asyncio.gather(running, return_exceptions=True)


async def test_five_wrong_codes_close_pairing(pair_of):
    laptop, mac = pair_of
    shown = await laptop.open_pairing()
    wrong = shown["code"]
    wrong = wrong[:-1] + ("A" if wrong[-1] != "A" else "B")
    for _ in range(devices.PAIRING_TRIES):
        with pytest.raises(LibraryError, match="code is not right"):
            await mac.join(f"127.0.0.1:{laptop.port}", wrong)
    assert laptop.view()["pairing"] is None
    with pytest.raises(LibraryError, match="no pairing code"):
        await mac.join(f"127.0.0.1:{laptop.port}", shown["code"])
    assert not laptop.view()["devices"] and not mac.view()["devices"]


async def test_a_code_works_once_and_expires(pair_of, tmp_path):
    laptop, mac = pair_of
    shown = await laptop.open_pairing()
    laptop._pairing.ends = time.monotonic() - 1
    assert laptop.view()["pairing"] is None
    with pytest.raises(LibraryError, match="no pairing code"):
        await mac.join(f"127.0.0.1:{laptop.port}", shown["code"])
    shown = await laptop.open_pairing()
    await mac.join(f"127.0.0.1:{laptop.port}", shown["code"])
    third = computer(tmp_path / "third", "Third")
    try:
        with pytest.raises(LibraryError, match="no pairing code"):
            await third.join(f"127.0.0.1:{laptop.port}", shown["code"])
    finally:
        await third.close()
        third.store.close()


async def test_someone_in_between_cannot_pair(pair_of, tmp_path, monkeypatch):
    """A computer that relays the pairing has another certificate, so the proof fails."""
    laptop, mac = pair_of
    relay = computer(tmp_path / "relay", "Laptop")
    await relay.switch(True)
    shown = await laptop.open_pairing()
    relayed = []

    async def pass_on(body, address):
        answer = await stranger(laptop, "/pair", json=body.model_dump())
        relayed.append(answer.status_code)
        return httpx_to_response(answer)

    monkeypatch.setattr(relay, "_accept", pass_on)
    try:
        with pytest.raises(LibraryError):
            await mac.join(f"127.0.0.1:{relay.port}", shown["code"])
    finally:
        await relay.close()
        relay.store.close()
    assert relayed == [403]
    assert not laptop.view()["devices"] and not mac.view()["devices"]


def httpx_to_response(answer):
    from fastapi.responses import Response

    return Response(answer.content, answer.status_code, media_type="application/json")


async def test_a_false_server_cannot_pretend_to_know_the_code(pair_of, monkeypatch):
    laptop, mac = pair_of
    shown = await laptop.open_pairing()
    # It accepts any proof, but it never saw the code.
    real = devices.pairing_key
    monkeypatch.setattr(devices, "pairing_key", lambda code, salt: real("WRONGWRONG22", salt))
    await laptop.open_pairing()
    monkeypatch.setattr(devices, "pairing_key", real)
    monkeypatch.setattr(
        laptop, "_accept", accept_anything(laptop, laptop._pairing.key, laptop._me())
    )
    with pytest.raises(LibraryError, match="could not prove"):
        await mac.join(f"127.0.0.1:{laptop.port}", shown["code"])
    assert not mac.view()["devices"]


def accept_anything(sharing, key, me):
    own_id, name, pem, own = me

    async def answer(body, address):
        _, joiner = devices.one_certificate(body.cert)
        token = "t" * 40
        sent = {"device_id": own_id, "name": name, "cert": pem, "token": token}
        sent["proof"] = devices.proof(key, b"accept", own, joiner, own_id, name, token)
        return sent

    return answer


async def test_a_computer_does_not_pair_with_itself(pair_of):
    laptop, _ = pair_of
    shown = await laptop.open_pairing()
    with pytest.raises(LibraryError, match="this computer"):
        await laptop.join(f"127.0.0.1:{laptop.port}", shown["code"])


async def test_unpairing_stops_the_other_computer(pair_of):
    laptop, mac = pair_of
    await pair(laptop, mac)
    await laptop.forget(device(laptop)["id"])
    add(mac, f"ANTHROPIC_API_KEY={CLAUDE}")
    assert (await mac.sync())["failed"] == 1
    assert device(mac)["problem"] == devices.UNPAIRED and not device(mac)["online"]
    assert values(laptop) == set()

    async def never(*args, **kwargs):
        pytest.fail("An unpaired computer is not contacted again")

    real, mac._post = mac._post, never
    assert (await mac.sync())["failed"] == 1
    mac._post = real
    # Pairing again repairs it without a second entry.
    await pair(laptop, mac)
    assert device(mac)["problem"] is None and values(laptop) == {CLAUDE}


async def test_a_computer_removed_during_its_request_gets_and_changes_nothing(pair_of):
    """A lost laptop could hold a request open, and end it after it was removed."""
    laptop, lost = pair_of
    await pair(laptop, lost)
    add(lost, f"ANTHROPIC_API_KEY={CLAUDE}")
    payload = share.snapshot(lost.library)
    body = json.dumps({"device_id": lost.device_id(), "payload": payload}).encode()
    head = (
        "POST /sync HTTP/1.1\r\nHost: laptop\r\nConnection: close\r\n"
        f"Authorization: Bearer {lost._token(lost._devices()[0])}\r\n"
        f"Content-Length: {len(body)}\r\n\r\n"
    )
    known, let_in = laptop._known, asyncio.Event()
    loop = asyncio.get_running_loop()

    def watched(header):
        found = known(header)
        loop.call_soon_threadsafe(let_in.set)
        return found

    laptop._known = watched
    trusting = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    trusting.check_hostname, trusting.verify_mode = False, ssl.CERT_NONE
    reader, writer = await asyncio.open_connection("127.0.0.1", laptop.port, ssl=trusting)
    writer.write(head.encode() + body[:5])
    await asyncio.wait_for(let_in.wait(), 10)
    await laptop.forget(device(laptop)["id"])
    add(laptop, f"GEMINI_API_KEY={GOOGLE}")
    writer.write(body[5:])
    answer = await asyncio.wait_for(reader.read(), 10)
    writer.close()
    assert answer.startswith(b"HTTP/1.1 401") and GOOGLE.encode() not in answer
    assert values(laptop) == {GOOGLE}


async def test_a_sync_that_waited_sends_nothing_to_a_removed_computer(pair_of):
    laptop, lost = pair_of
    await pair(laptop, lost)
    real, sent = laptop._post, []
    started, go = asyncio.Event(), asyncio.Event()

    async def slow(*args):
        sent.append(args)
        started.set()
        await go.wait()
        return await real(*args)

    laptop._post = slow
    first = asyncio.create_task(laptop.sync())
    await asyncio.wait_for(started.wait(), 10)
    waiting = asyncio.create_task(laptop._sync_one(laptop._devices()[0]))
    await asyncio.sleep(0)  # It now waits for the first one to end.
    await laptop.forget(device(laptop)["id"])
    add(laptop, f"GEMINI_API_KEY={GOOGLE}")
    go.set()
    assert (await first)["failed"] == 1 and await waiting is None
    assert len(sent) == 1 and values(lost) == set()


async def test_another_certificate_gets_no_token(pair_of):
    """After pairing, a computer at the same address with another certificate learns nothing."""
    laptop, mac = pair_of
    await pair(laptop, mac)
    asked = []
    port = laptop.port
    await laptop.close()
    (laptop.store.data_dir / devices.CERT_FILE).unlink()
    laptop._wanted_port = port
    laptop._known = lambda header: asked.append(header)
    await laptop.switch(True)
    assert (await mac.sync())["failed"] == 1
    assert asked == [] and device(mac)["problem"] == devices.OTHER_CERT


async def test_strangers_get_nothing(pair_of):
    laptop, mac = pair_of
    add(laptop, f"ANTHROPIC_API_KEY={CLAUDE}")
    await pair(laptop, mac)
    body = {"device_id": mac.device_id(), "payload": {}}
    for headers in ({}, {"Authorization": "Bearer nope"}, {"Authorization": "Basic x"}):
        refused = await stranger(laptop, "/sync", json=body, headers=headers)
        assert refused.status_code == 401 and CLAUDE not in refused.text
    # A paired computer cannot speak for another one, and a bad payload changes nothing.
    token = {"Authorization": f"Bearer {mac._token(mac._devices()[0])}"}
    for bad in ({"device_id": "0" * 32, "payload": {}}, body, [], {"payload": 1}):
        refused = await stranger(laptop, "/sync", json=bad, headers=token)
        assert refused.status_code == 400 and CLAUDE not in refused.text
    assert values(laptop) == {CLAUDE}
    for path in ("/", "/api/state", "/docs", "/openapi.json"):
        assert (await stranger(laptop, path)).status_code == 404
    bad = await stranger(laptop, "/pair", json={"proof": "do-not-repeat-me"})
    assert bad.status_code == 400 and "do-not-repeat-me" not in bad.text


async def test_quick_visits_do_not_use_up_the_connections(pair_of):
    laptop, _ = pair_of
    await laptop.switch(True)
    for _ in range(devices.MAX_PER_ADDRESS * 3):
        assert (await stranger(laptop, "/")).status_code == 404


async def test_only_the_persons_own_networks_reach_the_door(pair_of):
    laptop, _ = pair_of
    internet = ("8.8.8.8", "2001:4860:4860::8888", "::ffff:8.8.8.8", "203.0.113.9", "nonsense")
    own = ("192.168.1.7", "::ffff:192.168.1.7", "100.100.1.2", "fe80::1%en0")
    for address in internet + own:
        transport = httpx.ASGITransport(app=laptop.door, client=(address, 5000))
        async with httpx.AsyncClient(transport=transport, base_url="https://door") as client:
            answer = await client.post("/sync", json={})
        assert answer.status_code == (401 if address in own else 403), address


async def test_large_bodies_are_refused(pair_of):
    laptop, mac = pair_of
    await pair(laptop, mac)
    token = {"Authorization": f"Bearer {mac._token(mac._devices()[0])}"}
    claimed = token | {"Content-Length": str(devices.MAX_SYNC + 1)}

    async def chunks():
        for _ in range(17):
            yield b" " * 1024 * 1024

    transport = httpx.ASGITransport(app=laptop.door)
    async with httpx.AsyncClient(transport=transport, base_url="https://door") as client:
        assert (await client.post("/sync", headers=claimed)).status_code == 413
        assert (await client.post("/sync", headers=token, content=chunks())).status_code == 413


async def test_strangers_cannot_collect_open_connections(pair_of, monkeypatch):
    monkeypatch.setattr(devices, "MAX_PER_ADDRESS", 4)
    monkeypatch.setattr(devices, "HANDSHAKE_SECONDS", 0.5)
    laptop, mac = pair_of
    await laptop.switch(True)
    idle = [await asyncio.open_connection("127.0.0.1", laptop.port) for _ in range(12)]
    # The ones over the limit are closed at once, the silent ones when the handshake takes too long.
    ended = [asyncio.wait_for(reader.read(), 5) for reader, _ in idle]
    replies = await asyncio.gather(*ended, return_exceptions=True)
    assert all(reply == b"" or isinstance(reply, ConnectionError) for reply in replies)
    for _, writer in idle:
        writer.close()
    assert (await pair(laptop, mac))["name"] == "Laptop"  # And there is room again.


async def test_a_connection_without_a_request_is_closed(pair_of, monkeypatch):
    monkeypatch.setattr(devices, "FIRST_REQUEST_SECONDS", 0.2)
    laptop, _ = pair_of
    await laptop.switch(True)
    anyone = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    anyone.check_hostname, anyone.verify_mode = False, ssl.CERT_NONE
    reader, writer = await asyncio.open_connection("127.0.0.1", laptop.port, ssl=anyone)
    assert await asyncio.wait_for(reader.read(), 5) == b""
    writer.close()


async def test_nothing_secret_is_readable_on_disk(pair_of):
    laptop, mac = pair_of
    await pair(laptop, mac)
    folder = laptop.store.data_dir
    key = (folder / devices.KEY_FILE).read_bytes()
    assert b"ENCRYPTED PRIVATE KEY" in key
    with pytest.raises(TypeError):
        load_pem_private_key(key, None)
    if os.name != "nt":
        for name in (devices.KEY_FILE, devices.CERT_FILE):
            assert stat.S_IMODE((folder / name).stat().st_mode) == 0o600
    (row,) = laptop._devices()
    token, password = laptop._token(row), laptop.certificate()[1]
    stored = b"".join(path.read_bytes() for path in folder.iterdir() if path.is_file())
    assert token.encode() not in stored and password.encode() not in stored
    assert token not in json.dumps(laptop.view())
    # The certificate stays the same, or every paired computer would have to pair again.
    assert laptop.certificate() == laptop.certificate()


async def test_a_busy_port_is_said_plainly(tmp_path):
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]
        laptop = computer(tmp_path / "data", "Laptop")
        laptop._wanted_port = port
        with pytest.raises(LibraryError, match=f"Port {port} is busy"):
            await laptop.switch(True)
        view = laptop.view()
        assert not view["on"] and "busy" in view["problem"]
    await laptop.switch(True)
    assert laptop.view()["on"] and laptop.view()["problem"] is None
    await laptop.switch(False)
    view = laptop.view()
    assert not view["on"] and view["pairing"] is None and view["addresses"] == []
    laptop.store.close()


async def test_an_absent_computer_is_quietly_offline(pair_of):
    laptop, mac = pair_of
    await pair(laptop, mac)
    await laptop.switch(False)
    assert (await mac.sync())["failed"] == 1
    assert device(mac)["online"] is False and device(mac)["problem"] is None
    with pytest.raises(LibraryError, match="Turn on sharing"):
        await laptop.sync()


async def test_broadcasts_are_only_hints(pair_of):
    laptop, mac = pair_of
    await laptop.switch(True)

    def said(**changes):
        message = {"app": "quotamesh", "v": 1, "id": "ab" * 16, "port": 8790}
        return json.dumps(message | changes).encode()

    for junk in (
        b"",
        b"{",
        b"[]",
        b"7",
        b"[" * 500,
        b"x" * 2000,
        said(id="short", name="A"),
        said(port="8790", name="A"),
        said(port=True, name="A"),
        said(port=0, name="A"),
        said(app="other", name="A"),
        said(id=laptop.device_id(), name="Me"),
    ):
        laptop.hear(junk, "192.168.1.9")
    laptop.hear(said(name="Far away"), "8.8.8.8")
    assert laptop.view()["nearby"] == [] and not laptop._heard
    laptop.hear(said(), "192.168.1.9")
    assert laptop.view()["nearby"] == []  # It has no pairing code open.
    laptop.hear(said(name="Mac"), "192.168.1.9")
    assert laptop.view()["nearby"] == [{"name": "Mac", "address": "192.168.1.9:8790"}]
    laptop._heard["ab" * 16].at -= devices.HEARD_SECONDS
    assert laptop.view()["nearby"] == []
    for number in range(200):
        laptop.hear(said(id=f"{number:032x}", name="Many"), "192.168.1.9")
    assert len(laptop._heard) == devices.MAX_HEARD
    # A false hint for a paired computer does not stop the sync with the real one.
    await pair(laptop, mac)
    laptop.hear(said(id=mac.device_id(), port=1), "127.0.0.1")
    assert (await laptop.sync())["synced"] == 1


async def test_a_broadcast_arrives_at_the_open_door(pair_of):
    laptop, _ = pair_of
    laptop.discovery = True
    shown = await laptop.open_pairing()
    message = {"app": "quotamesh", "v": 1, "id": "cd" * 16, "port": 8790, "name": "Mac"}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as other:
        other.sendto(json.dumps(message).encode(), ("127.0.0.1", laptop.port))
    for _ in range(100):
        if laptop.view()["nearby"]:
            break
        await asyncio.sleep(0.02)
    assert laptop.view()["nearby"] == [{"name": "Mac", "address": "127.0.0.1:8790"}]
    # What this computer says never has the code, and has its name only while pairing is open.
    said = []
    laptop._broadcast.close()
    laptop._broadcast = type(
        "Fake", (), {"sendto": lambda _, data, to: said.append(data), "close": lambda _: None}
    )()
    laptop._announce()
    await laptop.close_pairing()
    laptop._announce()
    assert json.loads(said[0])["name"] == "Laptop" and "name" not in json.loads(said[-1])
    assert not any(shown["code"].encode() in data for data in said)


async def test_odd_addresses_are_refused(pair_of):
    laptop, _ = pair_of
    odd = ("", "https://192.168.1.2", "192.168.1.2:99999", "a b", "me@host", "192.168.1.2/x")
    for address in odd:
        with pytest.raises(LibraryError, match="address"):
            await laptop.join(address, "ABCD-EFGH-JKLM")
    assert not laptop.on


async def test_internet_addresses_and_short_codes_are_refused(pair_of, monkeypatch):
    laptop, _ = pair_of
    with pytest.raises(LibraryError, match="12 letters"):
        await laptop.join("127.0.0.1", "ABCD")
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a: [(0, 0, 0, "", ("8.8.8.8", 8790))])
    with pytest.raises(LibraryError, match="internet"):
        await laptop.join("example.com", "ABCD-EFGH-JKLM")
    assert not laptop.on


async def test_the_demo_shares_nothing(pair_of, tmp_path):
    laptop, _ = pair_of
    laptop.app.state.demo_folder = tmp_path
    for attempt in (
        laptop.switch(True),
        laptop.rename("X"),
        laptop.open_pairing(),
        laptop.close_pairing(),
        laptop.join("127.0.0.1", "ABCD-EFGH-JKLM"),
        laptop.sync(),
        laptop.forget(1),
    ):
        with pytest.raises(LibraryError, match="demo"):
            await attempt
    assert laptop.view()["on"] is False


async def test_renaming_this_computer(pair_of):
    laptop, _ = pair_of
    await laptop.rename("  Work laptop ")
    assert laptop.view()["name"] == "Work laptop"
    with pytest.raises(LibraryError):
        await laptop.rename("   ")


def test_codes_are_easy_to_read_and_long_enough():
    codes = {devices.new_code() for _ in range(200)}
    assert len(codes) == 200 and len(set(devices.ALPHABET)) == 32
    for code in codes:
        assert len(code) == 14 and not set(code) & set("IO01")
        assert len(devices.plain_code(code.lower())) == devices.CODE_LENGTH
