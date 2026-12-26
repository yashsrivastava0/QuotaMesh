"""Two real QuotaMesh processes on this computer pair, sync, and serve the phone page.

Uses temporary data folders and made-up keys, and contacts no outside service.
Run: python scripts/sharing_smoke.py
"""

from __future__ import annotations

import os
import re
import ssl
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from quotamesh.store import Store

NAMES = {"mac": (8795, 8796), "windows": (8797, 8798)}


def key(prefix: str, letter: str) -> str:
    return prefix + (letter + "3dE5gH7jK9mN1pQ4rS6tV8wX0yZ2cF") * 3


def wait(what: str, test, seconds: float = 20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if result := test():
            return result
        time.sleep(0.25)
    raise SystemExit(f"Timed out: {what}")


class Computer:
    def __init__(self, root: Path, name: str):
        self.name, (self.port, self.door) = name, NAMES[name]
        folder = root / name
        store = Store(folder)
        store.set_setting("checks_enabled", "0")
        store.set_setting("device_name", name)
        store.set_setting("sharing_port", str(self.door))
        store.close()
        self.env = os.environ | {"QUOTAMESH_DATA_DIR": str(folder), "PYTHONUNBUFFERED": "1"}
        self.log = root / f"{name}.log"
        self.process = None
        self.http = httpx.Client(base_url=f"http://127.0.0.1:{self.port}", trust_env=False)

    def start(self):
        self.log = self.log.with_suffix(self.log.suffix + "+")  # A new link for every start.
        with self.log.open("w") as log:
            command = [sys.executable, "-m", "quotamesh", "start", "--no-browser"]
            self.process = subprocess.Popen(
                [*command, "--port", str(self.port)], env=self.env, stdout=log, stderr=log
            )
        text = wait("start", lambda: re.findall(r"token=(\S+)", self.log.read_text()))
        self.http.cookies.clear()
        wait("health", self.alive)
        self.http.get("/bootstrap", params={"token": text[-1]})

    def alive(self) -> bool:
        try:
            return self.http.get("/health").status_code == 200
        except httpx.HTTPError:
            return False

    def stop(self):
        if self.process:
            self.process.terminate()
            self.process.wait(20)

    def post(self, path: str, body: dict | None = None):
        reply = self.http.post(path, json=body or {}, timeout=30)
        assert reply.is_success, (self.name, path, reply.status_code, reply.text[:300])
        return reply.json()

    def state(self) -> dict:
        return self.http.get("/api/state").json()

    def labels(self) -> list[str]:
        return sorted(k["label"] for k in self.state()["keys"])


def phone(computer: Computer) -> None:
    link = computer.post("/api/sharing/phone")["url"]
    picture = computer.http.get("/api/sharing/phone/qr.svg")
    assert picture.is_success and "svg" in picture.headers["content-type"]
    open_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    open_tls.check_hostname, open_tls.verify_mode = False, ssl.CERT_NONE  # Like "visit anyway".
    with httpx.Client(verify=open_tls, trust_env=False, follow_redirects=True) as safari:
        page = safari.get(link)
        assert page.status_code == 200 and "<html" in page.text
        origin = link.split("/phone")[0]
        keys = safari.get(origin + "/phone/keys").json()
        keys = keys["keys"] if isinstance(keys, dict) else keys
        assert len(keys) == len(computer.labels())
        value = safari.post(f"{origin}/phone/keys/{keys[0]['id']}/value")
        assert value.is_success and value.json()["value"]
        for path in ("/api/state", "/", "/v1/models", "/px/anthropic/v1/models"):
            assert safari.get(origin + path).status_code == 404, path
    with httpx.Client(verify=open_tls, trust_env=False) as other:
        assert other.get(link).status_code in {401, 403, 404, 410}  # The link works once.
        assert other.get(origin + "/phone/keys").status_code in {401, 403}
    computer.http.delete("/api/sharing/phone")


def main() -> None:
    os.environ["QUOTAMESH_KEYCHAIN"] = "off"
    with TemporaryDirectory(prefix="quotamesh-sharing-") as directory:
        mac, windows = (Computer(Path(directory), name) for name in NAMES)
        try:
            mac.start()
            windows.start()
            assert not mac.state()["sharing"]["on"]
            mac.post("/api/secrets", {"name": "Claude", "value": key("sk-ant-api03-", "a")})
            windows.post("/api/secrets", {"name": "Mail", "value": "made-up-password"})
            shown = mac.post("/api/sharing/pairing")
            own = shown["addresses"]
            address = f"{own[0] if own else '127.0.0.1'}:{shown['port']}"
            print("pairing at", address)
            assert "added" in windows.post(
                "/api/sharing/join", {"address": address, "code": shown["code"]}
            )
            wait("both have both keys", lambda: mac.labels() == windows.labels() != ["Mail"])
            print("paired, both have", mac.labels())

            mac.post("/api/secrets", {"name": "Second", "value": "another-made-up-one"})
            wait("a new key arrives by itself", lambda: "Second" in windows.labels())
            gone = next(k["id"] for k in windows.state()["keys"] if k["label"] == "Second")
            windows.http.delete(f"/api/keys/{gone}")
            wait("a removal arrives by itself", lambda: "Second" not in mac.labels())
            print("changes and removals travel both ways")

            windows.stop()
            mac.post("/api/secrets", {"name": "Late", "value": "made-up-while-away"})
            windows.start()
            wait("a computer that was away catches up", lambda: "Late" in windows.labels(), 45)
            print("a computer that was away catches up")

            if own:
                phone(mac)
                print("the phone page works once")
            else:
                print("SKIPPED the phone page: this computer is on no private network")
            for computer in (mac, windows):
                text = computer.log.read_text()
                assert "made-up" not in text and "Traceback" not in text, text[-2000:]
        finally:
            mac.stop()
            windows.stop()
    print("Sharing smoke test passed")


if __name__ == "__main__":
    main()
