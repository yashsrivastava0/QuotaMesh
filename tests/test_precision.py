"""What counts as a key and what only looks like one. Synthetic values only."""

from __future__ import annotations

import json

import pytest
from test_library import by_service, write
from test_recognize import GOOGLE, HEX, OPENAI, fake

from quotamesh.library import Library
from quotamesh.recognize import identify, recognize
from quotamesh.scan import file_kind, read_file, walk
from quotamesh.store import Store

STRIPE = fake("sk" + "_live_", 24)


def found(tmp_path, file, text):
    return {f.name: f.value.reveal() for f in read_file(write(tmp_path / file, text)).found}


@pytest.mark.parametrize(
    "file,text",
    [
        (
            "messages_en.properties",
            (
                "login.password=Password\nforgot.password=Forgot password?\npassword.hide=Hide\n"
                "error.password.short=Password must be at least 8 characters\npassword.new=Löschen\n"
            ),
        ),
        ("messages_de.properties", "login.password=Passwort\npassword.save=Passwort speichern\n"),
        (
            "locales/en/settings.json",
            '{"password": {"title": "Change password", "save": "Save"}, "token": "Access token"}',
        ),
        (
            "values.yaml",
            (
                "auth:\n  existingSecret: my-release-postgresql\n  secretKeys:\n"
                "    adminPasswordKey: postgres-password\n    userPasswordKey: password-for-user\n"
                "externalDatabase:\n  existingSecretPasswordKey: db-password\n"
                "serviceAccount:\n  tokenSecretRef: app-token-reader\n"
            ),
        ),
        (
            "secrets.yaml",
            (
                "kind: ExternalSecret\nspec:\n  data:\n    - secretKey: database-password\n"
                "      remoteRef:\n        key: prod/app/database\n        property: password\n"
            ),
        ),
        ("application.yml", "server:\n  ssl:\n    key-alias: tomcat-localhost-dev\n"),
        ("prod.tfvars", 'ssh_key = "my-ec2-keypair-prod"\nkms_key_alias = "alias/data"\n'),
    ],
)
def test_texts_and_names_of_secrets_are_no_secrets(tmp_path, file, text):
    assert found(tmp_path, file, text) == {}


def test_settings_files_keep_their_real_secrets(tmp_path):
    text = f'db_password = "Tr0ub4dor&3"\napi_key = "{fake("", 32)}"\nsmtp_password = "sunshine"\n'
    assert len(found(tmp_path, "prod.tfvars", text)) == 3
    text = "mail:\n  password: abcd efgh ijkl mnop\n"  # an app password as Google shows it
    assert found(tmp_path, "application.yml", text) == {"mail_password": "abcd efgh ijkl mnop"}


@pytest.mark.parametrize(
    "name,value",
    [
        ("AUTH_PASSWORD_BROKER", "users"),
        ("AUTH_PASSWORD_RESET_TOKEN_TABLE", "password_reset_tokens"),
        ("PASSWORD_HASHER", "argon2id"),
        ("PASSWORD_POLICY", "strong"),
        ("POSTGRES_PASSWORD_ENCRYPTION", "scram-sha-256"),
        ("TOKEN_ADDRESS", fake("0x", 40, HEX)),
        ("SECRET_MANAGER", "aws-secrets-manager"),
        ("WEBHOOK_EVENTS", "payment.created,payment.failed"),
        ("CACHE_KEY", "my-app-cache-v1"),
        ("S3_OBJECT_KEY", "uploads/2024/report.json"),
        ("REQUIRE_PASSWORD", "always"),
        # Encrypted by SOPS or Jasypt, or a pointer to another variable.
        ("STRIPE_SECRET_KEY", "ENC[" + f"AES256_GCM,data:{fake('', 40)},iv:x,tag:y,type:str]"),
        ("DB_PASSWORD", f"ENC({fake('', 32)})"),
        ("DB_PASSWORD", "$PROD_DB_PASSWORD"),
        ("DB_PASSWORD", "my-secret-password"),
        ("API_TOKEN", "myApiToken"),
    ],
)
def test_settings_about_a_secret_are_ignored(name, value):
    assert recognize(name, value) is None


@pytest.mark.parametrize(
    "name,value",
    [
        ("DB_PASSWORD", "$ecure-Pass99"),
        ("SMTP_PASSWORD", "MyPassword2024!"),
        ("ADMIN_PASSWORD", "my-token-value-9"),
        ("JWT_SECRET", "my_super_secret_jwt_key_2024_prod_x"),
        ("DB_PASSWORD", "correct horse battery staple"),
        ("STORE_PASSWORD", "sunshine"),
        ("CACHE_KEY", fake("", 32)),
        ("TOKEN_STORE", fake("", 32)),
        ("AZURE_STORAGE_KEY", fake("", 86) + "=="),
    ],
)
def test_real_secrets_are_kept(name, value):
    assert recognize(name, value) is not None


def account(project="acme-1"):
    key = f"-----BEGIN PRIVATE KEY-----\nMIIEv{fake('', 300)}\n-----END PRIVATE KEY-----\n"
    email = f"bot@{project}.iam.gserviceaccount.com"
    return {
        "type": "service_account",
        "project_id": project,
        "private_key": key,
        "client_email": email,
    }


def test_a_google_service_account_in_one_variable(tmp_path):
    text = json.dumps(account())
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    for number, line in enumerate((f"'{text}'", text, f'"{escaped}"')):
        scan = read_file(write(tmp_path / f"{number}/.env", f"GOOGLE_SERVICE_ACCOUNT_KEY={line}\n"))
        (key,) = scan.found
        assert (key.name, key.match.service) == ("GOOGLE_SERVICE_ACCOUNT_KEY", "google_cloud")
        assert key.username == account()["client_email"]
        assert json.loads(key.value.reveal()) == account()


def test_keys_of_editors_rails_and_expo(tmp_path):
    token = fake("gh" + "p_", 36)
    mcp = json.dumps({"servers": {"github": {"env": {"GITHUB_TOKEN": token}}}})
    assert found(tmp_path, "shop/.vscode/mcp.json", mcp) == {"GITHUB_TOKEN": token}
    assert [p.name for p in walk(tmp_path)] == ["mcp.json"]
    master = fake("", 32, HEX)
    for file in ("config/master.key", "config/credentials/production.key"):
        assert found(tmp_path, file, master + "\n") == {"RAILS_MASTER_KEY": master}
    assert found(tmp_path, "config/other.key", master) == {}
    build = {"build": {"production": {"env": {"STRIPE_SECRET_KEY": STRIPE}}}}
    assert found(tmp_path, "eas.json", json.dumps(build)) == {"STRIPE_SECRET_KEY": STRIPE}


def test_shell_lines_and_backticks(tmp_path):
    serper = fake("", 40, HEX)
    text = (
        f'export STRIPE_SECRET_KEY="{STRIPE}";\n'
        f"export OPENAI_API_KEY={OPENAI}; export PORT=1\n"
        f"export SERPER_API_KEY={serper};  # mine\n"
        "SMTP_PASSWORD=`Tr0ub#4dor`\n"
        "DB_PASSWORD=`half\n"
        "MSSQL=Server=db.example.com;User Id=app;Password=Tr0ub4dor;\n"
    )
    assert found(tmp_path, ".envrc", text) == {
        "STRIPE_SECRET_KEY": STRIPE,
        "OPENAI_API_KEY": OPENAI,
        "SERPER_API_KEY": serper,
        "SMTP_PASSWORD": "Tr0ub#4dor",
        "DB_PASSWORD": "`half",
        "MSSQL": "Server=db.example.com;User Id=app;Password=Tr0ub4dor;",
    }


def test_the_key_of_a_firebase_web_app_is_public(tmp_path):
    web = f'const config = {{ apiKey: "{GOOGLE}", authDomain: "x.firebaseapp.com" }}'
    phone = json.dumps({"client": [{"api_key": [{"current_key": GOOGLE}]}]})
    for file, text in {
        "src/firebase.ts": web,
        "lib/firebase_options.dart": f"apiKey: '{GOOGLE}',\n messagingSenderId: '123',",
        "app/google-services.json": phone,
        ".env": f"VITE_FIREBASE_API_KEY={GOOGLE}\n",
    }.items():
        scan = read_file(write(tmp_path / file, text))
        assert [(f.match.service, f.tags) for f in scan.ids] == [("firebase", ("Public",))], file
        assert scan.found == []
    # Alone in code it may be a Gemini key, and that costs money.
    scan = read_file(write(tmp_path / "src/ai.ts", f'const key = "{GOOGLE}"'))
    assert [f.match.service for f in scan.found] == ["gemini"]
    assert recognize("GEMINI_API_KEY", GOOGLE).service == "gemini"
    assert identify("GEMINI_API_KEY", GOOGLE) is None


@pytest.mark.parametrize(
    "comment,email,password",
    [
        ("billing@acme.com, password stored in 1Password", "billing@acme.com", None),
        ("rahul@example.com password reset in March", "rahul@example.com", None),
        ("rahul@example.com password: see the wiki", "rahul@example.com", None),
        ("rahul@example.com password is on https://example.com/x", "rahul@example.com", None),
        ("Questions? dev-team@acme.com", None, None),
        ("Ask it@acme.com if the password does not work", None, None),
        ("rahul@example.com password: sunshine", "rahul@example.com", "sunshine"),
        ("rahul@example.com pw Tr0ub4dor&3, since May", "rahul@example.com", "Tr0ub4dor&3"),
        ("rahul@example.com / password is Tr0ub4dor.", "rahul@example.com", "Tr0ub4dor"),
    ],
)
def test_only_a_password_in_a_comment_becomes_a_login(tmp_path, comment, email, password):
    library = Library(Store(tmp_path / "data"))
    write(tmp_path / "code/shop/.env", f"# {comment}\nOPENAI_API_KEY={OPENAI}\n")
    library.scan_folder(library.add_folder(str(tmp_path / "code"))["id"])
    keys = by_service(library)
    assert keys["openai"]["email"] == email and ("password" in keys) == bool(password)
    if password:
        assert library.reveal(keys["password"]["id"]) == password
    elif "assword" in comment:
        assert keys["openai"]["note"] is None  # it is not shown, just in case


def test_files_of_editors_are_not_searched_in_the_home(tmp_path, monkeypatch):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    write(tmp_path / ".vscode/extensions/x/.env", "A=1\n")
    write(tmp_path / "shop/.vscode/launch.json", "{}")
    assert [p.name for p in walk(tmp_path)] == ["launch.json"]
    assert file_kind("eas.json") == "tree"
