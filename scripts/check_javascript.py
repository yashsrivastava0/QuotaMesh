"""Check every bundled JavaScript file; no npm packages or frontend build needed."""

import shutil
import subprocess
from pathlib import Path


def find_node():
    """Node from PATH, or the copy that comes with the optional Playwright package."""
    if node := shutil.which("node"):
        return node
    try:
        import playwright
    except ImportError:
        return None
    driver = Path(playwright.__file__).parent / "driver"
    return next((str(p) for p in (driver / "node.exe", driver / "node") if p.exists()), None)


def main():
    node = find_node()
    if not node:
        raise SystemExit("Install Node.js to run JavaScript syntax checks.")
    files = sorted((Path(__file__).resolve().parents[1] / "src/quotamesh/ui/static").rglob("*.js"))
    for path in files:
        subprocess.run([node, "--check", str(path)], check=True)
    print(f"JavaScript syntax: {len(files)} files passed")


if __name__ == "__main__":
    main()
