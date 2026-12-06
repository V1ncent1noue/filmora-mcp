# Filmora MCP + video factory

Lets Claude (or any MCP client) read and edit **Wondershare Filmora** project
files directly, and build a finished short video from a single spec file.

Filmora has no API and no plugin system. A `.wfp` turns out to be a ZIP of plain
JSON, so this talks to the file instead of the app: no UI automation, no backend
service, no extra account. Python standard library only.

Decoded on **Filmora 16.0.16.22973** (Windows).

## Features

- **Read a project**: tracks, clips, trims, titles, transitions, media paths,
  all in seconds.
- **Edit a project**: text and text style, trims, timing, order, duplicates,
  deletions, transitions.
- **Add media Filmora has never imported**: MP4/MOV with sound, WAV, MP3, PNG,
  JPG, each on a new or existing track.
- **Add Filmora's own library items by name**: titles, filters, effects,
  elements, stock music, audio effects and motion animations, harvested from a
  project you made by hand.
- **Animate and mix**: keyframed zooms, pans, rotation and opacity, blend
  modes, clip volume in dB.
- **Check a project** for the faults a viewer actually notices: two captions at
  once, captions too long, a scene change under a caption.
- **The factory**: one JSON spec builds both the editable `.wfp` and the MP4 to
  upload, with captions timed to the voice-over and the mix at -14 LUFS.
- Every save keeps a backup, and the ZIP is written byte-for-byte the way
  Filmora writes it, so Filmora opens the result instead of rejecting it.

## Prerequisites

- **Windows** with **Filmora 16** installed (earlier versions are untested; the
  server warns when it meets a project format it has not seen).
- **Python 3.9+**. No packages to install.
- **ffmpeg and ffprobe** on `PATH`, for the factory scripts only. The MCP server
  itself needs nothing.
- Filmora must be **fully closed** while a project is edited, including
  `FilmoraTray` in the system tray. The server refuses to write while it runs.

## Installation

```bash
git clone https://github.com/<you>/filmora-mcp.git
cd filmora-mcp
python filmora_mcp/server.py --help    # a quick check that it starts
```

There is nothing to build.

## Configuration

### Claude Code

```bash
claude mcp add filmora -- python "C:\path\to\filmora-mcp\filmora_mcp\server.py"
```

### Claude Desktop

Add this to `%APPDATA%\Claude\claude_desktop_config.json` (there is a copy in
`mcp_config.example.json`), then restart the app:

```json
{
  "mcpServers": {
    "filmora": {
      "command": "python",
      "args": ["C:\\path\\to\\filmora-mcp\\filmora_mcp\\server.py"]
    }
  }
}
```

### Other MCP clients

The server speaks JSON-RPC 2.0 over stdio. Run `python filmora_mcp/server.py`
and point your client at its stdin and stdout. There is no HTTP mode.

### The skill (optional)

`skills/filmora-editing/SKILL.md` teaches a Claude client when to reach for these
tools and which rules to keep. Copy the folder into your skills directory, or
paste the file's contents into your own instructions.

## Available tools

| tool | what it does |
| --- | --- |
| `filmora_inspect` | tracks, clips, titles, transitions and media, times in seconds |
| `filmora_check_project` | faults a viewer would see; run it before handing a project over |
| `filmora_copy_project` | copy a project so the original is untouched |
| `filmora_set_text` | a title's words, font, size, colour, stroke, shadow, position |
| `filmora_trim_clip` | which part of the source a clip uses |
| `filmora_set_clip_timing` | where a clip sits on the timeline; a title's start and end |
| `filmora_remove_clip` | delete a clip and its linked audio, with or without ripple |
| `filmora_move_clip` | reorder a clip on its track |
| `filmora_duplicate_clip` | copy a clip or title, keeping style and animation |
| `filmora_add_clip` | add an MP4/MOV with sound, even one never imported |
| `filmora_add_audio` | add a WAV or MP3 (voice-over, music) to an audio track |
| `filmora_add_image` | add a PNG or JPG as a still for a number of seconds |
| `filmora_set_transition` | change, remove or copy the transition after a clip |
| `filmora_set_audio` | a clip's volume in dB, and AI denoise strength |
| `filmora_set_look` | fixed scale, position, rotation, opacity and blend mode |
| `filmora_set_keyframes` | animate scale, position, rotation or opacity: slow zooms, pans, fades |
| `filmora_add_audio_effect` | put a Filmora audio effect (reverbs and the like) on a clip |
| `filmora_set_animation` | give a clip one of Filmora's motion animations |
| `filmora_add_item` | add a Filmora library item from the catalog by name |
| `filmora_harvest_catalog` | learn every item and transition used in a project |
| `filmora_list_catalog` | list what can be added by name |

Every tool takes `project` (the full path of the `.wfp`); editing tools take
`save_as` to write a new file instead of overwriting.

### Example

```json
{ "project": "D:\\Videos\\my video.wfp", "track": 4, "index": 0,
  "text": "Are you okay?", "font_size": 82, "outline": 5, "pos_y": 0.42 }
```

## The factory

A spec file holds everything about one video: scenes and their trims,
transitions, voice-over, music and captions. See
`examples/are-you-okay.json`.

```bash
# 1. caption windows that sit exactly on the voice
python factory/timing.py voice/my-voice.wav --lines lines.txt > captions.json

# 2. the editable Filmora project
python factory/build.py examples/my-video.json

# 3. the MP4 to upload
python factory/render.py examples/my-video.json
```

- `build.py` writes `<name> - r<round>.wfp`, keeps the last 3 rounds
  (`--keep`), and **refuses to save a project that fails the checks** unless you
  pass `--force`.
- `render.py` renders with ffmpeg: scenes, cross-fades, captions burned in with
  the same style as the timeline, music ducked under the voice and a two-pass
  loudnorm to -14 LUFS. `--dry-run` prints the ffmpeg command instead.
- `timing.py` reads the voice with `silencedetect` and gives each line a window
  that starts just before the first word and holds after the last.

### base.wfp

The builder needs one project saved by Filmora itself, holding **one video clip
with sound**, as the pattern for new clips. Make it once: new 9:16 project, drop
a clip on track 1, save as `base.wfp` next to your spec. The pattern clip is
removed from the finished timeline.

### Fonts

`render.py` burns captions with ffmpeg, so it needs the font file, not the font
name: set `"font_file"` in the spec to the `.ttf`. Use the same family in
`catalog.json`'s `text_styles` so the timeline matches the render.

## Use cases

- Caption a voice-over without placing 17 text boxes by hand.
- Rebuild a video with different scene choices in seconds, then open the result
  in Filmora and keep editing.
- Keep a house style (font, stroke, positions, music level) in one file and have
  every video obey it.
- Let an agent cut a video and check its own work before a person reviews it.

## How it works

`filmora_wfp.py` opens the ZIP, edits `Medias/<id>/timeline.wesproj`, and writes
the archive back with Filmora's exact ZIP bytes. Two rules were learned the hard
way and are built in: `project_info.json` is never rewritten, and the ZIP is
rebuilt byte-for-byte. Both make the difference between a project that opens and
one that Filmora calls incompatible. `docs/wfp-format.md` has the format notes.

## Troubleshooting

**"Filmora is running"** - close the editor and `FilmoraTray` in the system tray;
closing the window is not enough.

**"This project file may be incompatible"** - the project was changed by
something that rewrote `project_info.json` or the ZIP headers. Restore from
`_wfp_backups/` and use these tools to make the change.

**"To add a new clip the project must already hold one video clip with sound"** -
the project, or `base.wfp`, has no pattern clip. Drop one video clip on track 1
in Filmora and save.

**An item is not in the catalog** - apply it once in Filmora by hand, save, then
run `filmora_harvest_catalog` on that project.

**The version warning** - the project was made by a Filmora version this was not
decoded on. Copy the project first and check the result before trusting it.

**ffmpeg cannot find the font** - `font_file` must be a real `.ttf` path; on
Windows write it with forward slashes.

## Contributing

Pull requests are welcome, in particular for speed changes, audio fades, crop,
curved (eased) keyframes, and other Filmora versions. Say which Filmora version you
tested on.

## License

MIT. See `LICENSE`.

## Acknowledgments

The approach, and the warnings about catalog ids and app-written files, came from
reading how the CapCut automation projects
([capcut-mcp-server](https://github.com/Atx-Guy/capcut-mcp-server), pyCapCut,
VectCutAPI) handle the same problem in a different editor.

---

Unofficial, and not connected to Wondershare. It edits your project files
directly, so keep the backups it makes.
