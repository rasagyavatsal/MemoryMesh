"""Assemble MemoryMesh-demo.mp4 (no captions, for voice-over) and narration.md (what to say, and when).

Parts: title card, a real Claude Code session (asciicast from record_terminal.py), a section card, the dashboard
clip from record_demo.py, and an end card.
Run: uv run --with playwright --with pyte --with pillow --with fonttools python submission/make_video.py SESSION.cast
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import render_terminal
from playwright.sync_api import sync_playwright

HERE = Path(__file__).parent
BUILD = HERE / "build"
W, H, FPS = 1440, 900, 30
FFMPEG = shutil.which("ffmpeg") or "ffmpeg"

CARD = """<html><body style="margin:0;width:1440px;height:900px;background:#1c1b19;color:#efebe5;
font-family:'Helvetica Neue',Helvetica,Arial,sans-serif;display:flex;flex-direction:column;justify-content:center;
padding:0 130px;box-sizing:border-box">{}</body></html>"""
CARDS = {
    "title": ("<div style='font-size:92px;font-weight:700'>MemoryMesh</div>"
              "<div style='font-size:36px;margin-top:18px;color:#cfcac2'>Memory for AI coding assistants that keeps up when facts change.</div>"
              "<div style='font-size:26px;margin-top:60px;color:#8f8a83'>SNH'26 · AI track · SNH-AI-03 · Rasagya Vatsal</div>", 5),
    "part1": ("<div style='font-size:28px;color:#d97757'>Part 1</div>"
              "<div style='font-size:60px;font-weight:700;margin-top:10px'>Real use in Claude Code</div>"
              "<div style='font-size:28px;margin-top:20px;color:#a8a29a'>The MemoryMesh plugin, starting from an empty memory.</div>", 4),
    "part2": ("<div style='font-size:28px;color:#d97757'>Part 2</div>"
              "<div style='font-size:60px;font-weight:700;margin-top:10px'>The memory dashboard</div>"
              "<div style='font-size:28px;margin-top:20px;color:#a8a29a'>Demo data with deliberate conflicts: <code>memorymesh ui --demo</code></div>", 4),
    "end": ("<div style='font-size:60px;font-weight:700'>Try it</div>"
            "<div style='font-family:Menlo,monospace;font-size:26px;margin-top:30px;background:#2a2926;padding:18px 24px;border-radius:10px'>"
            "/plugin install memorymesh --marketplace rasagyavatsal/MemoryMesh</div>"
            "<div style='font-size:30px;margin-top:40px;color:#cfcac2'>github.com/rasagyavatsal/MemoryMesh</div>", 6),
}

TERMINAL_LINES = [
    (0.0, "This is a real Claude Code session with the MemoryMesh plugin, starting from an empty memory. "
          "I tell Claude that Server A runs Python 3.10 and that the payments tests pass on it."),
    ("answer done", 0, "Claude saved both facts through MemoryMesh and tried to link the test result to the Python "
                       "version it ran on. It says plainly that it could not confirm the link yet."),
    ("answer done", 1, "Next I said we moved Server A to Python 3.12. Claude replaced 3.10 but kept it as history, "
                       "and marked the test result as stale, because that result was only true on 3.10. "
                       "That also shows the link from the first step worked."),
    ("new session", 0, "This is a brand-new session. There is no chat history, only what MemoryMesh remembered."),
    ("end", 0, "Claude answers 3.12 and warns that the test result is out of date and should be re-run."),
]


def run(cmd: list[str]) -> None:
    subprocess.run(cmd, check=True)


def clip_from_image(png: Path, seconds: float, out: Path) -> None:
    run([FFMPEG, "-y", "-loglevel", "error", "-loop", "1", "-i", str(png), "-t", str(seconds), "-r", str(FPS),
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(out)])


def duration(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=True).stdout
    return float(out.strip())


def stamp(seconds: float) -> str:
    return f"{int(seconds // 60)}:{int(seconds % 60):02d}"


def main(cast: str) -> None:
    BUILD.mkdir(exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": W, "height": H})
        for name, (html, secs) in CARDS.items():
            page.set_content(CARD.format(html))
            page.screenshot(path=str(BUILD / f"card-{name}.png"))
            clip_from_image(BUILD / f"card-{name}.png", secs, BUILD / f"card-{name}.mp4")
        browser.close()

    terminal = BUILD / "terminal.mp4"
    render_terminal.main(cast, str(terminal))
    dashboard = BUILD / "dashboard.mp4"
    parts = [BUILD / "card-title.mp4", BUILD / "card-part1.mp4", terminal, BUILD / "card-part2.mp4", dashboard,
             BUILD / "card-end.mp4"]
    inputs = [arg for part in parts for arg in ("-i", str(part))]
    chains = "".join(f"[{i}:v]scale={W}:{H},fps={FPS},setsar=1[v{i}];" for i in range(len(parts)))
    concat = "".join(f"[v{i}]" for i in range(len(parts))) + f"concat=n={len(parts)}:v=1:a=0[out]"
    out = HERE / "MemoryMesh-demo.mp4"
    run([FFMPEG, "-y", "-loglevel", "error", *inputs, "-filter_complex", chains + concat, "-map", "[out]",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "21", "-movflags", "+faststart", str(out)])

    # Narration script with timestamps in the final video.
    starts, t = {}, 0.0
    for part in parts:
        starts[part.name] = t
        t += duration(part)
    moments: dict[str, list[float]] = {}
    for name, at in render_terminal.MOMENTS:
        moments.setdefault(name, []).append(at)
    moments["end"] = [duration(terminal) - render_terminal.END_HOLD]
    lines = ["# Narration for MemoryMesh-demo.mp4", "",
             f"Total length {stamp(t)}. Times are where each line should start; the screen is silent, so read at your own pace.", "",
             f"**{stamp(0)}** MemoryMesh keeps an AI coding assistant's memory up to date when facts change: "
             "it knows what is true now, what was true before, and when two sources disagree.", ""]
    base = starts["terminal.mp4"]
    lines += [f"**{stamp(starts['card-part1.mp4'])}** Part one: real use in Claude Code.", ""]
    for item in TERMINAL_LINES:
        if isinstance(item[0], float):
            at, text = item
        else:
            kind, idx, text = item
            found = moments.get(kind, [])
            at = found[idx] if idx < len(found) else 0.0
        lines += [f"**{stamp(base + at)}** {text}", ""]
    lines += [f"**{stamp(starts['card-part2.mp4'])}** Part two: the dashboard, on demo data with deliberate conflicts.", ""]
    for at, text in json.loads((BUILD / "dashboard-cues.json").read_text()):
        lines += [f"**{stamp(starts['dashboard.mp4'] + at)}** {text}", ""]
    lines += [f"**{stamp(starts['card-end.mp4'])}** It installs as a Claude Code plugin with one command, and everything "
              "stays in a local SQLite file. The code is on GitHub.", ""]
    (HERE / "narration.md").write_text("\n".join(lines), encoding="utf-8")
    print(out, stamp(t))


if __name__ == "__main__":
    main(sys.argv[1])
