"""Tiny MP4/MOV reader (standard library only): just the numbers Filmora stores for a media file."""
import os
import struct
from fractions import Fraction


class ProbeError(Exception):
    pass


def _boxes(buf, start, end):
    pos = start
    while pos + 8 <= end:
        size, kind = struct.unpack(">I4s", buf[pos:pos + 8])
        head = 8
        if size == 1:
            size = struct.unpack(">Q", buf[pos + 8:pos + 16])[0]
            head = 16
        elif size == 0:
            size = end - pos
        if size < head:
            break
        yield kind.decode("latin-1"), pos + head, pos + size
        pos += size


def _find(buf, start, end, name):
    for kind, s, e in _boxes(buf, start, end):
        if kind == name:
            return s, e
    return None


def _read_moov(path):
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        pos = 0
        while pos + 8 <= size:
            f.seek(pos)
            head = f.read(16)
            box, kind = struct.unpack(">I4s", head[:8])
            hl = 8
            if box == 1:
                box = struct.unpack(">Q", head[8:16])[0]
                hl = 16
            elif box == 0:
                box = size - pos
            if kind == b"moov":
                f.seek(pos + hl)
                return f.read(box - hl)
            if box < hl:
                break
            pos += box
    raise ProbeError("Not an MP4/MOV file, or it has no index: %s" % path)


def probe(path):
    moov = _read_moov(path)
    out = {"path": path, "size": os.path.getsize(path), "mtime": int(os.path.getmtime(path)), "video": None, "audio": None}
    for kind, s, e in _boxes(moov, 0, len(moov)):
        if kind != "trak":
            continue
        mdia = _find(moov, s, e, "mdia")
        if not mdia:
            continue
        mdhd = _find(moov, mdia[0], mdia[1], "mdhd")
        hdlr = _find(moov, mdia[0], mdia[1], "hdlr")
        ver = moov[mdhd[0]]
        if ver == 1:
            timescale, duration = struct.unpack(">IQ", moov[mdhd[0] + 20:mdhd[0] + 32])
        else:
            timescale, duration = struct.unpack(">II", moov[mdhd[0] + 12:mdhd[0] + 20])
        handler = moov[hdlr[0] + 8:hdlr[0] + 12].decode("latin-1")
        minf = _find(moov, mdia[0], mdia[1], "minf")
        stbl = _find(moov, minf[0], minf[1], "stbl")
        stsd = _find(moov, stbl[0], stbl[1], "stsd")
        entry = stsd[0] + 8
        codec = moov[entry + 4:entry + 8].decode("latin-1")
        stsz = _find(moov, stbl[0], stbl[1], "stsz")
        uniform, count = struct.unpack(">II", moov[stsz[0] + 4:stsz[0] + 12])
        if uniform:
            total_bytes = uniform * count
        else:
            total_bytes = sum(struct.unpack(">%dI" % count, moov[stsz[0] + 12:stsz[0] + 12 + 4 * count]))
        seconds = duration / timescale if timescale else 0
        info = {"codec": codec, "seconds": seconds, "samples": count,
                "bitrate": int(total_bytes * 8 / seconds) if seconds else 0, "bytes": total_bytes}
        if handler == "vide" and out["video"] is None:
            info["width"], info["height"] = struct.unpack(">HH", moov[entry + 32:entry + 36])
            fps = Fraction(count * timescale, duration).limit_denominator(1001) if duration else Fraction(0)
            info["fps_num"], info["fps_den"] = fps.numerator, fps.denominator
            stss = _find(moov, stbl[0], stbl[1], "stss")
            gop = count
            if stss:
                n = struct.unpack(">I", moov[stss[0] + 4:stss[0] + 8])[0]
                keys = struct.unpack(">%dI" % n, moov[stss[0] + 8:stss[0] + 8 + 4 * n])
                gaps = [b - a for a, b in zip(keys, list(keys[1:]) + [count + 1])]
                gop = max(gaps) if gaps else count
            info["gop"] = gop
            out["video"] = info
        elif handler == "soun" and out["audio"] is None:
            info["channels"] = struct.unpack(">H", moov[entry + 24:entry + 26])[0]
            info["sample_rate"] = struct.unpack(">I", moov[entry + 32:entry + 36])[0] >> 16
            out["audio"] = info
    if out["video"] is None:
        raise ProbeError("No video track found in %s (audio-only files are not supported yet)" % path)
    return out
