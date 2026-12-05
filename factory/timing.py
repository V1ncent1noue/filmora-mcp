"""Find where the voice actually speaks, so captions can sit on it.

    python factory/timing.py voice.wav                  # list the speech runs
    python factory/timing.py voice.wav --lines lines.txt # one caption per run, as JSON

lines.txt holds one caption per line; use \\r inside a line for a line break on
screen. Pass --role on the hook and quote lines by writing "hook|Your opening line".
Paste the JSON into the spec's "captions".
"""
import argparse
import json
import re
import sys

from common import run

LEAD = 0.15   # a caption appears just before the first word
TAIL = 0.35   # and holds a moment after the last


def speech_runs(path, noise="-35dB", min_silence=0.35):
    out = run(["ffmpeg", "-hide_banner", "-nostats", "-i", path,
               "-af", "silencedetect=noise=%s:d=%s" % (noise, min_silence),
               "-f", "null", "-"]).stderr
    starts = [float(x) for x in re.findall(r"silence_start: *([0-9.]+)", out)]
    ends = [float(x) for x in re.findall(r"silence_end: *([0-9.]+)", out)]
    dur = re.search(r"Duration: *(\d+):(\d\d):([0-9.]+)", out)
    total = (int(dur.group(1)) * 3600 + int(dur.group(2)) * 60 + float(dur.group(3))) if dur else None
    runs, cursor = [], 0.0
    for i, s in enumerate(starts):
        if s > cursor + 0.05:
            runs.append((cursor, s))
        cursor = ends[i] if i < len(ends) else s
    if total and cursor < total - 0.05:
        runs.append((cursor, total))
    return runs, total


def windows(runs, total):
    """Pad each run, then make sure no two captions are ever on screen together."""
    out = []
    for i, (a, b) in enumerate(runs):
        start = max(0.0, a - LEAD)
        end = min(b + TAIL, total or b + TAIL)
        if i and start < out[-1][1] + 0.1:
            start = out[-1][1] + 0.1
        if out and end < start + 0.5:
            end = start + 0.5
        out.append((round(start, 2), round(end, 2)))
    for i in range(len(out) - 1):
        out[i] = (out[i][0], round(min(out[i][1], out[i + 1][0] - 0.1), 2))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("voice")
    ap.add_argument("--lines", help="text file, one caption per line")
    ap.add_argument("--noise", default="-35dB")
    ap.add_argument("--min-silence", type=float, default=0.35)
    a = ap.parse_args(argv)

    runs, total = speech_runs(a.voice, a.noise, a.min_silence)
    win = windows(runs, total)
    if not a.lines:
        for (s, e), (rs, re_) in zip(win, runs):
            print("%6.2f - %6.2f   (speech %.2f - %.2f)" % (s, e, rs, re_))
        print("%d speech runs, %.2f s of voice" % (len(runs), total or 0))
        return 0

    with open(a.lines, encoding="utf-8") as f:
        lines = [x.rstrip("\n").replace("\\r", "\r") for x in f if x.strip()]
    if len(lines) != len(win):
        print("%d lines but %d speech runs: split or join the lines, or change "
              "--min-silence" % (len(lines), len(win)), file=sys.stderr)
        for i, (s, e) in enumerate(win):
            print("  run %2d  %6.2f - %6.2f  %s" % (i, s, e, lines[i] if i < len(lines) else ""),
                  file=sys.stderr)
        return 1
    caps = []
    for (s, e), text in zip(win, lines):
        role = "caption"
        if "|" in text.split(" ")[0]:
            role, text = text.split("|", 1)
        caps.append({"start": s, "end": e, "text": text, "role": role})
    print(json.dumps(caps, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
