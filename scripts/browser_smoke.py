"""Walk through the dashboard in a real browser, the way a new user would.

Sample projects, made-up keys and stand-in services: nothing leaves the computer.

    python scripts/browser_smoke.py --screenshots output/browser

CHROMIUM_PATH chooses another browser than the one Playwright installs.
"""

import argparse
import json
import os
import re
import socket
import threading
import time
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
import uvicorn
from playwright.sync_api import Error, expect, sync_playwright

# Set before the first vault opens: a test must not touch the computer's credential store.
os.environ["QUOTAMESH_KEYCHAIN"] = "off"

from quotamesh import autostart
from quotamesh.app import create_app
from quotamesh.demo import StandIns, create_demo, write_projects
from quotamesh.desktop import ShareFiles
from quotamesh.envfile import parse_env
from quotamesh.security import mint_bootstrap_token

PAGES = {
    "Home": "/",
    "Keys": "/keys",
    "Projects": "/projects",
    "Activity": "/activity",
    "Devices": "/devices",
    "Settings": "/settings",
}
SIZES = {"desktop": (1280, 860), "phone": (390, 800)}


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@contextmanager
def serve(app, port):
    """Run the app on a real port and give a one-time sign-in link."""
    config = uvicorn.Config(app, host="127.0.0.1", port=port, access_log=False, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(200):
            if server.started:
                break
            time.sleep(0.05)
        assert server.started, "The local test server did not start"
        yield f"http://127.0.0.1:{port}/bootstrap?token={mint_bootstrap_token(app)}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def values(path):
    return {
        name: entry.value.reveal() for name, entry in parse_env(path.read_bytes()).entries.items()
    }


class Walk:
    """One browser tab, with its problems and screenshots."""

    def __init__(self, page, shots=None, pause=0.0):
        self.page, self.shots, self.pause, self.problems = page, shots, pause, []
        self.expected = 0  # failed requests a step causes on purpose
        page.set_default_timeout(20_000)
        page.on("console", self._console)
        page.on("pageerror", lambda error: self.problems.append(str(error)))

    def _console(self, message):
        if message.type not in ("error", "warning"):
            return
        if self.expected and "Failed to load resource" in message.text:
            self.expected -= 1
            return
        self.problems.append(message.text)

    def shot(self, name, full=True):
        if self.shots:
            self.page.wait_for_timeout(900)  # let page and card animations end
            self.page.screenshot(path=self.shots / f"{name}.png", full_page=full)
        time.sleep(self.pause)

    def go(self, name):
        self.page.get_by_role("navigation", name="Main").get_by_text(name, exact=True).click()
        expect(self.page.locator("h1")).to_have_text(name)

    def button(self, name, inside=None, exact=True):
        return (inside or self.page).get_by_role("button", name=name, exact=exact)

    @property
    def dialog(self):
        return self.page.locator("dialog[open]").last

    def says(self, text):
        expect(self.page.locator("#toast")).to_contain_text(text)


def find_keys(walk, folder):
    """First run: choose a folder, see what is in it, say who pays."""
    page = walk.page
    expect(page.locator("h1")).to_have_text("Where are your projects?")
    walk.shot("01-first-run")
    walk.button("Another folder…").click()
    page.get_by_label("Folder path").fill(str(folder))
    walk.button("Go").click()
    walk.button("online-shop").wait_for()
    walk.button("Use this folder").click()
    expect(page.get_by_role("checkbox", name=folder.name)).to_be_checked()
    walk.button("Find my keys").click()
    expect(page.get_by_text("16 keys in 4 projects", exact=True)).to_be_visible()
    expect(page.locator(".stat.no_credit")).to_contain_text("1")
    for project, owner in (("online-shop", "Company"), ("client-site", "Company")):
        page.get_by_label(f"Who pays for {project}").select_option(owner)
        expect(page.get_by_label(f"Who pays for {project}")).to_have_count(0)
    # A name that is not in the list yet.
    page.get_by_label("Who pays for research-agent").select_option(label="Someone else…")
    page.get_by_label("Who pays for research-agent").fill("Asha")
    page.keyboard.press("Enter")
    expect(page.get_by_label("Who pays for research-agent")).to_have_count(0)
    expect(page.get_by_text(re.compile("Claude.* has no credit")).first).to_be_visible()
    walk.shot("02-home")


def write_another_key(walk, env):
    """The simple repair: put a working key of the same owner into the file."""
    walk.button("Use another key").first.click()
    expect(walk.dialog.locator(".lines")).to_be_visible()
    walk.shot("03-use-another-key", full=False)
    old = values(env)["ANTHROPIC_API_KEY"]
    walk.button("Change the files").click()
    walk.says("Changed 1 file")
    assert values(env)["ANTHROPIC_API_KEY"] != old
    return old


def connect_and_undo(walk, project, env):
    """Connect once; the app then gets a working key without a change. Undo restores the file."""
    page, before = walk.page, env.read_bytes()
    walk.go("Projects")
    page.locator(".project-row", has_text=project).click()
    walk.button(f"Connect {project}").click()
    expect(walk.dialog.locator(".lines").first).to_be_visible()
    walk.shot("04-connect", full=False)
    walk.button("Save recovery file, then connect").click()
    for field in walk.dialog.locator("input[type=password]").all():
        field.fill("correct horse battery")
    with page.expect_download() as download:
        walk.button("Save file").click()
    assert download.value.suggested_filename.endswith(".qmr")
    walk.says(f"{project} is connected")
    card = page.locator(".project").filter(has=page.get_by_role("heading", name=project))
    expect(card.locator(".linked")).to_be_visible()
    settings = values(env)
    assert settings["ANTHROPIC_API_KEY"].startswith("sk-qm-")
    response = httpx.post(
        settings["ANTHROPIC_BASE_URL"] + "/v1/messages",
        headers={"x-api-key": settings["ANTHROPIC_API_KEY"]},
        json={"model": "claude-sonnet-5-6", "max_tokens": 20, "messages": []},
        trust_env=False,
    )
    assert response.status_code == 200, response.text
    expect(card).to_contain_text("1 request")
    walk.shot("05-connected")
    walk.button(f"Undo Connect for {project}").click()
    walk.button("Undo Connect", walk.dialog).click()
    expect(card.locator(".linked")).to_have_count(0)
    assert env.read_bytes() == before, "Undo must give back the identical file"


def recharge(walk, services):
    """An empty key works again as soon as a check sees its credit."""
    walk.go("Keys")
    walk.page.get_by_label("Any status").select_option("no_credit")
    row = walk.page.locator(".key-row .key-main")
    expect(row).to_have_count(1)
    row.click()
    walk.shot("06-key", full=False)
    services.empty.clear()
    walk.button("Check now").click()
    walk.says("works")
    walk.go("Home")
    expect(walk.page.get_by_text(re.compile("Claude.* has credit again"))).to_be_visible()


def look_after_keys(walk, secret):
    """Search, reveal, credit, add a password, and an error that says what happened."""
    page = walk.page
    walk.go("Keys")
    page.get_by_label("Any status").select_option("")
    page.locator("h1").click()
    page.keyboard.press("/")
    page.keyboard.type("stripe")
    expect(page.locator(".key-row")).to_have_count(1)
    assert secret not in page.content()
    page.locator(".key-row .key-main").click()
    inspector = page.locator(".inspector")
    walk.button("Reveal").click()
    expect(inspector.locator("code.secret")).to_have_text(secret)
    walk.button("Hide").click()
    expect(inspector.locator("code.secret")).not_to_have_text(secret)
    page.get_by_label("Search keys").fill("openai")
    page.locator(".key-row .key-main").click()
    page.get_by_label("Credit in dollars").fill("20")
    walk.button("Set credit").click()
    expect(inspector.get_by_text("$20.00 left")).to_be_visible()
    walk.button("Add key").click()
    walk.button("Password or other secret").click()
    page.get_by_label("Name", exact=True).fill("Hosting login")
    page.get_by_label("User name").fill("admin")
    page.get_by_label("Password or secret").fill("Tr0ub4dor&3")
    walk.button("Save", walk.dialog).click()
    expect(page.locator("dialog[open]")).to_have_count(0)
    page.get_by_label("Search keys").fill("")
    expect(page.get_by_text("Hosting login")).to_be_visible()
    walk.shot("07-keys")
    walk.go("Settings")
    page.route("**/api/settings", lambda route: route.fulfill(status=500, json={}))
    walk.expected = 1
    page.get_by_label("Check keys automatically").click()
    expect(page.locator("#toast.bad")).to_be_visible()
    page.unroute("**/api/settings")


def new_features(walk, secret):
    """The command palette, Activity, appearance, pins, grid view and copy as NAME=value."""
    page = walk.page
    walk.go("Home")
    page.keyboard.press("Control+k")
    box = page.get_by_role("combobox", name="Search or run a command")
    box.fill("no credit")
    results = page.get_by_role("listbox", name="Results")
    expect(results.get_by_role("option").first).to_contain_text("no credit")
    box.fill("copy stripe as")
    expect(results.get_by_role("option").first).to_contain_text("STRIPE_SECRET_KEY=value")
    box.fill("activity")
    page.keyboard.press("Enter")
    expect(page.locator("h1")).to_have_text("Activity")
    expect(page.locator("table.calls tbody tr").first).to_be_visible()
    walk.button("7 days").click()
    expect(walk.button("7 days")).to_have_attribute("aria-pressed", "true")
    walk.button("Cost").click()
    expect(page.locator("svg.chart rect.bar")).to_have_count(7)
    walk.shot("08-activity")
    walk.go("Settings")
    theme = page.get_by_role("group", name="Theme")
    walk.button("Dark", theme).click()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    walk.button("Purple").click()
    expect(page.locator("html")).to_have_attribute("data-accent", "purple")
    page.reload()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    expect(page.locator("html")).to_have_attribute("data-accent", "purple")
    walk.button("System", theme).click()
    walk.button("Blue").click()
    walk.go("Keys")
    walk.button("Pin Stripe").click()
    walk.says("Pinned")
    expect(page.locator(".key-row").first).to_contain_text("Stripe")
    walk.button("Grid view").click()
    expect(page.locator("ul.key-grid").first).to_be_visible()
    walk.shot("09-keys-grid")
    walk.button("List view").click()
    expect(page.locator("ul.key-grid")).to_have_count(0)
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    page.locator(".key-row .key-main").first.click()
    walk.button("Copy as STRIPE_SECRET_KEY=value").click()
    walk.says("Copied")
    assert page.evaluate("navigator.clipboard.readText()") == f"STRIPE_SECRET_KEY={secret}"
    page.keyboard.press("?")
    expect(walk.dialog.locator("dl.shortcuts")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("dialog[open]")).to_have_count(0)


def check_pages(walk, label):
    """Every page fits the window and has one heading, at desktop and phone width."""
    for size, (width, height) in SIZES.items():
        walk.page.set_viewport_size({"width": width, "height": height})
        for name in PAGES:
            walk.go(name)
            assert walk.page.locator("h1").count() == 1
            sizes = walk.page.evaluate("[document.documentElement.scrollWidth, innerWidth]")
            assert sizes[0] <= sizes[1], (name, size, sizes)
            walk.shot(f"{label}-{size}-{name.lower()}")


def first_run_journey(browser, shots, pause=0.0, **options):
    services = StandIns()
    with TemporaryDirectory(prefix="quotamesh-browser-", ignore_cleanup_errors=True) as directory:
        root = Path(directory).resolve()
        folder = root / "Projects"
        write_projects(folder, services)
        app = create_app(root / "data", httpx.MockTransport(services), background=True)
        env = folder / "online-shop/backend/.env"
        stripe = values(folder / "online-shop/.env")["STRIPE_SECRET_KEY"]
        with serve(app, free_port()) as link:
            context = browser.new_context(
                viewport=dict(zip(("width", "height"), SIZES["desktop"], strict=True)), **options
            )
            walk = Walk(context.new_page(), shots, pause)
            stranger = httpx.get(re.sub(r"/bootstrap.*", "/keys", link), trust_env=False)
            assert stripe not in stranger.text and '"keys"' not in stranger.text
            walk.page.goto(link)
            find_keys(walk, folder)
            original = write_another_key(walk, env)
            env.write_text(env.read_text().replace(values(env)["ANTHROPIC_API_KEY"], original))
            connect_and_undo(walk, "online-shop", env)
            recharge(walk, services)
            look_after_keys(walk, stripe)
            new_features(walk, stripe)
            if not pause:
                check_pages(walk, "own")
            assert not walk.problems, walk.problems
            video = walk.page.video
            context.close()
            return video


class DesktopDialogs(ShareFiles):
    """Stands in for a desktop app's native dialogs and clipboard."""

    system = "windows"
    folder = save = copied = sent = None

    def choose_folder(self):
        return self.folder

    def choose_save_file(self, name):
        return self.save

    def copy(self, text):
        self.copied = text

    def restore(self):
        self.asked = True

    def send_file(self, path):
        self.sent = path
        return True


def desktop_journey(browser, shots):
    """The same pages inside the desktop app: nothing to choose first, and native dialogs."""
    services = StandIns()
    with TemporaryDirectory(prefix="quotamesh-browser-", ignore_cleanup_errors=True) as directory:
        root = Path(directory).resolve()
        home = root / "home"
        write_projects(home / "Developer", services)
        (home / "work").mkdir()
        app = create_app(root / "data", httpx.MockTransport(services), background=True)
        dialogs = app.state.desktop = DesktopDialogs()
        assert app.state.library.add_usual_folders(home) == 2
        env = home / "Developer/online-shop/backend/.env"
        before = env.read_bytes()
        with serve(app, free_port()) as link:
            context = browser.new_context(viewport={"width": 1180, "height": 800})
            walk = Walk(context.new_page(), shots)
            page = walk.page
            page.goto(link)
            expect(page.get_by_text("16 keys in 4 projects", exact=True)).to_be_visible()
            page.get_by_label("Who pays for online-shop").select_option("Company")
            expect(page.get_by_label("Who pays for online-shop")).to_have_count(0)
            walk.shot("app-home")
            walk.go("Projects")
            page.locator(".project-row", has_text="online-shop").click()
            walk.button("Connect online-shop").click()
            walk.button("Save recovery file, then connect").click()
            for field in walk.dialog.locator("input[type=password]").all():
                field.fill("correct horse battery")
            walk.button("Save file").click()
            walk.says("Nothing was saved")
            assert env.read_bytes() == before, "Connect needs a recovery file that exists"
            dialogs.save = root / "keys.qmr"
            walk.button("Save file").click()
            walk.says("online-shop is connected")
            assert dialogs.save.stat().st_size and env.read_bytes() != before
            walk.go("Keys")
            page.get_by_label("Search keys").fill("stripe")
            walk.button("Copy Stripe").click()
            walk.says("Copied")
            assert (
                dialogs.copied == values(home / "Developer/online-shop/.env")["STRIPE_SECRET_KEY"]
            )
            assert dialogs.copied not in page.content()
            walk.go("Settings")
            dialogs.folder = str(root / "elsewhere")
            (root / "elsewhere").mkdir()
            walk.button("Add folder").click()
            expect(page.get_by_text(dialogs.folder, exact=True)).to_be_visible()
            walk.button("Restore from a file").click()
            expect(page.locator("[aria-busy]")).to_have_count(0)
            assert dialogs.asked
            walk.shot("app-settings")
            assert not walk.problems, walk.problems
            context.close()


def moment(seconds):
    return (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat()


class OtherDevices:
    """Stands in for the sharing side of the server, so no second device is needed.

    `scripts/sharing_smoke.py` runs the real thing between two processes.
    """

    NAME, PLACE = "MacBook", "192.168.1.31:8790"

    def __init__(self, context):
        self.calls, self.busy = [], False
        self.view = {
            "on": True,
            "addresses": ["192.168.1.20"],
            "pairing": None,
            "meeting": None,
            "met": None,
            "nearby": [],
            "devices": [],
            "phone": None,
            "phones": [],
        }
        context.route("**/api/state", self.state)
        context.route("**/api/sharing/**", self.answer)

    def state(self, route):
        # A page that reloads or closes no longer waits for its answer.
        with suppress(Error):
            state = route.fetch().json()
            state["sharing"] |= self.view
            route.fulfill(json=state)

    def answer(self, route):
        request = route.request
        what = f"{request.method} {request.url.split('/api/sharing/')[1].split('?')[0]}"
        self.calls.append(what)
        if what == "GET phone/qr.svg":
            picture = "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 1 1'/>"
            return route.fulfill(content_type="image/svg+xml", body=picture)
        if what == "POST pairing":
            code = {"code": "K7QM-X4RD-9TBW", "expires_at": moment(600)}
            self.view |= {"pairing": code, "met": None}
        elif what == "DELETE pairing":
            self.view["pairing"] = None
        elif what == "POST meet":
            if self.busy:
                error = {"error": {"message": "The other computer is busy."}}
                return route.fulfill(status=409, json=error)
            self.meet()
        elif what == "DELETE meet":
            self.view |= {"meeting": None}
        elif what == "POST meet/confirm":
            assert json.loads(request.post_data)["number"] == self.view["meeting"]["number"]
            self.view["meeting"]["confirmed"] = True
        elif what == "POST join":
            still_open = self.view["pairing"]
            self.paired("")
            self.view |= {"pairing": still_open, "met": None}
            return route.fulfill(json={"name": self.NAME, "added": 2, "updated": 0, "removed": 0})
        elif what == "POST phone":
            link = {"url": "https://192.168.1.20:8790/phone/open", "expires_at": moment(600)}
            self.view["phone"] = link | {"opened": False}
            return route.fulfill(json=link)
        elif what == "DELETE phone":
            self.view["phone"] = None
        elif what == "DELETE phones/1":
            self.view["phones"] = []
        return route.fulfill(json=self.view["pairing"] or {})

    def appear(self):
        self.view["nearby"] = [{"name": self.NAME, "address": self.PLACE}]

    def meet(self, number="482 913"):
        self.view |= {
            "met": None,
            "meeting": {
                "name": self.NAME,
                "number": number,
                "confirmed": False,
                "expires_at": moment(120),
            },
        }

    def fail(self, text):
        self.view |= {"meeting": None, "met": {"ok": False, "name": self.NAME, "text": text}}

    def paired(self, text):
        device = {"id": 1, "name": self.NAME, "paired_at": moment(0), "synced_at": moment(0)}
        self.view |= {
            "pairing": None,
            "meeting": None,
            "met": {"ok": True, "name": self.NAME, "text": text},
            "nearby": [],
            "devices": [device | {"online": True, "problem": None}],
        }

    def keep_phone(self):
        phone = {"id": 1, "name": "iPhone", "paired_at": moment(0), "seen_at": moment(-7200)}
        self.view |= {"phone": None, "phones": [phone]}


def connect_computers(walk, other):
    """One button and one press; the number is compared before anything is copied."""
    page = walk.page
    heading, area = (
        page.locator("dialog[open]").last.locator("h2"),
        page.locator("dialog[open]").last,
    )
    connect = walk.button("Connect a computer")
    warning = area.get_by_text("All your saved keys are copied both ways").last

    connect.click()
    expect(area.get_by_text("Looking for your other computer…")).to_be_visible()
    walk.shot("connect-1-looking", full=False)
    # Somebody types a code while computers appear: nothing typed may get lost.
    area.get_by_text("They don’t find each other?").click()
    expect(area.locator(".code")).to_have_text("K7QM-X4RD-9TBW")
    expect(warning).to_be_visible()
    area.get_by_label("Address on the other computer").fill("192.168.1.31")
    typed = area.get_by_label("Code on the other computer")
    typed.press_sequentially("abcdefgh")
    other.appear()
    found = walk.button("Connect MacBook")
    expect(found).to_be_visible()
    expect(typed).to_have_value("ABCD-EFGH")
    expect(typed).to_be_focused()
    walk.shot("connect-2-code", full=False)
    area.get_by_text("They don’t find each other?").click()
    walk.shot("connect-3-found", full=False)

    # Refused: it says so, and the window stays.
    other.busy, walk.expected = True, 1
    found.click()
    walk.says("The other computer is busy.")
    other.busy = False
    found.click()
    expect(heading).to_have_text("Is this number also on MacBook?")
    expect(heading).to_be_focused()
    expect(area.locator(".number")).to_have_text("482 913")
    expect(warning).to_be_visible()
    expect(walk.button("They match")).to_be_enabled()
    walk.shot("connect-4-number", full=False)
    walk.button("They differ").click()
    expect(heading).to_have_text("Not connected")
    assert other.calls[-1] == "DELETE meet"
    walk.shot("connect-5-differ", full=False)
    # The other person tries again while this one still reads that.
    other.meet("105 220")
    expect(area.locator(".number")).to_have_text("105 220")
    other.fail("Time ran out.")
    expect(area.get_by_text("Time ran out.")).to_be_visible()
    walk.button("Try again").click()
    found.click()
    walk.button("They match").click()
    expect(heading).to_have_text("Now press They match on MacBook")
    expect(area.locator(".number")).to_have_text("482 913")
    walk.shot("connect-6-waiting", full=False)
    other.calls.clear()
    other.paired("Paired with MacBook.")
    walk.says("Paired with MacBook")
    expect(page.locator("dialog[open]")).to_have_count(0)
    expect(connect).to_be_focused()
    page.wait_for_timeout(300)
    assert not [call for call in other.calls if call.startswith("DELETE")], other.calls
    walk.shot("connect-7-done", full=False)


def cancel_and_answer(walk, other):
    """Closing the window cancels, and a question from the other side opens it on any page."""
    page = walk.page
    other.view |= {"devices": [], "met": None}
    other.appear()
    walk.go("Devices")
    walk.button("Connect a computer").click()
    walk.button("Connect MacBook").click()
    walk.button("They match").wait_for()
    other.calls.clear()
    page.keyboard.press("Escape")
    expect(page.locator("dialog[open]")).to_have_count(0)
    page.wait_for_timeout(500)
    assert other.calls == ["DELETE meet", "DELETE pairing"], other.calls
    expect(page.locator("dialog[open]")).to_have_count(0)

    walk.go("Keys")
    other.view["pairing"] = {"code": "K7QM-X4RD-9TBW", "expires_at": moment(600)}
    other.meet()
    page.evaluate("QM.refresh()")
    walk.button("They match").click()
    expect(walk.dialog.get_by_text("Waiting for MacBook…")).to_be_visible()
    other.paired("Paired with MacBook.")
    walk.says("Paired with MacBook")
    expect(page.locator("dialog[open]")).to_have_count(0)

    other.view |= {"devices": [], "met": None}
    walk.go("Devices")
    walk.button("Connect a computer").click()
    walk.dialog.get_by_text("They don’t find each other?").click()
    walk.dialog.get_by_label("Address on the other computer").fill("192.168.1.31")
    walk.dialog.get_by_label("Code on the other computer").fill("abcdefghjklm")
    walk.button("Connect with this code").click()
    walk.says("Paired with MacBook. 2 keys added.")
    expect(page.locator("dialog[open]")).to_have_count(0)
    page.wait_for_timeout(300)
    assert other.calls[-1] == "DELETE pairing", other.calls


def keep_a_phone(walk, other):
    """A phone that stays connected is listed, and can be removed."""
    page = walk.page
    walk.button("Show QR code").click()
    expect(walk.dialog.get_by_text("Keep this phone connected")).to_be_visible()
    walk.shot("phone-1-code", full=False)
    other.keep_phone()
    walk.says("iPhone stays connected")
    expect(page.locator("dialog[open]")).to_have_count(0)
    expect(page.get_by_text("Last used 2 hours ago")).to_be_visible()
    expect(page.locator("#live")).to_have_text("Shared with 2 devices")
    walk.shot("phone-2-kept")
    walk.button("Remove iPhone").click()
    expect(walk.dialog.get_by_text("Keys already copied stay on the phone.")).to_be_visible()
    walk.button("Remove", walk.dialog).click()
    walk.says("iPhone removed")
    expect(page.get_by_text("Last used")).to_have_count(0)


def drop_a_file(walk, folder):
    """A share file made here and dropped back on the page."""
    page, words = walk.page, "correct horse battery"
    walk.button("Make a share file").click()
    for field in walk.dialog.locator("input[type=password]").all():
        field.fill(words)
    walk.button("Make the file").click()
    with page.expect_download() as download:
        walk.button("Save file").click()
    path = folder / "keys.qms"
    download.value.save_as(path)
    walk.button("Close", walk.dialog.locator(".actions")).click()
    drop = """([name, bytes]) => {
        const data = new DataTransfer();
        data.items.add(new File([new Uint8Array(bytes)], name));
        for (const type of ['dragover', 'drop'])
            document.body.dispatchEvent(new DragEvent(type, {
                dataTransfer: data, bubbles: true, cancelable: true}));
    }"""
    page.evaluate(drop, ["notes.pdf", [1]])
    walk.says("Only a QuotaMesh share file can be dropped here")
    expect(page.locator("dialog[open]")).to_have_count(0)
    page.evaluate(drop, ["keys.qms", list(path.read_bytes())])
    expect(walk.dialog.get_by_text("keys.qms")).to_be_visible()
    walk.shot("file-dropped", full=False)
    walk.dialog.get_by_label("Passphrase").fill(words)
    walk.button("Add the keys").click()
    walk.says("You already have everything in this file")


def app_share_file(walk, app, folder):
    """In the desktop app: send the saved file, and take one that was opened with the app."""
    page, words = walk.page, "correct horse battery"
    dialogs = app.state.desktop = DesktopDialogs()
    dialogs.save = folder / "saved.qms"
    for system, label in (("mac", "Send with AirDrop"), ("windows", "Show in folder")):
        dialogs.system, dialogs.sent = system, None
        page.reload()
        walk.button("Make a share file").click()
        for field in walk.dialog.locator("input[type=password]").all():
            field.fill(words)
        walk.button("Save file").click()
        walk.button(label).click()
        expect(page.locator("[aria-busy]")).to_have_count(0)
        assert dialogs.sent == dialogs.save
        walk.shot(f"file-saved-{system}", full=False)
        if system == "windows":
            dialogs.save.rename(folder / "moved.qms")
            walk.button(label).click()
            walk.says("Find the file where you saved it")
            # A message in the window never covers the buttons of the dialog it belongs to.
        walk.button("Done").click()
    assert dialogs.offer_share_file(folder / "moved.qms")
    page.evaluate("QM.openShare({waiting: true})")
    page.evaluate("QM.openShare({waiting: true})")  # A second file replaces the first.
    expect(page.locator("dialog[open]")).to_have_count(1)
    expect(walk.dialog.get_by_label("Passphrase")).to_be_focused()
    walk.shot("file-opened-with-app", full=False)
    page.keyboard.type("not the right words")
    walk.expected = 1
    page.keyboard.press("Enter")
    expect(page.locator("#toast.bad")).to_be_visible()
    walk.dialog.get_by_label("Passphrase").fill(words)
    walk.button("Add the keys").click()
    walk.says("You already have everything in this file")
    expect(page.locator("dialog[open]")).to_have_count(0)
    assert not dialogs.share_waits()


def devices_journey(browser, shots, label="", **options):
    with TemporaryDirectory(prefix="quotamesh-browser-", ignore_cleanup_errors=True) as directory:
        root = Path(directory).resolve()
        app = create_app(root / "data", httpx.MockTransport(StandIns()))
        with serve(app, free_port()) as link:
            context = browser.new_context(**options)
            other = OtherDevices(context)
            folder = shots and shots / f"devices{label}"
            if folder:
                folder.mkdir(exist_ok=True)
            walk = Walk(context.new_page(), folder)
            walk.page.goto(link)
            origin = link.split("/bootstrap")[0]
            for name in ("Router", "Mail"):
                reply = context.request.post(
                    origin + "/api/secrets",
                    data={"name": name, "value": f"made-up-{name}"},
                    headers={"Origin": origin},
                )
                assert reply.ok, reply.text()
            walk.page.reload()
            walk.go("Devices")
            walk.shot("devices")
            connect_computers(walk, other)
            sizes = walk.page.evaluate("[document.documentElement.scrollWidth, innerWidth]")
            assert sizes[0] <= sizes[1], sizes
            cancel_and_answer(walk, other)
            keep_a_phone(walk, other)
            drop_a_file(walk, root)
            app_share_file(walk, app, root)
            assert not walk.problems, walk.problems
            context.close()


def demo_journey(browser, app, port, shots):
    with serve(app, port) as link:
        context = browser.new_context(color_scheme="dark")
        walk = Walk(context.new_page(), shots)
        walk.page.goto(link)
        expect(walk.page.get_by_text("research-agent switched to")).to_be_visible()
        check_pages(walk, "demo-dark")
        assert not walk.problems, walk.problems
        context.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path, help="write screenshots to this folder")
    shots = parser.parse_args().screenshots
    if shots:
        shots.mkdir(parents=True, exist_ok=True)
    # Never change what starts with the computer this runs on.
    autostart.enabled, autostart.switch = lambda: False, lambda *_: None
    with TemporaryDirectory(prefix="quotamesh-browser-", ignore_cleanup_errors=True) as directory:
        port = free_port()
        demo = create_demo(Path(directory).resolve(), port)
        with sync_playwright() as playwright:
            path = os.environ.get("CHROMIUM_PATH")
            browser = playwright.chromium.launch(executable_path=path)
            first_run_journey(browser, shots)
            print("First run, use another key, connect, undo, recharge, keys, settings: passed")
            desktop_journey(browser, shots)
            print("Desktop app: first scan, recovery file, copy, folder dialog: passed")
            devices_journey(browser, shots, viewport={"width": 1180, "height": 860})
            devices_journey(
                browser,
                shots,
                "-phone-dark",
                viewport={"width": 390, "height": 800},
                color_scheme="dark",
            )
            print("Connect a computer, keep a phone, share files: passed")
            demo_journey(browser, demo, port, shots)
            print("Demo, dark and phone layouts: passed")
            browser.close()


if __name__ == "__main__":
    main()
