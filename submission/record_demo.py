"""Record the SNH'26 demo video: drives the real `memorymesh ui --demo` dashboard with Playwright.

The clip has no captions; each step's narration cue is saved to build/dashboard-cues.json for make_video.py.

Needs a signed-in Claude Code (`claude`) for the live Curator step, Google Chrome, and ffmpeg.
Run: uv run --with playwright python submission/record_demo.py
"""

import json
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

HERE = Path(__file__).parent
ROOT = HERE.parent
PORT = 8790
W, H = 1440, 900

LIVE_CAPTIONS = {
    "replace": "Claude chose <b>replace</b>: 3.13 is now current and 3.12.4 moved into history, with its reason and the quote recorded.",
    "dispute": "Claude chose <b>dispute</b>: it was not sure the change was real, so it asks the user instead of overwriting.",
}

OVERLAY_JS = """
() => {
  if (document.getElementById('mm-cap')) return;
  const st = document.createElement('style');
  st.textContent = `
    #mm-cap { position: fixed; left: 50%; bottom: 34px; transform: translateX(-50%); max-width: 1100px;
      background: rgba(20,19,17,.94); color: #f1ede6; border: 1px solid #4a4642; border-radius: 14px;
      padding: 16px 26px; font: 500 21px/1.4 system-ui, -apple-system, sans-serif; z-index: 99999;
      box-shadow: 0 10px 40px rgba(0,0,0,.5); transition: opacity .3s; text-align: center; }
    #mm-cap b { color: #e08a68; font-weight: 600; }
    #mm-ring { position: fixed; width: 34px; height: 34px; margin: -17px 0 0 -17px; border-radius: 50%;
      border: 3px solid #e08a68; background: rgba(224,138,104,.18); z-index: 99998; pointer-events: none;
      transition: left .45s ease, top .45s ease, transform .15s; left: -100px; top: -100px; }
`;
  document.head.appendChild(st);
  const cap = document.createElement('div'); cap.id = 'mm-cap'; cap.style.opacity = 0; document.body.appendChild(cap);
  const ring = document.createElement('div'); ring.id = 'mm-ring'; document.body.appendChild(ring);
}
"""


CUES: list[tuple[float, str]] = []
T0 = [0.0]


def caption(page: Page, html: str, hold: float = 0) -> None:
    """Record a narration cue at this moment (nothing is drawn on screen) and hold for the given time."""
    if html:
        CUES.append((time.time() - T0[0], re.sub(r"<[^>]+>", "", html)))
    if hold:
        page.wait_for_timeout(int(hold * 1000))


def _center(locator) -> tuple[float, float]:
    locator.scroll_into_view_if_needed()
    box = locator.bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def point(page: Page, locator, click: bool = True, pause: float = 0.7) -> None:
    page.wait_for_timeout(500)  # let card layout animations settle before measuring
    x, y = _center(locator)
    page.evaluate("([x, y]) => { const r = document.getElementById('mm-ring'); r.style.left = x + 'px'; r.style.top = y + 'px'; }", [x, y])
    page.wait_for_timeout(int(pause * 1000))
    if click:
        page.evaluate("() => { const r = document.getElementById('mm-ring'); r.style.transform = 'scale(.7)'; setTimeout(() => r.style.transform = '', 160); }")
        locator.click()


def back_to_subjects(page: Page) -> None:
    close = page.get_by_role("button", name="Close", exact=True)
    if close.count() and close.first.is_visible():
        point(page, close.first, pause=0.3)
    point(page, page.get_by_role("button", name="← All subjects"))
    page.wait_for_timeout(900)


def type_slow(page: Page, locator, text: str) -> None:
    point(page, locator)
    locator.fill("")
    locator.press_sequentially(text, delay=28)


def wait_port(port: int, timeout: float = 30) -> None:
    end = time.time() + timeout
    while time.time() < end:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.2)
    raise RuntimeError(f"dashboard did not start on {port}")


def run(page: Page) -> None:
    page.goto(f"http://127.0.0.1:{PORT}/")
    page.wait_for_selector("text=server-a")
    page.evaluate(OVERLAY_JS)


    caption(page, "The demo memory holds <b>deliberately conflicting facts</b> from two projects: an infra server and a client shop.", 6)
    point(page, page.get_by_text("server-a", exact=True).first)
    caption(page, "Selecting <b>server-a</b> gathers its links: payments-app <b>depends on</b> Server A's Python version.", 5.5)
    point(page, page.get_by_role("button", name="Open facts →").first)
    page.wait_for_timeout(800)
    point(page, page.get_by_text("python_version").first)
    caption(page, "Python <b>3.10 → 3.12</b> was a <b>replace</b>: 3.12.4 is current and 3.10 is kept as <b>historical</b>, not deleted.", 6.5)
    caption(page, "Every fact has <b>two timelines</b> (world time and when it was learned) and its <b>sources with quotes and confidence</b>.", 6.5)
    drawer = page.get_by_text("VERSION HISTORY", exact=False).first
    point(page, drawer, click=False)
    caption(page, "The version history shows <b>3.12 refined to 3.12.4</b> from the terminal: more detail, not a conflict.", 6)

    back_to_subjects(page)
    point(page, page.get_by_text("payments-app", exact=True).first)
    point(page, page.get_by_role("button", name="Open facts →").first)
    page.wait_for_timeout(700)
    point(page, page.get_by_text("tests_pass").first)
    caption(page, "“Tests pass” was measured on Python 3.10. When 3.10 was replaced, this fact was marked <b>stale</b> automatically.", 7)

    back_to_subjects(page)
    point(page, page.get_by_text("shop-db", exact=True).first)
    point(page, page.get_by_role("button", name="Open facts →").first)
    page.wait_for_timeout(700)
    point(page, page.get_by_text("primary_region").first)
    caption(page, "Elena's email arrived on Aug 10: the DB <b>moved to eu-central-1 on Aug 1</b>. A low-trust wiki saying us-east-1 was <b>rejected</b>.", 8)

    back_to_subjects(page)
    point(page, page.get_by_text("storefront", exact=True).first)
    point(page, page.get_by_role("button", name="Open facts →").first)
    page.wait_for_timeout(700)
    caption(page, "Different contexts don't conflict: the storefront deploys <b>develop to staging</b> and <b>main to prod</b>. They <b>coexist</b>.", 6.5)

    point(page, page.get_by_role("button", name="Disputes"))
    page.wait_for_timeout(600)
    caption(page, "The PM and the CTO gave <b>different launch dates</b> with equal trust. MemoryMesh doesn't guess: it <b>asks the user</b>.", 7)

    point(page, page.get_by_role("button", name="Now"))
    page.wait_for_timeout(600)
    point(page, page.get_by_text("Server A on Jun 15", exact=True))
    caption(page, "<b>Temporal queries.</b> What was Server A's Python on Jun 15? <b>3.10</b>, true at the time.", 5.5)
    point(page, page.get_by_text("shop-db true Aug 5", exact=True))
    caption(page, "Where was shop-db on Aug 5 in reality? <b>eu-central-1</b>: it moved on Aug 1.", 5.5)
    point(page, page.get_by_text("shop-db believed Aug 5", exact=True))
    caption(page, "What did the agent <b>believe</b> on Aug 5? <b>eu-west-1</b>: the email hadn't arrived yet. Both answers are kept.", 7)
    point(page, page.locator("#btn-play"))
    caption(page, "<b>Replay</b> rebuilds memory event by event, as it stood at each moment.", 7)

    page.keyboard.press("Escape")
    point(page, page.get_by_role("button", name="Graph"))
    page.wait_for_timeout(500)
    back_to_subjects(page)
    caption(page, "Now a <b>live</b> update: Claude (the Curator agent) reconciles new text against memory.", 4)
    point(page, page.get_by_role("button", name="+ Add claim"))
    page.wait_for_timeout(500)
    type_slow(page, page.locator("#note-text"), "Server A was upgraded to Python 3.13 today.")
    type_slow(page, page.locator("#note-proj"), "infra")
    type_slow(page, page.locator("#note-src"), "terminal")
    point(page, page.locator("#btn-curate"))
    caption(page, "Claude reads the note with the related memories and returns <b>structured graph operations</b>…", 0)
    toast = page.wait_for_selector("text=/Applied|No lasting facts/", timeout=120_000).inner_text()
    action = toast.split(":")[-1].strip().split(",")[0].lower() if "Applied" in toast else ""
    page.wait_for_timeout(1200)
    point(page, page.get_by_text("server-a", exact=True).first)
    point(page, page.get_by_role("button", name="Open facts →").first)
    page.wait_for_timeout(700)
    point(page, page.get_by_text("python_version").first)
    caption(page, LIVE_CAPTIONS.get(action, f"Claude chose <b>{action or 'no change'}</b>; its reason and the quote are recorded on the fact."), 8)

    point(page, page.get_by_role("button", name="Activity"))
    caption(page, "The <b>Activity</b> log keeps every decision, including the one Claude just made.", 6)

    page.wait_for_timeout(1500)


def main() -> None:
    out = HERE / "build" / "dashboard.mp4"
    out.parent.mkdir(exist_ok=True)
    server = subprocess.Popen(
        [str(ROOT / ".venv" / "bin" / "memorymesh"), "ui", "--demo", "--port", str(PORT), "--no-open"],
        cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        wait_port(PORT)
        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as p:
            browser = p.chromium.launch(channel="chrome")
            ctx = browser.new_context(viewport={"width": W, "height": H}, color_scheme="dark", record_video_dir=tmp, record_video_size={"width": W, "height": H})
            page = ctx.new_page()
            T0[0] = time.time()
            try:
                run(page)
            except Exception:
                page.screenshot(path=str(HERE / "build" / "record-failure.png"))
                raise
            finally:
                video = page.video.path()
                ctx.close()
                browser.close()
            subprocess.run(
                [shutil.which("ffmpeg") or "ffmpeg", "-y", "-loglevel", "error", "-i", str(video),
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "22", "-movflags", "+faststart", str(out)],
                check=True,
            )
    finally:
        server.terminate()
    (HERE / "build" / "dashboard-cues.json").write_text(json.dumps(CUES, indent=1))
    print(out)


if __name__ == "__main__":
    sys.exit(main())
