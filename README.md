<p align="center">
  <img src="browser/extension/icon-128.png" width="96" alt="Omameme frog">
</p>

<h1 align="center">Omameme</h1>

<p align="center">
  A meme library for <a href="https://omarchy.org">Omarchy</a>, run from the keyboard.<br>
  Save memes from anywhere, tag and sort them without touching the mouse,<br>
  then find one in a keystroke and drag it into the conversation.
</p>

<p align="center">
  <img src="docs/manager.png" alt="The Omameme manager: a list of memes with tags and folders beside a large preview of a rocket launch">
</p>

## What it does

- **Find a meme fast.** A search popout opens from the bar or a hotkey. Type
  part of a name or a `#tag`, and drag the result straight into a browser,
  chat app, or anything else that takes files. The ones you use most recently
  come first.
- **Sort from the keyboard.** A full-screen manager steps through your memes
  with `j`/`k`: rename, tag, zoom, scrub through videos, and file them into
  folders, all without the mouse.
- **Save from anywhere.** Copy a picture and press a hotkey. Highlight a link
  and press a hotkey. Or right-click a picture in the browser and choose
  "Add to Omameme".
- **Never lose track.** Every meme is indexed by the hash of its content, so
  tags follow a file even when it is moved or renamed outside Omameme.
- **Nothing is final.** Deleting goes to the Trash, and `u` undoes renames,
  tags, moves, deletes, and saves.

<table>
  <tr>
    <td width="38%" valign="top">
      <img src="docs/search.png" alt="The search popout: a grid of meme thumbnails under a search line">
      <p align="center"><sub>The search popout. Drag a meme out, or press Enter to copy it.</sub></p>
    </td>
    <td width="62%" valign="top">
      <img src="docs/tagging.png" alt="Adding a tag, with a dropdown of tags used before">
      <p align="center"><sub>Tagging, with the tags you have used before on offer.</sub></p>
      <img src="docs/folders.png" alt="Moving a meme into a folder">
      <p align="center"><sub>Filing a meme into a folder.</sub></p>
    </td>
  </tr>
</table>

<sub>The pictures in the manager screenshots are backgrounds from Omarchy's
themes.</sub>

## Install

```bash
omarchy plugin add https://github.com/cd-4/omameme --enable
```

A frog appears in the bar. Left-click it for the search popout, right-click
it for the manager.

Then add the keybindings to `~/.config/hypr/bindings.lua`:

```lua
o.bind("SUPER + D", "Omameme search", { ipc = "omameme.search" })
o.bind("SUPER + SHIFT + D", "Omameme manager", { panel = "cd-4.omameme" })
o.bind("SUPER + SHIFT + V", "Save clipboard to Omameme", { ipc = "omameme.saveClipboard" })
o.bind("SUPER + SHIFT + U", "Save highlighted link to Omameme", { ipc = "omameme.saveSelection" })
```

Omameme needs `python3`. These are optional, and each part that wants one is
skipped without it:

| Package | Used for |
|---------|----------|
| `wl-clipboard` | Saving from and copying to the clipboard |
| `libnotify` (`notify-send`) | The "Saved to Omameme" notification |
| `ffmpegthumbnailer` or `ffmpeg` | Stills for videos |
| `qt6-multimedia` | Playing videos in the manager |
| `imagemagick` | Showing AVIF, HEIC and JPEG XL pictures |

## Getting memes in

| How | What happens |
|-----|--------------|
| Copy a picture, files, or a link, then `SUPER + SHIFT + V` | Whatever is on the clipboard is saved. A copied GIF is fetched from its page address when the clipboard has one, so it keeps moving |
| Highlight a link, then `SUPER + SHIFT + U` | The link is downloaded. No copying needed |
| `Ctrl+V` in the popout or the manager | Same as the clipboard hotkey |
| Right-click a picture in the browser | "Add to Omameme", with the [browser extension](#browser-extension) |
| Put files in `~/Memes` yourself | Indexed the next time the popout or manager opens |

A notification says what was saved and goes away on its own.

Only pictures and videos are kept. What arrives is checked by its content
rather than its name, so a link to a web page is refused, and something
already in the library is not saved twice. Downloads use http or https only,
with a 20 second timeout and a 200 MB limit.

Supported: `png` `jpg` `gif` `webp` `bmp` `tiff` `svg` `avif` `heic` `jxl`,
and `mp4` `mov` `webm` `mkv` `avi` `m4v` `wmv` `flv` `mpg` `ogv` `3gp`.

## Search popout

Open it with `SUPER + D` or a click on the frog.

| Key | Action |
|-----|--------|
| Type | Filter by file name, folder, or tag. A word starting with `#` matches tags only |
| Arrows, or `Ctrl` + `h` `j` `k` `l` | Move through the results |
| Drag | Carry a meme into another window. The popout gets out of the way as the drag starts |
| `Enter` | Copy the meme to the clipboard |
| `Ctrl+V` | Save what is on the clipboard |
| `Ctrl+E` | Open the meme in the manager |
| `Esc` | Clear the search, then close |

Enter copies a still as image data, which chat apps and browsers paste
directly. A GIF or video is copied as a file; dragging is the surer way to
send those.

The popout opens in the top right corner, and settings can put it in any
other.

## Manager

Open it with `SUPER + SHIFT + D` or a right-click on the frog. Arrow keys work
wherever `h` `j` `k` `l` do.

| Key | Action |
|-----|--------|
| `j` / `k` | Next / previous meme |
| `r` | Rename. The extension is kept |
| `?` | Add a tag. `Shift+J` / `Shift+K` or Down / Up walk the dropdown of tags used before, `Enter` adds, `Enter` on an empty line finishes |
| `x` | Remove a tag |
| `/` | Move into a folder: `j` / `k` choose, `Space` or `l` opens, `h` or `Backspace` goes up, `+` makes a folder here, `Enter` moves |
| `Backspace` | Delete, to the Trash. Asks first unless turned off in settings |
| `u` / `U` | Undo / redo |
| `Ctrl+V` | Save what is on the clipboard |
| `f` | Filter the list. `:dupes` shows identical copies side by side, `:untagged` shows memes with no tags |
| `,` | Settings |
| `F5` | Rescan the meme folder |
| `Esc` | Clear the filter, then close |

Looking closer:

| Key | On a picture | On a video |
|-----|--------------|------------|
| `i` / `o` or `+` / `-` | Zoom in / out | Zoom in / out |
| `0` | Reset the view | Reset the view |
| `w` `a` `s` `d` | Pan | `a` / `d` seek 5 seconds, 1 second with `Shift`; `w` / `s` pan |
| `h` / `l` | Pan sideways | Pan sideways |
| `Space` | | Pause |
| `m` | | Mute. Videos start muted |

## Deleting, undo, and duplicates

A deleted meme goes to the desktop Trash, where the file manager can see it
too. `u` brings it back with its tags; emptying the Trash is what removes it
for good.

Undo and redo cover renames, tags, moves, deletes, and saves, and the history
is kept when the manager closes.

Memes with identical content are marked in the list, and settings shows how
many there are. Deleting one of a set of copies moves its tags onto the ones
that stay. Only byte-identical files count as copies: a resized or
re-compressed version is a different file.

## The meme folder and the background job

Memes live under one base folder, `~/Memes` unless changed in settings.

Every 6 hours a background job checks the library against the disk. A meme
that is no longer where the index says is looked for under the base folder by
size and then by content hash; found, it keeps its tags at the new path. The
job can be given a different interval or turned off in settings.

The job never looks outside the base folder. A meme moved to a folder outside
it stays in the library, but will not be found again if it is later moved by
hand. The folder picker says so when you step outside.

## Settings

Press `,` in the manager.

| Setting | Default |
|---------|---------|
| Meme folder | `~/Memes` |
| Find moved memes in the background | On |
| Check every | 6 hours |
| Ask before deleting | On |
| Search popout corner | Top right |

They are kept in `~/.config/omameme/config.json`, and `memes.py config set`
changes them from a terminal.

## Browser extension

Adds "Add to Omameme" to the right-click menu of pictures, videos, and links:

```bash
~/.config/omarchy/plugins/cd-4.omameme/browser/install.sh
```

Restart the browser afterwards. `install.sh --uninstall` reverses it.

The installer registers a small helper with each Chromium-family browser and
Firefox it finds a profile for, and adds the extension to Chromium's
`--load-extension` list in `~/.config/chromium-flags.conf`, the way Omarchy
loads its own extensions.

The browser fetches the picture itself when it can, so pictures behind a login
still arrive, then hands it to the helper, which saves it and shows the
notification. For that the extension asks for access to all sites; it reads a
page only when you choose "Add to Omameme" on something in it.

Other Chromium-family browsers load it from `chrome://extensions`: turn on
Developer mode, choose "Load unpacked", and pick `browser/extension`. Firefox
loads it from `about:debugging` as a temporary add-on, which it forgets when
it closes.

## How it is built

| Part | File | Role |
|------|------|------|
| Bar widget | `BarWidget.qml` | The frog and the search popout |
| Overlay | `Manager.qml` | The manager |
| Service | `Service.qml` | The background job |
| Backend | `memes.py` | The index, in SQLite. Python standard library only |
| Browser | `browser/` | The extension and its helper |

```
~/.config/omameme/config.json     settings
~/.local/share/omameme/memes.db   the index: content hash, path, tags, use
~/.cache/omameme/thumbs/          video stills, safe to delete
~/.local/share/Trash/             where deleted memes go
```

The backend also works on its own:

```bash
python3 memes.py scan                      # index new files, repair moved ones
python3 memes.py list                      # everything, as JSON
python3 memes.py import-url <link>         # download a picture or video
python3 memes.py import-file <path>...     # copy files in
python3 memes.py undo                      # take back the last change
python3 memes.py config set popout_corner bottom-left
python3 memes.py prune                     # forget memes whose files are gone for good
```

Tests:

```bash
python3 tests/test_memes.py
node tests/test_model.js
```

## License

MIT
