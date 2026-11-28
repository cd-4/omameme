# Omameme

Index, tag, and sort memes from the keyboard, and drag them out of a search
popout into a browser. An Omarchy shell plugin in three parts:

| Part | File | What it does |
|------|------|--------------|
| Bar widget | `BarWidget.qml` | Frog icon in the bar; opens the search popout |
| Overlay | `Manager.qml` | The manager: rename, tag, zoom, scrub, sort into folders |
| Service | `Service.qml` | Background job that re-finds memes moved outside the plugin |

Everything is stored by `memes.py` (Python standard library only) in SQLite:
each meme's SHA-256 content hash, its path, and its tags.

## Install

```bash
omarchy plugin add https://github.com/cd-4/omameme --enable
```

Needs `python3`. Video stills use `ffmpegthumbnailer` (or `ffmpeg`), video
playback in the manager uses `qt6-multimedia`, and Enter-to-copy uses
`wl-copy`; without them those parts are skipped and the rest still works.

Optional keybindings, in `~/.config/hypr/bindings.lua`:

```lua
o.bind("SUPER + ALT + M", "Omameme search", { ipc = "omameme.search" })
o.bind("SUPER + CTRL + M", "Omameme manager", { panel = "cd-4.omameme" })
```

## Opening it

```bash
omarchy-shell omameme search              # toggle the search popout
omarchy-shell shell toggle cd-4.omameme   # toggle the manager
```

Left-click the frog for the popout, right-click it for the manager.

## Search popout

Type to filter by file name, folder, or tag; a word starting with `#` matches
tags only. Arrows (or Ctrl+h/j/k/l) move, Enter copies the file to the
clipboard, Ctrl+E opens it in the manager. Drag a meme out of the popout and
drop it on any window that accepts files; the popout gets out of the way as
the drag starts.

## Manager keys

Arrow keys work wherever h/j/k/l do.

| Key | Action |
|-----|--------|
| `j` / `k` | Next / previous meme |
| `r` | Rename (the extension is kept) |
| `?` | Add a tag. Shift+J / Shift+K (or Down / Up) walk the dropdown of tags used before, Enter adds, Enter on an empty line finishes |
| `x` | Remove a tag |
| `/` | Move into a folder: `j`/`k` choose, Space or `l` opens, `h` or Backspace goes up, `+` makes a folder here, Enter moves |
| `f` | Filter the list |
| `i` / `o`, `+` / `-` | Zoom in / out (pictures and videos); `0` resets |
| `w` `a` `s` `d` | Pan a picture |
| `a` / `d` | On a video: back / forward 5 s; with Shift, 1 s |
| `w` / `s`, `h` / `l` | Pan a zoomed video |
| Space, `m` | Pause, mute (videos start muted) |
| `,` | Settings |
| F5 | Rescan the meme folder |
| Esc | Clear the filter, then close |

## The meme folder and the background job

Memes live under a base folder, `~/Memes` unless changed in settings. Files
put there by any means are indexed the next time the popout or manager opens.

Every 6 hours (configurable, or off) the service checks the index against the
disk. A meme that is no longer where the index says is looked for under the
base folder by size and then by content hash; found, it keeps its tags at the
new path. The job never walks anything outside the base folder, so a meme
moved to a folder outside it stays indexed there, but will not be found again
if it is later moved by hand.

## Files

```
~/.config/omameme/config.json     settings (base_dir, repair_enabled, repair_interval_hours)
~/.local/share/omameme/memes.db   the index
~/.cache/omameme/thumbs/          video stills, safe to delete
```

## Command line

```bash
python3 memes.py scan                      # index new files, repair moved ones
python3 memes.py list                      # everything, as JSON
python3 memes.py config set base_dir ~/Pictures/Memes
python3 memes.py config set repair_enabled off
python3 memes.py config set repair_interval_hours 24
python3 memes.py prune                     # forget memes whose files are gone for good
```

## Tests

```bash
python3 tests/test_memes.py
node tests/test_model.js
```
