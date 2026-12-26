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
    assert list(PAGES)[-3:] == ["/projects", "/devices", "/settings"]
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
    warning = "All your saved keys are copied both ways, so pair only your own computers."
    assert text.count(warning) == 1
    # In both pairing windows and on the card itself.
    assert text.count("h('p', {class: 'notice'}, BOTH_WAYS)") == 2
    assert "Keys already copied stay on that computer" in text
    assert "Not shared: projects, folders, usage and credit" in text


def test_the_page_never_writes_a_code_or_passphrase_into_an_address():
    text = script("devices.js")
    addresses = re.findall(r"QM\.(?:api|request)\(([^,)]+)", text)
    assert addresses
    for address in addresses:
        assert not re.search(r"code|passphrase|token|url", address), address
    assert "console." not in text


def test_every_page_script_is_loaded_and_the_key_drawer_can_share_one_key():
    template = (STATIC.parent / "templates" / "app.html").read_text(encoding="utf-8")
    loaded = set(re.findall(r"'([a-z]+)'", re.search(r"for name in \[(.*?)\]", template)[1]))
    assert loaded == {path.stem for path in STATIC.glob("*.js")}
    assert "QM.shareFile([key.id])" in script("keys.js")
    assert "QM.shareFile = (ids = null)" in script("devices.js")
