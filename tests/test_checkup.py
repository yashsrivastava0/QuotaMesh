"""The check-up of a project's .env files: what is missing, odd or gone. It never holds a value."""

from __future__ import annotations

import pytest
from test_recognize import CLAUDE, OPENAI, fake

from quotamesh import checkup


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")
    return path


def templates(root):
    return [p for p in root.rglob("*") if p.is_file() and checkup.is_template(p.name)]


@pytest.mark.parametrize(
    "name,expected",
    [
        (".env.example", True),
        (".env.local.example", True),
        ("example.env", True),
        ("env.sample", True),
        (".env.dist", True),
        (".dev.vars.example", True),
        (".env", False),
        (".env.local", False),
        ("example.py", False),
        ("env.example.ts", False),
        ("template.json", False),
    ],
)
def test_example_files_are_known_by_name(name, expected):
    assert checkup.is_template(name) is expected


@pytest.mark.parametrize(
    "name,target",
    [
        (".env.example", ".env"),
        (".env.local.example", ".env.local"),
        ("example.env", ".env"),
        (".env.production.sample", ".env.production"),
        (".dev.vars.example", ".dev.vars"),
    ],
)
def test_an_example_file_names_the_file_it_is_for(name, target):
    assert checkup.template_target(name) == target


def test_variables_that_a_teammate_added_are_named(tmp_path):
    write(tmp_path / ".env.example", "A_KEY=\nB_KEY=your-key-here\nPORT=3000\n#OPTIONAL=\nC=\n")
    files = {".env": f"A_KEY={CLAUDE}\n", ".env.local": "C=1\n", ".env.production": "B_KEY=x\n"}
    [gap] = checkup.missing(tmp_path, files, templates(tmp_path))
    assert gap.needed == ("B_KEY",) and gap.preset == ("PORT",)
    assert (gap.template, gap.target, gap.exists) == (".env.example", ".env", True)
    assert (
        checkup.missing(tmp_path, {".env": "A_KEY=\nB_KEY=\nPORT=\nC=\n"}, templates(tmp_path))
        == []
    )


def test_parts_of_a_project_have_their_own_example(tmp_path):
    write(tmp_path / "apps/web/.env.example", "WEB_KEY=\nSHARED=\n")
    write(tmp_path / "apps/api/.env.example", "API_KEY=\n")
    gaps = checkup.missing(tmp_path, {".env": "SHARED=1\n"}, templates(tmp_path))
    assert [(g.target, g.needed, g.exists) for g in gaps] == [
        ("apps/api/.env", ("API_KEY",), False),
        ("apps/web/.env", ("WEB_KEY",), False),
    ]


def test_values_that_will_not_work_are_told_without_the_value():
    text = (
        f'A_KEY="{CLAUDE} "\n'
        f"B_KEY={CLAUDE}\u200b\n"
        f"C_KEY=“{CLAUDE}”\n"
        f"D_KEY=D_KEY={CLAUDE}\n"
        "E_PASSWORD=abc#def\n"
        "F_KEY=your-api-key\n"
        'G_KEY="never closed\n'
        "just a line\n"
        "H=1\nH=2\n"
        f'OK_KEY={OPENAI}\nOK_PASSWORD="abc#def"\nEMPTY=\nTITLE="two words "\n'
    )
    odd = checkup.odd_values(text)
    assert [(o.line, o.name, o.kind) for o in odd] == [
        (1, "A_KEY", "space"),
        (2, "B_KEY", "invisible"),
        (3, "C_KEY", "curly"),
        (4, "D_KEY", "name"),
        (5, "E_PASSWORD", "hash"),
        (6, "F_KEY", "example"),
        (7, "G_KEY", "quote"),
        (8, "", "line"),
        (10, "H", "twice"),
    ]
    assert CLAUDE not in repr(odd) and all(o.text for o in odd)


@pytest.mark.parametrize(
    "value", [f"{CLAUDE} ", f"{CLAUDE}\u200b", f"“{CLAUDE}”", f"A_KEY={CLAUDE}", f"\u00a0{CLAUDE}"]
)
def test_what_crept_into_a_value_is_taken_out(value):
    assert checkup.mended("A_KEY", value) == CLAUDE


@pytest.mark.parametrize(
    "value", ["abc#def", "a b", "a$b", 'a"b', "it's #1", "plain-1.2/3", "a\\b"]
)
def test_written_values_read_back_the_same(value):
    text = f"A={checkup.quoted(value)}\n"
    assert checkup.values(text) == {"A": value}


def test_lines_that_vanished_are_noticed():
    earlier = f"A_KEY={CLAUDE}\nB_KEY={OPENAI}\nPORT=3000\nMOVED=1\nEMPTY=\n"
    now = "A_KEY=your-key\nPORT=3000\n"
    names = checkup.lost(now, earlier, ["MOVED=1\n"])
    assert names == ["A_KEY", "B_KEY"]
    assert not checkup.is_accident(["B_KEY"], earlier)
    assert checkup.is_accident(["A_KEY", "B_KEY", "PORT"], earlier)


def test_files_are_compared_by_name_only():
    [table] = checkup.compare(
        {".env.local": f"A={CLAUDE}\nB=1\nC=\n", ".env.production": f"A={CLAUDE}\nD=2\n"}
    )
    assert table["files"] == [".env.local", ".env.production"]
    assert [(r["name"], r["in"], r["same"]) for r in table["rows"]] == [
        ("A", ["set", "set"], True),
        ("B", ["set", "none"], False),
        ("C", ["empty", "none"], False),
        ("D", ["none", "set"], False),
    ]
    assert CLAUDE not in repr(table)
    assert checkup.compare({".env": "A=1\n", "web/.env": "A=1\n"}) == []


@pytest.mark.parametrize(
    "rules,file,expected",
    [
        (".env\n", ".env", True),
        (".env\n", "apps/web/.env", True),
        (".env*\n!.env.example\n", ".env.local", True),
        (".env*\n!.env.example\n", ".env.example", False),
        ("/.env\n", "apps/.env", False),
        ("*.local\n", ".env.local", True),
        (".env*.local\n", ".env", False),
        ("apps/\n", "apps/web/.env", True),
        ("**/secrets/*.env\n", "a/b/secrets/x.env", True),
        ("# .env\n\n", ".env", False),
        ("node_modules\n", ".env", False),
        (".env\n!.env\n", ".env", False),
        (".en[uv]\n", ".env", True),
        ("[broken\n", ".env", False),
        (".env/\n", ".env", False),
    ],
)
def test_ignore_rules_are_read_like_git_reads_them(tmp_path, rules, file, expected):
    write(tmp_path / ".gitignore", rules)
    assert checkup.ignored(tmp_path, file) is expected


def test_ignore_rules_of_folders_count_from_there(tmp_path):
    write(tmp_path / "web/.gitignore", "/.env\n")
    write(tmp_path / ".git/info/exclude", "private.env\n")
    assert checkup.ignored(tmp_path, "web/.env") and not checkup.ignored(tmp_path, ".env")
    assert checkup.ignored(tmp_path, "private.env")


def test_the_code_tells_which_variables_it_needs(tmp_path):
    write(
        tmp_path / "src/app.ts",
        "const a = process.env.STRIPE_KEY!;\nconst b = process.env['MAIL_KEY'];\n"
        "const c = process.env.WITH_DEFAULT || 'x';\nconst d = import.meta.env.VITE_MAPS;\n"
        "const { ONE_KEY, TWO_KEY: two, THREE = 'x' } = process.env;\nprocess.env.NODE_ENV;\n",
    )
    write(
        tmp_path / "main.py",
        'os.environ["DB_URL"]\nos.getenv("OPTIONAL", "x")\nos.environ.get("REDIS_URL")\n',
    )
    write(tmp_path / "node_modules/x/index.js", "process.env.HIDDEN\n")
    code = checkup.read_code(tmp_path)
    found = checkup.undefined(code, {".env": "STRIPE_KEY=x\n#MAIL_KEY=\n"})
    assert [(f["name"], f["file"], f["line"]) for f in found] == [
        ("DB_URL", "main.py", 1),
        ("MAIL_KEY", "src/app.ts", 2),
        ("ONE_KEY", "src/app.ts", 5),
        ("REDIS_URL", "main.py", 3),
        ("TWO_KEY", "src/app.ts", 5),
        ("VITE_MAPS", "src/app.ts", 4),
    ]


def test_variables_that_nothing_mentions_are_listed_with_care(tmp_path):
    write(tmp_path / "app.py", "from openai import OpenAI\nclass Settings:\n    db_url: str\n")
    write(tmp_path / "docker-compose.yml", "environment:\n  - QUEUE=${QUEUE_NAME}\n")
    files = {".env": f"OPENAI_API_KEY={OPENAI}\nDB_URL=x\nQUEUE_NAME=q\nOLD_KEY=abc\nEMPTY=\n"}
    assert checkup.unused(checkup.read_code(tmp_path), files) == [
        {"name": "OLD_KEY", "file": ".env"}
    ]


def test_an_example_file_has_no_values():
    password = fake("", 20)
    text = (
        "# Database\n"
        f"DATABASE_URL=postgresql://app:{password}@db.example.com/shop\n"
        f"# me@example.com password: {password}\n"
        "# pw hunter2\n# Anna: hunter22\n"
        f"# OLD_KEY={CLAUDE}\n"
        f"OPENAI_API_KEY={OPENAI}\n"
        "\n\n\nPORT=3000\nDEBUG=true\nexport API_URL=http://localhost:8000\n"
        'ADMIN_PASSWORD=1234\nNAME="Anna"\n'
    )
    assert checkup.example(text) == (
        "# Database\nDATABASE_URL=\nOPENAI_API_KEY=\n\nPORT=3000\nDEBUG=true\n"
        "export API_URL=http://localhost:8000\nADMIN_PASSWORD=\nNAME=\n"
    )
