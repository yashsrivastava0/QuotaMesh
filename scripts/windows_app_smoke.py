"""Install and drive the Windows app from the outside, the way a person's computer does.

It uses a temporary home with one made-up password, so nothing of yours is read and no service is
contacted. But it does install and remove QuotaMesh, switch "Start with Windows" on and off, and
delete the saved master key, so it runs only on a throwaway computer such as GitHub's.

    python scripts/windows_app_smoke.py dist/QuotaMesh-0.3.0-setup.exe --screenshots output/windows
"""

import argparse
import ctypes
import os
import secrets
import subprocess
import threading
import time
import winreg
from ctypes import wintypes
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

ORIGIN = "http://127.0.0.1:8787"
RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
THEME = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
SHARE_TYPE = r"Software\Classes\.qms"
PASSPHRASE = "correct horse battery"
DIALOG = "#32770"
WM_GETTEXT, WM_CLOSE, WM_KEYDOWN, WM_COMMAND = 0x0D, 0x10, 0x100, 0x111
WM_SYSCOMMAND, CLOSE_BUTTON = 0x112, 0xF060
EM_SETSEL, EM_REPLACESEL = 0xB1, 0xC2
OK, YES, ENTER = 1, 6, 0x0D
user32 = ctypes.WinDLL("user32")
user32.SendMessageW.argtypes = [
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPCWSTR,
]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]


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


def powershell(script):
    done = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script],
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    if done.returncode:
        raise SystemExit(f"FAILED: {script}\n{done.stdout}{done.stderr}")
    return done.stdout.strip()


def processes(name):
    listed = subprocess.run(
        ["tasklist", "/FI", f"IMAGENAME eq {name}", "/FO", "CSV", "/NH"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return {int(line.split('","')[1]) for line in listed.splitlines() if line.startswith('"')}


def windows():
    """The visible windows of the app, as handle, class and title."""
    ours, found = processes("QuotaMesh.exe"), []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(handle, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(wintypes.HWND(handle), ctypes.byref(owner))
        if owner.value in ours and user32.IsWindowVisible(wintypes.HWND(handle)):
            kind, title = ctypes.create_unicode_buffer(200), ctypes.create_unicode_buffer(200)
            user32.GetClassNameW(wintypes.HWND(handle), kind, 200)
            user32.GetWindowTextW(wintypes.HWND(handle), title, 200)
            found.append((handle, kind.value, title.value))
        return True

    user32.EnumWindows(each, 0)
    return found


def window(title):
    return next((handle for handle, _, text in windows() if text == title), None)


def dialog(what):
    return wait(
        lambda: next((h for h, kind, _ in windows() if kind == DIALOG), None), f"no {what}", 20
    )


def in_front(handle):
    """True for a dialog that stays above other programs, by itself or through its owner."""
    owner = user32.GetWindow(wintypes.HWND(handle), 4)
    return any(user32.GetWindowLongW(wintypes.HWND(one), -20) & 8 for one in (handle, owner) if one)


def texts(handle):
    """Everything written in a window, such as the details of an error."""
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(child, _):
        text = ctypes.create_unicode_buffer(8000)
        user32.SendMessageW(child, WM_GETTEXT, 8000, text)
        if text.value:
            found.append(text.value.replace("\r", "").replace("\n", "\n    "))
        return True

    user32.EnumChildWindows(wintypes.HWND(handle), each, 0)
    return found


def press(handle, button):
    """Press a button of a system dialog, whatever window has the keyboard."""
    user32.PostMessageW(handle, WM_COMMAND, button, 0)


def fill(handle, text):
    """Put ``text`` in the dialog's text box and return the box."""
    boxes = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(child, _):
        kind = ctypes.create_unicode_buffer(200)
        user32.GetClassNameW(wintypes.HWND(child), kind, 200)
        if "edit" in kind.value.lower() and user32.IsWindowVisible(wintypes.HWND(child)):
            boxes.append(child)
        return True

    user32.EnumChildWindows(wintypes.HWND(handle), each, 0)
    assert boxes, "the dialog has no text box"
    # Replacing the selection tells the dialog about the change, as typing does.
    user32.PostMessageW(boxes[0], EM_SETSEL, 0, -1)
    time.sleep(1)
    user32.SendMessageW(boxes[0], EM_REPLACESEL, 1, text)
    time.sleep(1)
    return boxes[0]


def choose(handle, path):
    """Pick a file or folder. The folder dialog first opens the folder, then selects it."""
    fill(handle, str(path))
    for _ in range(10):
        if not user32.IsWindow(wintypes.HWND(handle)):
            return
        press(handle, OK)
        time.sleep(2)


def web_view_connected():
    """The dashboard's live feed: only a page that loaded, signed in and ran keeps it open."""
    listing = subprocess.run(
        ["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, check=True
    ).stdout
    pages = processes("msedgewebview2.exe")
    return any(
        parts[2] == "127.0.0.1:8787" and parts[3] == "ESTABLISHED" and int(parts[4]) in pages
        for parts in map(str.split, listing.splitlines())
        if len(parts) == 5
    )


def start_entry():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN) as key:
            return winreg.QueryValueEx(key, "QuotaMesh")[0]
    except FileNotFoundError:
        return None


def share_files_open_with():
    try:
        return winreg.QueryValue(winreg.HKEY_CURRENT_USER, SHARE_TYPE)
    except FileNotFoundError:
        return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("installer", type=Path)
    parser.add_argument("--screenshots", type=Path)
    options = parser.parse_args()
    if not os.environ.get("CI"):
        raise SystemExit("This changes the computer it runs on. See the top of this file.")
    if options.screenshots:
        options.screenshots.mkdir(parents=True, exist_ok=True)

    def shot(name):
        if options.screenshots:
            powershell(
                "Add-Type -AssemblyName System.Windows.Forms,System.Drawing; "
                "$s = [System.Windows.Forms.SystemInformation]::VirtualScreen; "
                "$b = New-Object System.Drawing.Bitmap $s.Width, $s.Height; "
                "[System.Drawing.Graphics]::FromImage($b)"
                ".CopyFromScreen($s.Location, [System.Drawing.Point]::Empty, $s.Size); "
                f"$b.Save('{(options.screenshots / (name + '.png')).resolve()}')"
            )

    def passed(text):
        print("ok  " + text, flush=True)

    installed = Path(os.environ["LOCALAPPDATA"]) / "Programs/QuotaMesh"
    program = str(installed / "QuotaMesh.exe")
    menu = Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/QuotaMesh.lnk"

    def install():
        subprocess.run(
            [str(options.installer.resolve()), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"],
            check=True,
            timeout=300,
        )

    with TemporaryDirectory(prefix="quotamesh-windows-", ignore_cleanup_errors=True) as temporary:
        root = Path(temporary).resolve()
        home, data, recovery = root / "home", root / "data", root / "keys.qmr"
        shared = root / "my shared keys.qms"
        project = home / "Projects/shop"
        project.mkdir(parents=True)
        for name in ("Desktop", "Documents", "Pictures"):
            (home / name).mkdir()
        (root / "more work").mkdir()
        value = secrets.token_hex(12)
        for folder in (project, home / "Pictures"):
            (folder / ".env").write_text(f"APP_PASSWORD={value}\n", encoding="utf-8")
        environment = os.environ | {"USERPROFILE": str(home), "QUOTAMESH_DATA_DIR": str(data)}

        def launch(*arguments):
            return subprocess.Popen([program, *arguments], env=environment)

        def double_click(path):
            """Open a file as Explorer does. The app that this starts gets our environment."""
            with patch.dict(os.environ, environment):
                os.startfile(path)

        def one_process():
            return len(processes("QuotaMesh.exe")) == 1

        def quit_app():
            began = time.monotonic()
            subprocess.run([program, "--quit"], env=environment, check=True, timeout=60)
            print(f"    asked and answered in {time.monotonic() - began:.1f} s")
            wait(lambda: not processes("QuotaMesh.exe"), "the process stayed", 20)
            assert not healthy()
            took = time.monotonic() - began
            assert took < 8, f"quitting took {took:.1f} s"
            return took

        client = httpx.Client(base_url=ORIGIN, follow_redirects=True, trust_env=False)

        def state():
            return client.get("/api/state").json()

        def sign_in():
            key = (data / "gateway-key").read_text().strip()
            bearer = {"Authorization": "Bearer " + key}
            link = client.post("/api/session/link", headers=bearer).json()["url"]
            client.get(link).raise_for_status()

        def share_file_waits():
            """Give the passphrase as the window does. It counts only while a file waits."""
            body = {"passphrase": PASSPHRASE, "waiting": True}
            reply = client.post("/api/desktop/open-share", json=body, timeout=60)
            return reply.is_success and "added" in reply.json()

        def with_dialog(path, name, answer, body=None):
            """Call something that opens a dialog, answer it, and return the reply."""
            replies = []
            asking = threading.Thread(
                target=lambda: replies.append(client.post(path, json=body, timeout=60).json())
            )
            asking.start()
            handle = dialog(f"{name} dialog")
            time.sleep(2)
            if answer is None:
                shot(f"dialog-{name}")
                user32.PostMessageW(handle, WM_CLOSE, 0, 0)
            else:
                choose(handle, answer)
            asking.join(30)
            assert replies, f"the {name} dialog did not finish"
            return replies[0]

        try:
            install()
            assert Path(program).exists() and menu.exists()
            passed("installed for this user, with a Start menu entry")
            assert share_files_open_with() == "QuotaMesh.share", share_files_open_with()

            began = time.monotonic()
            first = launch()
            wait(healthy, "the app did not start")
            passed(f"started in {time.monotonic() - began:.1f} s")
            main_window = wait(lambda: window("QuotaMesh"), "no window")
            wait(web_view_connected, "the window did not show the dashboard")
            passed("the window is signed in and follows changes")

            sign_in()
            wait(lambda: state()["keys"] and not state()["scan"], "no key was found")
            found = state()
            assert found["desktop"] == "windows"
            folders = [f["path"] for f in found["folders"]]
            assert folders == [str(home / name) for name in ("Desktop", "Documents", "Projects")]
            assert [p["name"] for p in found["projects"]] == ["shop"]
            passed("found the project and its key without being asked, and left Pictures alone")
            assert found["settings"]["vault"] == "keychain", found["settings"]["vault"]
            passed("the master key is in the Windows credential store")
            time.sleep(2)
            shot("home")

            key = found["keys"][0]["id"]
            client.post(f"/api/desktop/keys/{key}/copy").raise_for_status()
            assert powershell("Get-Clipboard") == value
            passed("copy reaches the clipboard")

            client.post("/api/settings", json={"autostart": True}).raise_for_status()
            assert start_entry() == f'"{program}" --background', start_entry()
            client.post("/api/settings", json={"autostart": False}).raise_for_status()
            assert start_entry() is None
            passed("Start with Windows can be switched on and off")

            listed = subprocess.run(
                [str(installed / "quotamesh-cli.exe"), "list"],
                capture_output=True,
                env=environment,
                check=True,
            ).stdout.decode("mbcs", "replace")
            assert "shop" in listed and value not in listed, listed
            passed("quotamesh-cli answers commands in a terminal")

            body = {"passphrase": PASSPHRASE}
            assert with_dialog("/api/desktop/folder", "folder", None) == {"path": None}
            chosen = with_dialog("/api/desktop/folder", "folder", root / "more work")
            assert chosen == {"path": str(root / "more work")}, chosen
            passed("the folder dialog works and can be cancelled")
            url = "/api/desktop/recovery"
            assert with_dialog(url, "recovery", None, body) == {"saved": False}
            assert with_dialog(url, "recovery", recovery, body) == {"saved": True}
            assert recovery.exists(), "the recovery file went somewhere else"
            assert value.encode() not in recovery.read_bytes()
            passed("the save dialog writes a recovery file and can be cancelled")

            assert client.post("/api/desktop/send-share").json() == {"sent": False}
            assert with_dialog("/api/desktop/share", "share", shared, body) == {"saved": True}
            assert value.encode() not in shared.read_bytes()
            assert client.post("/api/desktop/send-share").json() == {"sent": True}
            for _ in range(40):
                if explorer := user32.FindWindowW("CabinetWClass", None):
                    time.sleep(2)
                    shot("show-in-folder")
                    user32.PostMessageW(explorer, WM_CLOSE, 0, 0)
                    passed("a saved share file is shown in its folder")
                    break
                time.sleep(0.5)
            else:
                shot("show-in-folder")
                print("--  no folder window appeared for the saved share file: see the screenshot")

            user32.PostMessageW(main_window, WM_SYSCOMMAND, CLOSE_BUTTON, 0)
            wait(lambda: not window("QuotaMesh"), "the window did not close", 20)
            time.sleep(2)
            shot("closed")
            assert healthy() and first.poll() is None
            passed("closing the window leaves QuotaMesh running")
            assert launch().wait(30) == 0
            wait(lambda: window("QuotaMesh"), "the window did not come back", 20)
            assert one_process()
            passed("opening it again brings the window back, without a second copy")

            assert not share_file_waits(), "a share file waits that nobody opened"
            double_click(shared)
            time.sleep(3)
            shot("share-file")
            wait(share_file_waits, "a double-clicked share file did not reach the running app", 20)
            wait(one_process, "a double-clicked share file left a second copy running", 20)
            passed("double-clicking a share file hands it to the running app")

            install()
            wait(lambda: not healthy(), "setup left the old version running", 5)
            passed("an update stops the running app and replaces it")
            launch("--background")
            wait(healthy, "the app did not start again")
            time.sleep(3)
            assert not windows() and not web_view_connected(), windows()
            passed("started with Windows it has no window")
            assert launch().wait(30) == 0
            wait(web_view_connected, "opening the running app did not show its window")
            sign_in()
            assert len(state()["keys"]) == 1
            passed("the keys are still there")
            user32.PostMessageW(window("QuotaMesh"), WM_CLOSE, 0, 0)  # as Task Manager does
            wait(lambda: not processes("QuotaMesh.exe"), "Task Manager left it half running", 20)
            passed("ending it from Task Manager stops everything")
            launch()
            wait(web_view_connected, "the app did not start a third time")
            passed(f"quit stops everything, in {quit_app():.1f} s")

            double_click(shared)
            double_click(shared)  # The second start finds the first one still starting.
            wait(web_view_connected, "a double-clicked share file did not open the app")
            time.sleep(3)
            shot("share-file-start")
            sign_in()
            wait(share_file_waits, "the share file that started the app was lost", 20)
            wait(one_process, "two double-clicks left two copies running", 30)
            quit_app()
            passed("a share file starts the app and waits for its passphrase")

            subprocess.run(["cmdkey", "/delete:QuotaMesh"], check=True, capture_output=True)
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, THEME) as theme:
                winreg.SetValueEx(theme, "AppsUseLightTheme", 0, winreg.REG_DWORD, 0)
            launch()
            question = dialog("question about the locked keys")
            time.sleep(1)
            shot("locked")
            assert in_front(question)
            press(question, YES)
            title = "Choose your QuotaMesh recovery file"
            files = wait(lambda: window(title), "no file dialog", 20)
            assert in_front(files)
            time.sleep(2)
            choose(files, recovery)
            form = wait(lambda: window("Open recovery file"), "no passphrase question", 20)
            assert in_front(form)
            time.sleep(1)
            shot("passphrase")
            user32.PostMessageW(fill(form, PASSPHRASE), WM_KEYDOWN, ENTER, 0)
            restored = "Your keys are restored"
            message = wait(lambda: window(restored), "the keys were not restored", 30)
            assert in_front(message)
            shot("restored")
            user32.PostMessageW(message, WM_CLOSE, 0, 0)
            wait(web_view_connected, "the window did not open after restoring")
            sign_in()
            assert len(state()["keys"]) == 1
            client.post(f"/api/desktop/keys/{state()['keys'][0]['id']}/copy").raise_for_status()
            assert powershell("Get-Clipboard") == value
            time.sleep(2)
            shot("dark")
            passed(
                "with its master key lost, the app offers the recovery file and gets the key back"
            )

            client.post("/api/settings", json={"autostart": True}).raise_for_status()
            subprocess.run(
                [str(installed / "unins000.exe"), "/VERYSILENT", "/SUPPRESSMSGBOXES"],
                check=True,
                timeout=120,
            )
            wait(lambda: not Path(program).exists(), "the program was not removed", 60)
            wait(lambda: not menu.exists(), "the Start menu entry was not removed", 20)
            assert not processes("QuotaMesh.exe") and start_entry() is None
            assert not share_files_open_with(), "share files still belong to the removed app"
            assert any(data.glob("*.db"))
            passed("removing it stops it, cleans up and keeps the saved keys")
        except BaseException:
            for handle, _, title in windows():
                print("window:", title, *texts(handle), sep="\n    ")
            shot("failed")
            raise
        finally:
            subprocess.run(
                ["taskkill", "/F", "/IM", "QuotaMesh.exe"], capture_output=True, check=False
            )
            subprocess.run(["cmdkey", "/delete:QuotaMesh"], capture_output=True, check=False)
    print("QuotaMesh for Windows passed")


if __name__ == "__main__":
    main()
