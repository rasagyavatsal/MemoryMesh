"""Assemble MemoryMesh-demo.mp4 with captions under the picture, and narration.md (the same lines, with times).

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
from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import sync_playwright

HERE = Path(__file__).parent
BUILD = HERE / "build"
W, H, FPS = 1440, 900, 30
BAND = 130  # caption strip under the picture
FFMPEG = shutil.which("ffmpeg") or "ffmpeg"

CARD = """<html><body style="margin:0;width:1440px;height:900px;background:#1c1b19;color:#efebe5;
font-family:'Helvetica Neue',Helvetica,Arial,sans-serif;display:flex;flex-direction:column;justify-content:center;
padding:0 130px;box-sizing:border-box">{}</body></html>"""
CARDS = {
    "title": ("<div style='font-size:92px;font-weight:700'>MemoryMesh</div>"
              "<div style='font-size:36px;margin-top:18px;color:#cfcac2'>Memory for AI coding assistants that keeps up when facts change.</div>"
              "<div style='font-size:26px;margin-top:60px;color:#8f8a83'>SNH'26 · AI track · SNH-AI-03 · Rasagya Vatsal</div>", 9),
    "part1": ("<div style='font-size:28px;color:#d97757'>Part 1</div>"
              "<div style='font-size:60px;font-weight:700;margin-top:10px'>Real use in Claude Code</div>"
              "<div style='font-size:28px;margin-top:20px;color:#a8a29a'>The MemoryMesh plugin, starting from an empty memory.</div>", 4),
    "part2": ("<div style='font-size:28px;color:#d97757'>Part 2</div>"
              "<div style='font-size:60px;font-weight:700;margin-top:10px'>The memory dashboard</div>"
              "<div style='font-size:28px;margin-top:20px;color:#a8a29a'>Demo data with deliberate conflicts: <code>memorymesh ui --demo</code></div>", 4),
    "end": ("<div style='font-size:60px;font-weight:700'>Try it</div>"
            "<div style='font-family:Menlo,monospace;font-size:26px;margin-top:30px;background:#2a2926;padding:18px 24px;border-radius:10px'>"
            "/plugin install memorymesh --marketplace rasagyavatsal/MemoryMesh</div>"
            "<div style='font-size:30px;margin-top:40px;color:#cfcac2'>github.com/rasagyavatsal/MemoryMesh</div>", 9),
}

TERMINAL_LINES = [
    (0.0, "This is a real Claude Code session with the MemoryMesh plugin, starting from an empty memory. "
          "I tell Claude that Server A runs Python 3.10 and that the payments tests pass on it."),
    ("answer done", 0, "Claude saved both facts through MemoryMesh and tried to link the test result to the Python "
                       "version it ran on. It says plainly that it could not confirm the link yet."),
    ("answer done", 1, "Next I said Server A moved to Python 3.12. Claude replaced 3.10 but kept it as history, and "
                       "marked the test result stale, since it was only true on 3.10. So the link did work."),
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


def caption_png(text: str, out: Path) -> None:
    text = text.replace(" → ", " to ")  # Helvetica has no arrow glyph
    font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 27)
    words, lines = text.split(), [""]
    for word in words:
        trial = f"{lines[-1]} {word}".strip()
        if font.getlength(trial) > W - 160:
            lines.append(word)
        else:
            lines[-1] = trial
    img = Image.new("RGB", (W, BAND), (14, 14, 13))
    d = ImageDraw.Draw(img)
    top = (BAND - 36 * len(lines)) / 2
    for i, line in enumerate(lines):
        d.text((W / 2, top + 36 * i + 18), line, font=font, fill=(240, 236, 229), anchor="mm")
    img.save(out)


def burn_captions(src: Path, cues: list[tuple[float, str]], total: float, out: Path) -> None:
    """Put the picture on top and each cue's text in the strip below it, until the next cue starts."""
    inputs, graph, last = ["-i", str(src)], f"[0:v]pad={W}:{H + BAND}:0:0:color=0x0e0e0d[c0];", "c0"
    for i, (at, text) in enumerate(cues):
        png = BUILD / f"caption-{i:02d}.png"
        caption_png(text, png)
        inputs += ["-i", str(png)]
        end = cues[i + 1][0] if i + 1 < len(cues) else total
        graph += f"[{last}][{i + 1}:v]overlay=0:{H}:enable='between(t,{at:.2f},{end - 0.05:.2f})'[c{i + 1}];"
        last = f"c{i + 1}"
    run([FFMPEG, "-y", "-loglevel", "error", *inputs, "-filter_complex", graph.rstrip(";"), "-map", f"[{last}]",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "21", "-movflags", "+faststart", str(out)])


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
    joined = BUILD / "joined.mp4"
    run([FFMPEG, "-y", "-loglevel", "error", *inputs, "-filter_complex", chains + concat, "-map", "[out]",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", str(joined)])

    # Captions and the narration script share one list of (time in the final video, text).
    starts, t = {}, 0.0
    for part in parts:
        starts[part.name] = t
        t += duration(part)
    moments: dict[str, list[float]] = {}
    for name, at in render_terminal.MOMENTS:
        moments.setdefault(name, []).append(at)
    moments["end"] = [duration(terminal) - render_terminal.END_HOLD]
    cues = [(0.0, "MemoryMesh keeps an AI coding assistant's memory up to date when facts change: "
                  "it knows what is true now, what was true before, and when two sources disagree."),
            (starts["card-part1.mp4"], "Part one: real use in Claude Code.")]
    for item in TERMINAL_LINES:
        if isinstance(item[0], float):
            at, text = item
        else:
            kind, idx, text = item
            found = moments.get(kind, [])
            at = found[idx] if idx < len(found) else 0.0
        cues.append((starts["terminal.mp4"] + at, text))
    cues.append((starts["card-part2.mp4"], "Part two: the dashboard, on demo data with deliberate conflicts."))
    cues += [(starts["dashboard.mp4"] + at, text) for at, text in json.loads((BUILD / "dashboard-cues.json").read_text())]
    cues.append((starts["card-end.mp4"], "It installs as a Claude Code plugin with one command, and everything "
                                         "stays in a local SQLite file. The code is on GitHub."))
    out = HERE / "MemoryMesh-demo.mp4"
    burn_captions(joined, cues, t, out)
    lines = ["# Narration for MemoryMesh-demo.mp4", "",
             f"Total length {stamp(t)}. The same lines are shown as captions; each starts at the time given.", ""]
    for i, (at, text) in enumerate(cues):
        end = cues[i + 1][0] if i + 1 < len(cues) else t
        lines += [f"**{stamp(at)}** {text}", ""]
        if len(text) / max(end - at, 0.1) > 17:
            print(f"fast caption at {stamp(at)}: {len(text)} chars in {end - at:.1f}s")
    (HERE / "narration.md").write_text("\n".join(lines), encoding="utf-8")
    print(out, stamp(t))


if __name__ == "__main__":
    main(sys.argv[1])
