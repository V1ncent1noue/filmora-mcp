---
name: filmora-editing
description: Edit Wondershare Filmora projects (.wfp) and build short vertical videos end to end through the Filmora MCP server. Use when asked to cut, caption, score, check or render a Filmora project, or to turn a voice-over and clips into a finished video.
---

# Filmora editing

A `.wfp` is a ZIP of JSON, so a project can be read and rewritten without opening
Filmora. The MCP server does the reading and writing; the factory scripts build a
whole video from one spec file.

## Before touching a project

1. **Filmora must be fully closed**, including `FilmoraTray` in the system tray.
   It keeps its own copy in memory and overwrites outside edits when it saves.
2. **Work on a copy** for anything exploratory: `filmora_copy_project`. Every
   save also leaves a backup in `_wfp_backups/` beside the project.
3. **Read before you write**: `filmora_inspect` gives track and clip numbers, and
   every tool addresses clips by those numbers.

## Editing an existing project

`filmora_inspect` → make the change → `filmora_check_project`.

| to do this | use |
| --- | --- |
| change a caption's words or style | `filmora_set_text` |
| trim what part of a clip plays | `filmora_trim_clip` |
| move a clip or retime a caption | `filmora_set_clip_timing` |
| delete, reorder or copy a clip | `filmora_remove_clip`, `filmora_move_clip`, `filmora_duplicate_clip` |
| add media Filmora has never seen | `filmora_add_clip`, `filmora_add_audio`, `filmora_add_image` |
| add a Filmora title, filter or effect | `filmora_add_item` (names from `filmora_list_catalog`) |
| change or remove a transition | `filmora_set_transition` |
| make a clip louder or quieter, or denoise it | `filmora_set_audio` (dB; music under a voice sits around -20) |
| resize, move, rotate, fade or blend a clip | `filmora_set_look` |
| slow zoom, pan, spin or fade over time | `filmora_set_keyframes` (points are `[seconds from clip start, value]`) |
| add a reverb or other audio effect | `filmora_add_audio_effect` |
| add a motion animation | `filmora_set_animation` |

A transition is stored on the clip to the **left** of the cut and borrows trimmed
frames from both sides, so changing it never changes the timeline's length.

Filmora's own titles, filters and effects cannot be invented. They are harvested
from a project where a person applied them by hand: apply the item in Filmora,
save, then run `filmora_harvest_catalog` on that project to add it to the
catalog by name.

## Building a whole video

Write one spec file (see `examples/are-you-okay.json`), then:

```
python factory/timing.py voice.wav --lines lines.txt   # caption windows that sit on the voice
python factory/build.py video.json                     # the editable .wfp
python factory/render.py video.json                    # the MP4 to upload
```

`build.py` names the file `<name> - r<round>.wfp`, keeps the last 3 rounds, and
**refuses to save a project that fails the checks**. The spec drives both the
project and the render, so the MP4 and the timeline always agree.

The build needs a `base.wfp`: any project saved by Filmora that holds one video
clip with sound. The clip is used as the pattern for new clips and is removed
from the finished timeline.

## Rules that are checked, not suggested

- Never two captions on screen at once.
- At most two lines, about 20 characters a line.
- A caption starts 0.15 s before its voice line and holds 0.35 s after it.
- No scene change while a caption is on screen, transition window included.
- Never move a caption off its voice to make room for a cut; move the cut.

`docs/video-rules.md` has the rest, including the music levels and the file
naming. Run `filmora_check_project` before handing a project to anyone.

## Known gaps

Speed changes, audio fade handles, crop, eased (curved) keyframes and Filmora's
Stylize presets are not written. Keyframes move in straight lines. `render.py`
does not yet draw keyframes, blend modes or audio effects, so use those in the
`.wfp` and export from Filmora when a video depends on them.
