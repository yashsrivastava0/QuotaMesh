"""`quotamesh demo`: sample projects, made-up keys and stand-ins for the services.

Everything lives in one temporary folder. The keys are random and made when the demo starts, so
no realistic key is in the source code, and no request leaves the computer.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from fastapi import FastAPI

from quotamesh import wiring
from quotamesh.app import create_app
from quotamesh.check import run_check
from quotamesh.exchange import collect_device, join_device
from quotamesh.library import Library
from quotamesh.store import Store, utc_now

# Without vowels no word can appear that marks a value as a placeholder.
LETTERS = "BCDFGHJKLMNPQRSTVWZbcdfghjklmnpqrstvwz23456789"
OWNERS = {"online-shop": "Company", "client-site": "Company", "research-agent": "Mine"}
CLAUDE_MODELS = ("claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5")


def made_up(prefix: str, length: int, alphabet: str = LETTERS) -> str:
    return prefix + "".join(secrets.choice(alphabet) for _ in range(length))


class StandIns:
    """Answers like the real services would, depending on the key."""

    def __init__(self):
        self.empty: set[str] = set()
        self.left: dict[str, int] = {}  # answers left today, for keys with a quota

    def __call__(self, request: httpx.Request) -> httpx.Response:
        headers = request.headers
        key = (
            headers.get("x-api-key")
            or headers.get("x-goog-api-key")
            or headers.get("authorization", "").removeprefix("Bearer ")
        )
        status, body = self.answer(request.url.host, request.method, key)
        # GitHub names the last day of a token in a header.
        soon = (datetime.now(UTC) + timedelta(days=5)).strftime("%Y-%m-%d %H:%M:%S UTC")
        extra = {"github-authentication-token-expiration": soon}
        github = request.url.host == "api.github.com"
        return httpx.Response(status, json=body, headers=extra if github else None)

    def answer(self, host: str, method: str, key: str) -> tuple[int, dict]:
        match host:
            case "api.anthropic.com" if method == "GET":
                return 200, {"data": [{"id": name} for name in CLAUDE_MODELS]}
            case "api.anthropic.com" if key in self.empty:
                error = {
                    "type": "invalid_request_error",
                    "message": "Your credit balance is too low to access the Anthropic API.",
                }
                return 400, {"type": "error", "error": error}
            case "api.anthropic.com":
                return 200, {
                    "type": "message",
                    "role": "assistant",
                    "model": CLAUDE_MODELS[1],
                    "content": [{"type": "text", "text": "A made-up reply from the demo."}],
                    "usage": {"input_tokens": 5200, "output_tokens": 900},
                }
            case "api.openai.com" if method == "GET":
                return 200, {"data": [{"id": "gpt-4.1-nano"}, {"id": "gpt-4.1-mini"}]}
            case "api.openai.com":
                choice = {"index": 0, "message": {"role": "assistant", "content": "Made up."}}
                return 200, {
                    "model": "gpt-4.1-nano",
                    "choices": [choice | {"finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 12, "completion_tokens": 3},
                }
            case "generativelanguage.googleapis.com" if method == "GET":
                return 200, {"models": [{"name": "models/gemini-3.5-flash"}]}
            case "generativelanguage.googleapis.com" if self.left.get(key) == 0:
                message = "You exceeded your current quota. Quota exceeded: requests per day."
                error = {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": message}
                return 429, {"error": error}
            case "generativelanguage.googleapis.com":
                if key in self.left:
                    self.left[key] -= 1
                content = {"role": "model", "parts": [{"text": "A made-up reply."}]}
                return 200, {
                    "candidates": [{"content": content, "finishReason": "STOP"}],
                    "usageMetadata": {"promptTokenCount": 800, "candidatesTokenCount": 120},
                }
            case "api.tavily.com":
                return 200, {"account": {"plan_usage": 258, "plan_limit": 1000}}
            case "api.firecrawl.dev":
                return 200, {"data": {"remainingCredits": 80, "planCredits": 500}}
            case "api.resend.com":
                return 200, {"data": []}
            case "api.github.com":
                return 200, {"login": "example-studio", "email": "dev@example.com"}
        return 200, {}


def write_projects(folder: Path, services: StandIns) -> None:
    """Four small projects: a company key without credit, a backup key and personal keys.

    Around them is what real projects have too: IDs, a public key, a token that ends soon, a
    login and a key that somebody wrote into the code.
    """
    company = made_up("sk-ant-" + "api03-", 93) + "AA"
    backup = made_up("sk-ant-" + "api03-", 93) + "AA"
    personal = made_up("sk-ant-" + "api03-", 93) + "AA"
    google = [made_up("AQ" + ".", 50) for _ in range(3)]
    services.empty.add(company)
    services.left[google[0]] = 1
    files = {
        "online-shop/package.json": ["{}"],
        "online-shop/.env": [
            "PORT=3000",
            f"DATABASE_URL=postgresql://shop:{made_up('', 16)}@db.example.com/shop",
            f"JWT_SECRET={made_up('', 48)}",
            f"STRIPE_SECRET_KEY={made_up('sk' + '_test_', 30)}",
            f"NEXT_PUBLIC_STRIPE_PUBLISHABLE_KEY={made_up('pk' + '_test_', 30)}",
            "GOOGLE_CLOUD_PROJECT=online-shop-4821",
        ],
        "online-shop/.vercel/project.json": [
            json.dumps({"projectId": made_up("prj_", 28), "orgId": made_up("team_", 24)})
        ],
        "online-shop/.git/config": [
            '[remote "origin"]',
            "\turl = https://github.com/example-studio/online-shop.git",
        ],
        "online-shop/backend/.env": [
            "# Used by the support chat",
            f"ANTHROPIC_API_KEY={company}",
            f"SERPER_API_KEY={made_up('', 40, 'abcdef0123456789')}",
        ],
        "online-shop/frontend/.env.local": [f"VITE_GEMINI_API_KEY={google[2]}"],
        "research-agent/.env": [
            f"GEMINI_API_KEY={google[0]}",
            f"GEMINI_API_KEY_2={google[1]}",
            f"ANTHROPIC_API_KEY={personal}",
            f"TAVILY_API_KEY={made_up('tvly' + '-', 32)}",
            f"FIRECRAWL_API_KEY={made_up('fc' + '-', 32, 'abcdef0123456789')}",
        ],
        "research-agent/try_it.py": [
            "from groq import Groq",
            "",
            f'client = Groq(api_key="{made_up("gsk" + "_", 52)}")',
        ],
        "client-site/server/.env": [
            f"ANTHROPIC_API_KEY={backup}",
            f"RESEND_API_KEY={made_up('re' + '_', 32)}",
            "SMTP_USER=mailer@example.com",
            f"SMTP_PASSWORD={made_up('', 14)}",
            f"GITHUB_TOKEN={made_up('ghp' + '_', 36)}",
        ],
        "blog/.env": [
            f"OPENAI_API_KEY={made_up('sk-' + 'proj-', 100)}",
            f"ACME_API_KEY={made_up('', 36)}",
        ],
        # What a chat with an assistant and a shell keep. Beside the projects, as in a home folder.
        ".claude/projects/-Projects-online-shop/support-chat.jsonl": [
            json.dumps({"type": "user", "message": {"role": "user", "content": text}})
            for text in (
                "Why does the support chat not answer?",
                f"Try it with this one:\nexport ANTHROPIC_API_KEY={company}",
            )
        ],
        ".zsh_history": [
            ": 1766480400:0;npm run dev",
            f": 1766480460:0;curl -H 'x-goog-api-key: {google[0]}' https://example.com/models",
        ],
    }
    for name, lines in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def add_other_device(library: Library, directory: Path) -> None:
    """What a second computer brings along: a project that this one does not have."""
    project = directory / "Office PC/mobile-app"
    project.mkdir(parents=True)
    lines = [
        f"SUPABASE_ACCESS_TOKEN={made_up('sbp' + '_', 40, 'abcdef0123456789')}",
        f"OPENWEATHER_API_KEY={made_up('', 32, 'abcdef0123456789')}",
    ]
    (project / ".env").write_text("\n".join(lines) + "\n", encoding="utf-8")
    other = Library(Store(directory / "office-data"))
    other.scan_folder(other.add_folder(str(project.parent))["id"])
    device = {"id": secrets.token_hex(8), "name": "Office PC", "system": "Windows"}
    join_device(library, device, collect_device(other))


def add_everyday_trouble(library: Library, folder: Path) -> None:
    """What happens to files and keys over time, for the check-up and for changing keys."""
    env, example = folder / "blog/.env.local", folder / "online-shop/backend/.env.example"
    database = f"postgresql://blog:{made_up('', 16)}@db.example.com/blog"
    env.write_text(
        f"DATABASE_URL={database}\nNEXTAUTH_SECRET={made_up('', 40)}\nPREVIEW_SECRET={made_up('', 24)}\n",
        encoding="utf-8",
    )
    # A new checkout of the same repository, without its .env files.
    checkout = folder / "online-shop-new-design"
    shutil.copytree(folder / "online-shop/.git", checkout / ".git")
    (checkout / ".env.example").write_text("PORT=3000\nDATABASE_URL=\n", encoding="utf-8")
    library.scan_folder(library.folders()[0]["id"])
    # A program wrote its own file over the old one, and a colleague added a variable.
    env.write_text("NEXT_PUBLIC_THEME=dark\n", encoding="utf-8")
    example.write_text("ANTHROPIC_API_KEY=\nSERPER_API_KEY=\nRESEND_API_KEY=\n", encoding="utf-8")
    later = (folder / "online-shop/backend/.env").stat().st_mtime + 3600
    os.utime(example, (later, later))
    library.scan_folder(library.folders()[0]["id"])
    old = library.add_secret(
        name="Tavily (old)",
        value=made_up("tvly" + "-", 32),
        username=None,
        note=None,
        owner="Mine",
    )
    library.update_key(old, {"replaced": True})
    claude = next(
        k for k in library.all_keys() if k["service"] == "anthropic" and k["owner"] == "Mine"
    )
    soon = (datetime.now(UTC) + timedelta(days=20)).date().isoformat()
    library.update_key(claude["id"], {"credit_usd": 20, "credit_ends": soon})


async def _prepare(app: FastAPI, port: int) -> None:
    """Scan, check and connect one project, and let it make a few requests."""
    library, site = app.state.library, f"http://127.0.0.1:{port}"
    library.scan_folder(library.add_folder(str(app.state.demo_folder))["id"])
    projects = {project["name"]: project for project in library.projects()}
    for name, owner in OWNERS.items():
        library.update_project(projects[name]["id"], {"owner": owner})
    office = [k["id"] for k in library.all_keys() if k["owner"] == "Company"]
    library.update_keys(office, {"add_tags": ["Office"]})
    add_other_device(library, app.state.demo_folder.parent)
    add_everyday_trouble(library, app.state.demo_folder)
    for key in library.checkable():
        # One at a time: the limit on parallel checks must first be used by the server's own loop.
        await run_check(app, key)
    # The demo is deleted at the end, so Connect need not ask for a recovery file.
    library.store.set_setting("recovery_saved_at", utc_now())
    agent = projects["research-agent"]["id"]
    wiring.connect(library, agent, site, wiring.plan_connect(library, agent, site).version(library))
    token = library.project_token(agent)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=site) as client:
        for _ in range(2):
            await client.post(
                "/px/gemini/v1beta/models/gemini-3.5-flash:generateContent",
                headers={"x-goog-api-key": token},
                json={"contents": [{"parts": [{"text": "Hello"}]}]},
            )
        for _ in range(3):
            message = {"model": CLAUDE_MODELS[1], "max_tokens": 900}
            await client.post(
                "/px/anthropic/v1/messages",
                headers={"x-api-key": token, "content-type": "application/json"},
                content=json.dumps(message | {"messages": [{"role": "user", "content": "Hello"}]}),
            )


def create_demo(directory: Path, port: int) -> FastAPI:
    """The normal app, on a temporary folder and with stand-ins for every service."""
    services, projects = StandIns(), directory / "Projects"
    write_projects(projects, services)
    app = create_app(directory / "data", httpx.MockTransport(services), background=True)
    app.state.demo_folder = projects
    app.state.library.environment = {}  # real variables have no place among made-up projects
    asyncio.run(_prepare(app, port))
    return app
