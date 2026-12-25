"""What the larger catalogue recognises: more services, IDs, public keys, accounts and expiry."""

from __future__ import annotations

import base64
import hashlib
import json
import random
import re
import time

import pytest
from test_recognize import CLAUDE, GOOGLE, HEX, OPENAI, fake

from quotamesh import formats, tools
from quotamesh.recognize import (
    addresses,
    expiry_of,
    identify,
    label_for,
    not_an_api_key,
    recognize,
    tags_for,
    username_for,
)
from quotamesh.scan import file_kind, is_code, read_file, read_pasted, walk
from quotamesh.services import fixed_start, services

UPPER = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"


def token(**claims) -> str:
    """A JSON Web Token with a made-up signature."""

    def part(data):
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()

    return ".".join([part({"alg": "HS256"}), part(claims), fake("", 43)])


@pytest.mark.parametrize(
    "name,value,expected",
    [
        ("A", fake("vc" + "p_", 56), "vercel"),
        ("A", fake("vc" + "k_", 56), "vercel_ai_gateway"),
        ("A", fake("rn" + "d_", 28), "render"),
        ("A", fake("nf" + "p_", 36), "netlify"),
        ("A", fake("HRKU" + "-AA", 58), "heroku"),
        ("A", fake("pul" + "-", 40, HEX), "pulumi"),
        ("A", fake("hv" + "s.", 90), "vault_hashicorp"),
        ("A", fake("dp" + ".pt.", 43), "doppler"),
        ("A", fake("sb" + "p_", 40, HEX), "supabase"),
        ("A", fake("lin" + "_api_", 40), "linear"),
        ("A", fake("figd" + "_", 43), "figma"),
        ("A", fake("PMAK" + "-", 24, HEX) + fake("-", 34, HEX), "postman"),
        ("A", fake("shp" + "at_", 32, HEX), "shopify"),
        ("A", fake("ATA" + "TT3", 180), "atlassian"),
        ("A", fake("dckr" + "_pat_", 27), "docker"),
        ("A", fake("gls" + "a_", 32) + "_" + HEX[:8], "grafana"),
        ("A", fake("xkey" + "sib-", 64, HEX) + "-" + fake("", 16), "brevo"),
        ("A", fake("GOC" + "SPX-", 28), "google_oauth"),
        ("A", fake("tsk" + "ey-auth-", 30), "tailscale"),
        ("DEPLOYER_PRIVATE_KEY", "0x" + fake("", 64, HEX), "wallet"),
        # Two services share a format, so the name decides.
        ("PAYSTACK_SECRET_KEY", fake("sk" + "_test_", 40, HEX), "paystack"),
        ("STRIPE_SECRET_KEY", fake("sk" + "_test_", 40, HEX), "stripe"),
        ("CLERK_SECRET_KEY", fake("sk" + "_test_", 42), "clerk"),
        # Only the name can say it.
        ("SARVAM_API_KEY", fake("", 36), "sarvam"),
        ("PHONEPE_SALT_KEY", fake("", 36), "phonepe"),
        ("SHOP_RAZORPAY_KEY_SECRET", fake("", 24), "razorpay"),
        ("AZURE_OPENAI_API_KEY", fake("", 32, HEX), "azure_openai"),
        ("UPSTASH_REDIS_REST_TOKEN", fake("", 60), "upstash"),
        ("FIREBASE_PRIVATE_KEY", "-----BEGIN PRIVATE KEY-----\nabc\n", "google_cloud"),
        ("DB", "Server=db.example.com;User Id=app;Password=Tr0ub4dor&3;", "database"),
        ("SUPABASE_SERVICE_ROLE_KEY", token(iss="supabase", role="service_role"), "supabase"),
    ],
)
def test_more_services_are_recognised(name, value, expected):
    assert recognize(name, value).service == expected


@pytest.mark.parametrize(
    "name,value,label",
    [
        ("VERCEL_PROJECT_ID", fake("prj_", 28), "Vercel · Project ID"),
        ("VERCEL_ORG_ID", fake("team_", 24), "Vercel · Org ID"),
        ("AWS_ACCOUNT_ID", "123456789012", "AWS · Account ID"),
        ("RENDER_SERVICE_ID", fake("srv-", 20), "Render · Service ID"),
        ("CLOUDFLARE_ACCOUNT_ID", fake("", 32, HEX), "Cloudflare · Account ID"),
        ("CLOUDFLARE_ZONE_ID", fake("", 32, HEX), "Cloudflare · Zone ID"),
        ("SUPABASE_PROJECT_REF", "abcdefghijklmnopqrst", "Supabase · Project ref"),
        ("GOOGLE_CLOUD_PROJECT", "my-shop-4821", "Google Cloud · Project"),
        ("GOOGLE_CLOUD_PROJECT", "my-shop-prod", "Google Cloud · Project"),
        ("NEXT_PUBLIC_FIREBASE_PROJECT_ID", "my-shop", "Firebase · Project ID"),
        ("GOOGLE_CLIENT_ID", "12345-abc.apps.googleusercontent.com", "Google sign-in · Client ID"),
        ("AZURE_TENANT_ID", "0a1b2c3d-1111-2222-3333-444455556666", "Azure · Tenant ID"),
        ("OPENAI_ORG_ID", fake("org-", 24), "OpenAI · Org ID"),
        ("SUPABASE_URL", "https://abcdefghij.supabase.co", "Supabase · URL"),
        ("SUPABASE_ANON_KEY", token(iss="supabase", role="anon"), "Supabase · Public key"),
        ("STRIPE_PUBLISHABLE_KEY", fake("pk" + "_live_", 24), "Stripe · Public key"),
        ("TWILIO_ACCOUNT_SID", fake("A" + "C", 32, HEX), "Twilio · Account SID"),
        ("GA_MEASUREMENT_ID", "G-ABC123XYZ", "Google Analytics · Measurement ID"),
        ("PROJECT_ID", "my-shop", "Project ID"),
        ("TEAM_ID", "team-42", "Team ID"),
    ],
)
def test_ids_and_public_keys_are_found_but_are_no_secrets(name, value, label):
    assert recognize(name, value) is None
    match = identify(name, value)
    assert match.kind == "id" and label_for(name, match) == label


@pytest.mark.parametrize(
    "name,value",
    [
        ("SESSION_ID", "abc"),
        ("OPENAI_MODEL_ID", "gpt-5"),
        ("NEXTAUTH_URL", "https://shop.example.com"),
        ("NEXT_PUBLIC_SITE_URL", "https://shop.example.com"),
        ("STRIPE_WEBHOOK_URL", "https://shop.example.com/api/stripe"),
        ("OPENAI_BASE_URL", "https://api.openai.com/v1"),
        ("PROJECT_ID", "your-project-id"),
        ("GITHUB_ACCOUNT", "/home/me/x"),
        ("PORT", "3000"),
        ("GITHUB_REF", "refs/heads/main"),
        ("VERCEL_GIT_COMMIT_REF", "main-branch"),
        ("ADMIN_PASSWORD", "Tr0ub4dor&3"),
    ],
)
def test_ordinary_settings_are_not_ids(name, value):
    assert identify(name, value) is None


def test_live_test_and_public_are_read_from_the_value_or_the_name():
    def tags(name, value):
        return tags_for(name, value, recognize(name, value) or identify(name, value))

    assert tags("A", fake("sk" + "_live_", 24)) == ["Live"]
    assert tags("A", fake("sk" + "_test_", 24)) == ["Test"]
    assert tags("STAGING_DEEPSEEK_KEY", fake("sk-", 32, HEX)) == ["Test"]
    assert tags("K", fake("pk" + "_live_", 24)) == ["Live", "Public"]
    assert tags("GCP_PROJECT_ID", "my-shop-prod-123") == []  # a name, not a statement
    assert tags("ANTHROPIC_API_KEY", CLAUDE) == []


def test_a_token_that_carries_its_end_date_tells_it():
    assert expiry_of(token(exp=1798761600)) == "2027-01-01T00:00:00+00:00"
    assert expiry_of(token(sub="x")) is None and expiry_of(CLAUDE) is None
    assert expiry_of("eyJ.not-base64!.x") is None


def test_the_other_half_of_a_pair_is_found():
    variables = {
        "PROD_AWS_ACCESS_KEY_ID": fake("AK" + "IA", 16, UPPER),
        "PROD_AWS_SECRET_ACCESS_KEY": fake("", 40),
        "RAZORPAY_KEY_ID": fake("rzp" + "_test_", 14),
        "RAZORPAY_KEY_SECRET": fake("", 24),
        "ADMIN_EMAIL": "owner@example.com",
        "ADMIN_PASSWORD": "Tr0ub4dor&3",
        "SMTP_USER": "mailer",
        "SMTP_PASS": "Tr0ub4dor&3",
    }

    def user(name):
        return username_for(name, recognize(name, variables[name]), variables)

    assert user("PROD_AWS_SECRET_ACCESS_KEY") == variables["PROD_AWS_ACCESS_KEY_ID"]
    assert user("RAZORPAY_KEY_SECRET") == variables["RAZORPAY_KEY_ID"]
    assert user("ADMIN_PASSWORD") == "owner@example.com" and user("SMTP_PASS") == "mailer"


def test_secrets_a_check_cannot_judge_are_marked():
    def other(name, value):
        return not_an_api_key(name, recognize(name, value))

    assert other("GITHUB_CLIENT_SECRET", fake("", 40, HEX))
    assert other("SLACK_SIGNING_SECRET", fake("", 32, HEX))
    assert not other("GITHUB_TOKEN", fake("gh" + "p_", 36))
    assert not other("MISTRAL_API_KEY", fake("", 32))


def test_every_format_has_a_start_or_a_reason():
    assert fixed_start(r"sk-ant-api\d{2}-x") == "sk-ant-api"
    assert fixed_start(r"SG\.[\w-]+") == "SG." and fixed_start(r"\d{8}:x") == ""
    for service in services().values():
        for pattern in (*service.values, *service.public):
            assert not pattern.fullmatch("") and not pattern.fullmatch("production")


# --- Files that are not .env files -----------------------------------------------------------


@pytest.mark.parametrize(
    "path,kind",
    [
        ("docker-compose.yml", "lines"),
        ("docker-compose.prod.yaml", "lines"),
        ("application-prod.properties", "lines"),
        ("terraform.tfvars", "lines"),
        (".npmrc", "lines"),
        ("appsettings.Production.json", "tree"),
        ("mcp.json", "tree"),
        ("GoogleService-Info.plist", "plist"),
        ("AuthKey_ABC123.p8", "pem"),
        (".vercel/project.json", "link"),
        (".firebaserc", "link"),
        ("shop-0123456789ab.json", "json"),
        ("package.json", None),
        ("tsconfig.json", None),
        ("appsettings.example.json", None),
        ("main.py", None),
        ("id_rsa.pub", None),
    ],
)
def test_settings_files_are_known_by_name(path, kind):
    folder, _, name = path.rpartition("/")
    assert file_kind(name, folder) == kind


def scan(tmp_path, name, text):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return read_file(path)


def found(result):
    return {(f.name, f.match.service, f.line) for f in result.found}


def test_yaml_ini_and_properties(tmp_path):
    text = (
        "services:\n  web:\n    environment:\n"
        f"      - ANTHROPIC_API_KEY={CLAUDE}\n"
        f"      TAVILY_API_KEY: '{fake('tvly' + '-', 32)}'  # search\n"
        f"      # OLD: {GOOGLE}\n"
        "      POSTGRES_PASSWORD: ${DB_PASSWORD}\n"
    )
    assert found(scan(tmp_path, "docker-compose.yml", text)) == {
        ("ANTHROPIC_API_KEY", "anthropic", 4),
        ("TAVILY_API_KEY", "tavily", 5),
    }
    text = f"stripe:\n  secret-key: {fake('', 40)}\n  timeout: 30\nserver:\n  port: 80\n"
    assert found(scan(tmp_path, "application.yml", text)) == {("stripe_secret_key", "stripe", 2)}
    text = f"//registry.npmjs.org/:_authToken={fake('npm' + '_', 36)}\nsave-exact=true\n"
    assert found(scan(tmp_path, ".npmrc", text)) == {("authToken", "npm", 1)}
    text = (
        f'aws_region = "eu-west-1"\ndb_password = "Tr0ub4dor&3"\nserper_key="{fake("", 40, HEX)}"\n'
    )
    assert found(scan(tmp_path, "prod.tfvars", text)) == {
        ("db_password", "password", 2),
        ("serper_key", "serper", 3),
    }


def test_json_with_and_without_comments(tmp_path):
    data = {"mcpServers": {"search": {"env": {"SERPER_API_KEY": fake("", 40, HEX)}}}}
    result = scan(tmp_path, "mcp.json", json.dumps(data, indent=2))
    assert found(result) == {("SERPER_API_KEY", "serper", 5)}
    text = '{\n // local\n "OpenAI": {"ApiKey": "' + fake("sk-" + "proj-", 100) + '"},\n}'
    assert found(scan(tmp_path, "appsettings.json", text)) == {("ApiKey", "openai", 3)}


def test_linked_folders_tell_their_project_and_team(tmp_path):
    link = {"projectId": fake("prj_", 28), "orgId": fake("team_", 24)}
    result = scan(tmp_path, ".vercel/project.json", json.dumps(link))
    assert not result.found
    assert [f.label for f in result.ids] == ["Vercel · Project ID", "Vercel · Team ID"]
    result = scan(tmp_path, ".firebaserc", '{"projects": {"default": "my-shop"}}')
    assert [(f.label, f.value.reveal()) for f in result.ids] == [
        ("Firebase · Project ID", "my-shop")
    ]


def test_keys_written_into_code(tmp_path):
    text = (
        "import os\n"
        f'client = Anthropic(api_key="{CLAUDE}")\n'
        f"const mapsKey = '{GOOGLE}';\n"
        f"// old: {fake('gh' + 'p_', 36)}\n"
        'password = "Tr0ub4dor&3"\n'
        "api_key = os.environ['ANTHROPIC_API_KEY']\n"
    )
    result = scan(tmp_path, "app.py", text)
    assert found(result) == {
        ("api_key", "anthropic", 2),
        ("mapsKey", "google_api", 3),
        ("old", "github", 4),
    }
    assert [f.commented for f in result.found] == [False, False, True]
    assert is_code("app.tsx") and not is_code("jquery.min.js") and not is_code("notes.txt")


def test_keys_in_a_notebook_keep_their_names(tmp_path):
    source = [
        f"client = Anthropic(api_key='{CLAUDE}')\n",
        f'os.environ["OPENAI_API_KEY"] = "{OPENAI}"\n',
    ]
    text = json.dumps({"cells": [{"cell_type": "code", "source": source}]}, indent=1)
    names = {f.name: f.match.service for f in scan(tmp_path, "try.ipynb", text).found}
    assert names == {"api_key": "anthropic", "OPENAI_API_KEY": "openai"}


def test_settings_of_ai_programs_hold_keys_of_their_servers(tmp_path):
    token, header = fake("gh" + "p_", 36), fake("lin" + "_api_", 40)
    servers = {
        "github": {"command": "npx", "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": token}},
        "linear": {"url": "https://x", "headers": {"Authorization": f"Bearer {header}"}},
        "own": {"url": "https://y", "headers": {"Authorization": f"Bearer {fake('', 40)}"}},
    }
    file = tmp_path / "claude_desktop_config.json"
    file.write_text(json.dumps({"mcpServers": servers}))
    result = tools.read(file, "tree").found
    assert [f.match.service for f in result] == ["github", "linear", "unknown"]
    assert result[1].value.reveal() == header


def test_certificates_pictures_and_variables_are_no_keys():
    adyen = "AQE" + fake("", 61)
    around = "\n".join(fake("", 64) for _ in range(3))
    data = f"-----BEGIN CERTIFICATE-----\n{around}\n{adyen}\n{around}\n"
    assert list(formats.code(data.encode())) == []
    assert [row[1] for row in formats.code(f'key = "{adyen}"\n'.encode())] == [adyen]
    assert list(formats.code(b"re_escape_misc_dash_sequences = 1\n")) == []


FILLER = "aB3dE5gH7jK9mN1pQ4rS6tV8wX0yZ2cF"


def sample(pattern: str, draw: random.Random) -> str:
    """A made-up value of one format, built from its pattern."""

    def one(members) -> str:
        choices = []
        for op, arg in members:
            kind = str(op)
            if kind == "LITERAL":
                choices.append(chr(arg))
            elif kind == "RANGE":
                choices += [c for c in FILLER if arg[0] <= ord(c) <= arg[1]] or [chr(arg[0])]
            elif kind == "CATEGORY":
                choices += "0123456789" if str(arg) == "CATEGORY_DIGIT" else FILLER
        return draw.choice(choices)

    def build(items) -> str:
        parts = []
        for op, arg in items:
            kind = str(op)
            if kind == "LITERAL":
                parts.append(chr(arg))
            elif kind == "ANY":
                parts.append(draw.choice(FILLER))
            elif kind == "IN":
                parts.append(one(arg))
            elif kind == "BRANCH":
                parts.append(build(draw.choice(arg[1])))
            elif kind == "SUBPATTERN":
                parts.append(build(arg[3]))
            elif kind == "MAX_REPEAT":
                low, high, inner = arg
                count = low or min(high, draw.randint(0, 1))
                parts.extend(build(inner) for _ in range(count))
            else:
                raise AssertionError(f"Teach the sample about {kind}")
        return "".join(parts)

    return build(re._parser.parse(pattern))


# Formats that code proves in another way as well, so a random one would not pass.
TYPICAL = {
    "discord": base64.b64encode(b"112233445566778899").decode() + ".Gh7kQ2." + fake("", 38),
    "telegram": "123456789:AAH" + fake("", 32),
    "mollie": "live_" + fake("", 30),
    "zai": fake("", 32, HEX) + "." + fake("", 16),
    "twitter": "A" * 22 + fake("", 40) + "%2F" + fake("", 30),
}
# What code that uses such a key says somewhere: other things have the same shape.
AROUND = {
    "ably": "// Ably\n",
    "asana": "# asana\n",
    "cursor": "// https://api.cursor.com\n",
    "fal": 'import { fal } from "@fal-ai/client";\n',
    "ghost": "const ghost = require('@tryghost/admin-api');\n",
    "launchdarkly": "import LaunchDarkly\n",
    "mailchimp": "import mailchimp\n",
    "mailgun": "import mailgun\n",
    "zai": "from zai import ZaiClient\n",
}
NAMED = {"wallet": "private_key"}  # the variable it is kept in


def test_every_format_is_found_in_code():
    """Also formats that start with nothing fixed, which `quotamesh check --staged` once let by."""
    missed = []
    for service in services().values():
        for pattern in service.values:
            if service.id == "private_key":
                continue  # it has a test of its own
            # Code is searched for fixed parts only in runs of 14 characters or more.
            assert re._parser.parse(pattern.pattern).getwidth()[0] >= 14, pattern.pattern
            draw = random.Random(pattern.pattern)
            for _ in range(1 if service.id in TYPICAL else 12):
                value = TYPICAL.get(service.id) or sample(pattern.pattern, draw)
                if formats.ONLY_WORDS.fullmatch(value):
                    continue  # reads like the name of a variable, which real keys never do
                name = NAMED.get(service.id, "key")
                text = f'{AROUND.get(service.id, "")}{name} = "{value}";\n'
                if value not in [row[1] for row in formats.code(text.encode())]:
                    missed.append((service.id, pattern.pattern))
                    break
    assert missed == []


BODY = [fake("MIIEvQIBADANBg", 50, FILLER) for _ in range(3)]
BEGIN, END = "-----BEGIN PRIVATE KEY-----", "-----END PRIVATE KEY-----"
KEY_BLOCK = "\n".join([BEGIN, *BODY, END])


@pytest.mark.parametrize(
    "text",
    [
        f'KEY = """{KEY_BLOCK}"""\n',
        f"const key = `\n    {BEGIN}\n    " + "\n    ".join(BODY) + f"\n    {END}\n`;\n",
        f'{{ key: "{BEGIN}\\n' + "\\n".join(BODY) + f'\\n{END}\\n" }}\n',
        f'key = ("{BEGIN}\\n"\n'
        + "".join(f'       "{row}\\n"\n' for row in BODY)
        + f'       "{END}")\n',
        f'key = "{BEGIN}\\r\\n" +\n'
        + "".join(f"  '{row}\\r\\n' +\n" for row in BODY)
        + f'  "{END}";\n',
        f"$key = '{BEGIN}' . \"\\n\" . '{BODY[0]}' . \"\\n\" . '{END}';\n",
    ],
    ids=["triple", "template", "escaped", "implicit", "plus", "php"],
)
def test_a_private_key_in_code_is_found_however_it_is_written(tmp_path, text):
    [found] = scan(tmp_path, "server.js", "// deploy\n" + text).found
    assert found.match.service == "private_key" and found.match.certain
    value = found.value.reveal().split("\n")
    assert (value[0], value[-1]) == (BEGIN, END) and set(value[1:-1]) <= set(BODY)
    assert BODY[0] in value and found.line >= 2


def test_a_hostile_file_of_key_lines_takes_no_time():
    content = (BEGIN + "\n").encode() * 30_000
    started = time.process_time()
    assert list(formats.code(content)) == []
    assert time.process_time() - started < 3


MD5 = hashlib.md5(b"quotamesh").hexdigest()
SHA = hashlib.sha256(b"quotamesh").hexdigest()
UUID = f"{SHA[:8]}-{SHA[8:12]}-{SHA[12:16]}-{SHA[16:20]}-{SHA[20:32]}"


@pytest.mark.parametrize(
    "text",
    [
        f'const chunk = "{MD5}.AbCdEfGh12345678.js";\n',  # as Z.ai writes its keys
        f'cache = "{UUID}:{MD5}"\n',  # fal
        f'etag = "{MD5}-us1"\n',  # Mailchimp
        f'gid = "1/1201234567890123:{MD5}"\n',  # Asana
        f'part = "{MD5}-{SHA[:8]}-{SHA[8:16]}"\n',  # Mailgun
        f'entry = "key-{MD5}"\n',  # Mailgun
        f'row = "{MD5[:24]}:{SHA}"\n',  # Ghost
        f'name = "vendor.chunks:{fake("", 43)}"\n',  # Ably
        f'db_cursor = "key_{SHA}"\n',  # Cursor
        f'const tx = "0x{SHA}";\n',  # a wallet key
    ],
)
def test_a_hash_in_code_is_no_key(tmp_path, text):
    result = scan(tmp_path, "app.js", "// probably reasonably\n" + text)
    assert not result.found, [(f.name, f.match.service) for f in result.found]


def test_webhooks_and_bot_tokens_in_code_are_found(tmp_path):
    slack = "https://hooks.slack.com/services/T0ABC123/B0DEF456/" + fake("", 24)
    discord = "https://discord.com/api/webhooks/112233445566778899/" + fake("", 60)
    telegram = "123456789:AAH" + fake("", 32)
    text = (
        f'SLACK = "{slack}";\n'
        f"post('{discord}');  // alerts\n"
        f"const bot = new Telegraf('{telegram}')\n"
        f"# see {slack}.\n"
    )
    values = [f.value.reveal() for f in scan(tmp_path, "bot.js", text).found]
    assert values[:3] == [slack, discord, telegram]  # without the quote or the full stop


@pytest.mark.parametrize(
    "text",
    [
        "-----BEGIN CERTIFICATE-----\n" + "\n".join(["A" * 20 + fake("", 44)] * 4) + "\n",
        "-----BEGIN PUBLIC KEY-----\n" + "\n".join(BODY) + "\n-----END PUBLIC KEY-----\n",
        f'if key.startswith("{BEGIN}") and key.endswith("{END}"):\n',
        f'pem = "{BEGIN}\\n" + body + "\\n{END}"\n',
        f"# {BEGIN}\n# MIIE...\n# {END}\n",
        f'sha = "{fake("", 40, HEX)}"; sha256 = "{fake("", 64, HEX)}"\n',
        'id = "550e8400-e29b-41d4-a716-446655440000"; rid = "api-550e8400-e29b-41d4-a716-446655440000"\n',
        f'"integrity": "sha512-{"A" * 40}{fake("", 46)}=="\n',
        f'img = "data:image/png;base64,{fake("", 90)}+{"A" * 24}{fake("", 80)}"\n',
        f'zeros = "{"A" * 120}="\n',
        "def test_theUserCanSignInWithTheirEmail():\n",
        'url = f"https://hooks.slack.com/services/{team}/{token}"\n',
        "# https://hooks.slack.com/" + "services/T00000000/B00000000/" + "X" * 24 + "\n",
        "fetch(`https://discord.com/api/webhooks/${id}/${token}`)\n",
        f'cache = "1700000000:{fake("", 35)}"\n',
        f'entry = "1234567890:{fake("", 35, HEX)}"\n',
        "value = Module_getInstanceOfThing.render." + "a" * 30 + "()\n",
        f'chunk = "{fake("", 32, HEX)}.abcdefghijklmnop"\n',
        f'tx = "0x{fake("", 64, HEX)}"\n',
    ],
)
def test_ordinary_code_holds_no_key(tmp_path, text):
    result = scan(tmp_path, "app.js", text)
    assert not result.found, [(f.name, f.match.service) for f in result.found]


LETTERS = "Qm4Zt8Lw2Xs6Vb0Nc5Hd9Jf3Kg7Pr1Ty"
SECRET, LOGIN = fake("", 40, LETTERS), fake("sk-ant-" + "oat01-", 90)


@pytest.mark.parametrize(
    "command,name,service",
    [
        (f"export ANTHROPIC_API_KEY={CLAUDE} && claude -p hi", "ANTHROPIC_API_KEY", "anthropic"),
        (f"DEBUG=1 GROQ_API_KEY={fake('gsk' + '_', 52)} python a.py:*", "GROQ_API_KEY", "groq"),
        (f'curl -H "x-api-key: {CLAUDE}" https://x.example', "api_key", "anthropic"),
        (f"curl --header 'x-api-key: {SECRET}' https://api.acme.example", "api_key", "unknown"),
        (
            f'curl https://api.mistral.ai/v1/models -H "Authorization: Bearer {SECRET}"',
            "MISTRAL_API_KEY",
            "mistral",
        ),
        (f'ssh a "curl -H \\"Authorization: Bearer {SECRET}\\" b"', "Authorization", "unknown"),
        (f'curl "https://x.example/v1beta/models?key={GOOGLE}"', "key", "gemini"),
        (f'docker run -e "ACME_API_KEY={SECRET}" acme/app *', "ACME_API_KEY", "unknown"),
        (f"bash -c 'SERPER_API_KEY={SECRET} node x.js'", "SERPER_API_KEY", "serper"),
        ("PGPASSWORD=Tr0ub4dor9 psql -h db.example.com -U app", "PGPASSWORD", "password"),
        (
            'psql "postgresql://app:Tr0ub4dor@db.example.com:5432/main" -c "select 1"',
            "DATABASE_URL",
            "database",
        ),
        (f"git clone https://me:{fake('gh' + 'p_', 36)}@github.com/a/b", "in code", "github"),
    ],
)
def test_keys_in_commands_that_need_no_question(tmp_path, command, name, service):
    """ "Yes, and don't ask again" in Claude Code saves the whole command."""
    rules = {"permissions": {"allow": ["Bash(ls:*)", f"Bash({command})"], "deny": []}}
    result = scan(tmp_path, ".claude/settings.local.json", json.dumps(rules, indent=2))
    assert [(f.name, f.match.service, f.line) for f in result.found] == [(name, service, 5)]


def test_the_two_parts_of_an_aws_key_in_a_command_stay_together(tmp_path):
    key = "AK" + "IA" + "ABCDEFGHIJKLMNOP"
    rule = f"PowerShell($env:AWS_ACCESS_KEY_ID = '{key}'; $env:AWS_SECRET_ACCESS_KEY = '{SECRET}')"
    text = json.dumps({"permissions": {"ask": [rule]}})
    [found] = scan(tmp_path, ".claude/settings.json", text).found
    assert (found.match.service, found.username) == ("aws", key)


@pytest.mark.parametrize(
    "rule",
    [
        "Bash(npm run test:*)",
        "Bash(NODE_ENV=production PORT=3000 npm run build:*)",
        "Bash(API_KEY=$(cat key.txt) ./run.sh)",
        "Bash(API_KEY=`pass show acme/api` ./run.sh)",
        "Bash(OPENAI_API_KEY=$OPENAI_API_KEY python a.py)",
        'Bash(OPENAI_API_KEY="prefix-9f3c17e0b5d2-${KEY}" python a.py)',
        "Bash(OPENAI_API_KEY=sk-test-key-1234567890 pytest)",
        "Bash(OPENAI_API_KEY=your-openai-api-key-1 pytest)",
        "Bash(JWT_SECRET=test-secret-for-ci-2024 pytest:*)",
        "Bash(SECRET_KEY=not-so-long-but-readable-1 python manage.py check)",
        "Bash(DATABASE_URL=postgresql://postgres:postgres@db:5432/app npx prisma migrate)",
        'Bash(DATABASE_URL="postgresql://app:hunter2222@localhost:5432/app" npx prisma migrate)',
        "Bash(PGPASSWORD=hunter2222 psql -h localhost -U app)",
        "Bash(PGPASSWORD=postgres psql -h db -U postgres)",
        f'Bash(curl -H "Authorization: Bearer {SECRET}" http://localhost:3000/api/me)',
        f'Bash(curl -H "Authorization: Bearer {token(sub="1")}" https://api.acme.example/me)',
        'Bash(curl -H "Authorization: Bearer $TOKEN" https://api.acme.example)',
        'Bash(curl -H "Authorization: Basic dXNlcjpwYXNzd29yZDEyMw==" https://acme.example)',
        'Bash(curl -H "Content-Type: application/json" https://acme.example)',
        'Bash(curl -H "Idempotency-Key: 9f1c2b3a-1d2e-4f5a-8b6c-7d8e9f0a1b2c" https://a.example)',
        'Bash(curl -H "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==" https://acme.example)',
        'Bash(curl -H "X-Request-Id: 4f3c2b1a9d8e7f6a5b4c3d2e" https://acme.example)',
        'Bash(curl "https://acme.example/list?page_token=CAUQAA9f8e7d6c5b4a3f2e1d")',
        "Bash(SSH_KEY=~/.ssh/id_ed25519 ./deploy.sh)",
        "Bash(S3_KEY=uploads/2024/01/report2024final.pdf ./copy.sh)",
        "Bash(CACHE_KEY=node18x9f8e7d6c5b4a npm ci)",
        "Bash(KEY=build20240101 make release)",
        "Bash(MAX_TOKENS=4096 TOKEN_LIMIT=200000 node x.js)",
        "Bash(PRIMARY_KEY=user_id SORT_KEY=created_at_2024_01_31 python x.py)",
        'Bash(git commit -m "fix: SECRET_KEY=abc is read twice")',
        "WebFetch(domain:api.example.com)",
        f"Read(API_KEY={SECRET})",
        # The sign-in of a subscription is never saved.
        f"Bash(CLAUDE_CODE_OAUTH_TOKEN={LOGIN} claude -p hi)",
        f'Bash(curl -H "Authorization: Bearer {LOGIN}" https://api.anthropic.com/v1/messages)',
        f'Bash(curl -H "Cookie: sessionKey={fake("sk-ant-" + "sid01-", 90)}" https://claude.ai)',
    ],
)
def test_ordinary_commands_hold_no_key(tmp_path, rule):
    text = json.dumps({"permissions": {"allow": [rule]}})
    result = scan(tmp_path, ".claude/settings.local.json", text)
    assert not result.found and not result.ids and not result.problem


@pytest.mark.parametrize("rules", [None, [], "x", {"allow": "Bash(ls)"}, {"allow": [None, 1, []]}])
def test_odd_permissions_are_no_problem(tmp_path, rules):
    result = scan(tmp_path, ".claude/settings.json", json.dumps({"permissions": rules}))
    assert not result.found and not result.problem


def test_a_hostile_command_takes_no_time(tmp_path):
    parts = ("a" * 250_000, "-H '" * 60_000, 'A="' * 80_000, "a://" * 60_000, "$env:A = " * 25_000)
    started = time.process_time()  # not what other programs take
    for part in parts:
        scan(
            tmp_path,
            ".claude/settings.json",
            json.dumps({"permissions": {"allow": [f"Bash({part})"]}}),
        )
    assert time.process_time() - started < 5


def test_code_is_walked_only_when_asked_and_only_when_changed(tmp_path):
    (tmp_path / "app.py").write_text("x = 1\n")
    (tmp_path / ".env").write_text("A=1\n")
    assert [p.name for p in walk(tmp_path)] == [".env"]
    assert {p.name for p in walk(tmp_path, code_since=0)} == {".env", "app.py"}
    later = (tmp_path / "app.py").stat().st_mtime + 60
    assert [p.name for p in walk(tmp_path, code_since=later)] == [".env"]


def test_a_comment_says_whose_key_it_is(tmp_path):
    text = (
        "# rahul@example.com password: Tr0ub4dor&3\n"
        f"ANTHROPIC_API_KEY={CLAUDE}\n\n"
        f"TAVILY_API_KEY={fake('tvly' + '-', 32)}  # recharge before June\n"
        "# ---- weather ----\n"
        f"OPENWEATHER_API_KEY={fake('', 32, HEX)}\n"
    )
    claude, tavily, weather = scan(tmp_path, ".env", text).found
    assert (claude.email, claude.login.reveal(), claude.note) == (
        "rahul@example.com",
        "Tr0ub4dor&3",
        None,
    )
    assert "Tr0ub4dor" not in repr(claude)
    assert (tavily.email, tavily.note) == (None, "recharge before June")
    assert weather.note is None


def test_an_email_variable_names_the_account(tmp_path):
    text = f"CLOUDFLARE_EMAIL=ops@example.com\nCLOUDFLARE_API_KEY={fake('', 37, HEX)}\n"
    assert scan(tmp_path, ".env", text).found[0].email == "ops@example.com"


def test_files_of_single_tools():
    rows = list(formats.git_credentials("https://me:" + fake("gh" + "p_", 36) + "@github.com\n"))
    assert [r[0] for r in rows] == ["GITHUB_TOKEN", "GITHUB_USERNAME"]
    rows = list(formats.netrc("machine api.heroku.com\n  login me@example.com\n  password abc\n"))
    assert rows == [
        ("HEROKU_USERNAME", "me@example.com", 2, False),
        ("HEROKU_TOKEN", "abc", 3, False),
    ]
    login = base64.b64encode(b"me:s3cret-value").decode()
    text = json.dumps({"auths": {"https://index.docker.io/v1/": {"auth": login}}})
    assert [r[:2] for r in formats.docker(text)] == [
        ("DOCKER_USERNAME", "me"),
        ("DOCKER_TOKEN", "s3cret-value"),
    ]
    rows = list(formats.pgpass("db.example.com:5432:*:app:Tr0ub4dor\n# comment\n"))
    assert rows[0][1] == "postgresql://app:Tr0ub4dor@db.example.com:5432/"
    text = (
        'export A_KEY="x"  # note\nalias ls=ls\n$env:B_KEY = "y"\nset -gx C_KEY z\nsetx D_KEY w\n'
    )
    assert [r[:2] for r in formats.shell(text)] == [
        ("A_KEY", "x"),
        ("B_KEY", "y"),
        ("C_KEY", "z"),
        ("D_KEY", "w"),
    ]


def test_pasting_an_id_or_a_public_key_saves_it_as_one():
    result = read_pasted(fake("pk" + "_live_", 24))
    assert not result.found and result.ids[0].label == "Stripe · Public key"
    result = read_pasted(json.dumps({"OPENAI_API_KEY": fake("sk-" + "proj-", 100)}))
    assert result.found[0].match.service == "openai"


def test_a_neighbouring_address_still_decides():
    env = [("OPENAI_API_KEY", "x"), ("OPENAI_BASE_URL", "https://api.deepseek.com/v1")]
    assert addresses(env) == {("OPENAI",): "https://api.deepseek.com/v1"}
