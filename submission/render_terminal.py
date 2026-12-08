"""Render an asciicast from record_terminal.py into an MP4 with pyte, Pillow and ffmpeg.

Long waits (model thinking, the pause between sessions) are shortened, and the `/exit` typed at the end of each
session is cut. Run: uv run --with pyte --with pillow python submission/render_terminal.py IN.cast OUT.mp4
"""

import json
import re
import shutil
import subprocess
import sys

import pyte
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont

W, H, FPS = 1440, 900, 15
MOMENTS: list[tuple[str, float]] = []  # filled by load_events, used for the narration script
MAX_GAP = 2.0  # seconds: longer silences are shortened to this
END_HOLD = 12.0
READ_HOLD = 13.0  # seconds to keep a finished answer on screen before the next prompt
NOISE = ("CLAUDE_CODE_CHILD_SESSION", "D_SESSION marker", "CLAUDE_CODE_FORCE_")  # nested-session notice
SUBST = {"⏺": "●", "⏵": "▸", "⏸": "‖"}  # glyphs only the emoji font has
BG, FG = (28, 27, 25), (230, 226, 219)
PALETTE = {
    "black": (60, 58, 55), "red": (222, 104, 90), "green": (143, 177, 94), "brown": (227, 166, 70),
    "yellow": (227, 166, 70), "blue": (126, 169, 216), "magenta": (176, 150, 224), "cyan": (110, 190, 190),
    "white": (230, 226, 219), "brightblack": (120, 115, 108), "brightred": (240, 130, 110),
    "brightgreen": (170, 205, 120), "brightyellow": (240, 200, 110), "brightblue": (150, 190, 235),
    "brightmagenta": (200, 175, 240), "brightcyan": (140, 210, 210), "brightwhite": (250, 248, 244),
}


def color(value: str, default: tuple[int, int, int]) -> tuple[int, int, int]:
    if value in ("default", "", None):
        return default
    if value in PALETTE:
        return PALETTE[value]
    if len(value) == 6:
        try:
            return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))
        except ValueError:
            return default
    return default


def load_events(path: str) -> tuple[dict, list]:
    lines = open(path, encoding="utf-8").read().splitlines()
    header, events = json.loads(lines[0]), [json.loads(line) for line in lines[1:]]
    # Each session ends with a long quiet wait (the last answer is done) and then "/exit"; cut from there.
    segments, cur = [], []
    for ev in events:
        if ev[1] == "m":
            segments.append(cur)
            cur = [ev]
        else:
            cur.append(ev)
    segments.append(cur)
    kept = []
    for seg in segments:
        out_idx = [k for k, ev in enumerate(seg) if ev[1] == "o"]
        cut = len(seg)
        for a, b in zip(out_idx, out_idx[1:], strict=False):
            if seg[b][0] - seg[a][0] >= 11:
                cut = b
        kept.extend(seg[:cut])
    # Retime: shorten long silences. A finished answer stays up for READ_HOLD; any other screen that does not
    # change (Claude starting up, invisible redraws) stays up for at most MAX_GAP in total.
    screen = pyte.Screen(header["width"], header["height"])
    stream = pyte.Stream(screen)
    out, last_in, clock, held, starting = [], None, 0.0, 0.0, False

    def visible() -> tuple[str, ...]:  # the screen without the spinner line, which changes every few frames
        return tuple(line for line in screen.display if "…" not in line)

    shown = visible()
    for t, kind, data in kept:
        if last_in is not None:
            gap = t - last_in
            if gap >= 11 and not starting:
                MOMENTS.append(("answer done", round(clock, 1)))
                step, held = READ_HOLD, 0.0
            else:
                step = max(0.0, min(gap, MAX_GAP - held))
            clock += step
            held += step
        if kind == "m":
            MOMENTS.append(("new session", round(clock, 1)))
            starting, held = True, 0.0
        last_in = t
        if kind == "o":
            data = re.sub("\ufffd+", "─", data)  # older recordings split box-drawing characters between reads
            stream.feed(data)
            now = visible()
            if now != shown:
                shown, held, starting = now, 0.0, False
        out.append((clock, kind, data))
    return header, out


def main(src: str, dst: str) -> None:
    header, events = load_events(src)
    cols, rows = header["width"], header["height"]
    font = ImageFont.truetype("/System/Library/Fonts/Menlo.ttc", 19)
    bold = ImageFont.truetype("/System/Library/Fonts/Menlo.ttc", 19, index=1)
    menlo = set(TTFont("/System/Library/Fonts/Menlo.ttc", fontNumber=0)["cmap"].getBestCmap())
    fallback = ImageFont.truetype("/System/Library/Fonts/Apple Symbols.ttf", 19)
    cw = font.getlength("M")
    ch = 25
    ox, oy = (W - cw * cols) / 2, (H - ch * rows) / 2
    screen = pyte.Screen(cols, rows)
    stream = pyte.Stream(screen)
    ffmpeg = subprocess.Popen(
        [shutil.which("ffmpeg") or "ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
         "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20",
         "-movflags", "+faststart", dst],
        stdin=subprocess.PIPE,
    )

    def frame() -> bytes:
        img = Image.new("RGB", (W, H), BG)
        d = ImageDraw.Draw(img)
        for y in range(rows):
            line = screen.buffer[y]
            text = "".join(line[x].data for x in range(cols))
            stop = min([text.index(k) for k in NOISE if k in text] or [cols])
            stop = text.rfind(")", 0, stop) + 1 if stop < cols else cols
            x = 0
            while x < stop:
                c = line[x]
                fg, bg = color(c.fg, FG), color(c.bg, BG)
                if c.reverse:
                    fg, bg = bg, fg
                run, x0 = "", x
                while x < stop:
                    n = line[x]
                    if (n.fg, n.bg, n.bold, n.reverse) != (c.fg, c.bg, c.bold, c.reverse):
                        break
                    run += SUBST.get(n.data, n.data) or " "
                    x += 1
                px, py = ox + x0 * cw, oy + y * ch
                if bg != BG:
                    d.rectangle([px, py, px + cw * len(run), py + ch], fill=bg)
                if not run.strip():
                    continue
                if all(ord(k) in menlo for k in run):
                    d.text((px, py + 3), run, font=bold if c.bold else font, fill=fg)
                    continue
                for k, char in enumerate(run):
                    f = (bold if c.bold else font) if ord(char) in menlo else fallback
                    d.text((px + k * cw, py + 3), char, font=f, fill=fg)
        return img.tobytes()

    total = events[-1][0] + END_HOLD
    i, current = 0, frame()
    for n in range(int(total * FPS)):
        t = n / FPS
        changed = False
        while i < len(events) and events[i][0] <= t:
            _, kind, data = events[i]
            if kind == "o":
                stream.feed(data)
                changed = True
            elif kind == "m":
                screen.reset()
                changed = True
            i += 1
        if changed:
            current = frame()
        ffmpeg.stdin.write(current)
    ffmpeg.stdin.close()
    ffmpeg.wait()
    print(dst)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
