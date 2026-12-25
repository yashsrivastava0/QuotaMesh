"""The documents name tests as proof, so those tests have to exist."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_every_test_named_as_proof_exists():
    tests = {
        name
        for path in (ROOT / "tests").rglob("test_*.py")
        for name in re.findall(r"def (test_\w+)", path.read_text(encoding="utf-8"))
    }
    for name in ("use-cases.md", "user-stories.md"):
        text = (ROOT / "docs" / name).read_text(encoding="utf-8")
        named = {n for n in re.findall(r"`(test_\w+)`", text)}
        assert named and named <= tests, (name, sorted(named - tests))
