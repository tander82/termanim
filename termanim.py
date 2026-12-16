#!/usr/bin/env python3
"""termanim — turn any video into a looping ANSI animation in your terminal.

Requires: python 3.9+, ffmpeg in PATH (only for `convert`; `play` is stdlib-only).

  python termanim.py convert video.mp4 -o anim.tanim
  python termanim.py play anim.tanim
"""

import argparse
import re
import shutil
import struct
import subprocess
import sys
import time
import zlib
from pathlib import Path

MAGIC = b"TANIM2"
HALF_BLOCK = "\u2580"


def run_ffmpeg(video: str, cols: int, rows: int, fps: float):
    if shutil.which("ffmpeg") is None:
        sys.exit("error: ffmpeg not found in PATH (on Arch: sudo pacman -S ffmpeg)")
    w = cols
    h = rows * 2
    cmd = [
        "ffmpeg", "-v", "error", "-i", video,
        "-vf", f"fps={fps},scale={w}:{h}:flags=area",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
    ]
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def encode_frame(pixels: bytes, cols: int, rows: int) -> bytes:
    out = bytearray()
    stride = cols * 3
    for r in range(rows):
        top = pixels[r * 2 * stride:(r * 2 + 1) * stride]
        bot = pixels[(r * 2 + 1) * stride:(r * 2 + 2) * stride]
        for c in range(cols):
            out += top[c * 3:c * 3 + 3] + bot[c * 3:c * 3 + 3]
    return bytes(out)


def cmd_convert(args):
    cols, rows, fps = args.cols, args.rows, args.fps
    cell_bytes = cols * rows * 6
    proc = run_ffmpeg(args.video, cols, rows, fps)
    frames = []
    last, skip = None, 0
    while True:
        chunk = proc.stdout.read(cell_bytes)
        if not chunk or len(chunk) < cell_bytes:
            break
        if chunk == last:
            skip += 1
            continue
        if last is not None:
            frames.append((skip, zlib.compress(encode_frame(last, cols, rows), 9)))
        last, skip = chunk, 1
    if last is not None:
        frames.append((skip, zlib.compress(encode_frame(last, cols, rows), 9)))
    proc.wait()
    if proc.returncode != 0:
        sys.exit("error: ffmpeg failed:\n" + proc.stderr.read().decode(errors="replace"))
    if not frames:
        sys.exit("error: no frames decoded — bad file?")
    out_path = Path(args.output)
    with out_path.open("wb") as f:
        f.write(MAGIC + struct.pack("<IIIf", cols, rows, len(frames), fps))
        for skip, blob in frames:
            f.write(struct.pack("<HI", skip, len(blob)) + blob)
    size_mb = out_path.stat().st_size / 1e6
    secs = sum(s for s, _ in frames) / fps
    print(f"done: {len(frames)} unique frames, {cols}x{rows}, "
          f"{secs:.1f}s loop, {size_mb:.1f} MB -> {out_path}")
    print(f"play it: python {Path(sys.argv[0]).name} play {out_path}")


def load_anim(path):
    data = Path(path).read_bytes()
    if data[:6] != MAGIC:
        sys.exit("error: not a .tanim file (or made by an older version — reconvert it)")
    cols, rows, count, fps = struct.unpack_from("<IIIf", data, 6)
    off, frames = 22, []
    for _ in range(count):
        skip, ln = struct.unpack_from("<HI", data, off)
        off += 6
        frames.append((skip, data[off:off + ln]))
        off += ln
    return cols, rows, frames, fps


def cell_escape(cell: bytes) -> str:
    t, b = cell[:3], cell[3:]
    return f"\x1b[38;2;{t[0]};{t[1]};{t[2]};48;2;{b[0]};{b[1]};{b[2]}m{HALF_BLOCK}"


def render_full(raw: bytes, cols: int, rows: int) -> str:
    parts = ["\x1b[H"]
    for r in range(rows):
        base = r * cols * 6
        parts.append("".join(cell_escape(raw[base + c * 6:base + c * 6 + 6])
                             for c in range(cols)))
        if r < rows - 1:
            parts.append("\n")
    parts.append("\x1b[0m")
    return "".join(parts)


def render_frame(raw: bytes, cols: int, rows: int, prev: bytes | None) -> str:
    if prev is None:
        return render_full(raw, cols, rows)
    changed = 0
    for o in range(0, cols * rows * 6, 6):
        if raw[o:o + 6] != prev[o:o + 6]:
            changed += 1
    if changed * 2 > cols * rows:
        return render_full(raw, cols, rows)
    parts = []
    for r in range(rows):
        base = r * cols * 6
        c = 0
        while c < cols:
            o = base + c * 6
            if raw[o:o + 6] == prev[o:o + 6]:
                c += 1
                continue
            run_start, run = c, []
            while c < cols and raw[base + c * 6:base + c * 6 + 6] != prev[base + c * 6:base + c * 6 + 6]:
                run.append(cell_escape(raw[base + c * 6:base + c * 6 + 6]))
                c += 1
            parts.append(f"\x1b[{r + 1};{run_start + 1}H" + "".join(run))
    parts.append("\x1b[0m")
    return "".join(parts)


def cmd_play(args):
    cols, rows, frames, fps = load_anim(args.file)
    if args.fps:
        fps = args.fps
    spf = 1.0 / fps
    total = sum(s for s, _ in frames)
    timeline = []
    t = 0.0
    for skip, blob in frames:
        timeline.append((t, blob))
        t += skip * spf
    duration = total * spf
    print(f"{total} ticks @ {fps:.0f} fps = {duration:.1f}s loop, {cols}x{rows} — Ctrl+C to stop")
    time.sleep(1.0)
    sys.stdout.write("\x1b[2J\x1b[?25l")
    start = time.monotonic()
    last, prev = -1, None
    loops = args.times
    try:
        while True:
            now = time.monotonic()
            tick = int((now - start) / spf)
            if tick >= total:
                if loops:
                    loops -= 1
                    if loops == 0:
                        break
                start += duration
                last, prev = -1, None
                continue
            if tick == last:
                time.sleep(0.002)
                continue
            raw = zlib.decompress(timeline[tick][1])
            sys.stdout.write(render_frame(raw, cols, rows, prev))
            sys.stdout.flush()
            prev, last = raw, tick
    except KeyboardInterrupt:
        pass
    finally:
        sys.stdout.write("\x1b[0m\x1b[?25h\n")
        sys.stdout.flush()


def probe_video(video: str):
    out = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", video],
        capture_output=True, text=True, stdin=subprocess.DEVNULL)
    return out.stderr


def auto_rows(cols: int, video: str) -> int:
    m = re.search(r"(\d{2,5})x(\d{2,5})", probe_video(video))
    try:
        w, h = int(m.group(1)), int(m.group(2))
        return max(2, round(cols * (h / w) * 0.5))
    except Exception:
        return round(cols * 0.45)


def source_fps(video: str) -> float:
    m = re.search(r"([\d.]+)\s*fps", probe_video(video))
    try:
        return min(30.0, max(10.0, float(m.group(1))))
    except Exception:
        return 15.0


def main():
    p = argparse.ArgumentParser(description="video -> looping terminal ANSI animation")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("convert", help="video file -> .tanim")
    c.add_argument("video")
    c.add_argument("-o", "--output", default=None)
    c.add_argument("--cols", type=int, default=100, help="width in characters (default 100)")
    c.add_argument("--rows", type=int, default=None, help="height in characters (default: auto)")
    c.add_argument("--fps", type=float, default=None, help="target fps (default: same as source, capped at 30)")
    c.set_defaults(fn=cmd_convert)

    pl = sub.add_parser("play", help="play a .tanim on loop")
    pl.add_argument("file")
    pl.add_argument("--fps", type=float, default=None, help="override playback fps (default: from file)")
    pl.add_argument("--times", type=int, default=0, help="play N loops (0 = forever)")
    pl.set_defaults(fn=cmd_play)

    args = p.parse_args()
    if args.cmd == "convert":
        if args.output is None:
            args.output = str(Path(args.video).with_suffix(".tanim"))
        if args.rows is None:
            args.rows = auto_rows(args.cols, args.video)
        if args.fps is None:
            args.fps = source_fps(args.video)
    args.fn(args)


if __name__ == "__main__":
    main()
