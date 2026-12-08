"""Fill measured numbers into slides.html and print it to MemoryMesh-SNH26.pdf with Playwright's Chromium."""

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).parent

# Measured on 2026-12-08: live Curator calls (Claude Opus 5.5) and a live pass over eval/scenarios.json and eval/held_out.json.
NUMBERS = {
    "TOK_ADD": "3,799 in / 246 out",
    "TOK_REPLACE": "3,953 in / 287 out",
    "TOK_DISPUTE": "3,962 in / 433 out",
    "LAT_RANGE": "3.9–5.4 s",
    "HELD_ACC": "92%",
    "HELD_Q": "61 of 66",
    "EVAL_NOTE": "One live pass on 8 Dec 2026 with Claude Opus 5.5 as the Curator (89 of 100). The baselines replay the same "
                 "observations with no reasoning. On the held-out set they score 50% and 24%.",
}
BARS = [("MemoryMesh", 89, "var(--accent)"), ("Latest-write-wins", 46, "var(--faint)"), ("Append-only", 15, "var(--faint)")]


def bars() -> str:
    rows = []
    for name, pct, color in BARS:
        rows.append(
            f'<div style="display:flex;align-items:center;gap:20px;margin-bottom:22px;">'
            f'<div style="width:250px;font-size:23px;color:var(--text)">{name}</div>'
            f'<div style="flex:1;height:46px;background:var(--panel2);border-radius:10px;">'
            f'<div style="width:{pct}%;height:100%;background:{color};border-radius:10px;"></div></div>'
            f'<div style="width:90px;font-size:30px;font-weight:700;text-align:right">{pct}%</div></div>'
        )
    return "".join(rows)


def main(project_id: str) -> None:
    html = (HERE / "slides.html").read_text(encoding="utf-8")
    for key, value in {**NUMBERS, "BARS": bars(), "PROJECT_ID": project_id}.items():
        html = html.replace("{{" + key + "}}", value)
    assert "{{" not in html, "unfilled placeholder"
    built = HERE / "build" / "slides.html"
    built.parent.mkdir(exist_ok=True)
    built.write_text(html, encoding="utf-8")
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        page.goto(built.as_uri())
        page.pdf(path=str(HERE / "MemoryMesh-SNH26.pdf"), width="1920px", height="1080px", print_background=True)
        for i, el in enumerate(page.query_selector_all(".slide"), 1):
            el.screenshot(path=str(built.parent / f"slide-{i}.png"))
        browser.close()


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "—")
