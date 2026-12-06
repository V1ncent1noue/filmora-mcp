# How to publish this folder as a GitHub repo

Written for Claude Code running on the Windows PC. Everything here happens on
this machine; nothing needs to be created on github.com by hand.

The folder is a finished project, not an empty repo. That is normal: git turns an
existing folder into a repo, and `gh repo create --source=.` makes the GitHub
side from it.

## 0. Move the folder first

It is currently here, which is **not** where it belongs:

```
D:\Project\Personal\VideoFormContent\FimoraProject\filmora-mcp
```

It only landed there because that was the folder the Filmora thread could write
to. `FimoraProject` is the working folder for actual video production, not for
tools. Put it under `D:\Project\Personal\Tools` before anything else. **Copy, do not
move**: another thread is building videos right now and may be running
`factory\*.py` from the old path. The old folder gets deleted later, by hand,
once that work is finished.

```powershell
New-Item -ItemType Directory -Force -Path "D:\Project\Personal\Tools"
Copy-Item -Recurse "D:\Project\Personal\VideoFormContent\FimoraProject\filmora-mcp" "D:\Project\Personal\Tools\filmora-mcp"
Get-ChildItem -Recurse -File "D:\Project\Personal\Tools\filmora-mcp" | Measure-Object   # expect 20 files
```

If the copy brought along `__pycache__`, `_wfp_backups` or any media that the
other thread produced in that folder, delete those from the **copy** before
`git init`:

```powershell
cd "D:\Project\Personal\Tools\filmora-mcp"
Get-ChildItem -Recurse -Directory -Include __pycache__,_wfp_backups | Remove-Item -Recurse -Force
Get-ChildItem -Recurse -File -Include *.mp4,*.wav,*.mp3,*.wfp | Remove-Item -Force
```

The repo lives at `D:\Project\Personal\Tools\filmora-mcp` from here on, and
every command below runs there.

One thing to know about the MCP registration: the Filmora MCP server is registered in Claude Code
and in Claude Desktop by its old path. Those point at the separate working copy
at `FimoraProject\filmora_mcp\server.py`, a different folder that is **not**
moving, so nothing breaks today. If Zanis later wants both to be the same copy, repoint them at
`D:\Project\Personal\Tools\filmora-mcp\filmora_mcp\server.py`:

```powershell
claude mcp remove filmora
claude mcp add filmora -- python "D:\Project\Personal\Tools\filmora-mcp\filmora_mcp\server.py"
```

and edit the same path in `%APPDATA%\Claude\claude_desktop_config.json`, then
restart the desktop app. Ask him first; it is not needed to publish.

## 1. Check the tools

```powershell
git --version
gh --version
gh auth status
```

- No `git`: install from https://git-scm.com/download/win, then reopen the shell.
- No `gh`: `winget install --id GitHub.cli`, then reopen the shell.
- `gh auth status` says not logged in: `gh auth login` and choose **GitHub.com**,
  **HTTPS**, **Login with a web browser**. Zanis has to approve it in the browser;
  do not ask him to paste a token anywhere.

If `gh` cannot be installed, use the fallback in section 7.

## 2. Two things to decide first

1. **The licence name.** `LICENSE` currently says `Copyright (c) 2026 Zanis`.
   Ask Zanis whether he wants his real name or his GitHub handle there, and edit
   that one line. Do not change the rest of the MIT text.
2. **Public or private.** The commands below use `--public`. If he is not sure,
   `--private` is the safe choice; it can be flipped later in the repo settings.

## 3. Make the first commit

```powershell
cd "D:\Project\Personal\Tools\filmora-mcp"
git init
git add .
git status
```

**Read `git status` before committing.** The list should be only these 19 files:

```
.gitignore
LICENSE
README.md
PUBLISHING.md
mcp_config.example.json
docs/video-rules.md
docs/wfp-format.md
examples/are-you-okay.json
examples/lines.txt
factory/build.py
factory/common.py
factory/render.py
factory/timing.py
filmora_mcp/catalog.json
filmora_mcp/filmora_wfp.py
filmora_mcp/mediaprobe.py
filmora_mcp/mp4probe.py
filmora_mcp/server.py
filmora_mcp/templates.json
skills/filmora-editing/SKILL.md
```

If anything else appears, stop and look at it. In particular there must be **no**
`.mp4`, `.wav`, `.mp3`, `.wfp`, `__pycache__`, `_wfp_backups` or `export/`
entries. `.gitignore` covers them, but check rather than assume: media files
bloat the repo permanently and cannot be removed by a later commit.

Then:

```powershell
git commit -m "Filmora MCP server and video factory"
git branch -M main
```

## 4. Check nothing personal is in the code

This repo was cleaned already: the Windows username and the `D:`/`G:` paths were
taken out of `catalog.json` and `templates.json`, and Filmora's AppData paths are
stored as `${APPDATA}`, which `server.py` expands at load. Verify it anyway,
because it is cheap and permanent once pushed:

```powershell
git grep -n -i -e "conca" -e "My Drive" -e "VideoFormContent" -e "C:\\Users\\" -e "AYO_voice"
```

Expect **no output**. A hit in `README.md` or `PUBLISHING.md` showing a path as an
example is fine; a hit inside `filmora_mcp\` or `factory\` is not, and should be
replaced with a placeholder before the push.

Also confirm `examples\are-you-okay.json` holds only relative paths plus the
`device_dir` placeholder `D:\Video\production\...`, which is already fake.

## 5. Create the repo and push

```powershell
gh repo create filmora-mcp --public --source=. --push --description "Edit Wondershare Filmora projects (.wfp) from an MCP client, and build short vertical videos from one spec file."
```

That single command creates `filmora-mcp` under Zanis's account, adds it as
`origin`, and pushes `main`. Report the URL it prints.

## 6. After the push

```powershell
gh repo view --web
```

Worth doing, in this order:

1. **Topics**, so people can find it:
   ```powershell
   gh repo edit --add-topic mcp --add-topic filmora --add-topic video-editing --add-topic model-context-protocol --add-topic ffmpeg --add-topic claude
   ```
2. **Check the README renders**: the tool table, the code blocks, and the link to
   the CapCut repo in Acknowledgments.
3. **Tag the first version**, since the server reports `1.1.0`:
   ```powershell
   git tag -a v1.1.0 -m "First release: 21 tools, factory scripts, editing skill"
   git push origin v1.1.0
   gh release create v1.1.0 --title "v1.1.0" --notes "Filmora MCP server (21 tools), the spec-driven factory scripts, and the filmora-editing skill. Decoded on Filmora 16.0.16.22973 (Windows)."
   ```

Do **not** attach any video, project file or font to the release.

## 7. Fallback without the GitHub CLI

Zanis creates an empty repo at https://github.com/new named `filmora-mcp`, with
**no** README, **no** .gitignore and **no** licence, because the folder already
has all three. Then:

```powershell
cd "D:\Project\Personal\Tools\filmora-mcp"
git remote add origin https://github.com/<his-username>/filmora-mcp.git
git push -u origin main
```

## 8. If something goes wrong

| what you see | what it means |
| --- | --- |
| `remote origin already exists` | `git remote set-url origin <url>` instead of `add` |
| `failed to push some refs` | the GitHub repo was created with a README; `git pull --rebase origin main` then push again |
| `Authentication failed` | `gh auth login` again, or `gh auth refresh -s repo` |
| `Updates were rejected` on a fresh repo | you are on `master`, not `main`; `git branch -M main` then push |
| the repo is empty on GitHub after a push | you pushed a branch nobody is watching; `git push -u origin main` |

Do not force-push, and do not rewrite history to fix a mistake in the first
commit. If a media file slipped in, say so and ask before doing anything: the
clean fix is to delete the repo on GitHub and push again from a corrected commit,
and that is Zanis's call.

## What this repo is, in one paragraph

A `.wfp` is a ZIP of plain JSON, so `filmora_mcp/` reads and rewrites Filmora
projects without opening Filmora, and exposes 21 tools over MCP stdio. `factory/`
turns one JSON spec into both the editable `.wfp` and the MP4 to upload, with
captions timed to the voice-over and the mix at -14 LUFS. `skills/` holds the
skill that teaches a Claude client when to use it all. Python standard library
only; ffmpeg is needed for the factory scripts alone.
