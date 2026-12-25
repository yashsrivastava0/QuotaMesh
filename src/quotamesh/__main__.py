"""Allow ``python -m quotamesh`` when the console script is not on PATH."""

import os
import sys

# pythonw.exe, used when Windows starts QuotaMesh, has no console to print to.
if sys.stdout is None or sys.stderr is None:
    sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115

if __name__ == "__main__":
    if sys.argv[1:2] == ["hook"]:  # runs before every shell command of Codex: skip the CLI
        from quotamesh.hooks import run

        run("".join(sys.argv[2:3]))
    else:
        from quotamesh.cli import app

        app(prog_name="quotamesh")
