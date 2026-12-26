"""Walk through the dashboard in a real browser, the way a new user would.

Sample projects, made-up keys and stand-in services: nothing leaves the computer.

    python scripts/browser_smoke.py --screenshots output/browser

CHROMIUM_PATH chooses another browser than the one Playwright installs.
"""

import argparse
import os
import re
import socket
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
import uvicorn
from playwright.sync_api import expect, sync_playwright

# Set before the first vault opens: a test must not touch the computer's credential store.
os.environ["QUOTAMESH_KEYCHAIN"] = "off"

from quotamesh import autostart
from quotamesh.app import create_app
from quotamesh.demo import StandIns, create_demo, write_projects
from quotamesh.envfile import parse_env
from quotamesh.security import mint_bootstrap_token

PAGES = {
    "Home": "/",
    "Keys": "/keys",
    "Projects": "/projects",
    "Activity": "/activity",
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
    walk.button("Close", walk.dialog).click()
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
    walk.button("Reveal").click()
    expect(walk.dialog.locator("code.secret")).to_have_text(secret)
    walk.button("Hide").click()
    expect(walk.dialog.locator("code.secret")).not_to_have_text(secret)
    walk.button("Close", walk.dialog).click()
    page.get_by_label("Search keys").fill("openai")
    page.locator(".key-row .key-main").click()
    page.get_by_label("Credit in dollars").fill("20")
    walk.button("Set credit").click()
    expect(walk.dialog.get_by_text("$20.00 left")).to_be_visible()
    walk.button("Close", walk.dialog).click()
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
    walk.button("Close", walk.dialog).click()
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


class DesktopDialogs:
    """Stands in for a desktop app's native dialogs and clipboard."""

    system = "windows"
    folder = save = copied = None

    def choose_folder(self):
        return self.folder

    def choose_save_file(self, name):
        return self.save

    def copy(self, text):
        self.copied = text

    def restore(self):
        self.asked = True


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
            walk.button("Copy", exact=False).click()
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
            demo_journey(browser, demo, port, shots)
            print("Demo, dark and phone layouts: passed")
            browser.close()


if __name__ == "__main__":
    main()
