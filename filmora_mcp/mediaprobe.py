"""Read the few facts Filmora stores about audio and image files (standard library only)."""
import os
import struct


class ProbeError(Exception):
    pass


def probe_wav(path):
    with open(path, "rb") as f:
        head = f.read(12)
        if head[:4] != b"RIFF" or head[8:12] != b"WAVE":
            raise ProbeError("Not a WAV file: %s" % path)
        fmt = None
        while True:
            h = f.read(8)
            if len(h) < 8:
                break
            cid, size = h[:4], struct.unpack("<I", h[4:])[0]
            if cid == b"fmt ":
                fmt = struct.unpack("<HHIIHH", f.read(size)[:16])
            elif cid == b"data":
                if fmt is None:
                    break
                size = min(size, os.path.getsize(path) - f.tell())
                _, channels, rate, byte_rate, _, bits = fmt
                return {"kind": "audio", "container": "wav", "codec_fourcc": 0x204D4350, "container_fourcc": 0x00766177,
                        "description": "Uncompressed PCM", "channels": channels, "sample_rate": rate,
                        "bits": bits, "bytes_per_second": byte_rate, "bitrate": byte_rate * 8,
                        "seconds": size / byte_rate if byte_rate else 0}
            else:
                f.seek(size + (size & 1), 1)
    raise ProbeError("WAV file has no audio data: %s" % path)


_MP3_BITRATES = {1: [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320],
                 2: [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160]}
_MP3_RATES = {3: [44100, 48000, 32000], 2: [22050, 24000, 16000], 0: [11025, 12000, 8000]}


def probe_mp3(path):
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        data = f.read(min(size, 4 * 1024 * 1024))
    pos = 0
    if data[:3] == b"ID3" and len(data) > 10:
        pos = 10 + ((data[6] & 0x7F) << 21 | (data[7] & 0x7F) << 14 | (data[8] & 0x7F) << 7 | (data[9] & 0x7F))
    while pos + 4 < len(data):
        b1, b2, b3 = data[pos + 1], data[pos + 2], data[pos + 3]
        if data[pos] == 0xFF and (b1 & 0xE0) == 0xE0 and ((b1 >> 1) & 3) == 1:  # layer III
            ver, br_i, sr_i = (b1 >> 3) & 3, b2 >> 4, (b2 >> 2) & 3
            if ver != 1 and 0 < br_i < 15 and sr_i < 3:
                kbps = _MP3_BITRATES[1 if ver == 3 else 2][br_i]
                rate = _MP3_RATES[ver][sr_i]
                channels = 1 if (b3 >> 6) == 3 else 2
                spf = 1152 if ver == 3 else 576
                seconds = None
                side = (17 if channels == 1 else 32) if ver == 3 else (9 if channels == 1 else 17)
                tag = pos + 4 + side
                if data[tag:tag + 4] in (b"Xing", b"Info") and struct.unpack(">I", data[tag + 4:tag + 8])[0] & 1:
                    frames = struct.unpack(">I", data[tag + 8:tag + 12])[0]
                    seconds = frames * spf / rate
                    kbps = int((size - pos) * 8 / seconds / 1000) if seconds else kbps
                if seconds is None:
                    seconds = (size - pos) * 8 / (kbps * 1000)
                return {"kind": "audio", "container": "mp3", "codec_fourcc": 0x2033504D, "container_fourcc": 0x0033706D,
                        "description": "MPEG Audio Layer 3", "channels": channels, "sample_rate": rate, "bits": 16,
                        "bytes_per_second": kbps * 125, "bitrate": kbps * 1000, "seconds": seconds}
        pos += 1
    raise ProbeError("Could not read this MP3: %s" % path)


def probe_image(path):
    with open(path, "rb") as f:
        head = f.read(32)
        if head[:8] == b"\x89PNG\r\n\x1a\n":
            w, h = struct.unpack(">II", head[16:24])
            return {"kind": "image", "width": w, "height": h, "fourcc": 0x20474E50}
        if head[:2] == b"\xff\xd8":
            f.seek(2)
            while True:
                b = f.read(4)
                if len(b) < 4 or b[0] != 0xFF:
                    break
                marker, length = b[1], struct.unpack(">H", b[2:4])[0]
                if marker in (0xC0, 0xC1, 0xC2):
                    d = f.read(5)
                    h, w = struct.unpack(">HH", d[1:5])
                    return {"kind": "image", "width": w, "height": h, "fourcc": 0x2047504A}
                f.seek(length - 2, 1)
    raise ProbeError("Only PNG and JPG images are supported: %s" % path)


def probe(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".wav":
        return probe_wav(path)
    if ext == ".mp3":
        return probe_mp3(path)
    if ext in (".png", ".jpg", ".jpeg"):
        return probe_image(path)
    raise ProbeError("File type %s is not supported yet (use MP4/MOV, WAV, MP3, PNG or JPG)" % ext)
