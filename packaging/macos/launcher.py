"""What QuotaMesh.app starts."""

import sys

if __name__ == "__main__":
    if sys.argv[1:2] == ["hook"]:  # a coding agent's hook: no window system, and it is quick
        from quotamesh.hooks import run

        run("".join(sys.argv[2:3]))
    else:
        from quotamesh.macos import main

        main()
