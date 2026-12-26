"""The Devices page: private and strict like every page, and honest about what is shared."""

import re
from pathlib import Path

import httpx

from quotamesh.app import create_app
from quotamesh.routes.dashboard import PAGES

STATIC = Path(__file__).parents[1] / "src" / "quotamesh" / "ui" / "static"


def script(name):
    return (STATIC / name).read_text(encoding="utf-8")


async def test_the_devices_page_is_private_and_comes_before_settings(tmp_path):
    app = create_app(tmp_path, httpx.MockTransport(lambda r: None), allow_test_host=True)
    assert list(PAGES)[-3:] == ["/activity", "/devices", "/settings"]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        assert (await client.get("/devices")).status_code == 401
        await client.get("/bootstrap", params={"token": app.state.bootstrap_token})
        page = await client.get("/devices")
        assert page.status_code == 200
        assert "<title>Devices · QuotaMesh</title>" in page.text
        assert re.search(r'<a href="/devices" aria-current="page">', page.text)
        # The QR code is an ordinary image from this server, so the policy needs no exception.
        assert "img-src 'self';" in page.headers["content-security-policy"]
        scripts = re.findall(r'<script src="/static/([a-z]+\.js)\?', page.text)
        assert scripts.index("core.js") < scripts.index("devices.js") < scripts.index("app.js")


def test_the_page_warns_before_pairing_and_names_what_is_shared():
    text = script("devices.js")
    warning = "All your saved keys are copied both ways, so connect only your own computers."
    assert text.count(warning) == 1
    # Above the number to confirm, above the code, and on the card itself.
    assert text.count("h('p', {class: 'notice warn'}, BOTH_WAYS)") == 2
    number = text.index("const answers = [")
    assert text.index("BOTH_WAYS)", number) < text.index("}, answers)]", number)
    assert "Keys already copied stay on that computer" in text
    assert "Keys already copied stay on the phone" in text
    assert "Not shared: projects, folders, usage and credit" in text


def test_connecting_starts_with_one_button_and_needs_no_typing():
    text = script("devices.js")
    assert text.count("button(CONNECT,") == 1
    assert "Show a code" not in text and "Enter a code" not in text
    # The code is only for computers that do not find each other.
    folded = text.index("h('details', {class: 'by-code'}")
    assert folded < text.index("h('output', {class: 'code'}")
    # An older or a closed server side leaves these out.
    assert "meeting: null, met: null" in text and "phones: []" in text


def test_the_page_never_writes_a_code_or_passphrase_into_an_address():
    text = script("devices.js")
    addresses = re.findall(r"QM\.(?:api|request)\(([^,)]+)", text)
    assert addresses
    for address in addresses:
        assert not re.search(r"code|passphrase|token|url", address), address
    assert "console." not in text


def test_every_page_script_is_loaded_and_the_key_drawer_can_share_one_key():
    template = (STATIC.parent / "templates" / "app.html").read_text(encoding="utf-8")
    styles, scripts = (
        re.findall(r"'([a-z]+)'", names) for names in re.findall(r"for name in \[(.*?)\]", template)
    )
    assert set(styles) == {path.stem for path in STATIC.glob("*.css")}
    assert set(scripts) == {path.stem for path in STATIC.glob("*.js")}
    assert "QM.shareFile([key.id])" in script("keys.js")
    assert "QM.shareFile = (ids = null)" in script("devices.js")
    # The desktop app opens this window by name, without a path or a file name.
    assert "QM.openShare = ({waiting = false" in script("devices.js")
