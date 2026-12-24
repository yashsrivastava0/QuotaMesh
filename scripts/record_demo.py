"""Record the browser walk-through as a video, with made-up keys and stand-in services.

python scripts/record_demo.py --output output/quotamesh.webm
"""

import argparse
import os
from pathlib import Path

from browser_smoke import SIZES, first_run_journey
from playwright.sync_api import sync_playwright

from quotamesh import autostart


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("output/quotamesh.webm"))
    output = parser.parse_args().output
    size = dict(zip(("width", "height"), SIZES["desktop"], strict=True))
    autostart.enabled, autostart.switch = lambda: False, lambda *_: None
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"))
        folder = output.parent / "recordings"
        video = first_run_journey(
            browser, None, pause=1.5, record_video_dir=str(folder), record_video_size=size
        )
        video.save_as(str(output))
        browser.close()
    print(output.resolve())


if __name__ == "__main__":
    main()
