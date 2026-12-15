#!/usr/bin/env python3
"""termanim — turn any video into a looping ANSI animation in your terminal.

Requires: python 3.9+, ffmpeg in PATH (only for `convert`; `play` is stdlib-only).

  python termanim.py convert video.mp4 -o anim.tanim
  python termanim.py play anim.tanim
"""

import argparse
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


def render_frame(raw: bytes, cols: int, rows: int, prev: bytes) -> str:
    parts = ["\x1b[H"]
    for r in range(rows):
        line = []
        base = r * cols * 6
        for c in range(cols):
            o = base + c * 6
            cell = raw[o:o + 6]
            if prev is not None and cell == prev[o:o + 6]:
                continue
            t, b = cell[:3], cell[3:]
            line.append(f"\x1b[38;2;{t[0]};{t[1]};{t[2]};48;2;{b[0]};{b[1]};{b[2]}m{HALF_BLOCK}")
        parts.append("".join(line))
        if r < rows - 1:
            parts.append("\n")
    parts.append("\x1b[0m")
    return "".join(parts)


def cmd_play(args):
    cols, rows, frames, fps = load_anim(args.file)
    if args.fps:
        fps = args.fps
    spf = 1.0 / fps
    total = sum(s for s, _ in frames)
    print(f"{total} ticks @ {fps:.0f} fps = {total * spf:.1f}s loop, {cols}x{rows} — Ctrl+C to stop")
    time.sleep(1.0)
    sys.stdout.write("\x1b[2J\x1b[?25l")
    try:
        while True:
            prev = None
            for skip, blob in frames:
                start = time.monotonic()
                raw = zlib.decompress(blob)
                sys.stdout.write(render_frame(raw, cols, rows, prev))
                sys.stdout.flush()
                prev = raw
                delay = skip * spf - (time.monotonic() - start)
                if delay > 0:
                    time.sleep(delay)
            if args.times:
                args.times -= 1
                if args.times == 0:
                    break
    except KeyboardInterrupt:
        pass
    finally:
        sys.stdout.write("\x1b[0m\x1b[?25h\n")
        sys.stdout.flush()


def auto_rows(cols: int, video: str) -> int:
    out = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", video],
        capture_output=True, text=True, stdin=subprocess.DEVNULL)
    import re
    m = re.search(r"(\d{2,5})x(\d{2,5})", out.stderr)
    try:
        w, h = int(m.group(1)), int(m.group(2))
        return max(2, round(cols * (h / w) * 0.5))
    except Exception:
        return round(cols * 0.45)


def main():
    p = argparse.ArgumentParser(description="video -> looping terminal ANSI animation")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("convert", help="video file -> .tanim")
    c.add_argument("video")
    c.add_argument("-o", "--output", default=None)
    c.add_argument("--cols", type=int, default=100, help="width in characters (default 100)")
    c.add_argument("--rows", type=int, default=None, help="height in characters (default: auto)")
    c.add_argument("--fps", type=float, default=15.0, help="target fps (default 15)")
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
    args.fn(args)


if __name__ == "__main__":
    main()
