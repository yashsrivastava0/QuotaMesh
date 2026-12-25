"""The checks of the larger catalogue: how each service passes a key, refuses it and names its owner."""

from __future__ import annotations

import base64

import httpx
import pytest
from test_catalogue import UPPER, token
from test_check import NOW, reply
from test_recognize import HEX, fake

from quotamesh.check import check_key, moment
from quotamesh.services import service

GITHUB = fake("gh" + "p_", 36)
VERCEL = fake("", 24)
GITLAB = fake("glp" + "at-", 20)


async def check(name, secret, handler, username=None, **options):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await check_key(client, service(name), secret, username, now=NOW, **options)


def basic(pair):
    return "Basic " + base64.b64encode(pair.encode()).decode()


@pytest.mark.parametrize(
    "name,secret,username,header,expected",
    [
        ("deepgram", "k" * 40, None, "authorization", "Token " + "k" * 40),
        ("deepl", "k" * 40, None, "authorization", "DeepL-Auth-Key " + "k" * 40),
        ("assemblyai", "k" * 32, None, "authorization", "k" * 32),
        ("mailgun", "k" * 32, None, "authorization", basic("api:" + "k" * 32)),
        ("razorpay", "k" * 24, "rzp_test_x", "authorization", basic("rzp_test_x:" + "k" * 24)),
        ("gitlab", GITLAB, None, "private-token", GITLAB),
        ("notion", fake("ntn_", 46), None, "notion-version", "2022-06-28"),
        ("discord", f"M{'a' * 25}.{'b' * 6}.{'c' * 38}", None, "authorization", None),
    ],
)
async def test_a_key_is_passed_the_way_its_service_wants(name, secret, username, header, expected):
    seen = []

    def handler(request):
        seen.append(request)
        return reply(401)

    await check(name, secret, handler, username)
    assert seen[0].headers[header] == (expected or "Bot " + secret)
    assert secret not in str(seen[0].url)


async def test_keys_that_are_part_of_the_address():
    urls = []

    def handler(request):
        urls.append(str(request.url))
        return reply(body={"ok": True, "result": {"username": "shop_bot"}})

    bot = "1234567890:" + fake("", 35)
    result = await check("telegram", bot, handler)
    assert urls == [f"https://api.telegram.org/bot{bot}/getMe"] and result.state == "working"
    await check("mailchimp", fake("", 32, HEX) + "-us14", handler)
    assert urls[1].startswith("https://us14.api.mailchimp.com/3.0/")
    account = fake("A" + "C", 32, HEX)
    await check("twilio", fake("", 32, HEX), handler, account)
    assert urls[2] == f"https://api.twilio.com/2010-04-01/Accounts/{account}.json"


async def test_a_key_never_goes_to_an_address_made_from_untrusted_text():
    def never(request):
        raise AssertionError(request.url)

    for user in ("AC1/../../x", "evil.example.com/#", "", None):
        result = await check("twilio", fake("", 32, HEX), never, user)
        assert (result.state, result.reason) == ("unknown", "incomplete")
    for name, secret in (
        ("mailchimp", fake("", 32, HEX) + "-evil.example.com/"),
        ("github", fake("", 40, HEX)),  # an app's client secret, not a token
        ("slack", fake("", 32, HEX)),  # a signing secret
        ("stripe", fake("wh" + "sec_", 32)),
        ("vercel", "https://api.vercel.com/v1/integrations/deploy/x"),
    ):
        assert (await check(name, secret, never)).reason == "unsupported"


@pytest.mark.parametrize(
    "name,secret,body,account,email",
    [
        ("github", GITHUB, {"login": "octo", "email": "o@example.com"}, "octo", "o@example.com"),
        ("github", GITHUB, {"login": "octo", "email": None}, "octo", None),
        (
            "huggingface",
            "k" * 37,
            {"name": "octo", "email": "o@example.com", "auth": {}},
            "octo",
            "o@example.com",
        ),
        (
            "digitalocean",
            fake("do" + "p_v1_", 64, HEX),
            {"account": {"email": "o@example.com", "name": "Octo"}},
            "Octo",
            "o@example.com",
        ),
        ("groq", "k" * 40, {"data": []}, None, None),
    ],
)
async def test_the_account_comes_from_the_reply(name, secret, body, account, email):
    result = await check(name, secret, lambda r: reply(body=body))
    assert result.state == "working"
    assert (result.account or {}).get("name") == account
    assert (result.account or {}).get("email") == email


async def test_aws_tells_its_account_number():
    body = b"<Arn>arn:aws:iam::123456789012:user/deploy</Arn><Account>123456789012</Account>"
    key_id = fake("AK" + "IA", 16, UPPER)
    result = await check("aws", "s" * 40, lambda r: httpx.Response(200, content=body), key_id)
    assert result.state == "working" and result.account == {"name": "123456789012 · deploy"}


@pytest.mark.parametrize(
    "value,expected",
    [
        ("2027-01-02T03:04:05Z", "2027-01-02T03:04:05+00:00"),
        ("2027-01-02T03:04:05.123+02:00", "2027-01-02T01:04:05.123000+00:00"),
        ("2027-01-02", "2027-01-02T00:00:00+00:00"),
        ("2027-01-02 03:04:05 UTC", "2027-01-02T03:04:05+00:00"),
        ("2027-01-02 03:04:05 +0530", "2027-01-01T21:34:05+00:00"),
        (1798761600, "2027-01-01T00:00:00+00:00"),
        (1798761600000, "2027-01-01T00:00:00+00:00"),
        (0, None),
        (None, None),
        (True, None),
        ("never", None),
        ("9999-12-31T23:59:59Z", None),
        ("0001-01-01T00:00:00Z", None),
    ],
)
def test_end_dates_are_read_in_every_form(value, expected):
    assert moment(value) == expected


async def test_expiry_from_the_reply_a_header_or_a_second_request():
    header = {"github-authentication-token-expiration": "2027-01-02 03:04:05 UTC"}
    result = await check("github", GITHUB, lambda r: reply(body={"login": "x"}, **header))
    assert result.expires == "2027-01-02T03:04:05+00:00"

    def vercel(request):
        if request.url.path == "/v2/user":
            return reply(body={"user": {"username": "octo"}})
        return reply(body={"token": {"expiresAt": 1798761600000}})

    result = await check("vercel", VERCEL, vercel)
    assert (result.state, result.expires) == ("working", "2027-01-01T00:00:00+00:00")

    def gitlab(request):  # the second request may fail; the key still works
        return reply(body={"username": "x"}) if request.url.path == "/api/v4/user" else reply(500)

    result = await check("gitlab", GITLAB, gitlab)
    assert (result.state, result.expires) == ("working", None)


@pytest.mark.parametrize(
    "name,secret,status,body,state",
    [
        # Refusals that do not come as HTTP 401
        ("resend", "re_x", 400, {"message": "API key is invalid"}, "rejected"),
        ("elevenlabs", "k", 400, {"detail": {"code": "invalid_api_key"}}, "rejected"),
        ("slack", fake("xo" + "xb-", 40), 200, {"ok": False, "error": "invalid_auth"}, "rejected"),
        ("mapbox", "pk.x", 200, {"code": "TokenInvalid"}, "rejected"),
        ("meta", fake("EA" + "A", 120), 400, {"error": {"code": 190}}, "rejected"),
        ("etherscan", "k" * 34, 200, {"status": "0", "result": "Invalid API Key"}, "rejected"),
        # A narrow key is still a good key
        ("stripe", fake("rk" + "_live_", 30), 403, {"error": {"type": "x"}}, "working"),
        ("notion", fake("ntn_", 46), 403, {"code": "restricted_resource"}, "working"),
        ("deepgram", "k" * 40, 403, {"err_code": "INSUFFICIENT_PERMISSIONS"}, "working"),
        ("vercel", VERCEL, 403, {"error": {"code": "forbidden", "invalidToken": True}}, "rejected"),
        ("vercel", VERCEL, 403, {"error": {"code": "forbidden"}}, "working"),
        # 200 alone proves nothing for these
        ("railway", "k" * 36, 200, {"errors": [{"message": "Not Authorized"}]}, "unknown"),
        ("slack", fake("xo" + "xb-", 40), 200, {"ok": False, "error": "ratelimited"}, "unknown"),
        ("linear", fake("lin" + "_api_", 40), 200, {"data": {"viewer": None}}, "unknown"),
        # A refusal by the public site does not condemn a key of your own server
        ("gitlab", GITLAB, 401, {"message": "401 Unauthorized"}, "unknown"),
        ("xai", "xai-x", 200, {"name": "k", "api_key_disabled": True}, "blocked"),
        ("xai", "xai-x", 200, {"name": "k", "api_key_disabled": False}, "working"),
    ],
)
async def test_each_service_refuses_in_its_own_words(name, secret, status, body, state):
    assert (await check(name, secret, lambda r: reply(status, body))).state == state


async def test_a_firewall_page_is_not_an_answer():
    page = httpx.Response(403, text="<html>Access denied</html>")
    assert (await check("stripe", fake("sk" + "_live_", 30), lambda r: page)).state == "unknown"


async def test_a_key_of_another_region_is_not_rejected():
    asked = []

    def handler(request):
        asked.append(request.url.host)
        return reply(403 if "free" in request.url.host else 200, {"character_limit": 500})

    result = await check("deepl", "k" * 40, handler)
    assert asked == ["api-free.deepl.com", "api.deepl.com"] and result.state == "working"
    wrong = {"message": "The provided API key is invalid"}
    assert (await check("deepl", "k" * 40, lambda r: reply(403, wrong))).state == "rejected"

    def one_is_down(request):
        return reply(500) if "free" in request.url.host else reply(403, wrong)

    assert (await check("deepl", "k" * 40, one_is_down)).state == "unknown"


async def test_amounts_are_converted_to_the_unit():
    result = await check("novita", "k" * 40, lambda r: reply(body={"availableBalance": 125000}))
    assert (result.balance["remaining"], result.balance["unit"]) == (12.5, "usd")


async def test_graphql_checks_send_only_the_listed_question():
    seen = []

    def handler(request):
        seen.append((request.method, request.content.decode()))
        return reply(body={"data": {"me": {"email": "o@example.com", "name": "Octo"}}})

    result = await check("railway", "k" * 36, handler)
    assert seen == [("POST", service("railway").check.body)] and "mutation" not in seen[0][1]
    assert result.account == {"email": "o@example.com", "name": "Octo"}
    assert (await check("monday", token(uid=1), handler)).state == "working"
