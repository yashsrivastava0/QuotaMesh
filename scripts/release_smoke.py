"""Check an installed QuotaMesh: real processes, temporary data, made-up keys, no real service.

    python scripts/release_smoke.py --wheel dist/quotamesh-<version>-py3-none-any.whl

Without --wheel or --package it uses the `quotamesh` command that is on PATH.
"""

import argparse
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import tomllib
from pathlib import Path

import httpx

WINDOWS = os.name == "nt"


def project_version() -> str:
    """The version this checkout declares; installed artifacts must report the same."""
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    return tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"]


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def wait_ready(client, process):
    for _ in range(600):
        if process.poll() is not None:
            raise AssertionError("The installed command stopped before it was ready")
        try:
            if client.get("/health").status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    raise AssertionError("The installed command was not ready within 60 seconds")


class Installed:
    """Runs the installed command and stops everything it started."""

    def __init__(self, command, directory):
        self.command, self.directory, self.processes, self.files = command, directory, [], []
        self.env = {
            **os.environ,
            "QUOTAMESH_DATA_DIR": str(directory / "data"),
            "QUOTAMESH_KEYCHAIN": "off",  # leave the computer's credential store alone
            "PYTHONPATH": "",
            "PYTHONUNBUFFERED": "1",
        }

    def run(self, *arguments, command=None):
        return subprocess.run(
            (command or self.command) + list(arguments),
            cwd=self.directory,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",  # Windows saves output in another encoding
            timeout=120,
            check=True,
        ).stdout.strip()

    def launch(self, name, *arguments):
        output = (self.directory / (name + ".log")).open("w", encoding="utf-8")
        self.files.append(output)
        process = subprocess.Popen(
            self.command + list(arguments),
            cwd=self.directory,
            env=self.env,
            stdout=output,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if WINDOWS else 0,
        )
        self.processes.append(process)
        return process

    def log(self, name):
        return (self.directory / (name + ".log")).read_text(encoding="utf-8", errors="replace")

    @staticmethod
    def stop(process, timeout=15):
        process.send_signal(signal.CTRL_BREAK_EVENT if WINDOWS else signal.SIGINT)
        process.wait(timeout=timeout)

    def close(self):
        for process in reversed(self.processes):
            if process.poll() is None:
                try:
                    self.stop(process, 10)
                except subprocess.TimeoutExpired:
                    if WINDOWS:
                        tree = ["taskkill", "/PID", str(process.pid), "/T", "/F"]
                        subprocess.run(tree, capture_output=True, check=False)
                    else:
                        process.kill()
                    process.wait(timeout=5)
        for output in self.files:
            output.close()


def resolve(args, installed):
    """Launch the installed entry point directly: uvx's wrapper may exit before its child."""
    if not (args.wheel or args.package):
        return
    python = installed.run(
        "python", "-c", "import sys; print(sys.executable)", command=installed.command[:-1]
    )
    entrypoint = Path(python).parent / ("quotamesh.exe" if WINDOWS else "quotamesh")
    assert entrypoint.is_file(), entrypoint
    installed.command = [str(entrypoint)]


def own_projects(installed):
    """Scan, list, start, restart. These keys have no check, so nothing is sent anywhere."""
    values = {
        "SERPER_API_KEY": secrets.token_hex(20),
        "JWT_SECRET": secrets.token_urlsafe(40),
        "SMTP_PASSWORD": secrets.token_urlsafe(12),
    }
    env = installed.directory / "work/shop/backend/.env"
    env.parent.mkdir(parents=True)
    lines = ["PORT=3000", *(f"{name}={value}" for name, value in values.items())]
    env.write_text("\n".join(lines) + "\n", encoding="utf-8")
    text = installed.run("scan", str(installed.directory / "work"))
    assert "3 keys in 1 file," in text, text
    text += installed.run("list")
    assert "Serper" in text and "shop" in text, text
    port = free_port()
    arguments = ("start", "--port", str(port), "--no-browser")
    server = installed.launch("start", *arguments)
    client = httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=5)
    with client:
        wait_ready(client, server)
        printed = {"Authorization": "Bearer " + installed.run("key")}
        assert client.get("/v1/models", headers=printed).status_code == 200
        assert client.get("/api/state", headers=printed).status_code == 401
        own = (installed.directory / "data" / "cli-key").read_text(encoding="utf-8").strip()
        client.headers["Authorization"] = "Bearer " + own
        state = client.get("/api/state")
        assert len(state.json()["keys"]) == 3 and state.json()["projects"][0]["name"] == "shop"
        text += state.text
        foreign = client.post(
            "/api/keys", json={"text": "A=b"}, headers={"Origin": "https://foreign.example"}
        )
        assert foreign.status_code == 403
        second = installed.launch("second", "start", "--port", str(free_port()), "--no-browser")
        assert second.wait(timeout=30) != 0, "Two servers must not share one data folder"
        installed.stop(server)
        server = installed.launch("restart", *arguments)
        wait_ready(client, server)
        assert len(client.get("/api/state").json()["keys"]) == 3
        installed.stop(server)
    text += installed.log("start") + installed.log("second") + installed.log("restart")
    stored = b"".join(
        p.read_bytes() for p in (installed.directory / "data").rglob("*") if p.is_file()
    )
    for value in values.values():
        assert value not in text, "A key value was printed or logged"
        assert value.encode() not in stored, "A key value was stored without encryption"
    assert env.read_text(encoding="utf-8").splitlines() == lines


def demo(installed):
    """The packaged dashboard and a connected project, with stand-ins for every service."""
    port = free_port()
    server = installed.launch("demo", "demo", "--port", str(port), "--no-browser")
    with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=10) as client:
        wait_ready(client, server)
        log = installed.log("demo")
        page = client.get(re.search(r"http\S+/bootstrap\?token=\S+", log)[0], follow_redirects=True)
        assert page.status_code == 200 and "<h1" not in page.text
        assets = re.findall(r'(?:src|href)="(/static/[^"]+)"', page.text)
        scripts = Path(__file__).parents[1].glob("src/quotamesh/ui/static/*.js")
        assert len(assets) == len(list(scripts)) + 2, assets  # with the styles and the icon
        for path in assets:
            assert client.get(path).status_code == 200, path
        projects = Path(re.search(r"Sample projects: (.+)", log)[1].strip())
        env = (projects / "research-agent/.env").read_text(encoding="utf-8")
        settings = dict(line.split("=", 1) for line in env.splitlines() if "=" in line)
        reply = httpx.post(
            settings["ANTHROPIC_BASE_URL"].strip('"') + "/v1/messages",
            headers={"x-api-key": settings["ANTHROPIC_API_KEY"].strip('"')},
            json={"model": "claude-sonnet-5-6", "max_tokens": 9, "messages": []},
            trust_env=False,
        )
        assert reply.status_code == 200 and "demo" in reply.json()["content"][0]["text"]
        installed.stop(server)
        assert not projects.exists(), "The demo must delete its files when it stops"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel", type=Path)
    parser.add_argument("--package")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--expect-version", default=project_version())
    parser.add_argument("--cache-dir", type=Path)
    args = parser.parse_args()
    if args.wheel or args.package:
        command = [shutil.which("uvx") or "uvx"]
        command += ["--offline"] if args.offline else []
        command += ["--cache-dir", str(args.cache_dir.resolve())] if args.cache_dir else []
        source = str(args.wheel.resolve()) if args.wheel else args.package
        command += ["--from", source, "quotamesh"]
    else:
        command = [shutil.which("quotamesh") or "quotamesh"]
    started = time.monotonic()
    with tempfile.TemporaryDirectory(
        prefix="quotamesh-release-", ignore_cleanup_errors=True
    ) as directory:
        installed = Installed(command, Path(directory).resolve())
        try:
            version = installed.run("--version")
            assert version == args.expect_version, (version, args.expect_version)
            resolve(args, installed)
            own_projects(installed)
            demo(installed)
        finally:
            installed.close()
    print(json.dumps({"version": version, "seconds": round(time.monotonic() - started, 1)}))
    print("Scan, list, start, single process, restart, privacy, dashboard files, demo: passed")


if __name__ == "__main__":
    main()
