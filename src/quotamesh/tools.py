"""Where command-line tools keep their keys on this computer: AWS, npm, GitHub, Docker and others.

These files lie outside the project folders, so they are read only after the person agreed. Left
out on purpose: SSH keys, browser passwords, sign-ins of AI subscriptions, and sign-ins that a tool
renews every hour, such as those of gcloud and wrangler.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

from quotamesh.scan import FileScan, read_file, recognise_rows

VARIABLES = "HKEY_CURRENT_USER\\Environment"  # where Windows keeps a user's own variables

# Path from the home folder: how to read it, and the service when the file does not name it.
EVERYWHERE = {
    ".aws/credentials": "lines AWS",
    ".npmrc": "lines NPM",
    ".yarnrc.yml": "lines NPM",
    ".pypirc": "lines PYPI",
    ".netrc": "netrc",
    "_netrc": "netrc",
    ".pgpass": "pgpass",
    ".git-credentials": "git",
    ".docker/config.json": "docker",
    ".config/gh/hosts.yml": "lines GITHUB",
    ".config/glab-cli/config.yml": "lines GITLAB",
    ".config/doctl/config.yaml": "lines DIGITALOCEAN",
    ".config/hcloud/cli.toml": "lines HETZNER",
    ".config/ngrok/ngrok.yml": "lines NGROK",
    ".config/stripe/config.toml": "lines STRIPE",
    ".config/netlify/config.json": "tree NETLIFY",
    ".config/composer/auth.json": "tree",
    ".composer/auth.json": "tree",
    ".cargo/credentials.toml": "lines CARGO",
    ".gem/credentials": "lines RUBYGEMS",
    ".fly/config.yml": "lines FLY",
    ".railway/config.json": "tree RAILWAY",
    ".render/cli.yaml": "lines RENDER",
    ".supabase/access-token": "plain SUPABASE",
    ".cache/huggingface/token": "plain HUGGINGFACE",
    ".huggingface/token": "plain HUGGINGFACE",
    ".kaggle/kaggle.json": "tree KAGGLE",
    ".terraform.d/credentials.tfrc.json": "tree TERRAFORM",
    ".pulumi/credentials.json": "tree PULUMI",
    ".sentryclirc": "lines SENTRY",
    ".databrickscfg": "lines DATABRICKS",
    ".snowflake/connections.toml": "lines SNOWFLAKE",
    ".codex/auth.json": "tree",
    ".codex/config.toml": "codex",
    ".claude.json": "tree",
    ".claude/settings.json": "tree",
    ".claude/settings.local.json": "tree",
    ".cursor/mcp.json": "tree",
    ".codeium/windsurf/mcp_config.json": "tree",
    ".continue/config.json": "tree",
    ".continue/config.yaml": "lines",
    ".gemini/settings.json": "tree",
    ".gemini/.env": "env",
    ".env": "env",
    ".zshrc": "shell",
    ".zshenv": "shell",
    ".zprofile": "shell",
    ".bashrc": "shell",
    ".bash_profile": "shell",
    ".profile": "shell",
    ".config/fish/config.fish": "shell",
}
MAC, ROAMING = "Library/Application Support/", "AppData/Roaming/"
BY_SYSTEM = {
    "darwin": {
        MAC + "Claude/claude_desktop_config.json": "tree",
        MAC + "Code/User/mcp.json": "tree",
        MAC + "com.vercel.cli/auth.json": "tree VERCEL",
        MAC + "doctl/config.yaml": "lines DIGITALOCEAN",
        MAC + "ngrok/ngrok.yml": "lines NGROK",
        "Library/Preferences/netlify/config.json": "tree NETLIFY",
    },
    "win32": {
        ROAMING + "Claude/claude_desktop_config.json": "tree",
        ROAMING + "Code/User/mcp.json": "tree",
        ROAMING + "com.vercel.cli/Data/auth.json": "tree VERCEL",
        ROAMING + "Composer/auth.json": "tree",
        ROAMING + "doctl/config.yaml": "lines DIGITALOCEAN",
        ROAMING + "GitHub CLI/hosts.yml": "lines GITHUB",
        ROAMING + "netlify/Config/config.json": "tree NETLIFY",
        ROAMING + "postgresql/pgpass.conf": "pgpass",
        "AppData/Local/ngrok/ngrok.yml": "lines NGROK",
    }
    | {
        f"{documents}/{shell}/Microsoft.PowerShell_profile.ps1": "shell"
        for documents in ("Documents", "OneDrive/Documents")
        for shell in ("PowerShell", "WindowsPowerShell")
    },
    "linux": {
        ".config/Claude/claude_desktop_config.json": "tree",
        ".config/Code/User/mcp.json": "tree",
        ".local/share/com.vercel.cli/auth.json": "tree VERCEL",
    },
}

SIGN_IN = re.compile(r"(?:tokens|\w*oauth\w*)_(?:access|refresh|id)_?token", re.IGNORECASE)


def _places(home: Path) -> dict[Path, str]:
    known = EVERYWHERE | BY_SYSTEM.get(sys.platform, {})
    return {home / path: how for path, how in known.items()}


def kinds(home: Path) -> dict[str, str]:
    """Every place that may hold a tool's key, by its path for comparing with other paths."""
    return {os.path.normcase(path): how for path, how in _places(home).items()}


def read(file: Path, how: str) -> FileScan:
    kind, _, prefix = how.partition(" ")
    scan = read_file(file, kind, prefix)
    # Codex and others keep the sign-in of a subscription beside a real API key.
    return replace(scan, found=[f for f in scan.found if not SIGN_IN.match(f.name)])


def for_every_program(short: str) -> bool:
    """Whether a file, named from the home folder, sets variables that every program sees."""
    known = EVERYWHERE | BY_SYSTEM.get(sys.platform, {})
    return known.get(short) == "shell" or short == "Windows user variables"


def is_variables(file: str) -> bool:
    return file == VARIABLES


def _variables() -> list[tuple[str, str, int, bool]]:
    """What ``setx`` or the Windows settings saved for this user."""
    if os.name != "nt":
        return []
    import winreg

    rows = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            for number in range(winreg.QueryInfoKey(key)[1]):
                name, value, _ = winreg.EnumValue(key, number)
                if isinstance(value, str):
                    rows.append((name, value, 1, False))
    except OSError:
        return []
    return rows


def read_all(home: Path) -> Iterator[tuple[Path, FileScan]]:
    for path, how in _places(home).items():
        if path.is_file():
            yield path, read(path, how)
    if rows := _variables():
        yield Path(VARIABLES), recognise_rows(rows)
