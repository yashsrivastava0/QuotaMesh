"""What quotamesh-cli.exe starts: the ordinary commands, for a terminal."""

import sys

if __name__ == "__main__":
    if sys.argv[1:2] == ["hook"]:  # a coding agent's hook, run before shell commands
        from quotamesh.hooks import run

        run("".join(sys.argv[2:3]))
    else:
        from quotamesh.cli import app

        app(prog_name="quotamesh-cli")
