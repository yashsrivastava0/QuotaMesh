"""Start QuotaMesh when the user signs in, and in the background when a command needs it.

Off until switched on, in Settings or with ``quotamesh service on``. Windows uses this user's Run
entry, for the app and the command-line version alike. The Mac app uses a launch agent in this
user's Library, and so does the command-line version on macOS. On Linux it is a systemd user
service, or the desktop's autostart folder where systemd cannot be used.
"""

from __future__ import annotations

import contextlib
import http.client
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from quotamesh.config import data_directory
from quotamesh.lifecycle import process_lock

RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
NAME = "QuotaMesh"
BUNDLE_ID = "io.github.yashsrivastava0.quotamesh"
UNIT = "quotamesh.service"
PORT = 8787
KEPT_SETTINGS = ("QUOTAMESH_DATA_DIR", "QUOTAMESH_KEYCHAIN")  # what a service has to know too
PROXIES = frozenset(["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"])
# The person's own settings of the coding agents. Their other variables describe one session.
AGENT_SETTINGS = frozenset(["CLAUDE_CONFIG_DIR", "CLAUDE_CODE_GIT_BASH_PATH", "CODEX_HOME"])
# A proxy on this computer itself, such as the one a coding agent's sandbox runs.
LOCAL_PROXY = re.compile(
    r"(?i)^(?:[a-z0-9+.-]+://)?(?:[^@/]*@)?(?:127(?:\.\d+){3}|localhost|\[::1\])(?::\d+)?/?$"
)
BREAKAWAY = 0x01000000  # Windows: stay alive when the program that started us is closed


def in_app() -> bool:
    """True inside a desktop app, not when the package runs from a terminal."""
    return bool(getattr(sys, "frozen", False))


def in_mac_app() -> bool:
    return sys.platform == "darwin" and in_app()


def _mac() -> bool:
    return in_mac_app() or sys.platform == "darwin"


def supported() -> bool:
    return os.name == "nt" or _mac() or sys.platform.startswith("linux")


def program() -> list[str]:
    """How to run this QuotaMesh in a terminal, whatever folder the terminal is in."""
    executable = Path(sys.executable)
    if in_app():
        if os.name == "nt":
            return [str(executable.with_name("quotamesh-cli.exe"))]
        return [str(executable)]
    if executable.name.lower() == "pythonw.exe":  # it has no output
        executable = executable.with_name("python.exe")
    # -P: without it, a file in the current folder such as secrets.py would run in place of
    # Python's own, and coding agents run these commands inside any project.
    return [str(executable), "-P", "-m", "quotamesh"]


def command(port: int = PORT) -> str:
    """Runs without a console window. Quoted, because paths often contain spaces."""
    if in_app():
        return f'"{Path(sys.executable).with_name("QuotaMesh.exe")}" --background'
    python = Path(sys.executable)
    quiet = python.with_name("pythonw.exe")
    program = quiet if quiet.exists() else python
    extra = "" if port == PORT else f" --port {port}"
    return f'"{program}" -m quotamesh start --no-browser{extra}'


def _serve(port: int) -> list[str]:
    return [*program(), "start", "--no-browser", "--port", str(port)]


def _settings() -> dict[str, str]:
    """Settings of this shell that a service started by the system would not see."""
    found = {name: os.environ[name] for name in KEPT_SETTINGS if os.environ.get(name)}
    if "QUOTAMESH_DATA_DIR" in found:
        found["QUOTAMESH_DATA_DIR"] = str(Path(found["QUOTAMESH_DATA_DIR"]).expanduser().absolute())
    return found


def _environment() -> dict[str, str]:
    """This shell's, for a server that stays long after the command.

    Started by a coding agent, it must not keep the session's variables, or a proxy on this
    computer that ends with the session. A company's proxy is somewhere else, and stays.
    """

    def of_an_agent(name: str) -> bool:
        upper = name.upper()
        return upper.startswith(("CLAUDE", "CODEX")) and upper not in AGENT_SETTINGS

    in_agent = any(map(of_an_agent, os.environ))

    def of_the_session(name: str, value: str) -> bool:
        local = name.upper() in PROXIES and LOCAL_PROXY.match(value)
        return of_an_agent(name) or bool(in_agent and local)

    kept = {name: value for name, value in os.environ.items() if not of_the_session(name, value)}
    return kept | _settings()


def _run(arguments: list[str]) -> int:
    """Run a system tool quietly. Its exit code, or 1 when it cannot be run."""
    try:
        return subprocess.run(
            arguments,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
            check=False,
        ).returncode
    except (OSError, subprocess.SubprocessError):
        return 1


# --- macOS ---------------------------------------------------------------------------------


def agent_file() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{BUNDLE_ID}.plist"


def _switch_mac(on: bool, port: int = PORT) -> None:
    path = agent_file()
    if not on:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"Label": BUNDLE_ID, "RunAtLoad": True}
    if in_mac_app():
        # Opened by its identifier, so it still starts after the app was moved or updated.
        opener = ["/usr/bin/open", "-g", "-b", BUNDLE_ID, "--args", "--background"]
        entry["ProgramArguments"] = opener
    else:
        entry["ProgramArguments"] = _serve(port)
        entry["KeepAlive"] = {"SuccessfulExit": False}  # again after a crash, not after Quit
        entry["ThrottleInterval"] = 60
        if settings := _settings():
            entry["EnvironmentVariables"] = settings
    path.write_bytes(plistlib.dumps(entry))


# --- Linux ---------------------------------------------------------------------------------


def _config_home() -> Path:
    given = os.environ.get("XDG_CONFIG_HOME")
    return Path(given) if given and os.path.isabs(given) else Path.home() / ".config"


def unit_file() -> Path:
    return _config_home() / "systemd" / "user" / UNIT


def desktop_file() -> Path:
    return _config_home() / "autostart" / "quotamesh.desktop"


def _systemd() -> bool:
    """Whether this user has a running systemd to talk to. Containers often have none."""
    return (
        bool(shutil.which("systemctl")) and _run(["systemctl", "--user", "show-environment"]) == 0
    )


def _unit_word(text: str) -> str:
    """One word of ``ExecStart=``: quoted, with ``%`` and ``$`` meant as they are."""
    text = text.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
    return f'"{text}"'


def _unit(port: int) -> str:
    settings = "".join(
        f"Environment={_unit_word(f'{name}={value}').replace('$$', '$')}\n"
        for name, value in _settings().items()
    )
    return (
        "# Written by QuotaMesh. `quotamesh service off` removes it.\n"
        "[Unit]\nDescription=QuotaMesh, the local key manager\n\n"
        "[Service]\n"
        f"ExecStart={' '.join(map(_unit_word, _serve(port)))}\n"
        f"{settings}"
        "Restart=on-failure\nRestartSec=30\n"
        "StandardOutput=null\n"  # it prints a sign-in link, which no log should keep
        "\n[Install]\nWantedBy=default.target\n"
    )


def _desktop_word(text: str) -> str:
    """One argument of ``Exec=``, escaped twice as the desktop entry format asks."""
    if re.search(r"[\s\"'\\<>~|&;$*?#()`%]", text):
        text = '"' + re.sub(r'(["`$\\])', r"\\\1", text) + '"'
    return text.replace("\\", "\\\\").replace("%", "%%")


def _desktop_entry(port: int) -> str:
    # ``service run`` starts the server without output, so no sign-in link lands in a session log.
    words = [*program(), "service", "run", "--port", str(port)]
    if settings := _settings():
        words = ["env", *(f"{name}={value}" for name, value in settings.items()), *words]
    return (
        "# Written by QuotaMesh. `quotamesh service off` removes it.\n"
        "[Desktop Entry]\nType=Application\nName=QuotaMesh\n"
        "Comment=The local key manager\n"
        f"Exec={' '.join(map(_desktop_word, words))}\n"
        "Terminal=false\n"
    )


def _switch_linux(on: bool, port: int) -> None:
    unit, entry = unit_file(), desktop_file()
    if not on:
        if unit.exists():
            running = _systemd()
            if running:
                _run(["systemctl", "--user", "disable", UNIT])
            unit.unlink(missing_ok=True)
            if running:
                _run(["systemctl", "--user", "daemon-reload"])
        entry.unlink(missing_ok=True)
        return
    if _systemd():
        unit.parent.mkdir(parents=True, exist_ok=True)
        unit.write_text(_unit(port), encoding="utf-8")
        reload = _run(["systemctl", "--user", "daemon-reload"])
        if reload == 0 and _run(["systemctl", "--user", "enable", UNIT]) == 0:
            entry.unlink(missing_ok=True)
            return
        unit.unlink(missing_ok=True)
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text(_desktop_entry(port), encoding="utf-8")


# --- The switch ----------------------------------------------------------------------------


def enabled() -> bool:
    if not supported():
        return False
    if _mac():
        return agent_file().exists()
    if os.name != "nt":
        return unit_file().exists() or desktop_file().exists()
    import winreg

    with contextlib.suppress(OSError), winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN) as key:
        return bool(winreg.QueryValueEx(key, NAME)[0])
    return False


def switch(on: bool, port: int = PORT) -> None:
    """Add or remove this user's own start-up entry. Raises OSError when the system refuses.

    Switching off never stops a QuotaMesh that is running, because connected projects need it.
    """
    if _mac():
        _switch_mac(on, port)
        return
    if os.name != "nt":
        _switch_linux(on, port)
        return
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN) as key:
        if on:
            winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, command(port))
        else:
            with contextlib.suppress(FileNotFoundError):
                winreg.DeleteValue(key, NAME)


def how() -> str | None:
    """In words, what starts QuotaMesh at sign-in. None when nothing does."""
    if not enabled():
        return None
    if _mac():
        return "a launch agent"
    if os.name == "nt":
        return "the Windows start-up list"
    return "a systemd user service" if unit_file().exists() else "your desktop's autostart"


# --- Running now ---------------------------------------------------------------------------


def saved_port(store) -> int:
    """The port of the last server that was started, which other commands look at."""
    if in_app():
        return PORT  # the desktop apps always use it
    value = store.setting("port") if store else None
    return int(value) if value and value.isdecimal() and 0 < int(value) < 65536 else PORT


def answers(port: int) -> bool:
    """Whether a QuotaMesh answers on this port of this computer. No proxy is asked."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        connection.request("GET", "/health")
        response = connection.getresponse()
        return response.status == 200 and b'"status":"ok"' in response.read(200)
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def held() -> bool:
    """Whether a server is using this data folder right now."""
    if not data_directory().is_dir():
        return False
    try:
        with process_lock(data_directory()):
            return False
    except RuntimeError:
        return True
    except OSError:
        return False


def running(port: int) -> bool:
    return held() and answers(port)


def spawn(port: int) -> None:
    """Start a server that stays when this command ends. The desktop app opens in the background."""
    if in_mac_app():
        arguments = ["/usr/bin/open", "-g", "-b", BUNDLE_ID, "--args", "--background"]
    elif in_app():
        arguments = [str(Path(sys.executable).with_name("QuotaMesh.exe")), "--background"]
    else:
        arguments = _serve(port)
        quiet = Path(arguments[0]).with_name("pythonw.exe")
        if os.name == "nt" and quiet.exists():
            arguments[0] = str(quiet)
    options = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "cwd": str(Path.home()),
        "env": _environment(),
    }
    if os.name != "nt":
        subprocess.Popen(arguments, start_new_session=True, **options)
        return
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        subprocess.Popen(arguments, creationflags=flags | BREAKAWAY, **options)
    except OSError:  # a job that does not allow leaving it
        subprocess.Popen(arguments, creationflags=flags, **options)


def _wait(port: int, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while not running(port):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.2)
    return True


def ensure_running(port: int = PORT, seconds: float = 30) -> bool:
    """Start QuotaMesh in the background unless it runs already. False when it did not come up."""
    port = PORT if in_app() else port
    if running(port):
        return True
    if held():  # it is just starting, or it was started on another port
        return _wait(port, min(seconds, 5))
    try:
        spawn(port)
    except OSError:
        return False
    return _wait(port, seconds)


def start_now(port: int = PORT, seconds: float = 30) -> bool:
    """Start what was just switched on the way it will be started at sign-in."""
    port = PORT if in_app() else port
    if running(port):
        return True
    if not held() and _start_service():
        return _wait(port, seconds)
    return ensure_running(port, seconds)


def _start_service() -> bool:
    """Ask systemd or launchd to start it now. False when neither has it."""
    if not _mac() and os.name != "nt":
        return (
            unit_file().exists()
            and _systemd()
            and _run(["systemctl", "--user", "start", UNIT]) == 0
        )
    if sys.platform == "darwin" and not in_app() and agent_file().exists():
        return _run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(agent_file())]) == 0
    return False
