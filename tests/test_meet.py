"""Pairing by comparing a number: two real computers' worth of QuotaMesh, and what can go wrong."""

from __future__ import annotations

import asyncio
import json
import secrets
import time

import httpx
import pytest
from test_devices import add, computer, device, stranger, values
from test_recognize import CLAUDE, GOOGLE
from test_share_api import PASS, FakeShell, new_app, signed_in

from quotamesh import devices
from quotamesh.library import LibraryError


@pytest.fixture
async def both(tmp_path, monkeypatch):
    monkeypatch.setattr(devices, "POLL_SECONDS", 0.05)
    pair = computer(tmp_path / "windows", "Laptop"), computer(tmp_path / "mac", "MacBook")
    yield pair
    await asyncio.gather(*(one.close() for one in pair))
    for one in pair:
        one.store.close()


def place(sharing):
    return f"127.0.0.1:{sharing.port}"


async def until(true, seconds=8):
    ends = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < ends, "It did not happen in time"
        await asyncio.sleep(0.02)


def meeting(sharing):
    return sharing.view()["meeting"]


def met(sharing):
    return sharing.view()["met"]


def nothing_saved(*all_of_them):
    return not any(one._devices() for one in all_of_them)


def by_id(both):
    """The computer whose request counts when both ask, and the other one."""
    return sorted(both, key=lambda one: one.device_id())


async def windows_open(*all_of_them):
    for one in all_of_them:
        await one.open_pairing()


async def ask(sharing, **changes):
    """Step 1, as another computer would send it. Returns the answer and what was sent."""
    own_id, name, pem, own = changes.pop("me")
    nonce, port = secrets.token_bytes(32), changes.pop("port", 8790)
    server = sharing._me()[3]
    sent = {"device_id": own_id, "name": name, "cert": pem, "port": port}
    sent["commit"] = devices.commitment(server, own, own_id, name, port, nonce)
    body = json.dumps(sent | changes)  # Unlike httpx, this can say half of a character.
    sent = {"content": body, "headers": {"Content-Type": "application/json"}}
    return await stranger(sharing, "/pair/ask", **sent), nonce.hex()


async def step(sharing, name, **body):
    return await stranger(sharing, f"/pair/{name}", json=body)


def code(answer):
    return answer.json()["error"]["code"]


async def test_two_people_compare_a_number_and_both_have_the_same_keys(both):
    laptop, mac = both
    add(laptop, f"ANTHROPIC_API_KEY={CLAUDE}")
    add(mac, f"GEMINI_API_KEY={GOOGLE}")
    await windows_open(*both)
    told = []
    laptop._changed = lambda: told.append("laptop")
    mac._changed = lambda: told.append("mac")
    shown = await laptop.meet(place(mac))
    assert shown == meeting(laptop) and shown["name"] == "MacBook" and not shown["confirmed"]
    assert meeting(mac) | {"expires_at": ""} == shown | {"name": "Laptop", "expires_at": ""}
    assert len(shown["number"]) == 7 and shown["number"].replace(" ", "").isdigit()
    assert told == ["laptop", "mac"] or told == ["mac", "laptop"]  # Both dashboards, at once.
    # One yes is not enough, whichever it is.
    assert (await laptop.confirm(shown["number"]))["confirmed"]
    await asyncio.sleep(0.4)
    assert nothing_saved(*both) and meeting(mac)["confirmed"] is False
    assert values(laptop) == {CLAUDE} and values(mac) == {GOOGLE}
    await mac.confirm(shown["number"].replace(" ", ""))
    await until(lambda: values(laptop) == values(mac) == {CLAUDE, GOOGLE})
    assert met(laptop) == {"ok": True, "name": "MacBook", "text": "Paired with MacBook."}
    assert met(mac) == {"ok": True, "name": "Laptop", "text": "Paired with Laptop."}
    for one in both:
        seen = one.view()
        assert seen["meeting"] is None and seen["pairing"] is None
        assert device(one)["online"] and device(one)["problem"] is None
    # It is a normal pairing from here on, in both directions.
    assert (await mac.sync())["synced"] == (await laptop.sync())["synced"] == 1


async def test_the_other_person_can_say_yes_first(both):
    laptop, mac = both
    await windows_open(*both)
    shown = await laptop.meet(place(mac))
    await mac.confirm(shown["number"])
    await asyncio.sleep(0.2)
    assert nothing_saved(*both) and meeting(laptop)["confirmed"] is False
    await laptop.confirm(shown["number"])
    await laptop.confirm(shown["number"])  # A second press changes nothing.
    await until(lambda: met(laptop) and met(mac))
    assert device(laptop)["name"] == "MacBook" and device(mac)["name"] == "Laptop"


async def test_pairing_again_replaces_and_the_code_still_works(both):
    laptop, mac = both
    for asker, other in (both, both[::-1]):
        await windows_open(*both)
        shown = await asker.meet(place(other))
        await asker.confirm(shown["number"])
        await other.confirm(shown["number"])
        await until(lambda: met(laptop) and met(mac))
        assert (await laptop.sync())["synced"] == (await mac.sync())["synced"] == 1
        assert len(laptop._devices()) == len(mac._devices()) == 1
    # The code ends a meeting that runs, and closes the windows on both computers.
    shown = await laptop.open_pairing()
    await mac.open_pairing()
    await mac.meet(place(laptop))
    await mac.join(place(laptop), shown["code"])
    for one in both:
        assert meeting(one) is met(one) is one.view()["pairing"] is None


async def test_somebody_in_between_cannot_show_the_same_number(both, tmp_path):
    """They answer in the Mac's place, ask the Mac in the laptop's place, and use the right names.

    They need a certificate of their own on both sides, and have to bind themselves before they
    see the values that decide the two numbers.
    """
    laptop, mac = both
    add(laptop, f"ANTHROPIC_API_KEY={CLAUDE}")
    add(mac, f"GEMINI_API_KEY={GOOGLE}")
    relay = computer(tmp_path / "relay", "MacBook")
    await windows_open(laptop, mac, relay)
    own_id, _, *rest = relay._me()
    answer, nonce = await ask(mac, me=(own_id, "Laptop", *rest), port=laptop.port)
    to_mac, real = answer.json(), relay._asked

    def reuse_the_macs_value(body, address):
        told = json.loads(real(body, address).body)
        relay._meeting.nonce = bytes.fromhex(to_mac["nonce"])
        return relay._private(told | {"nonce": to_mac["nonce"]})

    relay._asked = reuse_the_macs_value
    try:
        shown = await laptop.meet(place(relay))  # The person presses "MacBook".
        assert (await step(mac, "show", ask_id=to_mac["ask_id"], nonce=nonce)).status_code == 200
        # Everything looks right, except for the one thing that nobody in between can choose.
        assert shown["name"] == "MacBook" and meeting(mac)["name"] == "Laptop"
        assert shown["number"] == meeting(relay)["number"] != meeting(mac)["number"]
        # So the person at the Mac says no, and the laptop's yes gives nobody anything there.
        await laptop.confirm(shown["number"])
        await mac.decline()
        finish = await step(mac, "finish", ask_id=to_mac["ask_id"])
        assert (finish.status_code, code(finish)) == (403, "declined")
        await laptop.decline()
        assert nothing_saved(laptop, mac, relay) and values(relay) == set()
    finally:
        await relay.close()
        relay.store.close()
    assert values(laptop) == {CLAUDE} and values(mac) == {GOOGLE}


async def test_passing_the_request_on_unchanged_fails(both, tmp_path):
    """The request is bound to the certificate that the asker saw, which is another one."""
    laptop, mac = both
    relay = computer(tmp_path / "relay", "MacBook")
    await windows_open(laptop, mac, relay)
    real, passed = relay._asked, {}

    def keep(body, address):
        passed["ask"] = body.model_dump()
        return real(body, address)

    real_show = relay._shown

    def keep_show(body):
        passed["nonce"] = body.nonce
        return real_show(body)

    relay._asked, relay._shown = keep, keep_show
    try:
        await laptop.meet(place(relay))
        answer = await stranger(mac, "/pair/ask", json=passed["ask"])
        refused = await step(mac, "show", ask_id=answer.json()["ask_id"], nonce=passed["nonce"])
        assert (refused.status_code, code(refused)) == (403, "refused")
    finally:
        await relay.close()
        relay.store.close()
    assert meeting(mac) is None and nothing_saved(laptop, mac)


def test_the_number_covers_everything_both_sides_know():
    asker, server = (b"a" * 32, "1" * 32, "A", 1, b"x" * 32), (b"b" * 32, "2" * 32, "B", 2, b"y")
    numbers = {devices.meeting_number(asker, server), devices.meeting_number(server, asker)}
    commits = {devices.commitment(b"s", *asker)}
    for at, other in enumerate((b"c" * 32, "3" * 32, "C", 3, b"z" * 32)):
        changed = (*asker[:at], other, *asker[at + 1 :])
        numbers.add(devices.meeting_number(changed, server))
        numbers.add(devices.meeting_number(asker, (*server[:at], other, *server[at + 1 :])))
        commits.add(devices.commitment(b"s", *changed))
    commits.add(devices.commitment(b"t", *asker))
    assert len(numbers) == 12 and len(commits) == 7
    # Moving a letter from one part to the next is another number too.
    assert devices.framed("ab", "c") != devices.framed("a", "bc")


async def test_a_wrong_commitment_ends_the_meeting(both, tmp_path):
    laptop, mac = both
    await mac.open_pairing()
    answer, nonce = await ask(mac, me=laptop._me())
    ask_id = answer.json()["ask_id"]
    wrong = await step(mac, "show", ask_id=ask_id, nonce=secrets.token_hex(32))
    assert (wrong.status_code, code(wrong)) == (403, "refused")
    # There is no second try, not even with the right value.
    assert (await step(mac, "show", ask_id=ask_id, nonce=nonce)).status_code == 403
    assert meeting(mac) is met(mac) is None and nothing_saved(mac)


async def test_steps_work_once_and_in_order(both):
    laptop, mac = both
    await mac.open_pairing()
    # The last step before the number was shown.
    answer, nonce = await ask(mac, me=laptop._me())
    ask_id = answer.json()["ask_id"]
    assert (await step(mac, "finish", ask_id=ask_id)).status_code == 403
    assert (await step(mac, "show", ask_id=ask_id, nonce=nonce)).status_code == 403
    # Showing the value twice, after the person here said yes.
    answer, nonce = await ask(mac, me=laptop._me())
    ask_id = answer.json()["ask_id"]
    assert (await step(mac, "show", ask_id=ask_id, nonce=nonce)).status_code == 200
    await mac.confirm(meeting(mac)["number"])
    assert (await step(mac, "show", ask_id=ask_id, nonce=nonce)).status_code == 403
    assert (await step(mac, "finish", ask_id=ask_id)).status_code == 403
    assert meeting(mac) is None and met(mac)["ok"] is False and nothing_saved(mac)
    # Without the secret of the meeting nothing happens to it.
    answer, nonce = await ask(mac, me=laptop._me())
    assert (await step(mac, "show", ask_id=answer.json()["ask_id"], nonce=nonce)).is_success
    await mac.confirm(meeting(mac)["number"])
    guess = secrets.token_urlsafe(32)
    assert (await step(mac, "show", ask_id=guess, nonce=nonce)).status_code == 403
    assert (await step(mac, "finish", ask_id=guess)).status_code == 403
    assert (await step(mac, "cancel", ask_id=guess)).status_code == 200
    assert meeting(mac)["confirmed"] and nothing_saved(mac)


async def test_the_side_that_was_asked_has_no_steps_to_take_at_the_other_door(both):
    laptop, mac = both
    await windows_open(*both)
    shown = await laptop.meet(place(mac))
    ask_id = laptop._meeting.ask_id
    await laptop.confirm(shown["number"])
    # The laptop's person said yes, but it fetches the token and does not give one away.
    assert (await step(laptop, "finish", ask_id=ask_id)).status_code == 403
    assert (await step(laptop, "show", ask_id=ask_id, nonce="0" * 64)).status_code == 403
    assert nothing_saved(*both) and meeting(laptop)["confirmed"]


async def test_nobody_can_ask_without_an_open_window(both, monkeypatch):
    laptop, mac = both
    await mac.switch(True)
    monkeypatch.setattr(devices, "one_certificate", lambda pem: pytest.fail("Too much work"))
    sent = {"device_id": "ab" * 16, "name": "X", "cert": "x", "port": 1, "commit": "0" * 64}
    refused = await stranger(mac, "/pair/ask", json=sent)
    assert (refused.status_code, code(refused)) == (403, "pairing_closed")
    monkeypatch.undo()
    with pytest.raises(LibraryError, match="Press Connect a computer on the other"):
        await laptop.meet(place(mac))
    mac_open = await mac.open_pairing()
    mac._pairing.ends = time.monotonic() - 1
    with pytest.raises(LibraryError, match="Press Connect a computer on the other"):
        await laptop.meet(place(mac))
    assert mac_open["code"] and meeting(mac) is None


async def test_requests_with_odd_values_are_refused(both):
    laptop, mac = both
    await mac.open_pairing()
    me = laptop._me()
    odd = (
        {"cert": "x"},
        {"cert": "é"},
        {"port": 0},
        {"commit": "1"},
        {"name": ""},
        {"name": "\ud800"},
    )
    for changes in (*odd, {"device_id": "short"}):
        refused, _ = await ask(mac, me=me, **changes)
        assert refused.status_code == 400, changes
    for changes in ({"device_id": mac.device_id()}, {"cert": mac._me()[2]}):
        refused, _ = await ask(mac, me=me, **changes)
        assert (refused.status_code, code(refused)) == (409, "same_device")
    large, _ = await ask(mac, me=me, name="x" * devices.MAX_PAIR)
    assert large.status_code == 413
    assert mac._pairing.meetings == 0 and mac._meeting is None


async def test_a_second_computer_that_asks_has_to_wait(both, tmp_path):
    laptop, mac = both
    third = computer(tmp_path / "third", "Third")
    await windows_open(*both)
    try:
        shown = await laptop.meet(place(mac))
        with pytest.raises(LibraryError, match="busy"):
            await third.meet(place(mac))
        assert meeting(mac)["number"] == shown["number"] and meeting(third) is met(third) is None
        await laptop.confirm(shown["number"])
        await mac.confirm(shown["number"])
        await until(lambda: met(laptop) and met(mac))
        assert device(mac)["name"] == "Laptop" and nothing_saved(third)
    finally:
        await third.close()
        third.store.close()


async def test_a_stranger_cannot_hold_the_place_or_ask_for_ever(both, monkeypatch):
    laptop, mac = both
    await windows_open(*both)
    # Somebody asks first and then says nothing. No number is shown, and the place is free again.
    monkeypatch.setattr(devices, "ASK_SECONDS", 0.3)
    held, _ = await ask(mac, me=("00" * 16, "Laptop", *laptop._me()[2:]))
    assert held.status_code == 200 and meeting(mac) is None
    await until(lambda: mac._meeting is None)
    monkeypatch.setattr(devices, "ASK_SECONDS", 10)
    assert met(mac) is None
    # A silent one also gives way to the name that the person here presses.
    held, _ = await ask(mac, me=("00" * 16, "Laptop", *laptop._me()[2:]))
    assert held.status_code == 200
    assert (await mac.meet(place(laptop)))["name"] == "Laptop"
    await mac.decline()
    # After five in one window it closes, and the person is told why.
    while mac.view()["pairing"]:
        answer, _ = await ask(mac, me=laptop._me())
        assert answer.status_code == 200
        await step(mac, "cancel", ask_id=answer.json()["ask_id"])
    refused, _ = await ask(mac, me=laptop._me())
    assert (refused.status_code, code(refused)) == (403, "pairing_closed")
    assert met(mac)["ok"] is False and "too many tries" in met(mac)["text"]


async def test_five_numbers_close_the_window(both):
    laptop, mac = both
    await windows_open(*both)
    for _ in range(devices.MEETINGS):
        await laptop.meet(place(mac))
        await mac.decline()
        await until(lambda: meeting(laptop) is None)
    for one in both:
        assert one.view()["pairing"] is None and "too many tries" in met(one)["text"]
    await mac.open_pairing()  # Pressing the button again starts over.
    assert met(mac) is None and mac.view()["pairing"]


async def slow(sharing, path, seconds, monkeypatch):
    real = sharing._post

    async def post(address, port, pem, to, *rest):
        if to == path:
            await asyncio.sleep(seconds)
        return await real(address, port, pem, to, *rest)

    monkeypatch.setattr(sharing, "_post", post)


@pytest.mark.parametrize("late", ["nobody", "lower", "higher"])
async def test_both_people_press_at_the_same_moment(both, monkeypatch, late):
    lower, higher = by_id(both)
    await windows_open(*both)
    # Hold one request back until the other one arrived, so each order is tried.
    if late != "nobody":
        await slow(lower if late == "lower" else higher, "/pair/ask", 0.4, monkeypatch)
    shown = await asyncio.gather(lower.meet(place(higher)), higher.meet(place(lower)))
    assert shown[0]["number"] == shown[1]["number"] == meeting(lower)["number"]
    assert [one._meeting.asked_here for one in (lower, higher)].count(True) == 1
    if late != "nobody":  # Both were asking for sure, so the rule decided, in either order.
        assert lower._meeting.asked_here
    for one in both:
        await one.confirm(shown[0]["number"])
    await until(lambda: met(lower) and met(higher))
    assert met(lower)["ok"] and met(higher)["ok"]
    assert (await lower.sync())["synced"] == (await higher.sync())["synced"] == 1


async def test_pressing_a_name_that_already_asked_shows_that_number(both):
    laptop, mac = both
    await windows_open(*both)
    shown = await laptop.meet(place(mac))
    assert (await mac.meet(place(laptop)))["number"] == shown["number"]
    assert (await laptop.meet(place(mac)))["number"] == shown["number"]
    with pytest.raises(LibraryError, match="Finish or cancel"):
        await mac.meet("127.0.0.1:9")


@pytest.mark.parametrize("who", ["asker", "asked"])
@pytest.mark.parametrize("confirmed", [False, True])
async def test_one_no_ends_it_for_both(both, who, confirmed):
    asker, asked = both
    await windows_open(*both)
    shown = await asker.meet(place(asked))
    no, other = (asker, asked) if who == "asker" else (asked, asker)
    if confirmed:
        await other.confirm(shown["number"])
        await asyncio.sleep(0.1)
    await no.decline()
    assert met(no) == {"ok": False, "name": meeting_name(no), "text": devices.STOPPED}
    await until(lambda: met(other))
    assert met(other)["ok"] is False and met(other)["text"] == devices.SAID_NO
    await no.decline()  # Nothing left to end.
    with pytest.raises(LibraryError, match="no number"):
        await other.confirm(shown["number"])
    assert nothing_saved(*both)
    # The windows stay open for another try.
    again = await asker.meet(place(asked))
    assert met(asker) is met(asked) is None and meeting(asked)["number"] == again["number"]


def meeting_name(sharing):
    return {"Laptop": "MacBook", "MacBook": "Laptop"}[sharing.view()["name"]]


async def test_a_no_is_heard_even_when_it_cannot_be_sent(both, monkeypatch):
    """A firewall may let only one direction through."""
    laptop, mac = both
    await windows_open(*both)

    async def blocked(*args):
        raise httpx.ConnectError("blocked")

    monkeypatch.setattr(mac, "_post", blocked)
    shown = await laptop.meet(place(mac))
    await laptop.confirm(shown["number"])
    await mac.decline()
    await until(lambda: met(laptop))
    assert met(laptop)["text"] == devices.SAID_NO and nothing_saved(*both)


async def test_only_the_number_on_the_screen_can_be_confirmed(both):
    laptop, mac = both
    await windows_open(*both)
    with pytest.raises(LibraryError, match="no number"):
        await laptop.confirm("123 456")
    first = await laptop.meet(place(mac))
    await laptop.decline()
    await until(lambda: meeting(mac) is None)
    second = await laptop.meet(place(mac))
    wrong = first["number"] if first["number"] != second["number"] else "x"
    with pytest.raises(LibraryError, match="another number"):
        await laptop.confirm(wrong)
    assert meeting(laptop)["confirmed"] is False


async def test_closing_the_window_ends_the_meeting(both):
    laptop, mac = both
    for end in (mac.close_pairing, mac.open_pairing, lambda: mac.switch(False)):
        await windows_open(*both)
        await laptop.meet(place(mac))
        await end()
        await until(lambda: met(laptop))
        assert meeting(mac) is None and meeting(laptop) is None and nothing_saved(*both)


@pytest.mark.parametrize("confirmed", [(), ("asker",), ("asked",)])
async def test_time_runs_out(both, monkeypatch, confirmed):
    asker, asked = both
    await windows_open(*both)
    monkeypatch.setattr(devices, "MEETING_SECONDS", 1)
    shown = await asker.meet(place(asked))
    for name, one in (("asker", asker), ("asked", asked)):
        if name in confirmed:
            await one.confirm(shown["number"])
    await until(lambda: met(asker) and met(asked))
    assert met(asker)["text"] == met(asked)["text"] == devices.TIME_OVER
    assert nothing_saved(*both) and asker.view()["pairing"]


async def test_a_lost_last_answer_is_asked_for_again(both, monkeypatch):
    laptop, mac = both
    add(laptop, f"ANTHROPIC_API_KEY={CLAUDE}")
    await windows_open(*both)
    real, tokens = laptop._post, []

    async def lossy(address, port, pem, path, *rest):
        status, content = await real(address, port, pem, path, *rest)
        if path == "/pair/finish" and status == 200:
            tokens.append(json.loads(content)["token"])
            if len(tokens) < 3:
                raise httpx.ReadError("The Wi-Fi was gone for a moment")
        return status, content

    monkeypatch.setattr(laptop, "_post", lossy)
    shown = await laptop.meet(place(mac))
    ask_id = laptop._meeting.ask_id
    await mac.confirm(shown["number"])
    await laptop.confirm(shown["number"])
    await until(lambda: tokens)
    # Until the other one has its token, this one does not come with it and get refused.
    assert mac._due(laptop.device_id(), "") is False
    await until(lambda: values(mac) == {CLAUDE})
    assert len(tokens) == 3 and len(set(tokens)) == 1
    assert device(laptop)["problem"] is device(mac)["problem"] is None
    # Once it was used, nobody gets it again.
    again = await step(mac, "finish", ask_id=ask_id)
    assert again.status_code == 403 and tokens[0] not in again.text


async def test_an_answer_that_never_arrives_is_told_on_both_sides(both, monkeypatch):
    laptop, mac = both
    await windows_open(*both)
    monkeypatch.setattr(devices, "MEETING_SECONDS", 1)
    monkeypatch.setattr(devices, "KEPT_SECONDS", 0)
    real = laptop._post

    async def lossy(address, port, pem, path, *rest):
        status, content = await real(address, port, pem, path, *rest)
        if path == "/pair/finish" and status == 200:
            raise httpx.ReadError("gone")
        return status, content

    monkeypatch.setattr(laptop, "_post", lossy)
    shown = await laptop.meet(place(mac))
    for one in both:
        await one.confirm(shown["number"])
    await until(lambda: met(laptop))
    assert met(laptop) == {"ok": False, "name": "MacBook", "text": devices.LOST}
    assert nothing_saved(laptop) and met(mac)["ok"]
    await until(lambda: mac._due(laptop.device_id(), ""))
    assert (await mac.sync())["failed"] == 1
    assert device(mac)["problem"] == devices.UNPAIRED


async def test_a_false_last_answer_is_not_saved(both, monkeypatch):
    laptop, mac = both
    await windows_open(*both)
    real, wrong = laptop._post, {}

    async def changed(address, port, pem, path, *rest):
        status, content = await real(address, port, pem, path, *rest)
        if path == "/pair/finish" and status == 200:
            content = json.dumps(json.loads(content) | wrong).encode()
        return status, content

    monkeypatch.setattr(laptop, "_post", changed)
    for wrong in ({"device_id": "ab" * 16}, {"cert": laptop._me()[2]}, {"token": "short"}):
        await windows_open(*both)
        shown = await laptop.meet(place(mac))
        for one in both:
            await one.confirm(shown["number"])
        await until(lambda: met(laptop))
        assert met(laptop)["ok"] is False and nothing_saved(laptop)


async def test_a_computer_does_not_meet_itself_or_nobody(both, monkeypatch):
    laptop, _ = both
    await laptop.open_pairing()
    with pytest.raises(LibraryError, match="this computer"):
        await laptop.meet(place(laptop))
    with pytest.raises(LibraryError, match="No QuotaMesh answered"):
        await laptop.meet("127.0.0.1:9")
    with pytest.raises(LibraryError, match="address"):
        await laptop.meet("https://127.0.0.1")
    assert laptop._meeting is None and laptop.view()["pairing"]
    # An older QuotaMesh has no such request.
    monkeypatch.setattr(laptop, "_post", lambda *a: asyncio.sleep(0, (404, b"{}")))
    _, mac = both
    await mac.open_pairing()
    with pytest.raises(LibraryError, match="Update QuotaMesh"):
        await laptop.meet(place(mac))


async def test_nothing_secret_is_shown_or_logged(both, caplog):
    laptop, mac = both
    await windows_open(*both)
    shown = await laptop.meet(place(mac))
    held = laptop._meeting
    said = json.dumps([laptop.view(), mac.view()]) + repr(held) + repr(mac._meeting)
    for one in both:
        await one.confirm(shown["number"])
    await until(lambda: met(laptop) and met(mac))
    token = laptop._token(laptop._devices()[0])
    said += json.dumps([laptop.view(), mac.view()]) + repr(mac._past) + caplog.text
    for secret in (held.ask_id, held.nonce.hex(), repr(held.nonce), token):
        assert secret not in said


async def test_the_demo_meets_nobody(both, tmp_path):
    laptop, _ = both
    laptop.app.state.demo_folder = tmp_path
    for attempt in (laptop.meet("127.0.0.1"), laptop.confirm("123 456"), laptop.decline()):
        with pytest.raises(LibraryError, match="demo"):
            await attempt


async def test_both_computers_see_each_other_quickly(both, monkeypatch):
    """While the window is open the name goes out every few seconds, not every fifteen."""
    monkeypatch.setattr(devices, "TICK", 0.05)
    laptop, _ = both
    said = []
    laptop._announce = lambda: said.append(laptop._window is not None)
    await laptop.switch(True)
    running = asyncio.create_task(laptop.run())
    try:
        await asyncio.sleep(0.3)
        assert said.count(False) <= 2 and not any(said)
        await laptop.open_pairing()
        await until(lambda: said.count(True) > 4, 3)
    finally:
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)


async def test_the_dashboard_routes(tmp_path, monkeypatch):
    monkeypatch.setattr(devices, "POLL_SECONDS", 0.05)
    app, other = new_app(tmp_path / "laptop"), computer(tmp_path / "mac", "MacBook")
    app.state.sharing = devices.Sharing(app, host="127.0.0.1", port=0, discovery=False)
    app.state.store.set_setting("device_name", "Laptop")
    shell = app.state.desktop = FakeShell(save=tmp_path / "keys.qms")
    try:
        async with signed_in(app) as client:
            await client.post("/api/sharing/pairing")
            await other.open_pairing()
            shown = (await client.post("/api/sharing/meet", json={"address": place(other)})).json()
            state = (await client.get("/api/state")).json()["sharing"]
            assert state["meeting"] == shown and state["met"] is None and state["phones"] == []
            wrong = await client.post("/api/sharing/meet/confirm", json={"number": "12"})
            assert wrong.status_code == 400
            assert (await client.request("DELETE", "/api/sharing/meet")).json() == {"stopped": True}
            await until(lambda: met(other))
            shown = (await client.post("/api/sharing/meet", json={"address": place(other)})).json()
            sent = {"number": shown["number"]}
            assert (await client.post("/api/sharing/meet/confirm", json=sent)).status_code == 200
            await other.confirm(shown["number"])
            await until(lambda: app.state.sharing.view()["met"])
            state = (await client.get("/api/state")).json()["sharing"]
            assert state["met"]["ok"] and state["devices"][0]["name"] == "MacBook"
            gone = await client.request("DELETE", "/api/sharing/phones/99")
            assert gone.status_code == 404
            # The desktop app's share file: saved, sent, and opened by double-clicking it.
            assert (await client.post("/api/desktop/send-share")).json() == {"sent": False}
            add(app.state.sharing, f"ANTHROPIC_API_KEY={CLAUDE}")
            await client.post("/api/desktop/share", json=PASS)
            assert (await client.post("/api/desktop/send-share")).json() == {"sent": True}
            opened = {"waiting": True}
            empty = await client.post("/api/desktop/open-share", json=PASS | opened)
            assert empty.json() == {"cancelled": True}
            assert shell.offer_share_file(shell.save)
            typo = {"passphrase": "wrong horse"} | opened
            assert (await client.post("/api/desktop/open-share", json=typo)).status_code == 400
            right = await client.post("/api/desktop/open-share", json=PASS | opened)
            assert right.status_code == 200 and "cancelled" not in right.json()
            assert shell.take_share_file() is None
    finally:
        for one in (app.state.sharing, other):
            await one.close()
            one.store.close()


async def test_meeting_needs_the_browser_session(tmp_path):
    app = new_app(tmp_path)
    async with signed_in(app) as client:
        client.cookies.clear()
        client.headers["Authorization"] = "Bearer " + app.state.local_key
        for method, path in (
            ("POST", "sharing/meet"),
            ("POST", "sharing/meet/confirm"),
            ("DELETE", "sharing/meet"),
            ("DELETE", "sharing/phones/1"),
            ("POST", "desktop/send-share"),
        ):
            reply = await client.request(method, f"/api/{path}", json={})
            assert reply.status_code == 401, path


async def test_broadcasts_go_out_from_a_socket_of_their_own(both):
    """On Windows a failed send would otherwise end the listening for good."""
    laptop, _ = both
    laptop.discovery = True
    await laptop.switch(True)
    listening = laptop._listening.get_extra_info("sockname")
    sender = laptop._broadcast
    assert listening[1] == laptop.port != sender.getsockname()[1]

    class Forbidden:
        def __init__(self, error):
            self.error = error

        def sendto(self, data, to):
            raise self.error

        def close(self):
            pass

    for error in (ConnectionResetError(10054, "reset"), OSError(1234, "no service")):
        laptop._broadcast = Forbidden(error)
        laptop._announce()
    laptop._broadcast = sender
    await laptop.switch(False)
    assert sender.fileno() == -1 and laptop._listening is laptop._broadcast is None
