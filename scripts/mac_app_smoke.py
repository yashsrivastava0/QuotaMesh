"""Drive the built QuotaMesh.app on a Mac, from the outside, the way a person's Mac does.

It uses a temporary home with one made-up password, so nothing of yours is read and no service is
contacted. QuotaMesh must not be running.

    python scripts/mac_app_smoke.py dist/QuotaMesh.app --screenshots output/mac
"""

import argparse
import os
import plistlib
import secrets
import subprocess
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

ORIGIN = "http://127.0.0.1:8787"
PASSPHRASE = "correct horse battery"
# Tells macOS which files an app opens. Moving the app to Applications does the same.
REGISTER = (
    "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework"
    "/Support/lsregister"
)


def wait(check, what, seconds=60):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if result := check():
            return result
        time.sleep(0.25)
    raise SystemExit(f"FAILED: {what}")


def healthy():
    try:
        return httpx.get(ORIGIN + "/health", trust_env=False).status_code == 200
    except httpx.HTTPError:
        return False


def run(*command, check=True):
    done = subprocess.run(command, capture_output=True, text=True, timeout=60, check=False)
    if check and done.returncode:
        raise SystemExit(f"FAILED: {' '.join(command)}\n{done.stdout}{done.stderr}")
    return done.stdout


def ui(script):
    """Use the app's menus and keyboard. False when this terminal may not control the Mac."""
    tell = f'tell application "System Events" to tell process "QuotaMesh"\n{script}\nend tell'
    done = subprocess.run(
        ["osascript", "-e", tell], capture_output=True, text=True, timeout=60, check=False
    )
    if "not allowed" in done.stderr or "(-1719)" in done.stderr or "(-25211)" in done.stderr:
        return False
    if done.returncode:
        raise SystemExit("FAILED: " + done.stderr)
    return True


def menu(bar, item):
    return ui(f'click menu item "{item}" of menu 1 of menu bar item "{bar}" of menu bar 1')


def web_view_connected():
    """WebKit has a connection to the app. That does not yet mean the page's script has run."""
    listing = run("lsof", "-nP", "-iTCP:8787", "-sTCP:ESTABLISHED", check=False)
    return any(line.startswith("com.apple") for line in listing.splitlines())


def window_text():
    """The text in the window, read through accessibility. Empty when it cannot be read."""
    script = """set found to ""
tell application "System Events" to tell process "QuotaMesh"
    repeat with part in (entire contents of window 1)
        try
            set found to found & (value of part as text) & linefeed
        end try
        try
            set found to found & (name of part as text) & linefeed
        end try
    end repeat
end tell
return found"""
    try:
        done = subprocess.run(
            ["osascript", "-e", script], capture_output=True, text=True, timeout=60, check=False
        )
    except subprocess.TimeoutExpired:
        return ""
    return done.stdout


def home_drawn(seconds=30):
    """Wait for Home's count of keys, which only the page's script writes.

    Fails when the rest of the page can be read and the count never appears. False when
    accessibility cannot read the page at all.
    """
    deadline = time.monotonic() + seconds
    text = ""
    while time.monotonic() < deadline:
        text = window_text()
        if "1 key in 1 project" in text:
            return True
        time.sleep(0.5)
    if "Search or run" in text:  # Part of the page as served, before any script.
        raise SystemExit("FAILED: Home stayed empty")
    return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("app", type=Path)
    parser.add_argument("--screenshots", type=Path)
    options = parser.parse_args()
    app = options.app.resolve()
    program = str(app / "Contents/MacOS/QuotaMesh")
    if healthy():
        raise SystemExit("Quit QuotaMesh first.")

    def shot(name):
        if options.screenshots:
            options.screenshots.mkdir(parents=True, exist_ok=True)
            run("screencapture", "-x", str(options.screenshots / f"{name}.png"), check=False)

    def passed(text):
        print("ok  " + text, flush=True)

    def home_shot(name):
        if home_drawn():
            passed("Home drew its content")
        else:
            print("--  the page cannot be read from here: its screenshot may be early", flush=True)
            time.sleep(8)
        time.sleep(2)  # The cards fade in.
        shot(name)

    with TemporaryDirectory(prefix="quotamesh-mac-") as temporary:
        home, data = Path(temporary).resolve() / "home", Path(temporary).resolve() / "data"
        project = home / "Developer/shop"
        project.mkdir(parents=True)
        (home / "Pictures").mkdir()
        value = secrets.token_hex(12)
        for folder in (project, home / "Pictures"):
            (folder / ".env").write_text(f"APP_PASSWORD={value}\n", encoding="utf-8")
        settings = {"HOME": str(home), "QUOTAMESH_DATA_DIR": str(data)}
        environment = os.environ | settings
        # A home without a keychain makes macOS stop everything with a question.
        (home / "Library/Preferences").mkdir(parents=True)
        keychain = str(home / "test.keychain-db")
        for command in (
            ["create-keychain", "-p", "", keychain],
            ["list-keychains", "-d", "user", "-s", keychain],
            ["default-keychain", "-d", "user", "-s", keychain],
            ["unlock-keychain", "-p", "", keychain],
            ["set-keychain-settings", keychain],
        ):
            subprocess.run(["security", *command], env=environment, check=True, timeout=30)

        def launch(*arguments, file=None):
            extra = ["--stderr", str(home / "app.log")]
            extra += [part for k, v in settings.items() for part in ("--env", f"{k}={v}")]
            what = ["-a", str(app), str(file)] if file else [str(app)]
            run("open", *extra, *what, *(["--args", *arguments] if arguments else []))

        def quit_app():
            run("osascript", "-e", f'tell application "{app}" to quit')
            wait(lambda: not healthy(), "the app did not quit", 20)
            wait(lambda: not run("pgrep", "-f", program, check=False), "the process stayed", 20)

        def explain():
            """What the app was doing when a step failed."""
            shot("failed")
            if process := run("pgrep", "-f", program, check=False).split():
                print(run("sample", process[0], "1", "-mayDie", check=False)[:12000])
            if (home / "app.log").exists():
                print((home / "app.log").read_text(errors="replace")[-6000:])

        try:
            began = time.monotonic()
            launch()
            wait(healthy, "the app did not start")
            passed(f"started in {time.monotonic() - began:.1f} s")
            wait(web_view_connected, "the window did not show the dashboard")
            passed("the window asked for the dashboard")

            bearer = {"Authorization": "Bearer " + (data / "gateway-key").read_text().strip()}
            client = httpx.Client(base_url=ORIGIN, follow_redirects=True, trust_env=False)
            link = client.post("/api/session/link", headers=bearer).json()["url"]
            client.get(link).raise_for_status()

            def state():
                return client.get("/api/state").json()

            def share_file_waits():
                """Give the passphrase as the window does. It counts only while a file waits."""
                body = {"passphrase": PASSPHRASE, "waiting": True}
                reply = client.post("/api/desktop/open-share", json=body, timeout=60)
                return reply.is_success and "added" in reply.json()

            wait(lambda: state()["keys"] and not state()["scan"], "no key was found")
            found = state()
            assert found["desktop"] and [f["path"] for f in found["folders"]] == [
                str(home / "Developer")
            ], found["folders"]
            assert [p["name"] for p in found["projects"]] == ["shop"]
            passed("found the project and its key without being asked, and left Pictures alone")
            assert found["settings"]["vault"] == "keychain", found["settings"]["vault"]
            passed("the master key is in the macOS keychain")
            home_shot("home")
            log = home / "app.log"
            fallback = log.exists() and "Mac look" in log.read_text(errors="replace")
            assert not fallback, "part of the window's Mac look could not be set up"
            passed("the window has its unified title bar and translucent material")

            key = found["keys"][0]["id"]
            client.post(f"/api/desktop/keys/{key}/copy").raise_for_status()
            assert run("pbpaste") == value
            passed("copy reaches the clipboard")

            agent = home / "Library/LaunchAgents/io.github.yashsrivastava0.quotamesh.plist"
            client.post("/api/settings", json={"autostart": True}).raise_for_status()
            run("plutil", "-lint", str(agent))
            assert "--background" in plistlib.loads(agent.read_bytes())["ProgramArguments"]
            client.post("/api/settings", json={"autostart": False}).raise_for_status()
            assert not agent.exists()
            passed("open at login can be switched on and off")

            listed = subprocess.run(
                [program, "list"], capture_output=True, text=True, env=environment, check=True
            )
            assert "shop" in listed.stdout and value not in listed.stdout
            passed("the same program answers commands in a terminal")

            if menu("QuotaMesh", "Settings…"):
                time.sleep(2)
                shot("settings")
                ui('if name of window 1 is not "QuotaMesh" then error "the window lost its name"')
                menu("View", "Activity")
                time.sleep(2)
                shot("activity")
                passed("the hidden title keeps the window's name, and View opens Activity")
                answers = []
                for name, body in (
                    ("folder", None),
                    ("recovery", {"passphrase": PASSPHRASE}),
                ):
                    asking = threading.Thread(
                        target=lambda name=name, body=body: answers.append(
                            client.post(f"/api/desktop/{name}", json=body, timeout=60).json()
                        )
                    )
                    asking.start()
                    time.sleep(3)
                    shot(f"dialog-{name}")
                    assert asking.is_alive(), f"no {name} dialog: {answers}"
                    ui("key code 53")
                    asking.join(30)
                assert answers == [{"path": None}, {"saved": False}], answers
                passed("the menu, the folder dialog and the save dialog work and can be cancelled")
                menu("File", "Close Window")
                time.sleep(1)
                ui('if (count of windows) is not 0 then error "the window is still open"')
                assert healthy()
                passed("closing the window leaves QuotaMesh running")
                run("open", str(app))
                time.sleep(2)
                ui('if (count of windows) is 0 then error "the window did not come back"')
                passed("the Dock brings the window back")
            else:
                print("--  menus and dialogs not tried: this terminal may not control the Mac")

            quit_app()
            passed("quit stops everything")
            launch("--background")
            wait(healthy, "the app did not start again")
            time.sleep(3)
            assert not web_view_connected()
            passed("opened at login it has no window")
            shot("background")
            run("open", str(app))
            wait(web_view_connected, "opening the running app did not show its window")
            passed("opening it again shows the window")
            assert len(state()["keys"]) == 1
            home_shot("reopened")

            shared = home / "from my other Mac.qms"
            made = client.post("/api/share/file", json={"passphrase": PASSPHRASE}, timeout=60)
            shared.write_bytes(made.raise_for_status().content)
            assert not share_file_waits(), "a share file waits that nobody opened"
            run(REGISTER, "-f", str(app))
            run("open", str(shared))  # like a double-click: macOS finds the app by the file's type
            time.sleep(2)
            shot("share-file")
            wait(share_file_waits, "a double-clicked share file did not reach the running app", 20)
            passed("double-clicking a share file hands it to the running app")
            quit_app()
            launch(file=shared)
            wait(healthy, "opening a share file did not start the app")
            wait(web_view_connected, "opening a share file did not show the window")
            time.sleep(2)
            shot("share-file-start")
            wait(share_file_waits, "the share file that started the app was lost", 20)
            passed("a share file starts the app and waits for its passphrase")
            quit_app()
        except BaseException:
            explain()
            raise
        finally:
            run("pkill", "-f", program, check=False)
    print("QuotaMesh.app passed")


if __name__ == "__main__":
    main()
