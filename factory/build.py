"""Build a Filmora project (.wfp) from a video spec.

    python factory/build.py path/to/video.json [--round 3] [--out other.wfp]

Writes "<name> - r<round>.wfp" next to the spec, keeps only the last few rounds,
and refuses to finish if the project fails the viewer-visible checks.
"""
import argparse
import os
import re
import sys

from common import fw, mcp, load_spec, rel, style, tidy, cut_points


def strip_to_pattern(p):
    """Empty the base project, except the one video clip new clips are copied from.

    Filmora stores a lot of per-clip state that is easiest to clone, so the
    library keeps one real clip as the pattern. It is removed again in
    drop_pattern() once the new scenes are in.
    """
    try:
        (vt, vc), (at, ac) = p._template_video()
    except fw.WfpError as e:
        raise SystemExit("%s\n(open base.wfp in Filmora, drop one video clip with sound on "
                         "track 1 and save it)" % e)
    keep = {id(p.clip(vt, vc)), id(p.clip(at, ac))}
    for ti, tr in enumerate(p.tracks()):
        i = 0
        while i < len(tr["clipList"]):
            if id(tr["clipList"][i]) in keep:
                i += 1
            else:
                p.remove_clip(ti, i, ripple=False)
    return keep


def drop_pattern(p, keep):
    """Remove the pattern clip and close the gap it leaves at the start.

    Removing the video half takes its linked audio with it, so this looks for
    whatever is left rather than removing a fixed number of clips.
    """
    again = True
    while again:
        again = False
        for ti, tr in enumerate(p.tracks()):
            for ci, c in enumerate(tr["clipList"]):
                if id(c) in keep:
                    p.remove_clip(ti, ci, ripple=True)
                    again = True
                    break
            if again:
                break


def check_cuts(spec, caps):
    """A cut must not land while a caption is on screen, transition included."""
    bad = []
    for t, d in cut_points(spec["scenes"], spec.get("transitions", [])):
        a, b = t - d / 2.0, t + d / 2.0
        for c in caps:
            if c["start"] < b and a < c["end"]:
                bad.append("the cut at %.2f s (%.2f s transition) runs under the caption %r"
                           % (t, d, c["text"]))
    return bad


def build(spec, out_path, device_dir=None):
    base = rel(spec, spec["base_project"])
    p = fw.Project(base)
    pattern = strip_to_pattern(p)
    vt = next(ti for ti, tr in enumerate(p.tracks()) if tr["trackType"] == fw.TRACK_VIDEO
              and tr["clipList"])

    for sc in spec["scenes"]:
        p.add_video_clip(rel(spec, sc["file"]), source_in_s=float(sc["in"]),
                         source_out_s=float(sc["out"]), record_as=sc.get("record_as"))

    drop_pattern(p, pattern)

    cat = mcp.load_catalog()["transitions"]
    video_fx = cat.get(spec.get("transition_name", "video:Dissolve"))
    audio_fx = cat.get("audio:audio fade")
    trans = spec.get("transitions", [])
    if video_fx:
        for i in range(len(spec["scenes"]) - 1):
            p.apply_catalog_transition(vt, i, video_fx, audio_fx,
                                       float(trans[i]) if i < len(trans) else 0.5)

    if spec.get("voice"):
        p.add_audio_clip(rel(spec, spec["voice"]), start_s=0,
                         record_as=spec.get("voice_record_as"))

    music = spec.get("music")
    if music and music.get("file"):
        track = p._new_overlay_track() - 1          # the audio half of a fresh track pair
        p.add_audio_clip(rel(spec, music["file"]), start_s=float(music.get("start", 0.0)),
                         track=track, source_in_s=float(music.get("in", 0.0)),
                         source_out_s=music.get("out"), record_as=music.get("record_as"))

    caps = tidy(spec["captions"])
    item = mcp.find_item(spec.get("title_item", "Title 27"))
    for c in caps:
        st = style(spec, c.get("role", "caption"))
        ti, ci = p.add_catalog_item(item, c["start"], c["end"] - c["start"], None, c["text"])
        p.set_text(ti, ci, font_size=c.get("font_size", st["font_size"]),
                   pos_y=c.get("pos_y", st["pos_y"]), font=st["font"], bold=st["bold"],
                   outline=st["outline"], outline_color=st["outline_color"],
                   shadow=st["shadow"], align=st["align"], color=st["color"])
        for tc in p._text_clips(p.clip(ti, ci)):    # the text fills the whole title
            tc["tlBegin"] = 0
            tc["tlEnd"] = fw.to_ticks(c["end"] - c["start"])
            tc["outPoint"] = tc["inPoint"] + tc["tlEnd"]

    faults = check_cuts(spec, caps) + p.check()
    declared = None
    if device_dir:
        declared = device_dir.rstrip("\\/") + "\\" + os.path.basename(out_path)
    result = p.save(out_path, backup=False, declared_path=declared)
    return result, faults


def keep_last(folder, name, keep):
    """Delete older rounds so the folder does not fill up with .wfp files."""
    pat = re.compile(r"^%s - r(\d+)\.wfp$" % re.escape(name))
    rounds = sorted((int(m.group(1)), f) for f in os.listdir(folder)
                    for m in [pat.match(f)] if m)
    for _, f in rounds[:-keep] if keep else []:
        os.remove(os.path.join(folder, f))


def next_round(folder, name):
    pat = re.compile(r"^%s - r(\d+)\.wfp$" % re.escape(name))
    found = [int(m.group(1)) for f in os.listdir(folder) for m in [pat.match(f)] if m]
    return max(found) + 1 if found else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("spec")
    ap.add_argument("--round", type=int, help="round number (default: one past the newest)")
    ap.add_argument("--out", help="write this exact path instead")
    ap.add_argument("--keep", type=int, default=3, help="how many rounds to keep (0 keeps all)")
    ap.add_argument("--force", action="store_true", help="save even if the checks fail")
    a = ap.parse_args(argv)

    spec = load_spec(a.spec)
    folder = rel(spec, spec.get("project_dir", "."))
    os.makedirs(folder, exist_ok=True)
    name = spec["name"]
    out = a.out or os.path.join(folder, "%s - r%d.wfp" % (name, a.round or next_round(folder, name)))

    result, faults = build(spec, out, spec.get("device_dir"))
    print("wrote %s  (%.2f s)" % (out, result["duration_s"]))
    for f in faults:
        print("  FAULT: %s" % f)
    if faults and not a.force:
        os.remove(out)
        raise SystemExit("not saved: fix the faults above, or pass --force")
    if not a.out:
        keep_last(folder, name, a.keep)
    return 0


if __name__ == "__main__":
    sys.exit(main())
