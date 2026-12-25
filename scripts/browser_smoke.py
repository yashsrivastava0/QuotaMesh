"""Walk through the dashboard in a real browser, the way a new user would.

Sample projects, made-up keys and stand-in services: nothing leaves the computer.

    python scripts/browser_smoke.py --screenshots output/browser

CHROMIUM_PATH chooses another browser than the one Playwright installs.
"""

import argparse
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
import uvicorn
from playwright.sync_api import expect, sync_playwright

# Set before the first vault opens: a test must not touch the computer's credential store.
os.environ["QUOTAMESH_KEYCHAIN"] = "off"

from quotamesh import autostart
from quotamesh.app import create_app
from quotamesh.demo import StandIns, create_demo, made_up, write_projects
from quotamesh.envfile import parse_env
from quotamesh.library import Library
from quotamesh.security import mint_bootstrap_token
from quotamesh.store import Store
from quotamesh.sync import Sync

PAGES = {"Home": "/", "Keys": "/keys", "Projects": "/projects", "Settings": "/settings"}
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


@contextmanager
def own_home(folder):
    """A home folder of its own, so that nothing here reads or changes the real one."""
    moved = {
        "HOME": folder,
        "USERPROFILE": folder,
        "CLAUDE_CONFIG_DIR": folder / ".claude",
        "CODEX_HOME": folder / ".codex",
    }
    before = {name: os.environ.get(name) for name in moved}
    for agent in (".claude", ".codex"):  # both agents count as installed on this computer
        (folder / agent).mkdir(parents=True, exist_ok=True)
    os.environ.update({name: str(path) for name, path in moved.items()})
    try:
        yield folder
    finally:
        for name, value in before.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


# A status that reaches beyond its column, or that its column cuts off.
CLIPPED = """() => [...document.querySelectorAll('main .cell.state')].filter(cell => {
  const status = cell.querySelector('.status');
  if (!status || !cell.offsetParent) return false;
  return cell.scrollWidth > cell.clientWidth + 1
    || status.getBoundingClientRect().right > cell.getBoundingClientRect().right + 1;
}).map(cell => cell.textContent)"""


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
            self.page.wait_for_timeout(250)  # let transitions end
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

    def filters(self):
        """The lists to filter with wait behind one button."""
        if not self.page.get_by_label("Any status").is_visible():
            self.button(re.compile("^Filter")).click()

    def card(self, heading):
        return self.page.locator("section.card").filter(
            has=self.page.get_by_role("heading", name=heading, exact=True)
        )

    def recent_changes(self):
        """History is folded away until its heading is pressed."""
        history = self.page.locator(".fold-card details")
        expect(history.locator("ul")).to_be_hidden()
        history.locator("summary").click()
        return history


def counters_add_up(page):
    """The chips on Home and the line above them count the same keys."""
    line = page.get_by_text(re.compile(r"^\d+ keys? in \d+ projects?$")).inner_text()
    chips = page.locator(".stat strong").all_inner_texts()
    assert sum(map(int, chips)) == int(line.split()[0]), (line, chips)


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
    expect(page.get_by_text("18 keys in 4 projects", exact=True)).to_be_visible()
    expect(page.locator(".stat.no_credit")).to_contain_text("1")
    page.get_by_label("Who pays for client-site").select_option("Company")
    expect(page.get_by_label("Who pays for client-site")).to_have_count(0)
    shop = page.get_by_label("Who pays for online-shop")
    if sys.platform == "darwin":  # an arrow key opens the list there
        shop.select_option("Company")
    else:
        shop.press("ArrowDown")
        expect(shop).to_have_value("Company")
        page.wait_for_timeout(300)
        assert shop.count() == 1, "A choice made with an arrow key waits for Enter"
        shop.press("Enter")
    expect(shop).to_have_count(0)
    # A name that is not in the list yet.
    page.get_by_label("Who pays for research-agent").select_option(label="Someone else…")
    page.get_by_label("Who pays for research-agent").fill("Asha")
    page.keyboard.press("Enter")
    expect(page.get_by_label("Who pays for research-agent")).to_have_count(0)
    expect(page.get_by_label("Who pays for blog")).to_be_focused()  # the next one in the list
    # One list, with what others can read already at the top of it.
    needs = walk.card("Needs you").locator("li.issue")
    expect(needs.first).to_contain_text("visitors can take this key")
    more = walk.button(re.compile("^Show all"), walk.card("Needs you"))
    if more.count():
        more.click()
    expect(page.get_by_text(re.compile("Claude.* has no credit")).first).to_be_visible()
    expect(page.get_by_text("GitHub · client-site · Company expires in 5 days")).to_be_visible()
    expect(walk.card("When you have time")).to_contain_text("Written in code: 1 key")
    counters_add_up(page)
    walk.shot("02-home")
    walk.button("No, thanks").click()
    expect(page.get_by_text("Look at this computer’s tools too?")).to_have_count(0)


def write_another_key(walk, env):
    """The simple repair: put a working key of the same owner into the file."""
    walk.button("Use another key").first.click()
    walk.button("Show the lines", walk.dialog).click()
    expect(walk.dialog.locator(".lines")).to_be_visible()
    walk.shot("03-use-another-key", full=False)
    old = values(env)["ANTHROPIC_API_KEY"]
    walk.button("Change 1 file", walk.dialog).click()
    expect(walk.dialog).to_contain_text("Changed 1 file")
    assert values(env)["ANTHROPIC_API_KEY"] != old
    walk.button("Done", walk.dialog).click()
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
    expect(walk.dialog).to_contain_text("Did the file save?")
    walk.shot("04b-did-it-save", full=False)
    assert env.read_bytes() == before, "Connect waits until the person saw the file"
    walk.button("Yes, it is saved").click()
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
    # Where a limit is set, the person reads what it counts.
    counted = "Limits are counted for Claude, OpenAI and Gemini only, and are close estimates"
    walk.button(f"Spending limit for {project}").click()
    expect(walk.dialog).to_contain_text(counted)
    walk.dialog.get_by_label("Dollars per day").fill("5")
    walk.button("Save", walk.dialog).click()
    expect(page.locator("dialog[open]")).to_have_count(0)
    expect(card).to_contain_text("Limit: $5.00 per day")
    expect(card).to_contain_text(counted)
    walk.button(f"Undo Connect for {project}").click()
    walk.button("Undo Connect", walk.dialog).click()
    expect(card.locator(".linked")).to_have_count(0)
    assert env.read_bytes() == before, "Undo must give back the identical file"


def recharge(walk, services):
    """An empty key works again as soon as a check sees its credit."""
    walk.go("Keys")
    walk.filters()
    walk.page.get_by_label("Any status").select_option("no_credit")
    expect(walk.button("Filter (1)")).to_be_visible()
    row = walk.page.locator(".key-row .key-main")
    expect(row).to_have_count(1)
    row.click()
    walk.shot("06-key", full=False)
    services.empty.clear()
    walk.button("Check now").click()
    walk.says("works")
    walk.button("Close", walk.dialog).click()
    walk.go("Home")
    expect(walk.recent_changes()).to_contain_text(re.compile("Claude.* has credit again"))


def look_after_keys(walk, secret):
    """Search, reveal, credit, add a password, and an error that says what happened."""
    page = walk.page
    walk.go("Keys")
    walk.filters()
    page.get_by_label("Any status").select_option("")
    page.locator("h1").click()
    page.keyboard.press("/")
    page.keyboard.type("stripe_secret")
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
    walk.dialog.get_by_text("More", exact=True).click()
    page.get_by_label("Credit in dollars").fill("20")
    walk.button("Set credit").click()
    expect(walk.dialog.get_by_text("$20.00 left")).to_be_visible()
    walk.button("Close", walk.dialog).click()
    walk.button("Add key").click()
    walk.button("Password or other secret").click()
    page.get_by_label("Name", exact=True).fill("Hosting login")
    page.get_by_label("Email or user name").fill("admin@example.com")
    walk.button("Make one").click()
    assert re.fullmatch(r"\w{40}", page.get_by_label("Password, secret or ID").input_value())
    walk.shot("06-password", full=False)
    page.get_by_label("Password, secret or ID").fill("Tr0ub4dor&3")
    page.get_by_label("Website").fill("example.com/login")
    walk.button("Personal", walk.dialog.locator("form:not([hidden])")).click()
    walk.button("Save", walk.dialog).click()
    expect(page.locator("dialog[open]")).to_have_count(0)
    page.get_by_label("Search keys").fill("")
    page.get_by_text("Hosting login").click()
    expect(walk.dialog.get_by_role("link", name="Open example.com")).to_be_visible()
    walk.button("Close", walk.dialog).click()
    walk.shot("07-keys")
    page.get_by_label("Search keys").fill("github")
    page.locator(".key-row .key-main").click()
    expect(walk.dialog.get_by_text("example-studio · dev@example.com")).to_be_visible()
    page.get_by_label("Email", exact=True).fill("team@example.com")
    page.keyboard.press("Tab")
    walk.says("Saved")
    walk.dialog.get_by_text("More", exact=True).click()
    page.get_by_label("Password of the GitHub account").fill("Another-Passw0rd")
    walk.button("Save password").click()
    walk.button("GitHub login", walk.dialog).click()
    expect(walk.dialog.locator("h2")).to_have_text("GitHub login")
    walk.button("Close", walk.dialog).click()
    walk.go("Settings")
    page.route("**/api/settings", lambda route: route.fulfill(status=500, json={}))
    walk.expected = 1
    page.get_by_label("Check keys automatically").click()
    expect(page.locator("#toast.bad")).to_be_visible()
    page.unroute("**/api/settings")


def small_mishaps(walk):
    """What once went wrong: lost text, wrong dates, hidden ticks, double clicks, lost focus."""
    page = walk.page
    page.goto(page.url.rpartition("/")[0] + "/keys")
    # The order of the types is the same from the first moment.
    expect(page.locator(".group h2").last).to_contain_text("IDs and public keys")
    walk.button("Add key").click()
    page.get_by_label("Paste a key").fill("hello world")
    walk.expected = 1
    walk.button("Save", walk.dialog).click()
    walk.says("No key was found")
    walk.button("Close", walk.dialog).click()

    row = page.locator(".key-row .key-main", has_text="GitHub").first
    row.dblclick()
    page.wait_for_timeout(300)
    expect(walk.dialog).to_have_count(1)
    walk.dialog.get_by_text("More", exact=True).click()
    ends = walk.dialog.locator("input[name=expires]")
    for days, text in ((3, "Expires in 3 days."), (1, "Expires tomorrow."), (0, "Expires today.")):
        ends.fill(f"{date.today() + timedelta(days):%Y-%m-%d}")
        # Enter saves at once. Tab only moves on to the month or the year inside the field, and
        # a redraw between the two keys then left the date unsaved now and then.
        ends.press("Enter")
        expect(walk.dialog.get_by_text(text, exact=True)).to_be_visible()
    past = date.today() - timedelta(1)
    ends.fill(f"{past:%Y-%m-%d}")
    ends.press("Enter")
    expect(
        walk.dialog.get_by_text(f"Expired on {past:%b} {past.day}, {past.year}.")
    ).to_be_visible()
    ends.fill("")
    ends.press("Enter")
    expect(walk.dialog.get_by_text("Expire", exact=False).locator("css=p.notice")).to_have_count(0)
    page.keyboard.press("Escape")

    row = page.locator(".key-row .key-main", has_text="Tavily").first
    row.press("Enter")
    walk.dialog.get_by_text("More", exact=True).click()
    password = page.get_by_label("Password of the Tavily account")
    password.fill("not saved yet")
    walk.button("Office", walk.dialog).click()
    expect(walk.button("Office", walk.dialog)).to_have_attribute("aria-pressed", "true")
    expect(password).to_have_value("not saved yet")
    page.wait_for_timeout(500)  # a double click ends sooner
    page.mouse.click(20, 400)  # beside the panel
    walk.says("not saved yet")
    expect(walk.dialog).to_have_count(1)
    page.keyboard.press("Escape")
    expect(walk.dialog).to_have_count(0)
    expect(row).to_be_focused()

    row.click()
    page.go_back()
    expect(walk.dialog).to_have_count(0)
    walk.go("Projects")
    walk.button("Kept copies of .env in research-agent").dblclick()
    page.wait_for_timeout(300)
    expect(walk.dialog).to_have_count(1)
    walk.button("Close", walk.dialog).click()
    expect(walk.button("Kept copies of .env in research-agent")).to_be_focused()

    walk.go("Keys")
    walk.button("Select").click()
    page.locator(".key-main", has_text="Tavily").click()  # the whole row ticks
    page.get_by_label("Select Firecrawl").check()
    page.get_by_label("Search keys").fill("github")
    expect(page.locator(".bar")).to_contain_text("2 selected, 2 not shown")
    walk.button("Done").click()
    walk.filters()
    page.get_by_label("Any type").select_option(label="Developer")
    page.locator("h1").click()
    walk.button("Clear filters").click()
    expect(page.get_by_label("Search keys")).to_have_value("")
    expect(walk.button("Clear filters")).to_have_count(0)


def several_at_once(walk):
    """Tag, copy and share several keys, and open a share the way another person would."""
    page = walk.page
    walk.go("Keys")
    page.get_by_label("Search keys").fill("")
    walk.filters()
    page.get_by_label("Any status").select_option("")
    for name in ("By project", "By account", "By owner", "By tag", "By device"):
        page.get_by_label("Group").select_option(label=name)
        page.locator("h1").click()
        expect(page.locator(".group").first).to_be_visible()
        walk.shot("08-keys-" + name.lower().replace(" ", "-"))
    page.get_by_label("Group").select_option(label="By type")
    walk.button("Select").click()
    page.get_by_label("Select Tavily").check()
    page.get_by_label("Select Firecrawl").check()
    walk.button("Tags…").click()
    walk.button("Client", walk.dialog).click()
    page.get_by_label("Another tag").fill("Search")
    page.keyboard.press("Enter")
    walk.shot("09-tags", full=False)
    walk.button("Save", walk.dialog).click()
    walk.says("Saved")
    walk.button("Copy as .env").click()
    walk.says("Copied 2 lines")
    lines = page.evaluate("navigator.clipboard.readText()").splitlines()
    assert [line.partition("=")[0] for line in lines] == ["TAVILY_API_KEY", "FIRECRAWL_API_KEY"]
    walk.shot("10-select", full=False)
    walk.button("Share…").click()
    walk.dialog.get_by_label("Who gets it").fill("Sam")
    walk.button("Make the text", walk.dialog).click()
    text = page.get_by_label("Encrypted text").input_value()
    code = walk.dialog.locator(".code").inner_text()
    assert text.startswith("quotamesh-share:") and lines[0].partition("=")[2] not in text
    walk.shot("11-share", full=False)
    walk.button("Close", walk.dialog).click()
    walk.button("Remove").click()
    walk.button("Remove", walk.dialog).click()
    walk.says("Removed 2")
    walk.button("Done").click()
    page.get_by_label("Search keys").fill("tavily")
    expect(page.locator(".key-row")).to_have_count(0)
    walk.button("Add key").click()
    page.get_by_label("Paste a key").fill(text)
    page.get_by_label("Code of this share").fill(code.lower())
    walk.shot("12-open-share", full=False)
    walk.button("Save", walk.dialog).click()
    walk.says("Added 2 entries")
    expect(page.locator(".key-row")).to_have_count(1)
    expect(page.locator(".key-row")).to_contain_text("Client · Search")
    page.get_by_label("Search keys").fill("")


def lose_and_share_files(walk, env, cloud):
    """A deleted .env file comes back, and another device joins with the code."""
    page, before = walk.page, env.read_bytes()
    env.unlink()
    walk.go("Projects")
    walk.button("Put back .env of research-agent").click()
    walk.says("Created")
    assert env.read_bytes() == before
    page.get_by_text("4 IDs and public keys").click()
    expect(page.get_by_text("Vercel · Project ID")).to_be_visible()
    walk.button("Kept copies of .env in research-agent").click()
    walk.button("Show", walk.dialog).first.click()
    expect(walk.dialog.locator("pre")).to_contain_text("GEMINI_API_KEY=")
    walk.shot("13-kept-file", full=False)
    walk.button("Close", walk.dialog).click()
    walk.go("Settings")
    walk.button("Share with my devices").click()
    walk.button("Another folder…", walk.dialog, exact=False).click()
    page.get_by_label("Folder path").fill(str(cloud))
    walk.button("Go").click()
    expect(page.get_by_label("Folder path")).to_have_value(str(cloud))
    walk.button("Use this folder").click()
    code = walk.dialog.locator(".code").inner_text()
    walk.shot("14-device-code", full=False)
    walk.button("Done", walk.dialog).click()
    other = Library(Store(cloud.parent / "other-data"))
    assert Sync(other).start(str(cloud), code)["joined"]
    walk.button("Update now").click()
    walk.says("Up to date")
    expect(page.get_by_label("Name of this device")).to_be_visible()
    walk.shot("15-settings")
    saved = {key["label"] for key in other.all_keys()}
    assert {"Tavily", "Hosting login", "GitHub"} <= saved, saved


def look_after_settings(walk, home, folder):
    """Say who pays by folder, and turn the coding agents on and off again."""
    page = walk.page
    walk.go("Settings")
    expect(walk.card("Keep running").get_by_label("Start QuotaMesh when I sign in")).to_be_visible()
    who = walk.card("Who pays")
    expect(who).to_contain_text("A project takes its payer from the closest folder.")
    everything = who.get_by_label("Who pays for everything else on this computer")
    everything.select_option("Mine")
    walk.says("Saved")
    expect(everything).to_have_value("Mine")
    walk.button("Add a folder", who).click()
    page.get_by_label("Folder path").fill(str(folder))
    walk.button("Go").click()
    expect(page.get_by_label("Folder path")).to_have_value(str(folder))
    walk.button("Use this folder").click()
    page.get_by_role("combobox", name="Who pays for this folder").select_option("Company")
    expect(page.locator("dialog[open]")).to_have_count(0)
    rule = who.get_by_label(f"Who pays for {folder}")
    expect(rule).to_have_value("Company")
    walk.shot("16-who-pays")
    walk.button(f"Remove the payer of {folder}", who).click()
    expect(rule).to_have_count(0)

    agents = walk.card("Coding agents")
    expect(agents).to_contain_text("you never paste a key into a chat")
    expect(agents).to_contain_text("open /hooks once and trust the new hooks")
    expect(agents).to_contain_text("/plan opens plan mode instead of its side panel")
    expect(agents).to_contain_text("agent on")
    expect(agents.locator(".status.off")).to_have_count(2)
    walk.button("Set up both", agents).click()
    expect(agents.locator(".status.working")).to_have_count(2)
    expect(agents).to_contain_text("Claude Code: on. Type /keys in a project.")
    expect(agents).to_contain_text("open /hooks in Codex once")
    expect(walk.button("Set up both", agents)).to_have_count(0)
    assert (home / ".claude/skills/keys/SKILL.md").is_file()
    assert (home / ".agents/skills/keys/SKILL.md").is_file()
    walk.shot("17-coding-agents")
    walk.button("Turn off Claude Code", agents).click()
    expect(agents).to_contain_text("Claude Code: removed.")
    walk.button("Turn off Codex", agents).click()
    expect(agents.locator(".status.off")).to_have_count(2)
    assert not list(home.rglob("SKILL.md"))


def check_pages(walk, label):
    """Every page fits the window and has one heading, at desktop and phone width."""
    for size, (width, height) in SIZES.items():
        walk.page.set_viewport_size({"width": width, "height": height})
        for name in PAGES:
            walk.go(name)
            assert walk.page.locator("h1").count() == 1
            sizes = walk.page.evaluate("[document.documentElement.scrollWidth, innerWidth]")
            assert sizes[0] <= sizes[1], (name, size, sizes)
            assert walk.page.evaluate(CLIPPED) == [], (name, size)
            walk.shot(f"{label}-{size}-{name.lower()}")
    # The lists to filter with wait behind one button.
    walk.page.reload()
    walk.go("Keys")
    expect(walk.page.get_by_label("Any status")).to_be_hidden()
    walk.button("Filter").click()
    walk.page.get_by_label("Any status").select_option("working")
    walk.page.locator("h1").click()
    expect(walk.button("Filter (1)")).to_be_visible()
    walk.shot(f"{label}-phone-filter", full=False)
    walk.button("Clear filters").click()
    walk.page.locator(".key-row .key-main").first.click()
    box = walk.button("Check now").bounding_box()
    assert box["x"] + box["width"] <= walk.page.viewport_size["width"]
    walk.shot(f"{label}-phone-key", full=False)
    walk.button("Close", walk.dialog).click()


def first_run_journey(browser, shots, pause=0.0, **options):
    services = StandIns()
    with (
        TemporaryDirectory(prefix="quotamesh-browser-", ignore_cleanup_errors=True) as directory,
        own_home(Path(directory).resolve() / "home") as home,
    ):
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
            small_mishaps(walk)
            context.grant_permissions(["clipboard-read", "clipboard-write"])
            several_at_once(walk)
            (root / "cloud").mkdir()
            lose_and_share_files(walk, folder / "research-agent/.env", root / "cloud")
            if not pause:
                look_after_settings(walk, home, folder)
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

    def copy(self, text, *, secret=False):
        self.copied = text

    def notify(self, text):
        self.told = text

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
        with own_home(home), serve(app, free_port()) as link:
            context = browser.new_context(viewport={"width": 1180, "height": 800})
            walk = Walk(context.new_page(), shots)
            page = walk.page
            page.goto(link)
            expect(page.get_by_text("18 keys in 4 projects", exact=True)).to_be_visible()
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
            page.get_by_label("Search keys").fill("stripe_secret")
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
            # A folder rule is chosen with the dialog of the system.
            walk.button("Add a folder").click()
            page.get_by_role("combobox", name="Who pays for this folder").select_option("Company")
            rule = page.get_by_label(f"Who pays for {dialogs.folder}")
            expect(rule).to_have_value("Company")
            walk.button("Restore from a file").click()
            expect(page.locator("[aria-busy]")).to_have_count(0)
            assert dialogs.asked
            walk.shot("app-settings")
            assert not walk.problems, walk.problems
            context.close()


def committed_by_mistake(project, file):
    """A repository whose first commit has the keys and whose second one took them out."""
    who = [
        "-c",
        "user.name=Sample",
        "-c",
        "user.email=dev@example.com",
        "-c",
        "commit.gpgsign=false",
    ]
    for command in (
        ["init", "-q"],
        ["add", "-f", file],
        [*who, "commit", "-qm", "First version"],
        ["rm", "-q", "--cached", file],
        [*who, "commit", "-qm", "Take the keys out"],
    ):
        subprocess.run(["git", "-C", str(project), *command], check=True)


def care_journey(browser, app, port, shots):
    """Files and keys that need care: every change is shown first, and the file has it afterwards."""
    folder, library = app.state.demo_folder, app.state.library
    committed_by_mistake(folder / "client-site", "server/.env")
    with serve(app, port) as link:
        context = browser.new_context(viewport={"width": 1280, "height": 860})
        walk = Walk(context.new_page(), shots)
        page = walk.page
        page.goto(link)

        # Lines that a program overwrote come back.
        env = folder / "blog/.env.local"
        assert "DATABASE_URL" not in env.read_text()
        walk.button("Bring them back").first.click()
        expect(walk.dialog.locator("h2")).to_have_text("Check-up of blog")
        walk.shot("20-check-up", full=False)
        walk.button("Bring them back", walk.dialog).click()
        expect(walk.dialog.locator(".lines")).to_contain_text("NEXTAUTH_SECRET=")
        walk.shot("21-lines", full=False)
        walk.button("Change the file", walk.dialog).click()
        walk.says("Done")
        assert {"DATABASE_URL", "NEXTAUTH_SECRET", "NEXT_PUBLIC_THEME"} <= values(env).keys()
        expect(walk.dialog.get_by_text("Nothing is missing", exact=False)).to_be_visible()
        walk.button("Close", walk.dialog).click()

        # A variable that a colleague added is filled from a saved key. Back keeps what was typed,
        # and a file that changed meanwhile is shown again instead of leading nowhere.
        walk.go("Projects")
        walk.button("Check-up of online-shop", exact=False).click()
        choice = walk.dialog.get_by_label("RESEND_API_KEY", exact=True)
        expect(choice).to_contain_text("Resend")
        walk.shot("22-missing", full=False)
        resend = choice.input_value()
        choice.select_option("text")
        walk.dialog.get_by_label("Value of RESEND_API_KEY").fill("typed")
        walk.button("Show the lines", walk.dialog).first.click()
        walk.button("Back", walk.dialog).click()
        expect(walk.dialog.get_by_label("Value of RESEND_API_KEY")).to_have_value("typed")
        choice.select_option(resend)
        walk.button("Show the lines", walk.dialog).first.click()
        expect(walk.dialog.locator(".lines")).to_be_visible()
        shop = folder / "online-shop/backend/.env"
        shop.write_text("# Changed meanwhile\n" + shop.read_text())
        walk.expected += 1
        walk.button("Change the file", walk.dialog).click()
        walk.says("changed in the meantime")
        expect(walk.button("Change the file", walk.dialog)).to_be_enabled()
        walk.button("Change the file", walk.dialog).click()
        walk.says("Done")
        resend = values(folder / "client-site/server/.env")["RESEND_API_KEY"]
        assert values(folder / "online-shop/backend/.env")["RESEND_API_KEY"] == resend
        walk.button("Keep them out of Git", walk.dialog).click()
        walk.button("Create the file", walk.dialog).click()
        expect(walk.button("Create the file", walk.dialog)).to_have_count(0)
        expect(walk.dialog.get_by_text("The next commit would take")).to_have_count(0)
        assert ".env" in (folder / "online-shop/.gitignore").read_text()
        walk.button("Close", walk.dialog).click()

        # A new checkout takes the files of the other one.
        walk.button("Set up online-shop-new-design").click()
        walk.button("Take its files", walk.dialog).click()
        walk.button("Create 3 files", walk.dialog).click()
        expect(walk.button("Create 3 files", walk.dialog)).to_have_count(0)
        expect(walk.dialog.get_by_text("This copy has no .env file yet")).to_have_count(0)
        assert (folder / "online-shop-new-design/backend/.env").is_file()
        walk.button("Close", walk.dialog).click()

        # A key leaks: the new one is checked, written, and the old one is watched.
        walk.go("Keys")
        page.get_by_label("Search keys").fill("resend")
        page.locator(".key-row .key-main").first.click()
        walk.shot("23-key", full=False)
        walk.button("It leaked", walk.dialog).click()
        fresh = made_up("re" + "_", 32)
        walk.dialog.get_by_label("Paste it here").fill(fresh)
        walk.button("Check it and show the lines", walk.dialog).click()
        expect(walk.dialog.locator(".lines").first).to_be_visible()
        walk.shot("24-change", full=False)
        walk.button("Change", walk.dialog, exact=False).click()
        expect(walk.dialog.get_by_text("What is left")).to_be_visible()
        deploy = "online-shop on Vercel: enter the new RESEND_API_KEY there, then deploy again."
        expect(walk.dialog.locator(".todo li", has_text=deploy)).to_have_count(1)
        walk.shot("25-left", full=False)
        for file in ("client-site/server/.env", "online-shop/backend/.env"):
            assert values(folder / file)["RESEND_API_KEY"] == fresh
        walk.button("Done", walk.dialog).click()
        walk.button("Close", walk.dialog).click()
        walk.go("Home")
        walk.button("Show all", exact=False).first.click()
        expect(page.get_by_text(re.compile("Resend.*: the old key still works"))).to_be_visible()

        # Hide a notice, and show it again.
        row = page.locator("li.issue", has_text=re.compile("Tavily.*: the old key still works"))
        walk.button("Hide", row, exact=False).click()
        expect(row).to_have_count(0)
        leak = walk.button(re.compile("Hide: Gemini.*visitors can take this key"))
        leak.click()
        expect(leak).to_have_count(0)
        expect(page.get_by_text("Sent to browsers", exact=False)).to_have_count(0)
        walk.go("Settings")
        walk.button("Show them again").click()
        walk.go("Home")
        expect(row).to_have_count(1)
        assert not library.waved_off()

        # Copies nobody thinks of: a chat, a command history and an old commit.
        walk.go("Settings")
        walk.button("Look for copies").click()
        expect(walk.dialog).to_contain_text("Commands you typed in Zsh")
        expect(walk.dialog).to_contain_text("Chats of Claude Code")
        walk.shot("28-copies", full=False)
        page.keyboard.press("Escape")
        walk.go("Projects")
        walk.button("Check-up of client-site", exact=False).click()
        walk.button("Look in old commits", walk.dialog).click()
        expect(walk.dialog.locator("h2")).to_have_text("Old commits of client-site")
        expect(walk.dialog).to_contain_text("Taken out later, but the old commit still has it.")
        walk.shot("29-commits", full=False)
        page.keyboard.press("Escape")
        page.keyboard.press("Escape")

        # Undo says which lines it could not put back, and works once the file is there again.
        agent = folder / "research-agent/.env"
        agent.rename(agent.with_name("notes.txt"))
        walk.button("Undo Connect for research-agent").click()
        walk.button("Undo Connect", walk.dialog).click()
        expect(walk.dialog.locator("h2")).to_have_text("research-agent is still connected")
        expect(walk.dialog).to_contain_text("ANTHROPIC_BASE_URL")
        walk.shot("30-not-undone", full=False)
        walk.button("Try again", walk.dialog).click()
        walk.says("still left")
        agent.with_name("notes.txt").rename(agent)
        walk.button("Try again", walk.dialog).click()
        walk.says("Undone")
        assert values(agent)["ANTHROPIC_API_KEY"].startswith("sk-ant-")

        # A project whose folder was deleted leaves the list when asked, and its keys stay.
        keys = len(library.all_keys())
        shutil.rmtree(folder / "blog")
        library.scan_folder(library.folders()[0]["id"])
        page.reload()
        walk.go("Projects")
        listed = (
            page.get_by_role("status").filter(has_text=re.compile(r"^\d+ projects$")).inner_text()
        )
        assert listed.split()[0] == page.locator("[data-badge=projects]").inner_text()
        walk.button("Remove blog from the list").click()
        walk.button("Remove", walk.dialog).click()
        walk.says("Removed")
        expect(walk.button("Remove blog from the list")).to_have_count(0)
        assert len(library.all_keys()) == keys

        # Lists to take along.
        walk.go("Settings")
        with page.expect_download() as calendar:
            walk.button("Save calendar file").click()
        assert "BEGIN:VEVENT" in calendar.value.path().read_text()
        walk.button("Make a list…").click()
        walk.dialog.get_by_label("For").select_option(label="client-site")
        walk.shot("27-list", full=False)
        with page.expect_download() as handover:
            walk.button("Save as a page to print", walk.dialog).click()
        page_text = handover.value.path().read_text()
        assert "client-site" in page_text and fresh not in page_text
        walk.button("Save everything…").click()
        walk.dialog.get_by_label("I know that anyone", exact=False).check()
        with page.expect_download() as everything:
            walk.button("Save the file", walk.dialog).click()
        assert fresh in everything.value.path().read_text()

        # Dates, the way to sign in and a payment, in the key's panel.
        walk.go("Keys")
        page.get_by_label("Search keys").fill("claude (2)")
        page.locator(".key-row .key-main").first.click()
        walk.button("I have just paid", walk.dialog).click()
        walk.says("every two minutes")
        walk.dialog.get_by_label("How you sign in there").fill("Google")
        walk.dialog.locator("h2").click()
        walk.says("Saved")
        walk.dialog.get_by_text("More", exact=True).click()
        # Digit by digit, as a person types it: the year is not saved before it is complete.
        walk.dialog.get_by_label("Remind me to change it on").focus()
        page.keyboard.type("05052027", delay=60)
        walk.dialog.locator("h2").click()
        walk.says("Saved")
        claude = next(k for k in library.all_keys() if k["label"] == "Claude (2)")
        assert claude["sign_in"] == "Google" and claude["renew_at"].startswith("2027-05-0")
        assert claude["paid_at"]
        walk.shot("26-key-dates", full=False)
        walk.button("Close", walk.dialog).click()

        # The longest status is shown whole, also where there is little room.
        page.get_by_label("Search keys").fill("")
        expect(page.get_by_text("Replaced, still works").first).to_be_visible()
        for width in (1280, 900, 390):
            page.set_viewport_size({"width": width, "height": 860})
            assert page.evaluate(CLIPPED) == [], width
        walk.shot("31-replaced-phone", full=False)
        assert not walk.problems, walk.problems
        context.close()


def demo_journey(browser, app, port, shots):
    with serve(app, port) as link:
        context = browser.new_context(color_scheme="dark")
        walk = Walk(context.new_page(), shots)
        walk.page.goto(link)
        expect(walk.recent_changes()).to_contain_text("research-agent switched to")
        counters_add_up(walk.page)

        # Keys are told apart by what they are for, not by a number.
        walk.go("Keys")
        rows = walk.page.locator(".group .key-main strong")
        expect(rows.first).to_be_visible()
        names = rows.all_text_contents()  # the folded group of IDs included
        assert len(set(names)) == len(names), names
        assert not [name for name in names if re.search(r"\(\d+\)$", name)], names
        assert "Claude · client-site · Company" in names, names

        # The demo shows the cards of Settings, and changes nothing outside itself.
        walk.go("Settings")
        agents = walk.card("Coding agents")
        expect(agents).to_contain_text("This is the demo")
        expect(agents.locator(".status.off")).to_have_count(2)
        expect(agents.get_by_role("button", name=re.compile("Set up|Turn o"))).to_have_count(0)
        who = walk.card("Who pays")
        expect(who.get_by_label("Who pays for everything else on this computer")).to_be_visible()
        check_pages(walk, "demo-dark")
        assert not walk.problems, walk.problems
        context.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path, help="write screenshots to this folder")
    parser.add_argument(
        "--only", choices=("first-run", "desktop", "demo", "care"), help="one part only"
    )
    options = parser.parse_args()
    shots = options.screenshots
    if shots:
        shots.mkdir(parents=True, exist_ok=True)
    # Never change what starts with the computer this runs on.
    autostart.enabled, autostart.switch = lambda: False, lambda *_: None
    with TemporaryDirectory(prefix="quotamesh-browser-", ignore_cleanup_errors=True) as directory:
        # Prepared first: it runs an event loop, which Playwright does not allow beside its own.
        demos = {
            name: (create_demo(Path(directory).resolve() / name, port), port)
            for name in ("demo", "care")
            if options.only in (None, name) and (port := free_port())
        }
        with sync_playwright() as playwright:
            path = os.environ.get("CHROMIUM_PATH")
            browser = playwright.chromium.launch(executable_path=path)
            if options.only in (None, "first-run"):
                first_run_journey(browser, shots)
                print("First run, use another key, connect, undo, recharge, keys, settings: passed")
                print("Tags, copy as .env, shares, kept files, another device: passed")
            if options.only in (None, "desktop"):
                desktop_journey(browser, shots)
                print("Desktop app: first scan, recovery file, copy, folder dialog: passed")
            if "care" in demos:
                care_journey(browser, *demos["care"], shots)
                print("Check-up, a new checkout, a leaked key, notices, dates, lists: passed")
            if "demo" in demos:
                demo_journey(browser, *demos["demo"], shots)
                print("Demo, dark and phone layouts: passed")
            browser.close()


if __name__ == "__main__":
    main()
