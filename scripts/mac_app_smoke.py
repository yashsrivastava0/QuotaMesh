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
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

ORIGIN = "http://127.0.0.1:8787"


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


def web_view_connected():
    """The dashboard's live feed: only a page that loaded, signed in and ran keeps it open."""
    listing = run("lsof", "-nP", "-iTCP:8787", "-sTCP:ESTABLISHED", check=False)
    return any(line.startswith("com.apple") for line in listing.splitlines())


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

        def launch(*arguments):
            extra = ["--stderr", str(home / "app.log")]
            extra += [part for k, v in settings.items() for part in ("--env", f"{k}={v}")]
            run("open", *extra, str(app), *(["--args", *arguments] if arguments else []))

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
            passed("the window is signed in and follows changes")

            bearer = {"Authorization": "Bearer " + (data / "gateway-key").read_text().strip()}
            client = httpx.Client(base_url=ORIGIN, follow_redirects=True, trust_env=False)
            link = client.post("/api/session/link", headers=bearer).json()["url"]
            client.get(link).raise_for_status()

            def state():
                return client.get("/api/state").json()

            wait(lambda: state()["keys"] and not state()["scan"], "no key was found")
            found = state()
            assert found["desktop"] and [f["path"] for f in found["folders"]] == [
                str(home / "Developer")
            ], found["folders"]
            assert [p["name"] for p in found["projects"]] == ["shop"]
            passed("found the project and its key without being asked, and left Pictures alone")
            assert found["settings"]["vault"] == "keychain", found["settings"]["vault"]
            passed("the master key is in the macOS keychain")
            time.sleep(2)
            shot("home")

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
            time.sleep(2)
            shot("reopened")
            quit_app()
        except BaseException:
            explain()
            raise
        finally:
            run("pkill", "-f", program, check=False)
    print("QuotaMesh.app passed")


if __name__ == "__main__":
    main()
