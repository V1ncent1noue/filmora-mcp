"""Filmora MCP server: lets Claude read and edit Filmora project files (.wfp).

Run:  python server.py        (stdio MCP server, standard library only)
Filmora must be closed while a project is being edited.
"""
import json
import os
import re
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import filmora_wfp as fw  # noqa: E402

VERSION = "1.1.0"

CATALOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "catalog.json")
P = {"type": "string", "description": "Full path of the .wfp project file"}
T = {"type": "integer", "description": "Track number from filmora_inspect"}
C = {"type": "integer", "description": "Clip number on that track from filmora_inspect"}


def expand_env(text):
    """${APPDATA} and friends in catalog.json become this machine's own folders.

    Filmora's built-in titles, filters and effects live under the user's AppData,
    so a catalog harvested on one PC only loads on another once these expand.
    """
    for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE", "PROGRAMDATA", "PROGRAMFILES"):
        value = os.environ.get(name)
        if value:
            value = value.replace("\\", "/")
            text = text.replace("${%s}" % name, value)
    return text


def load_catalog(expand=True):
    cat = {"transitions": {}, "items": {}, "audio_effects": {}, "animations": {}}
    if os.path.exists(CATALOG):
        with open(CATALOG, encoding="utf-8") as f:
            text = f.read()
        cat.update(json.loads(expand_env(text) if expand else text))
    return cat


def save_catalog(cat):
    """Write the catalog with this machine's folders turned back into ${APPDATA}-style names."""
    text = json.dumps(cat, ensure_ascii=False, separators=(",", ":"))
    for name in ("LOCALAPPDATA", "APPDATA", "USERPROFILE"):
        value = os.environ.get(name)
        if value and len(value) > 3:
            fwd = value.replace("\\", "/")
            for form in (fwd, json.dumps(value)[1:-1], json.dumps(json.dumps(value)[1:-1])[1:-1]):
                text = text.replace(form, "${%s}" % name)
    with open(CATALOG, "w", encoding="utf-8") as f:
        f.write(text)


def find_named(group, name, what):
    entries = load_catalog()[group]
    for k in entries:
        if k.lower() == name.lower():
            return entries[k]
    close = [k for k in entries if name.lower() in k.lower()]
    if len(close) == 1:
        return entries[close[0]]
    raise fw.WfpError("%r is not a known %s. Known: %s. To add one, apply it once in Filmora by hand, save, and run "
                      "filmora_harvest_catalog on that project." % (name, what, ", ".join(sorted(entries)) or "none"))


def find_item(name):
    items = load_catalog()["items"]
    for k in items:
        if k.lower() == name.lower():
            return items[k]
    words = lambda s: set(re.findall(r"[a-z0-9]+", s.lower()))
    close = [k for k in items if name.lower() in k.lower() or (words(name) and words(name) <= words(k))]
    if len(close) == 1:
        return items[close[0]]
    raise fw.WfpError("%r is not in the catalog. Known items: %s" % (name, ", ".join(sorted(items)) or "none"))


def edit(args, fn):
    p = fw.Project(args["project"])
    extra = fn(p)
    result = p.save(args.get("save_as"))
    if p.version_warning:
        result["warning"] = p.version_warning
    if extra is not None:
        result["result"] = extra
    return result


def t_inspect(a):
    return fw.Project(a["project"]).describe()


def t_check(a):
    p = fw.Project(a["project"])
    faults = p.check()
    return {"ok": not faults, "faults": faults,
            "checked": "captions never overlap, no caption over 2 lines or 24 characters a line, "
                       "no scene change while a caption is on screen"}


def t_copy(a):
    src, dst = os.path.abspath(a["project"]), os.path.abspath(a["new_path"])
    if os.path.exists(dst):
        raise fw.WfpError("%s already exists" % dst)
    fw.Project(src)  # validates
    shutil.copy2(src, dst)
    p = fw.Project(dst)
    p.save(dst, force=True, backup=False)
    return {"copied_to": dst}


STYLE_KEYS = ("font", "bold", "color", "outline", "outline_color", "shadow", "align")


def style_args(a, role="caption"):
    """Fill in anything the call left out from the saved house style."""
    cat = load_catalog()
    name = a.get("style") or cat.get("default_text_style")
    st = cat.get("text_styles", {}).get(name)
    if st is None:
        if a.get("style"):
            raise fw.WfpError("Text style %r is not saved. Known: %s" % (a["style"], ", ".join(sorted(cat.get("text_styles", {}))) or "none"))
        return a
    out = dict(a)
    for k in STYLE_KEYS:
        if out.get(k) is None:
            out[k] = st.get(k)
    if out.get("font_size") is None and st.get(role + "_font_size"):
        out["font_size"] = st[role + "_font_size"]
    if out.get("pos_y") is None and st.get(role + "_pos_y"):
        out["pos_y"] = st[role + "_pos_y"]
    return out


def t_set_text(a):
    a = style_args(a, a.get("role", "caption"))
    return edit(a, lambda p: p.set_text(a["track"], a["clip"], a.get("text"), a.get("layer", 0), a.get("font_size"),
                                        a.get("color"), a.get("pos_x"), a.get("pos_y"), a.get("font"), a.get("bold"),
                                        a.get("outline"), a.get("outline_color"), a.get("shadow"), a.get("align")))


def t_trim(a):
    return edit(a, lambda p: p.trim_clip(a["track"], a["clip"], a.get("source_in_s"), a.get("source_out_s"),
                                         a.get("ripple", True)))


def t_timing(a):
    return edit(a, lambda p: p.set_clip_timing(a["track"], a["clip"], a.get("start_s"), a.get("end_s")))


def t_remove(a):
    return edit(a, lambda p: p.remove_clip(a["track"], a["clip"], a.get("ripple", True)))


def t_move(a):
    return edit(a, lambda p: p.move_clip(a["track"], a["clip"], a["new_position"]))


def t_duplicate(a):
    def fn(p):
        ti, ci = p.duplicate_clip(a["track"], a["clip"], a.get("start_s"))
        if a.get("text") is not None:
            p.set_text(ti, ci, a["text"])
        return {"new_clip": {"track": ti, "clip": ci}}
    return edit(a, fn)


def t_add_clip(a):
    def fn(p):
        ti, ci = p.add_video_clip(a["file"], a.get("start_s"), a.get("source_in_s"), a.get("source_out_s"))
        return {"new_clip": {"track": ti, "clip": ci}}
    return edit(a, fn)


def t_add_audio(a):
    def fn(p):
        ti, ci = p.add_audio_clip(a["file"], a.get("start_s"), a.get("track"), a.get("source_in_s"), a.get("source_out_s"))
        return {"new_clip": {"track": ti, "clip": ci}}
    return edit(a, fn)


def t_add_image(a):
    def fn(p):
        ti, ci = p.add_image_clip(a["file"], a.get("start_s"), a.get("duration_s", 5.0), a.get("track"))
        return {"new_clip": {"track": ti, "clip": ci}}
    return edit(a, fn)


def t_transition(a):
    def fn(p):
        if a.get("remove"):
            return p.set_transition(a["track"], a["clip"], remove=True)
        if a.get("name"):
            cat = load_catalog()["transitions"]
            v = cat.get("video:" + a["name"])
            if v is None:
                raise fw.WfpError("Transition %r is not in the catalog. Known: %s" % (
                    a["name"], ", ".join(k.split(":", 1)[1] for k in cat if k.startswith("video:")) or "none"))
            return p.apply_catalog_transition(a["track"], a["clip"], v, cat.get("audio:audio fade"), a.get("duration_s"))
        cf = a.get("copy_from")
        return p.set_transition(a["track"], a["clip"], a.get("duration_s"),
                                copy_from=(cf["track"], cf["clip"]) if cf else None)
    return edit(a, fn)


def t_harvest(a):
    p = fw.Project(a["project"])
    found, items = p.harvest_transitions(), p.harvest_items()
    audio_fx, animations = p.harvest_extras()
    cat = load_catalog(expand=False)
    cat["transitions"].update(found)
    cat["items"].update(items)
    cat["audio_effects"].update(audio_fx)
    cat["animations"].update(animations)
    save_catalog(cat)
    return {"added_transitions": sorted(found), "added_items": {k: v["kind"] for k, v in items.items()},
            "added_audio_effects": sorted(audio_fx), "added_animations": sorted(animations)}


def t_catalog(a):
    cat = load_catalog()
    return {"text_styles": cat.get("text_styles", {}), "default_text_style": cat.get("default_text_style"),
            "transitions": sorted(k.split(":", 1)[1] for k in cat["transitions"] if k.startswith("video:")),
            "items": {k: {"kind": v["kind"], "default_length_s": fw.to_seconds(v["length"])} for k, v in sorted(cat["items"].items())},
            "audio_effects": sorted(cat["audio_effects"]),
            "animations": {k: v["which"] for k, v in sorted(cat["animations"].items())},
            "blend_modes": "Multiply is confirmed; other Filmora blend names are passed through as typed"}


def t_set_audio(a):
    return edit(a, lambda p: p.set_audio(a["track"], a["clip"], a.get("volume_db"), a.get("denoise")))


def t_set_look(a):
    return edit(a, lambda p: p.set_look(a["track"], a["clip"], a.get("scale"), a.get("pos_x"), a.get("pos_y"),
                                        a.get("rotation"), a.get("opacity"), a.get("blend_mode")))


def t_keyframes(a):
    return edit(a, lambda p: p.set_keyframes(a["track"], a["clip"], a["property"], a.get("points"), a.get("clear", False)))


def t_audio_effect(a):
    def fn(p):
        if a.get("remove"):
            return p.add_audio_effect(a["track"], a["clip"], remove=True)
        return p.add_audio_effect(a["track"], a["clip"], find_named("audio_effects", a["name"], "audio effect"), a.get("level"))
    return edit(a, fn)


def t_animation(a):
    def fn(p):
        if a.get("remove"):
            return p.set_animation(a["track"], a["clip"], remove=True)
        return p.set_animation(a["track"], a["clip"], find_named("animations", a["name"], "animation"))
    return edit(a, fn)


def t_add_item(a):
    def fn(p):
        ti, ci = p.add_catalog_item(find_item(a["name"]), a.get("start_s", 0.0), a.get("duration_s"), a.get("track"), a.get("text"))
        if a.get("text") is not None:
            s = style_args({}, a.get("role", "caption"))
            p.set_text(ti, ci, None, 0, s.get("font_size"), s.get("color"), None, s.get("pos_y"), s.get("font"),
                       s.get("bold"), s.get("outline"), s.get("outline_color"), s.get("shadow"), s.get("align"))
        return {"new_clip": {"track": ti, "clip": ci}}
    return edit(a, fn)


SAVE_AS = {"type": "string", "description": "Optional. Write the result to this new .wfp path instead of changing the project in place"}


def schema(props, required):
    props = dict(props)
    props["save_as"] = SAVE_AS
    return {"type": "object", "properties": props, "required": required}


TOOLS = [
    ("filmora_inspect", "List a Filmora project's tracks, clips, titles and transitions, with times in seconds. Call this first; track and clip numbers change after edits.",
     {"type": "object", "properties": {"project": P}, "required": ["project"]}, t_inspect),
    ("filmora_check_project", "Check a project for faults a viewer would see: two captions at once, a caption over 2 lines or too wide, a scene change while a caption is up. Run it after every build and before handing a project over.",
     {"type": "object", "properties": {"project": P}, "required": ["project"]}, t_check),
    ("filmora_copy_project", "Copy a project to a new .wfp file to edit safely.",
     {"type": "object", "properties": {"project": P, "new_path": {"type": "string"}}, "required": ["project", "new_path"]}, t_copy),
    ("filmora_set_text", "Change a title's text. Without other arguments it takes the saved house style (font, stroke, shadow, size and height for the given role). Optionally set font size, font, bold, colour (#RRGGBB), outline (thickness, 0 = off), outline colour, shadow, line alignment or position (0-1 of the canvas; 0.5 is centre). Use \\r inside text for a line break.",
     schema({"project": P, "track": T, "clip": C, "text": {"type": "string"}, "layer": {"type": "integer"},
             "font_size": {"type": "number"}, "font": {"type": "string"}, "color": {"type": "string"},
             "pos_x": {"type": "number"}, "pos_y": {"type": "number"}, "bold": {"type": "boolean"},
             "outline": {"type": "integer"}, "outline_color": {"type": "string"}, "shadow": {"type": "boolean"},
             "align": {"type": "string", "enum": ["left", "center", "right"]},
             "style": {"type": "string", "description": "Saved text style to use; leave out for the house style"},
             "role": {"type": "string", "enum": ["caption", "hook", "quote"], "description": "Which size and height of the house style to use. Default caption."}},
            ["project", "track", "clip"]), t_set_text),
    ("filmora_trim_clip", "Set which part of the source a video or audio clip uses (seconds in the source file). Linked audio follows. With ripple, later clips on the track move to close or open the gap.",
     schema({"project": P, "track": T, "clip": C, "source_in_s": {"type": "number"}, "source_out_s": {"type": "number"},
             "ripple": {"type": "boolean"}}, ["project", "track", "clip"]), t_trim),
    ("filmora_set_clip_timing", "Move a clip to a start time on the timeline, or set a title's start and end. No ripple.",
     schema({"project": P, "track": T, "clip": C, "start_s": {"type": "number"}, "end_s": {"type": "number"}},
            ["project", "track", "clip"]), t_timing),
    ("filmora_remove_clip", "Delete a clip (and its linked audio). With ripple, later clips move left.",
     schema({"project": P, "track": T, "clip": C, "ripple": {"type": "boolean"}}, ["project", "track", "clip"]), t_remove),
    ("filmora_move_clip", "Reorder a clip on its track. The track is packed without gaps; transitions on that track are removed.",
     schema({"project": P, "track": T, "clip": C, "new_position": {"type": "integer"}}, ["project", "track", "clip", "new_position"]), t_move),
    ("filmora_duplicate_clip", "Copy a clip or a title (keeps style and animation). Placed at start_s, or at the end of the track. For a title, text sets the copy's text.",
     schema({"project": P, "track": T, "clip": C, "start_s": {"type": "number"}, "text": {"type": "string"}},
            ["project", "track", "clip"]), t_duplicate),
    ("filmora_add_clip", "Add a video file (MP4/MOV with sound) to the timeline, even one never imported into Filmora. Placed at start_s, or at the end of the main video track. source_in_s/source_out_s pick part of the file. The project must already contain at least one video clip with sound.",
     schema({"project": P, "file": {"type": "string", "description": "Full path of the video file"},
             "start_s": {"type": "number"}, "source_in_s": {"type": "number"}, "source_out_s": {"type": "number"}},
            ["project", "file"]), t_add_clip),
    ("filmora_add_audio", "Add a WAV or MP3 file (voice-over, music) to an audio track, even one never imported into Filmora. Default track: the stand-alone audio track; default place: start_s or the end of that track. Clips on one track cannot overlap, so put music and voice on different audio tracks.",
     schema({"project": P, "file": {"type": "string", "description": "Full path of the audio file"}, "track": T,
             "start_s": {"type": "number"}, "source_in_s": {"type": "number"}, "source_out_s": {"type": "number"}},
            ["project", "file"]), t_add_audio),
    ("filmora_add_image", "Add a PNG or JPG as a still picture on a video track for duration_s seconds (default 5). Default: first video track, at start_s or the end of that track. Change its length later with filmora_set_clip_timing.",
     schema({"project": P, "file": {"type": "string", "description": "Full path of the image file"}, "track": T,
             "start_s": {"type": "number"}, "duration_s": {"type": "number"}}, ["project", "file"]), t_add_image),
    ("filmora_set_transition", "Edit the transition after a clip: change duration_s, remove it, copy one from another cut (copy_from), or apply one from the catalog by name.",
     schema({"project": P, "track": T, "clip": C, "duration_s": {"type": "number"}, "remove": {"type": "boolean"},
             "name": {"type": "string"},
             "copy_from": {"type": "object", "properties": {"track": T, "clip": C}, "required": ["track", "clip"]}},
            ["project", "track", "clip"]), t_transition),
    ("filmora_add_item", "Add one of Filmora's own library items from the catalog by name: a title style, effect, filter, element/sticker or stock music. Goes on a free overlay track (a new track is made if needed) at start_s for duration_s. For titles, text sets the wording. Effects and filters change every track below them for their duration.",
     schema({"project": P, "name": {"type": "string", "description": "Item name from filmora_list_catalog"}, "start_s": {"type": "number"},
             "duration_s": {"type": "number"}, "track": T, "text": {"type": "string"},
             "role": {"type": "string", "enum": ["caption", "hook", "quote"], "description": "With text: which size and height of the house style to use. Default caption."}},
            ["project", "name"]), t_add_item),
    ("filmora_set_audio", "Set a clip's volume in dB (0 = as recorded, -6 = half as loud, -20 = quiet background) and Filmora's AI denoise strength (0-100, 0 = off). Works on an audio clip or on a video clip's own sound.",
     schema({"project": P, "track": T, "clip": C, "volume_db": {"type": "number"}, "denoise": {"type": "number"}},
            ["project", "track", "clip"]), t_set_audio),
    ("filmora_set_look", "Set the fixed size, place, rotation, opacity and blend mode of a video, image or title clip. scale is percent (100 = unchanged); pos_x and pos_y run 0-1 across the canvas with 0.5 the centre; rotation is degrees; opacity 0-100; blend_mode is a Filmora blend name such as Multiply, or Normal.",
     schema({"project": P, "track": T, "clip": C, "scale": {"type": "number"}, "pos_x": {"type": "number"},
             "pos_y": {"type": "number"}, "rotation": {"type": "number"}, "opacity": {"type": "number"},
             "blend_mode": {"type": "string"}}, ["project", "track", "clip"]), t_set_look),
    ("filmora_set_keyframes", "Animate one property of a video, image or title clip with keyframes: a slow zoom, a pan, a spin or a fade. points is a list of [seconds from the clip's start, value]; the value moves in a straight line between points. Example slow zoom on a 5 s clip: property scale, points [[0,100],[5,115]]. clear=true removes the animation.",
     schema({"project": P, "track": T, "clip": C,
             "property": {"type": "string", "enum": ["scale", "pos_x", "pos_y", "rotation", "opacity"]},
             "points": {"type": "array", "items": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2}},
             "clear": {"type": "boolean"}}, ["project", "track", "clip", "property"]), t_keyframes),
    ("filmora_add_audio_effect", "Put one of Filmora's audio effects from the catalog (for example a reverb: Lobby, Big Room) on a clip's sound. level is the effect's strength as Filmora shows it (1-10). remove=true takes every audio effect off the clip.",
     schema({"project": P, "track": T, "clip": C, "name": {"type": "string"}, "level": {"type": "integer"},
             "remove": {"type": "boolean"}}, ["project", "track", "clip"]), t_audio_effect),
    ("filmora_set_animation", "Give a video, image or title clip one of Filmora's motion animations from the catalog by name (for example Wham! (in)). remove=true takes animations off the clip.",
     schema({"project": P, "track": T, "clip": C, "name": {"type": "string"}, "remove": {"type": "boolean"}},
            ["project", "track", "clip"]), t_animation),
    ("filmora_harvest_catalog", "Save every Filmora library item (titles, effects, filters, elements, stock music), transition, audio effect and motion animation used in a hand-made project into the catalog, so they can be added to other projects by name.",
     {"type": "object", "properties": {"project": P}, "required": ["project"]}, t_harvest),
    ("filmora_list_catalog", "List the transitions, Filmora library items, audio effects and motion animations that can be added by name.",
     {"type": "object", "properties": {}}, t_catalog),
]
HANDLERS = {name: fn for name, _, _, fn in TOOLS}


def handle(msg):
    method, mid = msg.get("method"), msg.get("id")
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": msg.get("params", {}).get("protocolVersion", "2024-11-05"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "filmora", "version": VERSION},
            "instructions": "Edits Filmora .wfp project files. Filmora must be closed during edits. "
                            "Call filmora_inspect first. Every save makes a backup in _wfp_backups."}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": [
            {"name": n, "description": d, "inputSchema": s} for n, d, s, _ in TOOLS]}}
    if method == "tools/call":
        params = msg.get("params", {})
        fn = HANDLERS.get(params.get("name"))
        if fn is None:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "Unknown tool"}}
        try:
            out = fn(params.get("arguments") or {})
            return {"jsonrpc": "2.0", "id": mid, "result": {
                "content": [{"type": "text", "text": json.dumps(out, indent=1, ensure_ascii=False)}]}}
        except (fw.WfpError, KeyError, OSError, ValueError) as e:
            text = "Missing argument: %s" % e if isinstance(e, KeyError) else str(e)
            return {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": text}], "isError": True}}
    if mid is not None:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "Method not found"}}
    return None


def main():
    if "--help" in sys.argv or "-h" in sys.argv:
        print(__doc__)
        print("Tools: " + ", ".join(t[0] for t in TOOLS))
        print("Catalog: %s" % CATALOG)
        return
    if "--version" in sys.argv:
        print(VERSION)
        return
    stdin = open(sys.stdin.fileno(), "r", encoding="utf-8", newline="\n", closefd=False)
    stdout = open(sys.stdout.fileno(), "w", encoding="utf-8", newline="\n", closefd=False)
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            reply = handle(json.loads(line))
        except Exception as e:  # never die on a bad message
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(e)}}
        if reply is not None:
            stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            stdout.flush()


if __name__ == "__main__":
    main()
