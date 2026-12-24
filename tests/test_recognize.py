"""Which variables are secrets, and whose. Every value here is synthetic."""

from __future__ import annotations

import tomllib
from datetime import date
from pathlib import Path

import pytest

import quotamesh
from quotamesh.envfile import assignments
from quotamesh.recognize import addresses, entropy, label_for, recognize, words
from quotamesh.scan import read_pasted
from quotamesh.services import notice_for, notices, services
from quotamesh.vault import mask

REGISTRY = Path(quotamesh.__file__).parent / "registry"

HEX = "0123456789abcdef"
MIXED = "aB3dE5gH7jK9mN1pQ4rS6tV8wX0yZ2cF" * 4  # synthetic, high-entropy filler


def fake(prefix: str, length: int, alphabet: str = MIXED) -> str:
    """Built at run time, so secret scanners do not mistake the test file for a leak."""
    return prefix + (alphabet * (length // len(alphabet) + 1))[:length]


CLAUDE = fake("sk-ant-" + "api03-", 93) + "AA"
OPENAI = fake("sk-" + "proj-", 100)
GOOGLE = fake("AI" + "za", 35)


@pytest.mark.parametrize(
    "name,value,expected",
    [
        # The value alone is enough, whatever the variable is called.
        ("MY_THING", CLAUDE, "anthropic"),
        ("OPENAI_API_KEY", CLAUDE, "anthropic"),
        ("X", OPENAI, "openai"),
        ("KEY1", fake("sk-" + "or-v1-", 64, HEX), "openrouter"),
        ("ANYTHING", GOOGLE, "gemini"),
        ("GEMINI_API_KEY_3", fake("AQ" + ".", 50), "gemini"),
        ("A", fake("gsk" + "_", 52), "groq"),
        ("A", fake("tvly" + "-dev-", 32), "tavily"),
        ("A", fake("fc" + "-", 32, HEX), "firecrawl"),
        ("A", fake("sk" + "_live_", 30), "stripe"),
        ("A", fake("sk" + "_", 48, HEX), "elevenlabs"),
        ("A", fake("gh" + "p_", 36), "github"),
        ("A", fake("SG" + ".", 22) + "." + fake("", 43), "sendgrid"),
        ("A", fake("xox" + "b-", 40), "slack"),
        # One Google format, told apart by the name.
        ("GOOGLE_MAPS_API_KEY", GOOGLE, "google_api"),
        # Unmarked values need the name.
        ("SERPER_API_KEY", fake("", 40, HEX), "serper"),
        ("COMPANY_DEEPSEEK_KEY", fake("sk-", 32, HEX), "deepseek"),
        ("VITE_MISTRAL_API_KEY", fake("", 32), "mistral"),
        ("HUGGING_FACE_TOKEN", fake("", 34), "huggingface"),
        ("AWS_SECRET_ACCESS_KEY", fake("", 40), "aws"),
        ("elevenLabsApiKey", fake("", 32, HEX), "elevenlabs"),
        ("DATABASE_URL", "postgresql+asyncpg://app:Tr0ub4dor@db.example.com:5432/main", "database"),
        ("MONGO", "mongodb+srv://app:Tr0ub4dor@cluster0.example.net/x", "database"),
        ("SMTP_PASSWORD", "Tr0ub4dor&3", "password"),
        ("JWT_SECRET", fake("", 48), "app_secret"),
        ("SECRET_KEY", fake("django-insecure-", 50), "app_secret"),
        ("ACME_API_KEY", fake("", 40), "unknown"),
    ],
)
def test_secrets_are_attributed_to_their_service(name, value, expected):
    assert recognize(name, value).service == expected


@pytest.mark.parametrize(
    "name,value",
    [
        ("PORT", "3000"),
        ("LOG_LEVEL", "debug"),
        ("NODE_ENV", "production"),
        ("OPENAI_MODEL", "gpt-4.1-nano-2025-04-14"),
        ("ANTHROPIC_BASE_URL", "https://api.anthropic.com"),
        ("API_KEY_HEADER", "x-api-key-for-requests"),
        ("ACCESS_TOKEN_EXPIRE_MINUTES", "1440"),
        ("JWT_ALGORITHM", "HS256"),
        ("AWS_REGION", "ap-south-1"),
        ("AWS_ACCESS_KEY_ID", "AKIA" + "ABCDEFGHIJKLMNOP"),
        ("STRIPE_PUBLISHABLE_KEY", fake("pk_live_", 24)),
        ("OPENAI_API_KEY", "your_openai_api_key_here"),
        ("OPENAI_API_KEY", "sk-xxxxxxxxxxxxxxxxxxxx"),
        ("GEMINI_API_KEY", "<paste your key>"),
        ("GEMINI_API_KEY", "${GOOGLE_API_KEY}"),
        ("API_TOKEN", "op://vault/item/field"),
        ("DB_PASSWORD", "postgres"),
        ("DATABASE_URL", "postgres://postgres:postgres@localhost:5432/dev"),
        ("DATABASE_URL", "sqlite:///./app.db"),
        ("KEY_PATH", "./certs/private-server.key"),
        ("PRIMARY_KEY", "id"),
        ("QUOTAMESH", fake("sk-qm-", 32)),
        # A Claude subscription sign-in is not an API key and must never be collected.
        ("CLAUDE_CODE_OAUTH_TOKEN", fake("sk-ant-" + "oat01-", 90)),
    ],
)
def test_settings_placeholders_and_public_values_are_ignored(name, value):
    assert recognize(name, value) is None


def test_a_neighbouring_address_corrects_a_misleading_name():
    key = fake("sk-", 32, HEX)
    env = [("OPENAI_API_KEY", key), ("OPENAI_BASE_URL", "https://api.deepseek.com/v1")]
    assert recognize("OPENAI_API_KEY", key).service == "openai"
    assert recognize("OPENAI_API_KEY", key, addresses(env)).service == "deepseek"
    env = [("LLM_API_KEY", key), ("LLM_BASE_URL", "https://api.moonshot.ai/v1")]
    assert recognize("LLM_API_KEY", key, addresses(env)).service == "moonshot"


def test_only_the_header_itself_is_an_authorization():
    assert recognize("Authorization", fake("", 40)).service == "unknown"
    assert recognize("AUTHORIZATION_SERVER", "auth.example.com") is None
    assert recognize("AUTHORIZATION_MODE", "role-based-access") is None


def test_labels_keep_what_the_variable_name_adds():
    claude = recognize("X", CLAUDE)
    assert label_for("ANTHROPIC_API_KEY", claude) == "Claude"
    assert label_for("COMPANY_ANTHROPIC_KEY", claude) == "Claude · Company"
    assert label_for("CLAUDE_KEY_RAHUL_2", claude) == "Claude · Rahul"
    assert label_for("JWT_SECRET", recognize("JWT_SECRET", fake("", 48))) == "JWT_SECRET"
    assert words("NEXT_PUBLIC_SUPABASE_KEY") == ("SUPABASE", "KEY")
    assert entropy("aaaa") == 0 and entropy("abcd") == 2


def test_env_reader_handles_multiline_repeats_and_comments():
    text = (
        "A=one\n"
        "# OLD_KEY=two\n"
        "# this is prose = not a variable\n"
        'PEM="-----BEGIN PRIVATE KEY-----\nline\n-----END PRIVATE KEY-----"\n'
        "RAW=-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----\n"
        'OPEN="never closed\n'
        "A=three\n"
    )
    rows = list(assignments(text))
    assert [(r.name, r.line, r.end_line, r.commented) for r in rows] == [
        ("A", 1, 1, False),
        ("OLD_KEY", 2, 2, True),
        ("PEM", 4, 6, False),
        ("RAW", 7, 9, False),
        ("OPEN", 10, 10, False),
        ("A", 11, 11, False),
    ]
    assert rows[2].value.reveal().count("\n") == 2 and rows[4].problem
    assert rows[3].value.reveal().endswith("-----END RSA PRIVATE KEY-----")


@pytest.mark.parametrize(
    "text,services_found",
    [
        (CLAUDE, ["anthropic"]),
        ("  export TAVILY_API_KEY=" + fake("tvly" + "-", 32) + "  ", ["tavily"]),
        ("SERPER=" + fake("", 40, HEX), ["unknown"]),
        (fake("", 40), ["unknown"]),
        (f"PORT=1\nA={CLAUDE}\nB={OPENAI}\n", ["anthropic", "openai"]),
    ],
)
def test_pasting_accepts_a_key_a_line_or_a_file(text, services_found):
    assert [f.match.service for f in read_pasted(text).found] == services_found


def test_pasting_a_placeholder_explains_itself():
    for text in ("your-api-key-here", "sk-ant-…", CLAUDE[:12] + "…" + CLAUDE[-4:], "sk-..."):
        result = read_pasted(text)
        assert "placeholder" in result.problem and not result.found
    assert not read_pasted("PORT=1\nDEBUG=true").found
    assert not read_pasted("TAVILY_API_KEY=tvly-…").found


def test_pasting_plain_text_saves_nothing():
    for text in ("hello world", "OPENAI_API_KEY: " + OPENAI, "please use this one"):
        result = read_pasted(text)
        assert "No key was found" in result.problem and not result.found
        assert text not in result.problem
    # Spaces belong to some secrets: a name says so, or the format does.
    assert read_pasted("BACKUP_PHRASE=correct horse battery staple").found
    pem = "-----BEGIN PRIVATE KEY-----" + fake("", 64) + "-----END PRIVATE KEY-----"
    assert read_pasted(pem).found


def test_pages_for_keys_and_credit_are_dated_and_complete():
    rows = tomllib.loads((REGISTRY / "pages.toml").read_text(encoding="utf-8"))
    assert len(rows["pages"]) >= 110
    for name, page in rows["pages"].items():
        assert name in services() and page["checked"] >= "2026-12-24", name
        for field in ("keys", "billing", "limits", "source", "credit_source", "limits_source"):
            assert page.get(field, "https://").startswith("https://"), name
        assert ("credit_days" in page) == ("credit_source" in page), name
        assert ("limits" in page) == ("limits_source" in page), name
        assert services()[name].manage_url == page["keys"]
    claude = services()["anthropic"]
    assert "billing" in claude.billing_url and claude.credit_days == 365
    for notice in notices():
        assert notice.service in services() and notice.source.startswith("https://")
        assert notice.text or notice.models and date.fromisoformat(notice.ends)
        assert notice.kind in {"ends", "power"}


@pytest.mark.parametrize(
    "service,value,kind",
    [
        ("stripe", fake("sk" + "_live_", 30), "power"),
        ("stripe", fake("rk" + "_live_", 30), None),
        ("stripe", fake("sk" + "_test_", 30), None),
        ("github", fake("gh" + "p_", 36), "power"),
        ("github", fake("github" + "_pat_", 82), None),
        ("supabase", fake("ey" + "J", 60) + ".a.b", "ends"),
        ("supabase", fake("sb" + "_secret_", 30), None),
        ("anthropic_admin", fake("sk-ant-" + "admin01-", 90), "power"),
    ],
)
def test_notes_on_powerful_and_ending_keys(service, value, kind):
    """The start that a shortened key shows is enough to tell."""
    note = notice_for(service, mask(value))
    assert (note and note["kind"]) == kind


def test_catalogue_checks_are_dated_https_and_documented():
    assert len(services()) >= 350
    assert sum(1 for item in services().values() if item.check) >= 100
    for item in services().values():
        assert item.check is None or (
            item.check.verified and item.check.docs.startswith("https://")
        )
        assert not item.manage_url or item.manage_url.startswith("https://")
    # Services without a documented check must not pretend to have one.
    for unproven in ("serper", "nim", "brave", "wandb", "langsmith"):
        assert services()[unproven].check is None
