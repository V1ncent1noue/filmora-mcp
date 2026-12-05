"""Shared helpers for the factory scripts."""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "filmora_mcp"))

import filmora_wfp as fw  # noqa: E402
import server as mcp  # noqa: E402


def load_spec(path):
    with open(path, encoding="utf-8") as f:
        spec = json.load(f)
    spec["_dir"] = os.path.dirname(os.path.abspath(path))
    return spec


def rel(spec, path):
    """A path in the spec, resolved against the spec file's own folder."""
    if not path:
        return path
    return path if os.path.isabs(path) else os.path.normpath(os.path.join(spec["_dir"], path))


def style(spec, role="caption"):
    """Font, size and position for a caption role, from catalog.json's text_styles."""
    cat = mcp.load_catalog()
    name = spec.get("style") or cat.get("default_text_style", "house")
    s = dict(cat.get("text_styles", {}).get(name, {}))
    s.update(spec.get("style_overrides", {}))
    return {"font": s.get("font", "Arial"), "bold": s.get("bold", False),
            "color": s.get("color", "#FFFFFF"), "outline": s.get("outline", 5),
            "outline_color": s.get("outline_color", "#000000"),
            "shadow": s.get("shadow", True), "align": s.get("align", "center"),
            "font_size": s.get("%s_font_size" % role, s.get("caption_font_size", 56)),
            "pos_y": s.get("%s_pos_y" % role, s.get("caption_pos_y", 0.6)),
            "max_line_chars": s.get("max_line_chars", 20), "max_lines": s.get("max_lines", 2)}


def tidy(caps, gap=0.1):
    """No two captions on screen at once: each ends at least `gap` before the next starts."""
    out = []
    for i, c in enumerate(caps):
        start, end = float(c["start"]), float(c["end"])
        if i + 1 < len(caps):
            end = min(end, float(caps[i + 1]["start"]) - gap)
        if end - start < 0.5:
            end = start + 0.5
        d = dict(c)
        d["start"], d["end"] = round(start, 2), round(end, 2)
        out.append(d)
    for a, b in zip(out, out[1:]):
        if a["end"] > b["start"] - gap + 1e-9:
            raise SystemExit("captions %r and %r still overlap" % (a["text"], b["text"]))
    return out


def cut_points(scenes, transitions):
    """Where each cut lands on the finished timeline, and how wide its transition is.

    A Filmora transition borrows trimmed frames from both sides and is centred on
    the cut, so it never changes the timeline's length: the cut is simply the sum
    of the scene lengths before it.
    """
    points, t = [], 0.0
    for i, sc in enumerate(scenes[:-1]):
        t += float(sc["out"]) - float(sc["in"])
        points.append((t, float(transitions[i]) if i < len(transitions) else 0.5))
    return points


def run(cmd, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode:
        raise SystemExit("%s failed:\n%s" % (cmd[0], (r.stderr or r.stdout)[-2000:]))
    return r
