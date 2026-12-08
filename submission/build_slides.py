"""Print slides.html to MemoryMesh-SNH26.pdf (and one PNG per slide in build/) with Chrome via Playwright.

The numbers on the slides were measured on 2026-12-08; the raw results are in measurements/.
Run: uv run --with playwright python submission/build_slides.py [PROJECT_ID]
"""

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).parent


def main(project_id: str) -> None:
    html = (HERE / "slides.html").read_text(encoding="utf-8").replace("{{PROJECT_ID}}", project_id)
    built = HERE / "build" / "slides.html"
    built.parent.mkdir(exist_ok=True)
    built.write_text(html, encoding="utf-8")
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        page.goto(built.as_uri())
        page.pdf(path=str(HERE / "MemoryMesh-SNH26.pdf"), width="1920px", height="1080px", print_background=True)
        for old in built.parent.glob("slide-*.png"):
            old.unlink()
        for i, el in enumerate(page.query_selector_all(".slide"), 1):
            el.screenshot(path=str(built.parent / f"slide-{i}.png"))
        browser.close()


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "SNH-AI-03")
