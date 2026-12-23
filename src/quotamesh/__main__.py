"""Allow ``python -m quotamesh`` when the console script is not on PATH."""

import os
import sys

# pythonw.exe, used when Windows starts QuotaMesh, has no console to print to.
if sys.stdout is None or sys.stderr is None:
    sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115

from quotamesh.cli import app

if __name__ == "__main__":
    app(prog_name="quotamesh")
