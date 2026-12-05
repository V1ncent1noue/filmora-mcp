"""Render a preview MP4 of a video spec with ffmpeg, without opening Filmora.

    python factory/render.py path/to/video.json [--out export/name.mp4] [--dry-run]

The .wfp stays the editable master; this is the file you upload. Both are built
from the same spec, so what you see here is what the Filmora project holds.
"""
import argparse
import json
import os
import re
import sys

from common import load_spec, rel, style, tidy, run

FONT_HINT = "put the .ttf path in the spec as \"font_file\""


def esc(path):
    return path.replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def inputs(spec):
    """One ffmpeg input per scene, each extended by half of the transitions beside it."""
    trans = spec.get("transitions", [])
    args, lengths = [], []
    for i, sc in enumerate(spec["scenes"]):
        before = float(trans[i - 1]) / 2.0 if i else 0.0
        after = float(trans[i]) / 2.0 if i < len(trans) else 0.0
        want = float(sc["in"]) - before
        a = max(0.0, want)
        b = float(sc["out"]) + after + (a - want)   # a clip that starts at 0 borrows at its end
        args += ["-ss", "%.3f" % a, "-to", "%.3f" % b, "-i", rel(spec, sc["file"])]
        lengths.append(b - a)
    return args, lengths


def video_chain(spec, lengths):
    w = spec.get("canvas", {}).get("width", 1080)
    h = spec.get("canvas", {}).get("height", 1920)
    fps = spec.get("canvas", {}).get("fps", 24)
    parts, n = [], len(spec["scenes"])
    for i in range(n):
        parts.append("[%d:v]scale=%d:%d:flags=lanczos,fps=%s,setsar=1,format=yuv420p[v%d]"
                     % (i, w, h, fps, i))
        parts.append("[%d:a]aformat=sample_rates=48000:channel_layouts=stereo[a%d]" % (i, i))
    trans = spec.get("transitions", [])
    name = spec.get("ffmpeg_transition", "fade")
    vlab, alab, offset = "[v0]", "[a0]", 0.0
    for i in range(1, n):
        d = float(trans[i - 1]) if i - 1 < len(trans) else 0.5
        offset += lengths[i - 1] - d
        parts.append("%s[v%d]xfade=transition=%s:duration=%.3f:offset=%.3f[x%d]"
                     % (vlab, i, name, d, offset, i))
        parts.append("%s[a%d]acrossfade=d=%.3f:c1=tri:c2=tri[xa%d]" % (alab, i, d, i))
        vlab, alab = "[x%d]" % i, "[xa%d]" % i
    total = sum(lengths) - sum(float(t) for t in trans[:n - 1])
    return parts, vlab, alab, total


def caption_chain(spec, vlab, folder):
    font = rel(spec, spec.get("font_file", ""))
    if not font or not os.path.exists(font):
        raise SystemExit("font file not found (%s): %s" % (font or "none set", FONT_HINT))
    scale = spec.get("canvas", {}).get("width", 1080) / 1080.0 * spec.get("text_scale", 1.5)
    os.makedirs(folder, exist_ok=True)
    parts = []
    for i, c in enumerate(tidy(spec["captions"])):
        st = style(spec, c.get("role", "caption"))
        txt = os.path.join(folder, "%d.txt" % i)
        with open(txt, "w", encoding="utf-8") as f:   # a text file keeps ffmpeg's escaping out of it
            f.write(c["text"].replace("\r", "\n"))
        size = int(round(c.get("font_size", st["font_size"]) * scale))
        parts.append("%sdrawtext=fontfile=%s:textfile=%s:fontsize=%d:fontcolor=%s"
                     ":borderw=%d:bordercolor=%s:shadowcolor=black@0.6:shadowx=3:shadowy=4"
                     ":line_spacing=14:text_align=C:x=(w-text_w)/2:y=%s*h-text_h/2"
                     ":enable='between(t,%s,%s)'[d%d]"
                     % (vlab, esc(font), esc(txt), size,
                        st["color"].replace("#", "0x"), int(st["outline"] * 1.2),
                        st["outline_color"].replace("#", "0x"),
                        c.get("pos_y", st["pos_y"]), c["start"], c["end"], i))
        vlab = "[d%d]" % i
    return parts, vlab


def audio_chain(spec, alab, total, loudnorm_extra=""):
    n = len(spec["scenes"])
    parts = ["%svolume=%s[amb]" % (alab, spec.get("ambient_gain", 1.0))]
    mix = ["[amb]"]
    idx = n
    if spec.get("voice"):
        parts.append("[%d:a]aformat=sample_rates=48000:channel_layouts=stereo[vo]" % idx)
        mix.append("[vo]")
        idx += 1
    music = spec.get("music") or {}
    if music.get("file"):
        start = float(music.get("start", 0.0))
        fade = float(music.get("fade", 2.0))
        end = float(music.get("out", total)) - float(music.get("in", 0.0)) + start
        end = min(end, total)
        chain = ("[%d:a]aformat=sample_rates=48000:channel_layouts=stereo"
                 ",atrim=%s:%s,asetpts=PTS-STARTPTS,adelay=%d|%d,volume=%s"
                 % (idx, music.get("in", 0), music.get("out", total), int(start * 1000),
                    int(start * 1000), music.get("gain", 0.1)))
        swell = music.get("swell")
        if swell:
            chain += (",volume='if(between(t,%s,%s),%s,1)':eval=frame"
                      % (swell["from"], swell.get("to", total), swell.get("gain", 1.5)))
        chain += (",afade=t=in:st=%.2f:d=%.2f,afade=t=out:st=%.2f:d=%.2f[mus]"
                  % (start, fade, max(start, end - fade), fade))
        parts.append(chain)
        mix.append("[mus]")
    parts.append("%samix=inputs=%d:duration=longest:normalize=0,loudnorm=I=%s:TP=-1.5:LRA=11%s[aout]"
                 % ("".join(mix), len(mix), spec.get("lufs", -14), loudnorm_extra))
    return parts


def command(spec, out, measured=None, measuring=False):
    args, lengths = inputs(spec)
    vparts, vlab, alab, total = video_chain(spec, lengths)
    cparts, vlab = caption_chain(spec, vlab, os.path.join(os.path.dirname(out) or ".", "_txt"))
    for extra in ("voice", "music"):
        value = spec.get(extra)
        path = value.get("file") if isinstance(value, dict) else value
        if path:
            args += ["-i", rel(spec, path)]
    extra = ""
    if measured:
        extra = (":measured_I=%(input_i)s:measured_TP=%(input_tp)s:measured_LRA=%(input_lra)s"
                 ":measured_thresh=%(input_thresh)s:offset=%(target_offset)s:linear=true" % measured)
    elif measuring:
        extra = ":print_format=json"
    aparts = audio_chain(spec, alab, total, extra)
    graph = ";".join(vparts + cparts + aparts)
    fps = spec.get("canvas", {}).get("fps", 24)
    cmd = (["ffmpeg", "-hide_banner", "-nostats", "-y"] + args +
           ["-filter_complex", graph, "-map", vlab, "-map", "[aout]",
            "-c:v", "libx264", "-preset", spec.get("preset", "medium"),
            "-crf", str(spec.get("crf", 19)), "-pix_fmt", "yuv420p",
            "-profile:v", "high", "-level", "4.1", "-r", str(fps),
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
            "-movflags", "+faststart", "-t", "%.2f" % total, out])
    return cmd, total


def measure(spec, out):
    """First loudnorm pass: ask ffmpeg what the mix actually measures."""
    cmd, _ = command(spec, out, measuring=True)
    cmd[-1:] = ["-f", "null", "-"]
    text = run(cmd).stderr
    k = text.rfind('"input_i"')
    if k < 0:
        return None
    return json.loads(text[text.rfind("{", 0, k):text.find("}", k) + 1])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("spec")
    ap.add_argument("--out", help="output MP4 (default: export/<name>.mp4 beside the spec)")
    ap.add_argument("--one-pass", action="store_true", help="skip the loudness measuring pass")
    ap.add_argument("--dry-run", action="store_true", help="print the ffmpeg command and stop")
    a = ap.parse_args(argv)

    spec = load_spec(a.spec)
    out = a.out or rel(spec, os.path.join("export", spec["name"] + ".mp4"))
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)

    if a.dry_run:
        cmd, total = command(spec, out)
        print(" ".join(cmd))
        print("duration %.2f s" % total)
        return 0

    measured = None if a.one_pass else measure(spec, out)
    cmd, total = command(spec, out, measured)
    run(cmd)
    print("wrote %s  (%.2f s%s)" % (out, total, "" if a.one_pass else ", loudness matched"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
