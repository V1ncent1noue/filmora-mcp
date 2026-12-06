"""Read and edit Wondershare Filmora project files (.wfp).

Decoded on Filmora 16.0.16 (timeline serializationVersion 28). Standard library only.

A .wfp is a ZIP. Inside:
  ProjectFolder/project_info.json                  project settings and total duration
  ProjectFolder/Medias/medias_info.json            media library (has duplicate JSON keys: edit as text)
  ProjectFolder/Medias/{timeline id}/timeline.wesproj   the timeline, compact JSON with sorted keys
  ProjectFolder/Medias/{timeline id}/extra.json    map of clip GUID -> media id
Times are in units of 100 ns (10,000,000 per second).
"""
import base64
import copy
import datetime
import json
import os
import re
import shutil
import struct
import subprocess
import uuid
import zipfile
import zlib
import hashlib
import time

TICKS = 10_000_000
SUPPORTED_SERIALIZATION = {"28"}

TRACK_VIDEO, TRACK_AUDIO = 1, 2
CLIP_VIDEO, CLIP_AUDIO, CLIP_TEXT, CLIP_TITLE, CLIP_EFFECT = 1, 2, 4, 7, 8

UD_GUID, UD_MEDIA_ID, UD_NAME, UD_RESOURCE = 3, 10, 50, 12
UD_ANIM_IN, UD_ANIM_OUT = 13011, 13012   # motion animation names (13012 is a guess: only "in" was seen)


class WfpError(Exception):
    pass


def to_ticks(seconds):
    return int(round(float(seconds) * TICKS))


def to_seconds(ticks):
    return round(ticks / TICKS, 4)


def new_uid():
    return str(uuid.uuid4())


def new_guid():
    p = str(uuid.uuid4()).upper().split("-")
    p[2] = p[2].lower()
    return "{" + "-".join(p) + "}"


# ---------- userData helpers (list of {key, data(base64), size}) ----------

def ud_get(owner, key):
    for item in owner.get("userData", []):
        if item["key"] == key:
            return base64.b64decode(item["data"])
    return None


def ud_text(owner, key):
    raw = ud_get(owner, key)
    return None if raw is None else raw.rstrip(b"\0").decode("utf-8", "replace")


def ud_set(owner, key, raw):
    """Set a userData value, keeping the padded length Filmora used when the size allows."""
    for item in owner.setdefault("userData", []):
        if item["key"] == key:
            old = item["size"]
            if len(raw) < old and base64.b64decode(item["data"]).endswith(b"\0"):
                raw = raw + b"\0" * (old - len(raw))
            item["data"] = base64.b64encode(raw).decode("ascii")
            item["size"] = len(raw)
            return
    owner["userData"].append({"data": base64.b64encode(raw).decode("ascii"), "key": key, "size": len(raw)})


def filmora_running():
    if os.name != "nt":
        return False
    try:
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=15).stdout
    except Exception:
        return False
    for line in out.splitlines():
        exe = line.split(",")[0].strip('"').lower()
        # the tray helper (FilmoraTray.exe) and updaters do not hold the project open
        if "filmora" in exe and not any(h in exe for h in ("tray", "update", "helper", "service", "setup")):
            return True
    return False


class Project:
    def __init__(self, path):
        self.path = os.path.abspath(path)
        if not zipfile.is_zipfile(self.path):
            raise WfpError("Not a Filmora .wfp file (not a ZIP): %s" % self.path)
        self.entries = []  # [ZipInfo, bytes], in the original order
        with zipfile.ZipFile(self.path) as z:
            for info in z.infolist():
                self.entries.append([info, z.read(info.filename)])
        self.info_name = "ProjectFolder/project_info.json"
        self.info_text = self._read(self.info_name).decode("utf-8")
        info = json.loads(self.info_text)
        self.editor_version = info.get("project_editor_modify_version", "")
        self.timeline_media_id = info["timeline_mediaId"]
        base = "ProjectFolder/Medias/%s/" % self.timeline_media_id
        self.tl_name = base + "timeline.wesproj"
        self.extra_name = base + "extra.json"
        self.medias_name = "ProjectFolder/Medias/medias_info.json"
        raw = self._read(self.tl_name).decode("utf-8")
        self.doc = json.loads(raw)
        if json.dumps(self.doc, separators=(",", ":"), ensure_ascii=False) != raw:
            raise WfpError("This timeline does not survive a read/write round trip. "
                           "The Filmora format has probably changed; not editing it.")
        self.version_warning = None
        if self.doc.get("serializationVersion") not in SUPPORTED_SERIALIZATION:
            self.version_warning = ("Timeline format version %r was not decoded yet (known: %s). "
                                    "Edits may not load." % (self.doc.get("serializationVersion"),
                                                             ", ".join(sorted(SUPPORTED_SERIALIZATION))))
        self.extra = json.loads(self._read(self.extra_name).decode("utf-8"))

    # ---------- zip plumbing ----------
    def _read(self, name):
        for info, data in self.entries:
            if info.filename == name:
                return data
        raise WfpError("Missing %s inside the project file" % name)

    def _write(self, name, data):
        for entry in self.entries:
            if entry[0].filename == name:
                entry[1] = data
                return
        raise WfpError("Missing %s inside the project file" % name)

    # ---------- structure ----------
    @property
    def main(self):
        cur = self.doc.get("currentTimelineId", 0)
        for t in self.doc["timelineInfos"]:
            if t["timelineId"] == cur:
                return t
        return self.doc["timelineInfos"][0]

    def sub_timeline(self, timeline_id):
        for t in self.doc["timelineInfos"]:
            if t["timelineId"] == timeline_id:
                return t
        raise WfpError("Nested timeline %s not found" % timeline_id)

    def tracks(self):
        return self.main["trackInfos"]

    def track(self, index):
        tracks = self.tracks()
        if not 0 <= index < len(tracks):
            raise WfpError("Track %s does not exist (tracks are 0..%d)" % (index, len(tracks) - 1))
        return tracks[index]

    def clip(self, track, index):
        clips = self.track(track)["clipList"]
        if not 0 <= index < len(clips):
            raise WfpError("Track %s has no clip %s (it has %d clips)" % (track, index, len(clips)))
        return clips[index]

    def duration(self):
        end = 0
        for tr in self.tracks():
            for c in tr["clipList"]:
                end = max(end, c["tlEnd"])
        return end

    def linked(self, track, index):
        """Clips in other tracks that belong to the same piece of media (a video clip and its audio)."""
        c = self.clip(track, index)
        guid = ud_text(c, UD_GUID)
        found = []
        if not guid or c["type"] not in (CLIP_VIDEO, CLIP_AUDIO):
            return found
        for ti, tr in enumerate(self.tracks()):
            for ci, other in enumerate(tr["clipList"]):
                if other is not c and ud_text(other, UD_GUID) == guid:
                    found.append((ti, ci))
        return found

    # ---------- describe ----------
    def describe(self):
        m = self.main
        out = {
            "file": self.path,
            "filmora_version": self.editor_version,
            "canvas": "%dx%d" % (m["resolutionWidth"], m["resolutionHeight"]),
            "fps": m["frameRate"]["num"] / m["frameRate"]["den"],
            "duration_s": to_seconds(self.duration()),
            "media": [r["filename"].replace("file:/", "", 1) for r in self.doc.get("resources", [])],
            "tracks": [],
        }
        if self.version_warning:
            out["warning"] = self.version_warning
        for ti, tr in enumerate(self.tracks()):
            t = {"track": ti, "kind": "video" if tr["trackType"] == TRACK_VIDEO else "audio", "clips": []}
            for ci, c in enumerate(tr["clipList"]):
                d = {"clip": ci,
                     "type": {CLIP_VIDEO: "video", CLIP_AUDIO: "audio", CLIP_TITLE: "title", CLIP_TEXT: "text", CLIP_EFFECT: "effect"}.get(c["type"], c["type"]),
                     "start_s": to_seconds(c["tlBegin"]), "end_s": to_seconds(c["tlEnd"]),
                     "source_in_s": to_seconds(c["inPoint"]), "source_out_s": to_seconds(c["outPoint"])}
                name = ud_text(c, UD_NAME) or (ud_text(c, UD_MEDIA_ID) if c["type"] == CLIP_EFFECT else None)
                if name:
                    d["name"] = name
                if "filename" in c:
                    d["file"] = c["filename"].replace("file:/", "", 1)
                if self._is_image(c):
                    d["type"] = "image"
                if c["type"] == CLIP_TITLE:
                    d["texts"] = [self._script(x).get("Text") for x in self._text_clips(c)]
                d.update(self.clip_properties(c))
                tr_after = c.get("postTransition")
                if tr_after:
                    d["transition_after"] = {"name": tr_after.get("display"),
                                             "duration_s": to_seconds(tr_after["tlEnd"] - tr_after["tlBegin"])}
                t["clips"].append(d)
            out["tracks"].append(t)
        return out

    # ---------- titles / text ----------
    def _text_clips(self, title_clip):
        sub = self.sub_timeline(title_clip["timelineId"])
        return [c for tr in sub["trackInfos"] for c in tr["clipList"] if c["type"] == CLIP_TEXT]

    @staticmethod
    def _script(text_clip):
        return json.loads(text_clip["scriptBuf"])

    @staticmethod
    def _set_script(text_clip, script):
        buf = json.dumps(script, separators=(",", ":"), ensure_ascii=False)
        text_clip["scriptBuf"] = buf
        text_clip["scriptBufSize"] = len(buf.encode("utf-8")) + 1

    def set_text(self, track, index, text=None, layer=0, font_size=None, color=None, pos_x=None, pos_y=None, font=None,
                 bold=None, outline=None, outline_color=None, shadow=None, align=None):
        c = self.clip(track, index)
        if c["type"] != CLIP_TITLE:
            raise WfpError("Clip %s on track %s is not a title" % (index, track))
        layers = self._text_clips(c)
        if not 0 <= layer < len(layers):
            raise WfpError("This title has %d text layer(s)" % len(layers))
        tc = layers[layer]
        s = self._script(tc)
        if text is not None:
            s["Text"] = text
            if len(s.get("TextData", [])) == 1:
                s["TextData"][0]["CharData"] = text
            else:
                raise WfpError("This title mixes several styles in one text; only single-style titles are supported")
        basic = s["TextData"][0]["Basic"]
        if font_size is not None:
            for k in ("FontSize", "FontHSize", "FontVSize"):
                basic[k] = float(font_size)
        if font is not None:
            basic["FontName"] = font
        if color is not None:
            basic["TextColor"] = [{"Color": parse_color(color)}]
        td = s["TextData"][0]
        if bold is not None:
            basic["FontBold"] = 1 if bold else 0
        if outline is not None:
            td["Border"]["Enable"] = 1 if outline else 0
            if outline:
                td["Border"]["Size"] = int(outline)
                if outline_color is None:
                    td["Border"]["Color"] = 0
        if outline_color is not None:
            td["Border"]["Color"] = parse_color(outline_color)
        if shadow is not None:
            td["Shadow"]["Enable"] = 1 if shadow else 0
        if align is not None:
            if align not in ("left", "center", "right"):
                raise WfpError("align must be left, center or right")
            s["Layout"]["TextAlign"] = align
        if pos_x is not None:
            s["PosX"] = float(pos_x)
        if pos_y is not None:
            s["PosY"] = float(pos_y)
        self._set_script(tc, s)
        # the transform effect mirrors the position
        for chain in tc.get("effectChainList", []):
            for fx in chain["effectList"]:
                if fx.get("id") == "video/effect/transform":
                    for p in fx.get("paramList", []):
                        if p["name"] == "Position_y" and pos_y is not None:
                            p["fxParam"]["unValue"] = float(pos_y)
                        if p["name"] == "Position_x" and pos_x is not None:
                            p["fxParam"]["unValue"] = float(pos_x)

    # ---------- timing edits ----------
    def _shift_from(self, track_index, from_tick, delta, skip=None):
        """Move every clip (and transition) on one track that starts at or after from_tick."""
        for c in self.track(track_index)["clipList"]:
            if c is skip:
                continue
            if c["tlBegin"] >= from_tick:
                c["tlBegin"] += delta
                c["tlEnd"] += delta
        self._realign_transitions(track_index)

    def _realign_transitions(self, track_index):
        """Keep each transition centred on the cut that follows its clip."""
        clips = self.track(track_index)["clipList"]
        for i, c in enumerate(clips):
            t = c.get("postTransition")
            if not t:
                continue
            if i + 1 >= len(clips) or clips[i + 1]["tlBegin"] != c["tlEnd"]:
                del c["postTransition"]  # no touching neighbour any more
                continue
            half = (t["tlEnd"] - t["tlBegin"]) // 2
            limit = min(c["tlEnd"] - c["tlBegin"], clips[i + 1]["tlEnd"] - clips[i + 1]["tlBegin"])
            half = min(half, limit // 2)
            t["tlBegin"], t["tlEnd"] = c["tlEnd"] - half, c["tlEnd"] + half

    def _set_source_range(self, c, in_t, out_t):
        c["inPoint"], c["outPoint"] = in_t, out_t
        sp = c.get("speed")
        if sp is not None:
            sp["offset"] = round(in_t / TICKS, 7)
            sp["offsetEnd"] = round(out_t / TICKS, 7)

    def _media_length(self, c):
        for r in self.doc.get("resources", []):
            if r.get("sourceUuid") == c.get("sourceUuid"):
                streams = r.get("vidStreamInfo") if c["type"] == CLIP_VIDEO else r.get("audStreamInfo")
                if c["type"] == CLIP_VIDEO and streams:
                    return streams[0]["streamLength"]
                return r["mediaLength"]
        return None

    def trim_clip(self, track, index, source_in_s=None, source_out_s=None, ripple=True):
        targets = [(track, index)] + self.linked(track, index)
        first = self.clip(track, index)
        if first["type"] not in (CLIP_VIDEO, CLIP_AUDIO) or self._is_image(first):
            raise WfpError("Only video and audio clips can be trimmed; use set_clip_timing for titles and images")
        in_t = first["inPoint"] if source_in_s is None else to_ticks(source_in_s)
        out_t = first["outPoint"] if source_out_s is None else to_ticks(source_out_s)
        length = self._media_length(first)
        if length is not None:
            out_t = min(out_t, length)
        if not 0 <= in_t < out_t:
            raise WfpError("Trim range is empty or negative")
        for ti, ci in targets:
            c = self.clip(ti, ci)
            old_end = c["tlEnd"]
            self._set_source_range(c, in_t, out_t)
            c["tlEnd"] = c["tlBegin"] + (out_t - in_t)
            delta = c["tlEnd"] - old_end
            if ripple and delta:
                self._shift_from(ti, old_end, delta, skip=c)
            else:
                self._realign_transitions(ti)
        self._check_overlaps()

    def set_clip_timing(self, track, index, start_s=None, end_s=None):
        """Move a clip, or stretch a title, to an exact place on the timeline. No ripple."""
        targets = [(track, index)] + self.linked(track, index)
        for ti, ci in targets:
            c = self.clip(ti, ci)
            length = c["tlEnd"] - c["tlBegin"]
            begin = c["tlBegin"] if start_s is None else to_ticks(start_s)
            if c["type"] == CLIP_TITLE:
                end = (begin + length) if end_s is None else to_ticks(end_s)
                if end <= begin:
                    raise WfpError("End must be after start")
                self._resize_title(c, end - begin)
            elif self._is_image(c) or c["type"] == CLIP_EFFECT:
                end = (begin + length) if end_s is None else to_ticks(end_s)
                if end <= begin:
                    raise WfpError("End must be after start")
                c["outPoint"] = c["inPoint"] + (end - begin)
                if "speed" in c:
                    c["speed"]["offsetEnd"] = round(c["outPoint"] / TICKS, 7)
            else:
                if end_s is not None and to_ticks(end_s) - begin != length:
                    raise WfpError("To change the length of a video or audio clip use trim_clip")
                end = begin + length
            c["tlBegin"], c["tlEnd"] = begin, end
            self.track(ti)["clipList"].sort(key=lambda x: x["tlBegin"])
            self._realign_transitions(ti)
        self._check_overlaps()

    def _resize_title(self, title, new_len):
        old_len = title["tlEnd"] - title["tlBegin"]
        title["inPoint"], title["outPoint"] = 0, new_len
        ratio = new_len / old_len if old_len else 1
        sub = self.sub_timeline(title["timelineId"])
        for tr in sub["trackInfos"]:
            for tc in tr["clipList"]:
                if tc["type"] != CLIP_TEXT:
                    continue
                # text layers keep their relative place inside the title
                tc["tlBegin"] = int(round(tc["tlBegin"] * ratio))
                tc["tlEnd"] = max(tc["tlBegin"] + TICKS // 10, int(round(tc["tlEnd"] * ratio)))
                tc["outPoint"] = tc["inPoint"] + (tc["tlEnd"] - tc["tlBegin"])

    def remove_clip(self, track, index, ripple=True):
        targets = sorted([(track, index)] + self.linked(track, index), key=lambda x: (x[0], -x[1]))
        for ti, ci in targets:
            clips = self.track(ti)["clipList"]
            c = clips[ci]
            length = c["tlEnd"] - c["tlBegin"]
            guid = ud_text(c, UD_GUID)
            if ci > 0:
                clips[ci - 1].pop("postTransition", None)
            del clips[ci]
            if c["type"] == CLIP_TITLE:
                self.doc["timelineInfos"] = [t for t in self.doc["timelineInfos"] if t["timelineId"] != c["timelineId"]]
            if ripple:
                self._shift_from(ti, c["tlEnd"], -length)
            else:
                self._realign_transitions(ti)
            self._forget_guid(guid)
        self._check_overlaps()

    def _forget_guid(self, guid):
        if not guid:
            return
        still_used = any(ud_text(c, UD_GUID) == guid for tr in self.tracks() for c in tr["clipList"])
        if still_used:
            return
        self.extra.get("mediaClipsMapInfo", {}).pop(guid, None)
        self.extra.get("allMarkersInfo", {}).get("beatDetectInfo", {}).pop(guid, None)

    def move_clip(self, track, index, new_index):
        """Reorder clips on a track. The track is re-packed with no gaps from its first clip's start."""
        clips = self.track(track)["clipList"]
        self.clip(track, index)
        if not 0 <= new_index < len(clips):
            raise WfpError("new_index out of range")
        groups = {}
        for ti, ci in [(track, index)] + self.linked(track, index):
            groups[ti] = ci
        for ti, ci in groups.items():
            cl = self.track(ti)["clipList"]
            if len(cl) != len(clips):
                raise WfpError("The linked audio track has a different number of clips; reorder is not safe here")
            origin = cl[0]["tlBegin"]
            for c in cl:
                c.pop("postTransition", None)
            cl.insert(new_index, cl.pop(ci))
            pos = origin
            for c in cl:
                length = c["tlEnd"] - c["tlBegin"]
                c["tlBegin"], c["tlEnd"] = pos, pos + length
                pos += length
        self._check_overlaps()

    def duplicate_clip(self, track, index, start_s=None):
        """Copy a clip (and its linked audio, or a title with its text). Default place: end of the track."""
        guid_map = {}
        new_positions = []
        for ti, ci in [(track, index)] + self.linked(track, index):
            clips = self.track(ti)["clipList"]
            src = clips[ci]
            c = copy.deepcopy(src)
            c.pop("postTransition", None)
            self._fresh_ids(c, guid_map)
            if c["type"] == CLIP_TITLE:
                sub = copy.deepcopy(self.sub_timeline(src["timelineId"]))
                new_id = max(t["timelineId"] for t in self.doc["timelineInfos"]) + 1
                new_id = max(new_id, self.doc.get("serialNumber", 0))
                sub["timelineId"] = new_id
                for key in (11000, 3):
                    if ud_get(sub, key) is not None:
                        ud_set(sub, key, new_guid().encode())
                for b in sub.get("audioBusInfos", []):
                    b["busUid"] = new_uid()
                for tr in sub["trackInfos"]:
                    tr["uuid"] = new_uid()
                    for sc in tr["clipList"]:
                        self._fresh_ids(sc, {})
                self.doc["timelineInfos"].append(sub)
                c["timelineId"] = new_id
                self.doc["serialNumber"] = new_id + 1
            length = c["tlEnd"] - c["tlBegin"]
            begin = to_ticks(start_s) if start_s is not None else max(x["tlEnd"] for x in clips)
            c["tlBegin"], c["tlEnd"] = begin, begin + length
            clips.append(c)
            clips.sort(key=lambda x: x["tlBegin"])
            new_positions.append((ti, clips.index(c)))
            old_guid, new = ud_text(src, UD_GUID), ud_text(c, UD_GUID)
            m = self.extra.get("mediaClipsMapInfo", {})
            if old_guid in m and new not in m:
                m[new] = copy.deepcopy(m[old_guid])
            b = self.extra.get("allMarkersInfo", {}).get("beatDetectInfo", {})
            if old_guid in b and new not in b:
                b[new] = copy.deepcopy(b[old_guid])
        self._check_overlaps()
        return new_positions[0]

    def _fresh_ids(self, clip, guid_map):
        clip["thisUId"] = new_uid()
        old = ud_text(clip, UD_GUID)
        if old:
            guid_map.setdefault(old, new_guid())
            ud_set(clip, UD_GUID, guid_map[old].encode())
        for chain in clip.get("effectChainList", []):
            for fx in chain["effectList"]:
                fx["thisUId"] = new_uid()

    # ---------- new media ----------
    def _template_video(self):
        for ti, tr in enumerate(self.tracks()):
            if tr["trackType"] != TRACK_VIDEO:
                continue
            for ci, c in enumerate(tr["clipList"]):
                if c["type"] == CLIP_VIDEO and "filename" in c:
                    links = self.linked(ti, ci)
                    if links:
                        return (ti, ci), links[0]
        raise WfpError("To add a new clip the project must already hold one video clip with sound "
                       "(it is used as the pattern for the new one).")

    def add_video_clip(self, file_path, start_s=None, source_in_s=None, source_out_s=None,
                       library_entry=True, record_as=None):
        """Add a video file (MP4/MOV with sound) that Filmora has never seen. Default place: end of the track."""
        import mp4probe
        try:
            m = mp4probe.probe(file_path)
        except mp4probe.ProbeError as e:
            raise WfpError(str(e))
        if m["audio"] is None:
            raise WfpError("This video has no sound track; that is not supported yet")
        (vt, vc), (at, ac) = self._template_video()
        tv, ta = self.clip(vt, vc), self.clip(at, ac)
        norm = (record_as or os.path.abspath(file_path)).replace("\\", "/")
        uri = "file:/" + norm
        old_path = tv["filename"].replace("file:/", "", 1)
        stem = os.path.splitext(os.path.basename(norm))[0]
        v, a = m["video"], m["audio"]
        ms = lambda sec: int(round(sec * 1000)) * 10000  # Filmora keeps millisecond precision
        v_len, a_len = ms(v["seconds"]), ms(a["seconds"])

        res = next((r for r in self.doc["resources"] if r["filename"] == uri), None)
        media_id = None
        if res is None:
            src = next(r for r in self.doc["resources"] if r["sourceUuid"] == tv["sourceUuid"])
            res = copy.deepcopy(src)
            h = hashlib.md5(("%s|%d|%d" % (norm.lower(), m["size"], m["mtime"])).encode("utf-8")).hexdigest()
            res["sourceUuid"] = "%s-%s-%s-%s-%s" % (h[:8], h[8:12], h[12:16], h[16:20], h[20:])
            res["filename"] = uri
            stamp = m["mtime"] - (time.localtime(m["mtime"]).tm_gmtoff or 0)
            res["createDate"] = res["modifyDate"] = stamp
            res["mediaLength"] = max(v_len, a_len)
            res["bitRate"] = v["bitrate"] + 128000
            ra = res["audStreamInfo"][0]
            ra.update({"bitRate": 128000, "bytesPerSecond": a["bitrate"] // 8, "channels": a["channels"],
                       "duration": round(a_len / TICKS, 3) + 1e-8, "sampleRate": a["sample_rate"], "streamLength": a_len})
            rv = res["vidStreamInfo"][0]
            rv.update({"bitRate": v["bitrate"], "frameRate": {"den": v["fps_den"], "num": v["fps_num"]},
                       "height": v["height"], "width": v["width"], "xRatio": v["width"], "yRatio": v["height"],
                       "maxFrameRate": {"den": 1000, "num": int(round(1000 * v["fps_num"] / v["fps_den"]))},
                       "maxGopSize": v["gop"], "streamLength": v_len, "totalFrames": v["samples"]})
            self.doc["resources"].append(res)
            media_id = new_guid()
            if library_entry:
                with open(file_path, "rb") as f:
                    content_md5 = hashlib.md5(f.read()).hexdigest()
                self._add_library_item(media_id, norm, stem, v_len, stamp, content_md5)
        else:
            for tr in self.tracks():
                for c in tr["clipList"]:
                    if c.get("sourceUuid") == res["sourceUuid"] and ud_text(c, UD_MEDIA_ID):
                        media_id = ud_text(c, UD_MEDIA_ID)
            if media_id is None:   # the resource is known but no clip on the timeline uses it any more
                lib = self._read(self.medias_name).decode("utf-8")
                mm = re.search(r'"download_url":%s,"id":("[^"]+")' % re.escape(json.dumps(norm, ensure_ascii=False)), lib)
                if mm:
                    media_id = json.loads(mm.group(1))
                else:
                    media_id = new_guid()
            v_len = res["vidStreamInfo"][0]["streamLength"]
        in_t = 0 if source_in_s is None else to_ticks(source_in_s)
        out_t = v_len if source_out_s is None else min(to_ticks(source_out_s), v_len)
        if not 0 <= in_t < out_t:
            raise WfpError("Source range is empty")
        guid = new_guid()
        placed = None
        for ti, tmpl in ((vt, tv), (at, ta)):
            clips = self.track(ti)["clipList"]
            c = copy.deepcopy(tmpl)
            c.pop("postTransition", None)
            c["thisUId"] = new_uid()
            for chain in c.get("effectChainList", []):
                for fx in chain["effectList"]:
                    fx["thisUId"] = new_uid()
            c["filename"], c["sourceUuid"] = uri, res["sourceUuid"]
            self._set_source_range(c, in_t, out_t)
            total = repr(float(v_len / TICKS))
            c["speed"]["speedParam"] = re.sub(r'(\{"_time": )[0-9.]+(,"Interpolation": \d+,"_value": [0-9.]+\}\],)',
                                              lambda mm: mm.group(1) + total + mm.group(2), c["speed"]["speedParam"])
            c["speed"]["speedParam"] = re.sub(r'("_totalTime": )[0-9.]+', lambda mm: mm.group(1) + total, c["speed"]["speedParam"])
            ud_set(c, UD_GUID, guid.encode())
            ud_set(c, UD_MEDIA_ID, media_id.encode())
            if ud_get(c, UD_NAME) is not None:
                ud_set(c, UD_NAME, stem.encode("utf-8"))
            for key in (73, 74):
                raw = ud_get(c, key)
                if raw is not None:
                    ud_set(c, key, raw.decode("utf-8").replace(old_path, norm).encode("utf-8"))
            begin = to_ticks(start_s) if start_s is not None else max([x["tlEnd"] for x in clips] or [0])
            c["tlBegin"], c["tlEnd"] = begin, begin + (out_t - in_t)
            clips.append(c)
            clips.sort(key=lambda x: x["tlBegin"])
            if placed is None:
                placed = (ti, clips.index(c))
        self.extra.setdefault("mediaClipsMapInfo", {})[guid] = {"mediaId": media_id, "subClips": {}}
        self.extra.setdefault("allMarkersInfo", {}).setdefault("beatDetectInfo", {})[guid] = {"algorithmType": 0, "level": 0}
        self._check_overlaps()
        return placed

    def _templates(self):
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates.json")
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    def _frame_ceil(self, ticks):
        """Round a length up to a whole frame of this project, as Filmora does for audio clips."""
        fr = self.main["frameRate"]
        frames = -(-ticks * fr["num"] // (TICKS * fr["den"]))
        return int(round(frames * TICKS * fr["den"] / fr["num"]))

    def _pick_track(self, track, want_type, standalone_audio=False):
        if track is not None:
            tr = self.track(track)
            if tr["trackType"] != want_type:
                raise WfpError("Track %s is not %s track" % (track, "a video" if want_type == TRACK_VIDEO else "an audio"))
            return track
        for ti, tr in enumerate(self.tracks()):
            if tr["trackType"] != want_type:
                continue
            if standalone_audio and any(u["key"] == 20 for u in tr.get("userData", [])):
                continue  # this audio track belongs to a video track
            return ti
        raise WfpError("No suitable track in this project")

    def _new_resource(self, tmpl, uri, norm, file_path):
        st = os.stat(file_path)
        res = copy.deepcopy(tmpl)
        h = hashlib.md5(("%s|%d|%d" % (norm.lower(), st.st_size, int(st.st_mtime))).encode("utf-8")).hexdigest()
        res["sourceUuid"] = "%s-%s-%s-%s-%s" % (h[:8], h[8:12], h[12:16], h[16:20], h[20:])
        res["filename"] = uri
        return res, int(st.st_mtime) - (time.localtime(st.st_mtime).tm_gmtoff or 0)

    def _place(self, c, track, start_s, length, guid, media_id, stem, old_path, norm):
        clips = self.track(track)["clipList"]
        c["thisUId"] = new_uid()
        for chain in c.get("effectChainList", []):
            for fx in chain["effectList"]:
                fx["thisUId"] = new_uid()
        ud_set(c, UD_GUID, guid.encode())
        ud_set(c, UD_MEDIA_ID, media_id.encode())
        if ud_get(c, UD_NAME) is not None:
            ud_set(c, UD_NAME, stem.encode("utf-8"))
        for key in (73, 74):
            raw = ud_get(c, key)
            if raw is not None:
                ud_set(c, key, raw.decode("utf-8").replace(old_path, norm).encode("utf-8"))
        begin = to_ticks(start_s) if start_s is not None else max([x["tlEnd"] for x in clips] or [0])
        c["tlBegin"], c["tlEnd"] = begin, begin + length
        clips.append(c)
        clips.sort(key=lambda x: x["tlBegin"])
        self.extra.setdefault("mediaClipsMapInfo", {})[guid] = {"mediaId": media_id, "subClips": {}}
        self.extra.setdefault("allMarkersInfo", {}).setdefault("beatDetectInfo", {})[guid] = {"algorithmType": 0, "level": 0}
        self._check_overlaps()
        return track, self.track(track)["clipList"].index(c)

    def _existing(self, uri):
        res = next((r for r in self.doc["resources"] if r["filename"] == uri), None)
        media_id = None
        if res is not None:
            for t in self.doc["timelineInfos"]:
                for tr in t["trackInfos"]:
                    for c in tr["clipList"]:
                        if c.get("sourceUuid") == res["sourceUuid"] and ud_text(c, UD_MEDIA_ID):
                            media_id = ud_text(c, UD_MEDIA_ID)
        return res, media_id

    @staticmethod
    def _file_md5(path):
        h = hashlib.md5()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()

    def add_audio_clip(self, file_path, start_s=None, track=None, source_in_s=None, source_out_s=None, record_as=None):
        """Add a WAV or MP3 (voice-over, music). Default: the stand-alone audio track, at start_s or its end."""
        import mediaprobe
        try:
            m = mediaprobe.probe(file_path)
        except mediaprobe.ProbeError as e:
            raise WfpError(str(e))
        if m["kind"] != "audio":
            raise WfpError("Not an audio file")
        t = self._templates()["audio"]
        norm = (record_as or os.path.abspath(file_path)).replace("\\", "/")
        uri, stem = "file:/" + norm, os.path.splitext(os.path.basename(norm))[0]
        length = int(m["seconds"] * 100) * 100000  # Filmora keeps 10 ms steps for audio length
        res, media_id = self._existing(uri)
        if res is None:
            res, stamp = self._new_resource(t["resource"], uri, norm, file_path)
            res["createDate"] = res["modifyDate"] = stamp
            res["mediaLength"], res["bitRate"], res["fourCC"] = length, m["bitrate"], m["container_fourcc"]
            res["audStreamInfo"][0].update({
                "bitDepth": m["bits"], "bitRate": m["bitrate"], "bytesPerSecond": m["bytes_per_second"],
                "channels": m["channels"], "description": m["description"], "duration": round(length / TICKS, 2) + 1e-8,
                "fourCC": m["codec_fourcc"], "sampleRate": m["sample_rate"], "streamLength": length})
            self.doc["resources"].append(res)
            media_id = new_guid()
            self._add_library_item(media_id, norm, stem, length, stamp, self._file_md5(file_path), media_type=4)
        else:
            length = res["mediaLength"]
        if media_id is None:
            media_id = new_guid()
        total = self._frame_ceil(length)
        in_t = 0 if source_in_s is None else to_ticks(source_in_s)
        out_t = total if source_out_s is None else min(to_ticks(source_out_s), total)
        if not 0 <= in_t < out_t:
            raise WfpError("Source range is empty")
        c = copy.deepcopy(t["clip"])
        c["filename"], c["sourceUuid"] = uri, res["sourceUuid"]
        c["inPoint"], c["outPoint"] = in_t, out_t
        c["speed"]["offset"] = round(in_t / TICKS, 7)
        c["speed"]["offsetEnd"] = round(min(out_t, length) / TICKS, 7)
        tt = "%.8f" % (total / TICKS)
        sp = re.sub(r'(\{"_time": )[0-9.]+(,"Interpolation": \d+,"_value": [0-9.]+\}\],)', lambda mm: mm.group(1) + tt + mm.group(2), c["speed"]["speedParam"])
        c["speed"]["speedParam"] = re.sub(r'("_totalTime": )[0-9.]+', lambda mm: mm.group(1) + tt, sp)
        ti = self._pick_track(track, TRACK_AUDIO, standalone_audio=True)
        old = t["clip"]["filename"].replace("file:/", "", 1)
        return self._place(c, ti, start_s, out_t - in_t, new_guid(), media_id, stem, old, norm)

    def add_image_clip(self, file_path, start_s=None, duration_s=5.0, track=None, record_as=None):
        """Add a PNG or JPG as a still on a video track for duration_s seconds."""
        import mediaprobe
        try:
            m = mediaprobe.probe(file_path)
        except mediaprobe.ProbeError as e:
            raise WfpError(str(e))
        if m["kind"] != "image":
            raise WfpError("Not an image file")
        t = self._templates()["image"]
        norm = (record_as or os.path.abspath(file_path)).replace("\\", "/")
        uri, stem = "file:/" + norm, os.path.splitext(os.path.basename(norm))[0]
        res, media_id = self._existing(uri)
        if res is None:
            res, _ = self._new_resource(t["resource"], uri, norm, file_path)
            res["fourCC"] = m["fourcc"]
            fr = self.main["frameRate"]
            res["vidStreamInfo"][0].update({"frameRate": dict(fr), "maxFrameRate": dict(fr), "height": m["height"],
                                            "width": m["width"], "xRatio": m["width"], "yRatio": m["height"]})
            self.doc["resources"].append(res)
            media_id = new_guid()
            self._add_library_item(media_id, norm, stem, 50000000, 0, self._file_md5(file_path), media_type=16, stream_idx=-1)
        if media_id is None:
            media_id = new_guid()
        length = to_ticks(duration_s)
        if length <= 0:
            raise WfpError("duration_s must be more than 0")
        c = copy.deepcopy(t["clip"])
        c["filename"], c["sourceUuid"] = uri, res["sourceUuid"]
        c["outPoint"] = c["inPoint"] + length
        c["speed"]["offsetEnd"] = round(c["outPoint"] / TICKS, 7)
        ti = self._pick_track(track, TRACK_VIDEO)
        old = t["clip"]["filename"].replace("file:/", "", 1)
        return self._place(c, ti, start_s, length, new_guid(), media_id, stem, old, norm)

    def _is_image(self, c):
        return c["type"] == CLIP_VIDEO and any(
            r.get("sourceUuid") == c.get("sourceUuid") and r.get("streamType") == 5 for r in self.doc.get("resources", []))

    def _add_library_item(self, media_id, path, name, length, stamp, content_md5, media_type=8, stream_idx=0):
        text = self._read(self.medias_name).decode("utf-8")
        item = {"download_url": path, "id": media_id, "media_type": media_type, "media_length": length, "create_time": stamp,
                "name": name, "mediaCreationInfo": "{\"creationType\":0}", "import_time": int(time.time()),
                "src_md5": content_md5, "is_panorama_video": False, "stream_idx": stream_idx,
                "mark_info_list": [{"mark_in": -1, "mark_out": -1}], "scence_info": []}
        entry = json.dumps(media_id) + ":" + json.dumps(item, separators=(",", ":"), ensure_ascii=False)
        a = text.find('"Folder":{')
        b = text.find('"media_item":"', a) if a >= 0 else -1
        c = text.find('"media_items":{')
        if a < 0 or b < 0 or c < 0:
            raise WfpError("Unexpected media library layout; not adding the file")
        text = text[:c + 15] + entry + "," + text[c + 15:]
        text = text[:b] + '"media_item":%s,' % json.dumps(media_id) + text[b:]
        self._write(self.medias_name, text.encode("utf-8"))

    # ---------- catalog of Filmora's own items (titles, effects, filters, elements, stock music) ----------
    def _collect(self, clip, timelines, uuids):
        for k in ("sourceUuid", "alphaVideoUuid"):
            if clip.get(k):
                uuids.add(clip[k])
        if "timelineId" in clip:
            sub = self.sub_timeline(clip["timelineId"])
            timelines.append(copy.deepcopy(sub))
            for tr in sub["trackInfos"]:
                for c in tr["clipList"]:
                    self._collect(c, timelines, uuids)

    def harvest_items(self):
        """Every clip that came from Filmora's own library, packed so it can be re-used in other projects."""
        items = {}
        for tr in self.tracks():
            for c in tr["clipList"]:
                media_id = ud_text(c, UD_MEDIA_ID) or ""
                if not media_id or media_id.startswith("{"):
                    continue
                kind = {CLIP_TITLE: "title", CLIP_EFFECT: "effect", CLIP_AUDIO: "music"}.get(c["type"], "element")
                timelines, uuids = [], set()
                self._collect(c, timelines, uuids)
                clip = copy.deepcopy(c)
                clip.pop("postTransition", None)
                name = ud_text(c, UD_NAME) or media_id.replace("_", " ")
                items[name] = {"kind": kind, "media_id": media_id, "clip": clip, "timelines": timelines,
                               "resources": [copy.deepcopy(r) for r in self.doc["resources"] if r["sourceUuid"] in uuids],
                               "length": c["tlEnd"] - c["tlBegin"]}
        return items

    def _import_timelines(self, clip, pool):
        """Give a copied title its own nested timeline(s) with fresh ids."""
        if "timelineId" not in clip:
            return
        sub = copy.deepcopy(next(t for t in pool if t["timelineId"] == clip["timelineId"]))
        new_id = max(max(t["timelineId"] for t in self.doc["timelineInfos"]) + 1, self.doc.get("serialNumber", 0))
        sub["timelineId"] = clip["timelineId"] = new_id
        self.doc["serialNumber"] = new_id + 1
        for key in (11000, 3):
            if ud_get(sub, key) is not None:
                ud_set(sub, key, new_guid().encode())
        for b in sub.get("audioBusInfos", []):
            b["busUid"] = new_uid()
        self.doc["timelineInfos"].append(sub)
        for tr in sub["trackInfos"]:
            tr["uuid"] = new_uid()
            for sc in tr["clipList"]:
                self._fresh_ids(sc, {})
                self._import_timelines(sc, pool)

    def _new_overlay_track(self):
        """Add an empty video track (with its paired audio track) on top, the way Filmora lays them out."""
        tags = [tr.get("trackTag", 0) for tr in self.tracks()]
        tag = max(tags) + 1
        if tag % 2 == 0:
            tag += 1
        bus = self.main["audioBusInfos"][0]["busUid"]
        b4 = lambda n: base64.b64encode(struct.pack("<I", n)).decode("ascii")
        self.tracks().append({"busUuids": [bus], "clipList": [], "trackTag": tag, "trackType": TRACK_AUDIO,
                              "userData": [{"data": b4(tag + 1), "key": 20, "size": 4}], "uuid": new_uid()})
        self.tracks().append({"clipList": [], "trackTag": tag + 1, "trackType": TRACK_VIDEO,
                              "userData": [{"data": b4(1), "key": 21, "size": 4}, {"data": b4(0x20), "key": 12000, "size": 4}],
                              "uuid": new_uid()})
        return len(self.tracks()) - 1

    def _free_track(self, want_type, begin, end, overlay):
        for ti, tr in enumerate(self.tracks()):
            if tr["trackType"] != want_type:
                continue
            ud = {u["key"] for u in tr.get("userData", [])}
            if want_type == TRACK_VIDEO and overlay and 14 in ud:
                continue  # the main video track
            if want_type == TRACK_AUDIO and 20 in ud:
                continue
            if all(c["tlEnd"] <= begin or c["tlBegin"] >= end for c in tr["clipList"]):
                return ti
        if want_type == TRACK_VIDEO:
            return self._new_overlay_track()
        raise WfpError("The stand-alone audio track is busy at that time; pass track= for another audio track")

    def add_catalog_item(self, item, start_s=0.0, duration_s=None, track=None, text=None):
        c = copy.deepcopy(item["clip"])
        kind = item["kind"]
        length = item["length"] if duration_s is None else to_ticks(duration_s)
        begin = to_ticks(start_s)
        want = TRACK_AUDIO if kind == "music" else TRACK_VIDEO
        if track is None:
            track = self._free_track(want, begin, begin + length, overlay=True)
        elif self.track(track)["trackType"] != want:
            raise WfpError("Track %s is the wrong kind for this item" % track)
        have = {r["sourceUuid"] for r in self.doc["resources"]}
        for r in item["resources"]:
            if r["sourceUuid"] not in have:
                self.doc["resources"].append(copy.deepcopy(r))
        self._fresh_ids(c, {})
        self._import_timelines(c, item["timelines"])
        if kind == "title":
            c["tlBegin"], c["tlEnd"] = 0, item["length"]
            if length != item["length"]:
                self._resize_title(c, length)
        elif kind == "effect":
            c["outPoint"] = c["inPoint"] + length
        else:
            limit = c["outPoint"] - c["inPoint"]
            length = min(length, limit)
            self._set_source_range(c, c["inPoint"], c["inPoint"] + length)
        c["tlBegin"], c["tlEnd"] = begin, begin + length
        clips = self.track(track)["clipList"]
        clips.append(c)
        clips.sort(key=lambda x: x["tlBegin"])
        guid = ud_text(c, UD_GUID)
        self.extra.setdefault("mediaClipsMapInfo", {})[guid] = {"mediaId": item["media_id"], "subClips": {}}
        self.extra.setdefault("allMarkersInfo", {}).setdefault("beatDetectInfo", {})[guid] = {"algorithmType": 0, "level": 0}
        self._check_overlaps()
        ci = self.track(track)["clipList"].index(c)
        if text is not None:
            self.set_text(track, ci, text)
        return track, ci

    # ---------- transitions ----------
    def set_transition(self, track, index, duration_s=None, remove=False, copy_from=None):
        """Edit the transition after clip `index`. copy_from=(track, index) copies an existing one."""
        targets = [(track, index)] + self.linked(track, index)
        for n, (ti, ci) in enumerate(targets):
            clips = self.track(ti)["clipList"]
            c = clips[ci]
            if remove:
                c.pop("postTransition", None)
                continue
            if ci + 1 >= len(clips) or clips[ci + 1]["tlBegin"] != c["tlEnd"]:
                raise WfpError("There is no clip directly after clip %s on track %s" % (ci, ti))
            if "postTransition" not in c:
                src = None
                if copy_from is not None:
                    src_targets = [tuple(copy_from)] + self.linked(*copy_from)
                    for sti, sci in src_targets:
                        if self.track(sti)["trackType"] == self.track(ti)["trackType"]:
                            src = self.clip(sti, sci).get("postTransition")
                if src is None:
                    if n == 0:
                        raise WfpError("No transition here yet. Pass copy_from with the track and clip of an "
                                       "existing transition, or pass name= for one in the catalog")
                    continue
                t = copy.deepcopy(src)
                t["thisUId"] = new_uid()
                c["postTransition"] = t
            t = c["postTransition"]
            dur = (t["tlEnd"] - t["tlBegin"]) if duration_s is None else to_ticks(duration_s)
            t["tlBegin"], t["tlEnd"] = c["tlEnd"] - dur // 2, c["tlEnd"] + dur // 2
            self._realign_transitions(ti)

    def harvest_transitions(self):
        found = {}
        for tr in self.tracks():
            for c in tr["clipList"]:
                t = c.get("postTransition")
                if t:
                    kind = "video" if tr["trackType"] == TRACK_VIDEO else "audio"
                    found["%s:%s" % (kind, t.get("display"))] = copy.deepcopy(t)
        return found

    def apply_catalog_transition(self, track, index, entry_video, entry_audio, duration_s):
        for ti, ci in [(track, index)] + self.linked(track, index):
            clips = self.track(ti)["clipList"]
            c = clips[ci]
            if ci + 1 >= len(clips) or clips[ci + 1]["tlBegin"] != c["tlEnd"]:
                raise WfpError("There is no clip directly after clip %s on track %s" % (ci, ti))
            entry = entry_video if self.track(ti)["trackType"] == TRACK_VIDEO else entry_audio
            if entry is None:
                continue
            t = copy.deepcopy(entry)
            t["thisUId"] = new_uid()
            dur = to_ticks(duration_s) if duration_s is not None else t["tlEnd"] - t["tlBegin"]
            t["tlBegin"], t["tlEnd"] = c["tlEnd"] - dur // 2, c["tlEnd"] + dur // 2
            c["postTransition"] = t
            self._realign_transitions(ti)

    # ---------- self check ----------
    # ---------- clip properties: volume, transform, opacity, keyframes, animation ----------
    TRANSFORM_PROPS = {"scale": ("Scale_x", "Scale_y"), "pos_x": ("Position_x",), "pos_y": ("Position_y",),
                       "rotation": ("Rotation",)}
    TRANSFORM_DEFAULTS = [("Scale_y", 3, 100.0), ("Rotation", 3, 0.0), ("BlurSamples", 5, 16), ("Position_y", 3, 0.5),
                          ("ShutterPhase", 3, -90.0), ("Scale_x", 3, 100.0), ("ShutterAngle", 3, 180.0),
                          ("Position_x", 3, 0.5), ("LeftBottom", 3, 0.0), ("RightBottom", 3, 0.0),
                          ("LeftTop", 3, 0.0), ("RightTop", 3, 0.0)]

    @staticmethod
    def _find_fx(c, fx_id):
        for chain in c.get("effectChainList", []):
            for fx in chain["effectList"]:
                if fx.get("id") == fx_id:
                    return fx
        return None

    @staticmethod
    def _param(fx, name, value=None, ptype=3, remove=False):
        """Read, set or remove one named parameter of an effect."""
        plist = fx.setdefault("paramList", [])
        for i, p in enumerate(plist):
            if p["name"] == name:
                if remove:
                    del plist[i]
                    return None
                if value is not None:
                    p["fxParam"]["unValue"] = value
                return p["fxParam"]["unValue"]
        if value is not None and not remove:
            plist.append({"fxParam": {"paramType": ptype, "unValue": value}, "name": name})
        return value

    @staticmethod
    def _peek(fx, name):
        for p in fx.get("paramList", []):
            if p["name"] == name:
                return p["fxParam"]["unValue"]
        return None

    def _audio_of(self, track, index):
        """The clip that carries the sound: the clip itself, or a video clip's linked audio."""
        c = self.clip(track, index)
        if c["type"] == CLIP_AUDIO:
            return c
        for ti, ci in self.linked(track, index):
            other = self.clip(ti, ci)
            if other["type"] == CLIP_AUDIO:
                return other
        raise WfpError("Clip %s on track %s has no sound" % (index, track))

    def set_audio(self, track, index, volume_db=None, denoise=None):
        """Clip volume in dB (0 = unchanged, -6 = half as loud) and Filmora's AI denoise strength (0-100, 0 = off)."""
        c = self._audio_of(track, index)
        if volume_db is not None:
            fx = self._find_fx(c, "audio/effect/volume")
            if fx is None:
                raise WfpError("This clip has no volume control")
            if not -100.0 <= float(volume_db) <= 20.0:
                raise WfpError("volume_db must be between -100 and 20")
            self._param(fx, "LoudnessGainEnable", remove=True)   # auto-normalise would fight a fixed volume
            self._param(fx, "LoudnessGain", remove=True)
            if float(volume_db) == 0.0:
                self._param(fx, "VolumeGain", remove=True)
            else:
                self._param(fx, "VolumeGain", float(volume_db), ptype=2)
            if not fx["paramList"]:
                del fx["paramList"]
        if denoise is not None:
            if not 0 <= float(denoise) <= 100:
                raise WfpError("denoise must be between 0 and 100")
            if float(denoise) == 0:
                c.pop("enableV3Denoise", None)
                c.pop("CacheAlg", None)
                c["denoiseV3Strength"] = 50.0
            else:
                c["enableV3Denoise"] = True
                c["denoiseV3Strength"] = float(denoise)
                c["CacheAlg"] = [{"cache_mode": 0, "id": "AudioDenoiseCache",
                                  "params": [{"fxParam": {"paramType": 5, "unValue": 50}, "name": "AudioDenoiseAttenlimdb"}],
                                  "status": 1, "version": 1}]
        return self.clip_properties(c)

    def _visual(self, track, index):
        c = self.clip(track, index)
        if c["type"] not in (CLIP_VIDEO, CLIP_TITLE) or "pipBuf" not in c:
            raise WfpError("Clip %s on track %s is not a video, image or title" % (index, track))
        fx = self._find_fx(c, "video/effect/transform")
        if fx is None:
            raise WfpError("This clip has no transform control")
        return c, fx

    @staticmethod
    def _pip(c, **changes):
        pip = json.loads(c["pipBuf"])
        if changes:
            pip.update(changes)
            c["pipBuf"] = json.dumps(pip, separators=(",", ":"), ensure_ascii=False)
            c["pipBufSize"] = len(c["pipBuf"].encode("utf-8")) + 1
        return pip

    @staticmethod
    def _keyed(fx):
        return {m["name"] for m in fx.get("paramMapList", [])
                if len(json.loads(m["keyFrame"]["parameter"])["keyframeSets"]) > 1}

    def set_look(self, track, index, scale=None, pos_x=None, pos_y=None, rotation=None, opacity=None, blend_mode=None):
        """Fixed size, place, rotation, opacity and blend mode of a video, image or title clip.

        scale is percent (100 = as is). pos_x / pos_y run 0-1 across the canvas, 0.5 = centre.
        """
        c, fx = self._visual(track, index)
        keyed = self._keyed(fx)
        for prop, value in (("scale", scale), ("pos_x", pos_x), ("pos_y", pos_y), ("rotation", rotation)):
            if value is None:
                continue
            for name in self.TRANSFORM_PROPS[prop]:
                if name in keyed:
                    raise WfpError("%s is animated with keyframes on this clip; change the keyframes, or clear them first" % prop)
                self._param(fx, name, float(value), ptype=3)
                for m in fx.get("paramMapList", []):
                    if m["name"] == name:
                        m["keyFrame"]["parameter"] = self._keyframe_json([(to_seconds(c["inPoint"]), float(value))])
        if opacity is not None:
            if not 0 <= float(opacity) <= 100:
                raise WfpError("opacity must be between 0 and 100")
            pip = self._pip(c)
            if "OpacityKeyFrame" in pip and len(json.loads(pip["OpacityKeyFrame"])["keyframeSets"]) > 1:
                raise WfpError("opacity is animated with keyframes on this clip; change the keyframes, or clear them first")
            self._pip(c, Opacity=float(opacity))
        if blend_mode is not None:
            self._pip(c, BlendMode=0 if blend_mode.lower() in ("normal", "none", "") else blend_mode)
        return self.clip_properties(c)

    @staticmethod
    def _num(v):
        """Numbers the way Filmora prints them inside keyframe strings."""
        if isinstance(v, int):
            return str(v)
        text = repr(float(v))
        return text if round(v, 6) == v and "e" not in text else "%.8f" % v

    def _keyframe_json(self, points, time_fmt=None, ptype0=True):
        """points: [(time, value)] already in the clip's own time base, sorted."""
        tf = time_fmt or self._num
        sets = []
        for i, (t, v) in enumerate(points):
            part = '{"_time": %s,"Interpolation": 1,"_value": %s' % (tf(t), self._num(v))
            if i > 0:
                t0, v0 = points[i - 1]
                slope = (v - v0) / (t - t0)
                if slope:
                    part += ',"_leftDerivative": %s' % self._num(round(slope, 8))
            if i + 1 < len(points):
                t1, v1 = points[i + 1]
                slope = (v1 - v) / (t1 - t)
                if slope:
                    part += ',"_rightDerivative": %s' % self._num(round(slope, 8))
            sets.append(part + "}")
        body = ",".join(sets)
        head = '{"Version": 3,"ParameterType": 0,' if ptype0 else '{"Version": 3,"ParameterType": 1,"_minVal": -100,"_maxVal": 100,"_baseRatio": 1,'
        return '%s"keyframeSets": [%s],"MD5":"%s"}' % (head, body, hashlib.md5(body.encode("utf-8")).hexdigest())

    def set_keyframes(self, track, index, prop, points=None, clear=False):
        """Animate scale, pos_x, pos_y, rotation or opacity over time.

        points: [[seconds from the clip's start, value], ...]; values move in straight lines between them.
        clear=True removes the animation and keeps the first value.
        """
        c, fx = self._visual(track, index)
        if prop not in self.TRANSFORM_PROPS and prop != "opacity":
            raise WfpError("prop must be one of: scale, pos_x, pos_y, rotation, opacity")
        length = to_seconds(c["tlEnd"] - c["tlBegin"])
        pts = sorted((float(t), float(v)) for t, v in (points or []))
        if not clear:
            if len(pts) < 2:
                raise WfpError("Give at least two points, each [seconds from the clip's start, value]")
            if pts[0][0] < 0 or pts[-1][0] > length + 1e-6:
                raise WfpError("Keyframe times must lie inside the clip (0 to %.2f s)" % length)
            if len({t for t, _ in pts}) != len(pts):
                raise WfpError("Two keyframes share the same time")
        start = to_seconds(c["inPoint"])
        if prop == "opacity":
            if clear:
                first = json.loads(self._pip(c).get("OpacityKeyFrame", '{"keyframeSets": []}'))["keyframeSets"]
                value = first[0]["_value"] if first else self._pip(c)["Opacity"]
                self._pip(c, Opacity=float(value),
                          OpacityKeyFrame='{"Version": 3,"ParameterType": 0,"keyframeSets": [],"MD5":"d41d8cd98f00b204e9800998ecf8427e"}')
            else:
                ticks = [(float(c["inPoint"] + to_ticks(t)), v) for t, v in pts]
                self._pip(c, Opacity=float(pts[0][1]),
                          OpacityKeyFrame=self._keyframe_json(ticks, time_fmt=lambda t: "%d.0" % t))
            return self.clip_properties(c)
        # Filmora lists every transform parameter once a clip is animated: fixed ones hold a single keyframe.
        maps = {m["name"]: m for m in fx.get("paramMapList", [])}
        for name, ptype, default in self.TRANSFORM_DEFAULTS:
            current = self._peek(fx, name)
            if current is None:
                current = default
                self._param(fx, name, default, ptype=ptype)
            if name not in maps:
                maps[name] = {"key": ptype, "keyFrame": {"parameter": self._keyframe_json([(start, current)], ptype0=(ptype == 3))},
                              "name": name}
        for name in self.TRANSFORM_PROPS[prop]:
            if clear:
                first = json.loads(maps[name]["keyFrame"]["parameter"])["keyframeSets"][0]["_value"]
                maps[name]["keyFrame"]["parameter"] = self._keyframe_json([(start, first)])
                self._param(fx, name, float(first))
            else:
                maps[name]["keyFrame"]["parameter"] = self._keyframe_json([(start + t, v) for t, v in pts])
                self._param(fx, name, float(pts[0][1]))
        order = ["ShutterPhase", "Scale_y", "ShutterAngle", "Rotation", "LeftTop", "BlurSamples", "LeftBottom",
                 "Position_y", "Scale_x", "Position_x", "RightBottom", "RightTop"]   # the order Filmora writes
        fx["paramMapList"] = [maps[n] for n in order] + [m for n, m in maps.items() if n not in order]
        if not self._keyed(fx):
            del fx["paramMapList"]            # nothing animated any more
        return self.clip_properties(c)

    def harvest_extras(self):
        """Audio effects (reverbs and the like) and motion animations used in this project, for the catalog."""
        audio_fx, animations = {}, {}
        for tr in self.tracks():
            for c in tr["clipList"]:
                for chain in c.get("effectChainList", []):
                    if chain["name"] == "Effect" and c["type"] == CLIP_AUDIO:
                        for fx in chain["effectList"]:
                            audio_fx[ud_text(fx, UD_NAME) or fx.get("display")] = copy.deepcopy(fx)
                for which in ("inAnimation", "outAnimation"):
                    a = c.get(which)
                    if a:
                        animations[a["name"]] = {"which": "in" if which == "inAnimation" else "out", "animation": copy.deepcopy(a)}
        return audio_fx, animations

    def add_audio_effect(self, track, index, entry=None, level=None, remove=False):
        """Put one of Filmora's audio effects (from the catalog) on a clip's sound, or remove all of them."""
        c = self._audio_of(track, index)
        chain = next((ch for ch in c["effectChainList"] if ch["name"] == "Effect"), None)
        if chain is None:
            raise WfpError("This clip cannot hold audio effects")
        if remove:
            chain["effectList"] = []
            return self.clip_properties(c)
        fx = copy.deepcopy(entry)
        fx["thisUId"] = new_uid()
        if level is not None:
            if self._peek(fx, "Level") is None:
                raise WfpError("This effect has no level setting")
            self._param(fx, "Level", int(level))
        chain["effectList"] = [e for e in chain["effectList"] if e.get("id") != fx.get("id")] + [fx]
        return self.clip_properties(c)

    def set_animation(self, track, index, entry=None, remove=False):
        """Give a video, image or title clip one of Filmora's motion animations (from the catalog)."""
        c, _ = self._visual(track, index)
        if remove:
            for which in ("inAnimation", "outAnimation"):
                c.pop(which, None)
            c["userData"] = [u for u in c.get("userData", []) if u["key"] not in (UD_ANIM_IN, UD_ANIM_OUT)]
            return self.clip_properties(c)
        if entry.get("which", "in") != "in":
            raise WfpError("Only 'in' animations are decoded so far")
        c["inAnimation"] = copy.deepcopy(entry["animation"])
        ud_set(c, UD_ANIM_IN, entry["animation"]["name"].encode("utf-8"))
        return self.clip_properties(c)

    def clip_properties(self, c):
        """Volume, effects, transform, opacity, blend and animation of one clip, in plain words."""
        out = {}
        if c["type"] == CLIP_AUDIO:
            vol = self._find_fx(c, "audio/effect/volume")
            if vol is not None:
                gain = self._peek(vol, "VolumeGain")
                if gain:
                    out["volume_db"] = round(gain, 2)
                if self._peek(vol, "LoudnessGainEnable"):
                    out["auto_normalize"] = True
            if c.get("enableV3Denoise"):
                out["denoise"] = round(c.get("denoiseV3Strength", 0), 1)
            fxs = []
            for ch in c.get("effectChainList", []):
                if ch["name"] == "Effect":
                    for fx in ch["effectList"]:
                        d = {"name": ud_text(fx, UD_NAME) or fx.get("display")}
                        if self._peek(fx, "Level") is not None:
                            d["level"] = self._peek(fx, "Level")
                        fxs.append(d)
            if fxs:
                out["audio_effects"] = fxs
            return out
        fx = self._find_fx(c, "video/effect/transform")
        if fx is not None and c["type"] != CLIP_TEXT:
            keyed = {}
            for m in fx.get("paramMapList", []):
                sets = json.loads(m["keyFrame"]["parameter"])["keyframeSets"]
                if len(sets) > 1:
                    keyed[m["name"]] = [[round(k["_time"] - to_seconds(c["inPoint"]), 3), k["_value"]] for k in sets]
            for prop, names in self.TRANSFORM_PROPS.items():
                if names[0] in keyed:
                    out.setdefault("keyframes", {})[prop] = keyed[names[0]]
                else:
                    v = self._peek(fx, names[0])
                    default = {"scale": 100.0, "pos_x": 0.5, "pos_y": 0.5, "rotation": 0.0}[prop]
                    if v is not None and v != default:
                        out[prop] = round(v, 4)
        if "pipBuf" in c:
            pip = json.loads(c["pipBuf"])
            if pip.get("Opacity", 100.0) != 100.0:
                out["opacity"] = pip["Opacity"]
            if pip.get("BlendMode"):
                out["blend_mode"] = pip["BlendMode"]
            if pip.get("OpacityKeyFrame"):
                sets = json.loads(pip["OpacityKeyFrame"])["keyframeSets"]
                if len(sets) > 1:
                    out.setdefault("keyframes", {})["opacity"] = [[round(to_seconds(k["_time"] - c["inPoint"]), 3), k["_value"]] for k in sets]
        for which in ("inAnimation", "outAnimation"):
            if c.get(which):
                out["animation_" + which[:-9]] = c[which]["name"]
        return out

    def check(self):
        """Faults that a viewer would see. Run it after every build."""
        bad = []
        titles = sorted((c["tlBegin"], c["tlEnd"], self._script(x).get("Text", ""))
                        for tr in self.tracks() for c in tr["clipList"] if c["type"] == CLIP_TITLE
                        for x in self._text_clips(c)[:1])
        for a, b in zip(titles, titles[1:]):
            if b[0] < a[1]:
                bad.append("two captions on screen at once at %.2f s: %r and %r"
                           % (b[0] / TICKS, a[2][:30], b[2][:30]))
        for t in titles:
            lines = t[2].replace("\r\n", "\r").replace("\n", "\r").split("\r")
            if len(lines) > 2:
                bad.append("caption at %.2f s has %d lines: %r" % (t[0] / TICKS, len(lines), t[2][:40]))
            for ln in lines:
                if len(ln) > 24:
                    bad.append("caption line at %.2f s is %d characters: %r" % (t[0] / TICKS, len(ln), ln))
        for ti, tr in enumerate(self.tracks()):
            for c in tr["clipList"]:
                tn = c.get("postTransition")
                if not tn or self.track(ti)["trackType"] != TRACK_VIDEO:
                    continue
                for s0, e0, txt in titles:
                    if s0 < tn["tlEnd"] and e0 > tn["tlBegin"]:
                        bad.append("scene changes at %.2f s while the caption %r is on screen"
                                   % (c["tlEnd"] / TICKS, txt[:30]))
        return bad

    # ---------- checks and save ----------
    def _check_overlaps(self):
        for ti, tr in enumerate(self.tracks()):
            clips = sorted(tr["clipList"], key=lambda x: x["tlBegin"])
            tr["clipList"] = clips
            for a, b in zip(clips, clips[1:]):
                if b["tlBegin"] < a["tlEnd"]:
                    raise WfpError("Edit refused: clips would overlap on track %d at %.2f s" % (ti, b["tlBegin"] / TICKS))
            if clips and clips[0]["tlBegin"] < 0:
                raise WfpError("Edit refused: a clip would start before 0 s")

    def save(self, out_path=None, force=False, backup=True, declared_path=None, update_medias_info=True):
        """declared_path: the path to record inside the file when it will be moved to another PC."""
        out_path = os.path.abspath(out_path or self.path)
        if filmora_running() and not force:
            raise WfpError("Filmora is open. Close Filmora first, then run this again "
                           "(Filmora overwrites outside edits when it saves).")
        self._check_overlaps()
        dur = self.duration()
        self._write(self.tl_name, json.dumps(self.doc, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
        self._write(self.extra_name, json.dumps(self.extra, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
        # project_info.json is left exactly as Filmora wrote it: Filmora 16 refuses to open the
        # project ("may be incompatible") when that file is changed. Its duration field goes stale.
        name = os.path.splitext(os.path.basename(out_path))[0]
        # medias_info.json has duplicate keys, so patch the timeline's duration as text
        medias = self._read(self.medias_name).decode("utf-8")
        pat = r'("id":"%s","timeline_uuid":"[^"]*","media_type":\d+,"create_time":\d+,"duration":)\d+' % re.escape(self.timeline_media_id)
        if update_medias_info:
            medias, n = re.subn(pat, lambda m: m.group(1) + str(dur), medias)
            self._write(self.medias_name, medias.encode("utf-8"))

        backup_path = None
        if backup and os.path.exists(out_path):
            bdir = os.path.join(os.path.dirname(out_path), "_wfp_backups")
            os.makedirs(bdir, exist_ok=True)
            stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
            backup_path = os.path.join(bdir, "%s.%s.wfp" % (name, stamp))
            n = 1
            while os.path.exists(backup_path):
                n += 1
                backup_path = os.path.join(bdir, "%s.%s-%d.wfp" % (name, stamp, n))
            shutil.copy2(out_path, backup_path)
        tmp = out_path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(build_zip(self.entries))
        os.replace(tmp, out_path)
        self.path = out_path
        return {"saved": out_path, "backup": backup_path, "duration_s": to_seconds(dur)}


def build_zip(entries):
    """Write the ZIP exactly the way Filmora 16 does (same header fields, deflate level 9)."""
    out = bytearray()
    central = bytearray()
    for info, data in entries:
        name = info.filename.encode("utf-8")
        stored = info.compress_type == zipfile.ZIP_STORED
        if stored:
            body, method, need, flag = data, 0, 10, 0
        else:
            co = zlib.compressobj(9, zlib.DEFLATED, -15)
            body, method, need, flag = co.compress(data) + co.flush(), 8, 20, 2
        crc = zlib.crc32(data) & 0xFFFFFFFF
        y, mo, d, h, mi, sec = info.date_time
        dtime = (h << 11) | (mi << 5) | (sec // 2)
        ddate = ((y - 1980) << 9) | (mo << 5) | d
        offset = len(out)
        out += struct.pack("<IHHHHHIIIHH", 0x04034B50, need, flag, method, dtime, ddate, crc, len(body), len(data), len(name), 0)
        out += name + body
        central += struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, (info.create_system << 8) | info.create_version, need,
                               flag, method, dtime, ddate, crc, len(body), len(data), len(name), 0, 0, 0,
                               info.internal_attr, info.external_attr, offset)
        central += name
    cd_offset = len(out)
    out += central
    out += struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, len(entries), len(entries), len(central), cd_offset, 0)
    return bytes(out)


def parse_color(value):
    """'#RRGGBB' -> Filmora's integer colour (stored as BGR)."""
    if isinstance(value, int):
        return value
    v = value.strip().lstrip("#")
    if len(v) != 6:
        raise WfpError("Colour must look like #RRGGBB")
    r, g, b = int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)
    return (b << 16) | (g << 8) | r
