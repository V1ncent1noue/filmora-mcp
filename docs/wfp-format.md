# Inside a .wfp file

Decoded on **Filmora 16.0.16.22973** (`serializationVersion` 28), Windows. Later
versions may move things; the library warns when it meets a version it has not
seen, and refuses nothing.

## Container
A `.wfp` is a plain ZIP of JSON. Nothing is encrypted.

```
ProjectFolder/
  project_info.json              project name, duration, thumbnails
  medias_info.json               every media file the project knows about
  extra.json                     clip GUID -> media id
  Medias/<timeline id>/timeline.wesproj     the timeline itself
```

Two rules the hard way:

1. **Never rewrite `project_info.json`.** Any change at all, even one that keeps
   the file valid, makes Filmora 16 refuse the project with "This project file
   may be incompatible". Its duration field is allowed to go stale.
2. **Write the ZIP the way Filmora writes it.** A normal `zipfile` write is
   rejected. `filmora_wfp.build_zip()` reproduces Filmora's bytes exactly:
   deflate level 9, raw `-15` window, the same general-purpose flags, version
   fields, and date stamps. A project read and rebuilt without edits is
   byte-identical.

## Timeline
`timeline.wesproj` is compact JSON with sorted keys. All times are **100 ns
ticks**: 10,000,000 per second.

- `trackInfos[]` - tracks. `trackType` 1 = video, 2 = audio. `userData` key 14
  marks the main video track; key 20 marks an audio track that is the audio half
  of a video track.
- `clipList[]` - clips. `type` 1 = video, 2 = audio, 4 = text, 7 = title
  (a clip pointing at a nested timeline), 8 = effect or filter.
- `tlBegin` / `tlEnd` place a clip on the timeline; `inPoint` / `outPoint` trim
  its source.
- A video clip and its sound are two clips on two tracks sharing the GUID in
  `userData` key 3.
- `postTransition` sits on the clip to the **left** of a cut and is centred on
  it, borrowing trimmed frames from both sides. It never changes the timeline's
  length.
- A title is a type-7 clip whose nested timeline holds a type-4 clip; the words
  live in `scriptBuf`, a JSON string whose `size` is its byte count plus one.

### userData keys worth knowing
| key | holds |
| --- | --- |
| 3 | clip GUID (video and its audio share it) |
| 10 | media id |
| 50 | display name |
| 12 | catalog resource JSON |
| 73 / 74 | origin paths of AI effects |
| 11000 / 30309 | timeline GUIDs |

## What you can invent
Filmora's own `sourceUuid`, `src_md5` and the `MD5` inside `speedParam` cannot be
reproduced, and do not need to be. A `sourceUuid` made from the path, size and
mtime loads fine, as does a stale `speedParam` MD5 and no row at all in
`mediainfo.db`. Listing a new file in `medias_info.json` is optional; the library
lists it anyway.

## What is not decoded
Keyframes, speed changes, clip volume and fades, crop and zoom values, and
Filmora's Stylize presets. Text box auto-size and colour byte order are used but
not proven on every build.

## Why a catalog
Transitions, titles, filters and effects are referenced by Filmora's own resource
ids. They cannot be invented. `filmora_harvest_catalog` reads them out of a
project where you applied the item by hand, and `catalog.json` keeps them for
reuse. Paths under your AppData are stored as `${APPDATA}` so the catalog still
works on another machine.
