import QtQuick
import Quickshell
import Quickshell.Wayland
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "MemeModel.js" as MemeModel

// The Omameme manager: a keyboard-driven overlay for going through the index,
// renaming, tagging, and sorting memes into folders.
//
//   j/k or Down/Up   next / previous meme        f   filter by name or #tag
//   r                rename                      ?   add a tag     x  remove one
//   /                move into a folder          ,   settings      F5 rescan
//   Backspace        delete (to the Trash)       u   undo          U  redo
//   Ctrl+V           save what is on the clipboard
//   i/o or +/-       zoom in / out               0   reset the view
//   images           WASD pan
//   videos           A/D seek 5s, Shift+A/D 1s, W/S and h/l (or Left/Right) pan,
//                    Space pause, m mute
//
// Arrow keys do whatever h/j/k/l do, in every list.
Item {
  id: root

  property string omarchyPath: ""
  property var shell: null
  property var manifest: null
  property bool opened: false

  // --- index -----------------------------------------------------------------

  property var memes: []
  property var view: []
  property var allTags: []
  property var config: ({})
  property string baseDir: ""
  property int missing: 0
  property int duplicates: 0
  property bool loaded: false
  property bool scanning: false
  property int wantedId: -1
  property string filterText: ""
  property int index: 0

  readonly property var current: view.length > 0 ? view[Math.max(0, Math.min(index, view.length - 1))] : null
  readonly property int currentId: current ? current.id : -1
  readonly property bool isVideo: !!current && current.kind === "video"

  // --- interaction state -----------------------------------------------------

  // browse | filter | rename | tag | untag | dirs | mkdir | settings | setting | confirm
  property string mode: "browse"
  readonly property bool textMode: mode === "filter" || mode === "rename" || mode === "tag"
    || mode === "mkdir" || mode === "setting"

  property real zoom: 1
  property real panX: 0
  property real panY: 0
  property bool muted: true
  property string videoPath: ""
  property int animatedFailedId: -1
  property bool videoUnavailable: false

  property var suggestions: []
  property int suggestionIndex: -1

  property string dirPath: ""
  property string dirParent: ""
  property bool dirInBase: true
  property var dirEntries: []
  property int dirIndex: 0
  property string lastDir: ""

  property int settingIndex: 0
  property string settingKey: ""

  property string flashText: ""
  property bool flashError: false

  // --- look ------------------------------------------------------------------

  readonly property color background: Commons.Color.menu.background
  readonly property color foreground: Commons.Color.menu.text
  readonly property color dim: Util.alpha(foreground, 0.6)
  readonly property color faint: Util.alpha(foreground, 0.12)
  readonly property color accent: Commons.Color.menu.selectedText
  readonly property color selectedFill: Commons.Color.menu.selectedBackground
  readonly property color urgent: Commons.Color.urgent
  readonly property var borderSpec: Border.surfaceSpec("menu", "border", Commons.Color.menu.border, Math.max(1, Style.space(2)))
  readonly property string fontFamily: Style.font.menuFamily
  readonly property int pad: Style.spacing.panelPadding
  readonly property int rowHeight: Math.max(Style.space(30), Style.font.body + Style.spacing.controlPaddingY * 2)

  readonly property string pluginId: (manifest && manifest.id) || "cd-4.omameme"

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }
  Backend { id: backend }

  component Label: Text {
    textFormat: Text.PlainText
    color: Commons.Color.menu.text
    font.family: Style.font.menuFamily
    font.pixelSize: Style.font.body
    elide: Text.ElideRight
  }

  // --- lifecycle -------------------------------------------------------------

  function open(payloadJson) {
    var wanted = -1
    try {
      var payload = JSON.parse(payloadJson || "{}")
      if (payload && Number(payload.id) > 0) wanted = Number(payload.id)
    } catch (e) {
      wanted = -1
    }
    root.mode = "browse"
    root.flashText = ""
    if (wanted >= 0 && root.filterText !== "") root.filterText = ""
    root.opened = true
    root.refresh(wanted)
    root.focusNow()
  }

  function close() {
    root.opened = false
    root.videoPath = ""
  }

  function dismiss() {
    root.close()
    if (root.shell && typeof root.shell.hide === "function") root.shell.hide(root.pluginId)
  }

  function toggle() {
    if (root.opened) root.dismiss()
    else root.open("{}")
  }

  function focusNow() {
    Qt.callLater(function() {
      if (!root.opened) return
      if (root.textMode) prompt.forceActiveFocus()
      else keyCatcher.forceActiveFocus()
    })
  }

  onModeChanged: focusNow()

  function flash(text, isError) {
    root.flashText = String(text || "").slice(0, 240)
    root.flashError = isError === true
    if (root.flashText !== "") flashTimer.restart()
  }

  Timer {
    id: flashTimer
    interval: 6000
    onTriggered: root.flashText = ""
  }

  // --- index -----------------------------------------------------------------

  // Shows what the index already holds at once, then again once the meme
  // folder has been rescanned; hashing a folder of new files can take a while.
  function refresh(selectId) {
    if (selectId >= 0) root.wantedId = selectId
    root.scanning = true
    backend.run(["list"], function(result) { root.applyIndex(result, false) })
    backend.run(["sync"], function(result) {
      root.scanning = false
      root.applyIndex(result, true)
    })
  }

  function applyIndex(result, last) {
    if (!result.ok) {
      if (last) {
        root.loaded = true
        root.flash(result.error, true)
      }
      return
    }
    var data = MemeModel.sanitize(result)
    var keep = root.currentId
    if (root.wantedId >= 0 && MemeModel.indexOfId(data.memes, root.wantedId) >= 0) {
      keep = root.wantedId
      root.wantedId = -1
    }
    if (last) root.wantedId = -1
    root.memes = data.memes
    root.allTags = data.tags
    root.baseDir = data.baseDir
    root.missing = data.missing
    root.duplicates = data.duplicates
    root.config = result.config && typeof result.config === "object" ? result.config : ({})
    root.loaded = true
    root.rebuild(keep)
  }

  // Re-read the index after a change made elsewhere in it (undo, delete,
  // paste), optionally landing on one meme.
  function reload(selectId) {
    if (selectId >= 0) root.wantedId = selectId
    backend.run(["list"], function(result) { root.applyIndex(result, true) })
  }

  // --- delete, undo, paste -------------------------------------------------------

  function requestDelete() {
    if (!root.current) return
    if (root.config.confirm_delete === false) root.deleteCurrent()
    else root.mode = "confirm"
  }

  // To the Trash, never gone outright: u (or the file manager) brings it back.
  function deleteCurrent() {
    if (!root.current) { root.mode = "browse"; return }
    backend.run(["trash", root.current.id], function(result) {
      root.mode = "browse"
      if (!result.ok) { root.flash(result.error, true); return }
      root.flash(strings.t(result.merged === true ? "flash.deletedMerged" : "flash.deleted")
        .arg(String(result.name || "")), false)
      root.reload(-1)
    })
  }

  function history(command) {
    backend.run([command], function(result) {
      if (!result.ok) {
        root.flash(result.error, true)
        root.reload(-1)
        return
      }
      if (result.nothing === true) {
        root.flash(strings.t(command === "undo" ? "flash.nothingToUndo" : "flash.nothingToRedo"), false)
        return
      }
      root.flash(strings.t("flash." + String(result.direction) + "." + String(result.action))
        .arg(String(result.name || "")), false)
      root.reload(result.meme ? Number(result.meme.id) || -1 : -1)
    })
  }

  // Ctrl+V: a copied picture, copied files, or a copied link become a meme.
  function pasteIn() {
    backend.run(["import-clipboard"], function(result) {
      if (!result.ok) { root.flash(result.error, true); return }
      var name = result.meme ? String(result.meme.name || "") : ""
      if (result.added > 0) {
        if (root.filterText !== "") root.filterText = ""
        root.flash(strings.t("flash.saved").arg(name), false)
      } else {
        root.flash(strings.t("flash.duplicate").arg(name), false)
      }
      root.reload(result.meme ? Number(result.meme.id) || -1 : -1)
    })
  }

  // Refilter. keepId >= 0 follows that meme; otherwise the cursor keeps its
  // place in the list, which is what sorting one meme after another wants.
  function rebuild(keepId) {
    root.view = MemeModel.filter(root.memes, root.filterText, 0)
    var at = keepId >= 0 ? MemeModel.indexOfId(root.view, keepId) : -1
    root.index = Math.max(0, Math.min(at >= 0 ? at : root.index, root.view.length - 1))
    Qt.callLater(root.reveal)
  }

  function reveal() {
    if (root.view.length > 0) list.positionViewAtIndex(root.index, ListView.Contain)
  }

  function step(delta) {
    if (root.view.length === 0) return
    root.index = Math.max(0, Math.min(root.view.length - 1, root.index + delta))
    root.reveal()
  }

  function startFilter() {
    prompt.text = root.filterText
    root.mode = "filter"
  }

  function setFilter(text) {
    if (text === root.filterText) return
    var keep = root.currentId
    root.filterText = text
    root.rebuild(keep)
  }

  function applyMeme(raw, follow) {
    var meme = MemeModel.sanitizeOne(raw)
    if (!meme) return
    root.memes = MemeModel.withMeme(root.memes, meme)
    root.rebuild(follow ? meme.id : -1)
  }

  onCurrentIdChanged: {
    root.zoom = 1
    root.panX = 0
    root.panY = 0
    root.videoPath = ""
    videoSettle.restart()
  }

  // Hold a video back until the cursor rests, so running down the list with
  // j does not start and drop a player per row.
  Timer {
    id: videoSettle
    interval: 160
    onTriggered: root.videoPath = root.opened && root.isVideo ? root.current.path : ""
  }

  // --- view ------------------------------------------------------------------

  function clampPan() {
    var maxX = stage.width * (root.zoom - 1) / 2
    var maxY = stage.height * (root.zoom - 1) / 2
    root.panX = Math.max(-maxX, Math.min(maxX, root.panX))
    root.panY = Math.max(-maxY, Math.min(maxY, root.panY))
  }

  function zoomBy(factor) {
    var next = Math.max(1, Math.min(8, root.zoom * factor))
    // Keep what is in the middle of the viewport in the middle.
    root.panX = root.panX * next / root.zoom
    root.panY = root.panY * next / root.zoom
    root.zoom = Math.abs(next - 1) < 0.01 ? 1 : next
    root.clampPan()
  }

  // Moves the viewport over the picture, so the picture slides the other way.
  function pan(dx, dy) {
    root.panX -= dx * stage.width * 0.12
    root.panY -= dy * stage.height * 0.12
    root.clampPan()
  }

  function resetView() {
    root.zoom = 1
    root.panX = 0
    root.panY = 0
  }

  function seek(ms) {
    if (videoLoader.item) videoLoader.item.seekBy(ms)
  }

  // --- rename and tags -------------------------------------------------------

  function startRename() {
    if (!root.current) return
    prompt.text = MemeModel.stem(root.current.name)
    root.mode = "rename"
    prompt.selectAll()
  }

  function startTag() {
    if (!root.current) return
    prompt.text = ""
    root.mode = "tag"
    root.updateSuggestions()
  }

  function startUntag() {
    if (!root.current) return
    if (root.current.tags.length === 0) { root.flash(strings.t("flash.noTags"), false); return }
    root.suggestionIndex = 0
    root.mode = "untag"
  }

  function updateSuggestions() {
    root.suggestions = root.current
      ? MemeModel.suggestions(root.allTags, prompt.text, root.current.tags, 8) : []
    root.suggestionIndex = -1
  }

  function moveSuggestion(delta) {
    var count = root.mode === "untag" ? (root.current ? root.current.tags.length : 0) : root.suggestions.length
    var lowest = root.mode === "untag" ? 0 : -1
    root.suggestionIndex = Math.max(lowest, Math.min(count - 1, root.suggestionIndex + delta))
  }

  function removeSelectedTag() {
    if (!root.current) return
    var name = root.current.tags[root.suggestionIndex]
    if (!name) return
    backend.run(["untag", root.current.id, name], function(result) {
      if (!result.ok) { root.flash(result.error, true); return }
      root.allTags = MemeModel.sanitize({ tags: result.tags }).tags
      root.applyMeme(result.meme, true)
      var left = root.current ? root.current.tags.length : 0
      if (left === 0) root.mode = "browse"
      else root.suggestionIndex = Math.min(root.suggestionIndex, left - 1)
    })
  }

  // --- folders ---------------------------------------------------------------

  function startDirs() {
    if (!root.current) return
    var start = root.lastDir !== "" ? root.lastDir : root.baseDir
    // Shown at once; its folders arrive a moment later.
    root.dirPath = start
    root.dirParent = ""
    root.dirEntries = []
    root.dirIndex = 0
    root.dirInBase = true
    root.mode = "dirs"
    root.loadDirs(start, "")
  }

  function loadDirs(path, selectName) {
    backend.run(["dirs", path], function(result) {
      if (!result.ok) { root.flash(result.error, true); return }
      var entries = []
      var raw = Array.isArray(result.dirs) ? result.dirs : []
      for (var i = 0; i < raw.length && entries.length < 2000; i++) {
        if (raw[i] && typeof raw[i].path === "string" && raw[i].path.charAt(0) === "/")
          entries.push({ name: String(raw[i].name || "").slice(0, 255), path: raw[i].path })
      }
      root.dirPath = String(result.path || "")
      root.dirParent = String(result.parent || "")
      root.dirInBase = result.in_base === true
      root.dirEntries = entries
      var at = 0
      for (var j = 0; j < entries.length; j++) if (entries[j].name === selectName) at = j + 1
      root.dirIndex = at
      Qt.callLater(function() { dirList.positionViewAtIndex(root.dirIndex, ListView.Contain) })
    })
  }

  // Row 0 is the folder being looked at; the rest are the folders inside it.
  readonly property string dirTarget: dirIndex <= 0 || dirIndex > dirEntries.length
    ? dirPath : dirEntries[dirIndex - 1].path

  function moveDir(delta) {
    root.dirIndex = Math.max(0, Math.min(root.dirEntries.length, root.dirIndex + delta))
    dirList.positionViewAtIndex(root.dirIndex, ListView.Contain)
  }

  function enterDir() {
    if (root.dirIndex > 0 && root.dirIndex <= root.dirEntries.length)
      root.loadDirs(root.dirEntries[root.dirIndex - 1].path, "")
  }

  function leaveDir() {
    if (root.dirParent === "") return
    var from = root.dirPath.slice(root.dirPath.lastIndexOf("/") + 1)
    root.loadDirs(root.dirParent, from)
  }

  function confirmDir() {
    if (!root.current || root.dirTarget === "") return
    var target = root.dirTarget
    var before = root.current.path
    backend.run(["move", root.current.id, target], function(result) {
      if (!result.ok) { root.flash(result.error, true); return }
      root.lastDir = root.dirPath
      root.mode = "browse"
      root.applyMeme(result.meme, false)
      if (result.meme && result.meme.path === before) root.flash(strings.t("flash.alreadyThere").arg(root.shortPath(target)), false)
      else if (result.outside_base === true) root.flash(strings.t("flash.movedOutside").arg(root.shortPath(target)).arg(root.shortPath(root.baseDir)), true)
      else root.flash(strings.t("flash.moved").arg(root.shortPath(target)), false)
    })
  }

  function startMkdir() {
    prompt.text = ""
    root.mode = "mkdir"
  }

  // A path as the user thinks of it: under the meme folder, or under home.
  function shortPath(path) {
    var text = String(path || "")
    var home = String(Quickshell.env("HOME") || "")
    if (home !== "" && (text === home || text.indexOf(home + "/") === 0)) return "~" + text.slice(home.length)
    return text
  }

  // --- settings --------------------------------------------------------------

  readonly property var settingRows: [
    { key: "base_dir", label: strings.t("settings.baseDir"), value: String(config.base_dir || "") },
    { key: "repair_enabled", label: strings.t("settings.repair"),
      value: config.repair_enabled === false ? strings.t("settings.off") : strings.t("settings.on") },
    { key: "repair_interval_hours", label: strings.t("settings.interval"),
      value: strings.tn("settings.hours", Number(config.repair_interval_hours) || 6)
        .arg(Commons.I18n.formatNumber(Number(config.repair_interval_hours) || 6, 0)) },
    { key: "confirm_delete", label: strings.t("settings.confirmDelete"),
      value: config.confirm_delete === false ? strings.t("settings.off") : strings.t("settings.on") },
    { key: "popout_corner", label: strings.t("settings.corner"),
      value: strings.t("corner." + cornerOf(config)) },
    { key: "duplicates", label: strings.t("settings.duplicates"),
      value: duplicates > 0 ? strings.tn("settings.copies", duplicates).arg(Commons.I18n.formatNumber(duplicates, 0))
                            : strings.t("settings.none") },
    { key: "rescan", label: strings.t("settings.rescan"),
      value: missing > 0 ? strings.tn("settings.missing", missing).arg(Commons.I18n.formatNumber(missing, 0)) : "" }
  ]

  readonly property var corners: ["top-right", "bottom-right", "bottom-left", "top-left"]

  function cornerOf(settings) {
    var name = String(settings && settings.popout_corner || "")
    return corners.indexOf(name) !== -1 ? name : "top-right"
  }

  // Clockwise round the screen, or back the other way.
  function turnCorner(delta) {
    var at = corners.indexOf(cornerOf(root.config))
    root.setConfig("popout_corner", corners[(at + delta + corners.length) % corners.length])
  }

  function openSettings() {
    root.settingIndex = 0
    root.mode = "settings"
  }

  function setConfig(key, value, done) {
    backend.run(["config", "set", key, value], function(result) {
      if (!result.ok) { root.flash(result.error, true); return }
      root.config = result.config && typeof result.config === "object" ? result.config : root.config
      if (done) done()
    })
  }

  function activateSetting() {
    var row = root.settingRows[root.settingIndex]
    if (!row) return
    if (row.key === "rescan") {
      root.refresh(-1)
      root.flash(strings.t("flash.rescanning"), false)
    } else if (row.key === "repair_enabled" || row.key === "confirm_delete") {
      root.setConfig(row.key, root.config[row.key] === false ? "on" : "off")
    } else if (row.key === "popout_corner") {
      root.turnCorner(1)
    } else if (row.key === "duplicates") {
      root.setFilter(":dupes")
      root.mode = "browse"
    } else {
      root.settingKey = row.key
      prompt.text = row.key === "base_dir" ? String(root.config.base_dir || "")
        : String(Number(root.config.repair_interval_hours) || 6)
      root.mode = "setting"
      prompt.selectAll()
    }
  }

  function nudgeSetting(delta) {
    var row = root.settingRows[root.settingIndex]
    if (!row) return
    if (row.key === "repair_interval_hours")
      root.setConfig(row.key, (Number(root.config.repair_interval_hours) || 6) + delta)
    else if (row.key === "repair_enabled" || row.key === "confirm_delete")
      root.setConfig(row.key, delta > 0 ? "on" : "off")
    else if (row.key === "popout_corner")
      root.turnCorner(delta)
  }

  // --- text prompt -----------------------------------------------------------

  readonly property string promptLabel: mode === "rename" ? strings.t("prompt.rename")
    : mode === "tag" ? strings.t("prompt.tag")
    : mode === "mkdir" ? strings.t("prompt.mkdir").arg(shortPath(dirPath))
    : mode === "filter" ? strings.t("prompt.filter")
    : mode === "setting" ? (settingKey === "base_dir" ? strings.t("settings.baseDir") : strings.t("settings.interval"))
    : ""

  function cancelPrompt() {
    if (root.mode === "filter") {
      root.setFilter("")
      root.mode = "browse"
    } else if (root.mode === "mkdir") {
      root.mode = "dirs"
    } else if (root.mode === "setting") {
      root.mode = "settings"
    } else {
      root.mode = "browse"
    }
  }

  function submitPrompt() {
    var text = String(prompt.text)
    if (root.mode === "filter") {
      root.mode = "browse"
    } else if (root.mode === "rename") {
      if (!root.current) { root.mode = "browse"; return }
      backend.run(["rename", root.current.id, text], function(result) {
        if (!result.ok) { root.flash(result.error, true); return }
        root.applyMeme(result.meme, true)
        root.mode = "browse"
      })
    } else if (root.mode === "tag") {
      var chosen = root.suggestionIndex >= 0 ? root.suggestions[root.suggestionIndex] : text
      // Enter on an empty line is how adding tags ends.
      if (!root.current || String(chosen || "").trim() === "") { root.mode = "browse"; return }
      backend.run(["tag", root.current.id, chosen], function(result) {
        if (!result.ok) { root.flash(result.error, true); return }
        root.allTags = MemeModel.sanitize({ tags: result.tags }).tags
        root.applyMeme(result.meme, true)
        prompt.text = ""
        root.updateSuggestions()
      })
    } else if (root.mode === "mkdir") {
      backend.run(["mkdir", root.dirPath, text], function(result) {
        if (!result.ok) { root.flash(result.error, true); return }
        root.mode = "dirs"
        root.loadDirs(root.dirPath, String(result.name || ""))
      })
    } else if (root.mode === "setting") {
      var key = root.settingKey
      root.setConfig(key, text, function() {
        root.mode = "settings"
        if (key === "base_dir") root.refresh(-1)
      })
    }
  }

  // --- keys ------------------------------------------------------------------

  function browseKey(event) {
    var shift = (event.modifiers & Qt.ShiftModifier) !== 0
    var ctrl = (event.modifiers & Qt.ControlModifier) !== 0
    var key = event.key
    var text = event.text

    if (key === Qt.Key_Escape) {
      if (root.filterText !== "") root.setFilter("")
      else root.dismiss()
      return true
    }
    if (key === Qt.Key_F5 || (ctrl && key === Qt.Key_R)) {
      root.refresh(-1)
      root.flash(strings.t("flash.rescanning"), false)
      return true
    }
    if (ctrl && key === Qt.Key_V) { root.pasteIn(); return true }
    if (ctrl || (event.modifiers & (Qt.AltModifier | Qt.MetaModifier))) return false

    if (key === Qt.Key_Backspace || key === Qt.Key_Delete) { root.requestDelete(); return true }
    if (key === Qt.Key_U) { root.history(shift ? "redo" : "undo"); return true }
    if (key === Qt.Key_J || key === Qt.Key_Down) { root.step(1); return true }
    if (key === Qt.Key_K || key === Qt.Key_Up) { root.step(-1); return true }
    if (key === Qt.Key_PageDown) { root.step(10); return true }
    if (key === Qt.Key_PageUp) { root.step(-10); return true }
    if (key === Qt.Key_Home) { root.step(-root.view.length); return true }
    if (key === Qt.Key_End) { root.step(root.view.length); return true }

    if (text === "?") { root.startTag(); return true }
    if (text === "/") { root.startDirs(); return true }
    if (text === ",") { root.openSettings(); return true }
    if (text === "+" || text === "=" || key === Qt.Key_I) { root.zoomBy(1.25); return true }
    if (text === "-" || text === "_" || key === Qt.Key_O) { root.zoomBy(1 / 1.25); return true }
    if (text === "0") { root.resetView(); return true }

    if (key === Qt.Key_R) { root.startRename(); return true }
    if (key === Qt.Key_X) { root.startUntag(); return true }
    if (key === Qt.Key_F) { root.startFilter(); return true }
    if (key === Qt.Key_Q) { root.dismiss(); return true }
    if (key === Qt.Key_M) { root.muted = !root.muted; return true }
    if (key === Qt.Key_Space) {
      if (root.isVideo && videoLoader.item) videoLoader.item.togglePlaying()
      return true
    }

    // On a video A and D scrub; on a picture they pan with W and S.
    if (key === Qt.Key_A) {
      if (root.isVideo) root.seek(shift ? -1000 : -5000)
      else root.pan(-1, 0)
      return true
    }
    if (key === Qt.Key_D) {
      if (root.isVideo) root.seek(shift ? 1000 : 5000)
      else root.pan(1, 0)
      return true
    }
    if (key === Qt.Key_W) { root.pan(0, -1); return true }
    if (key === Qt.Key_S) { root.pan(0, 1); return true }
    if (key === Qt.Key_H || Util.readingKey(event) === Qt.Key_Left) { root.pan(-1, 0); return true }
    if (key === Qt.Key_L || Util.readingKey(event) === Qt.Key_Right) { root.pan(1, 0); return true }
    return false
  }

  function confirmKey(event) {
    var key = event.key
    if (key === Qt.Key_Return || key === Qt.Key_Enter || key === Qt.Key_Y) { root.deleteCurrent(); return true }
    if (key === Qt.Key_Escape || key === Qt.Key_N || key === Qt.Key_Q) { root.mode = "browse"; return true }
    return false
  }

  function untagKey(event) {
    var key = event.key
    if (key === Qt.Key_Escape || key === Qt.Key_Q) { root.mode = "browse"; return true }
    if (key === Qt.Key_J || key === Qt.Key_Down) { root.moveSuggestion(1); return true }
    if (key === Qt.Key_K || key === Qt.Key_Up) { root.moveSuggestion(-1); return true }
    if (key === Qt.Key_Return || key === Qt.Key_Enter || key === Qt.Key_X || key === Qt.Key_Delete) {
      root.removeSelectedTag()
      return true
    }
    return false
  }

  function dirsKey(event) {
    var key = event.key
    if (key === Qt.Key_Escape || key === Qt.Key_Q) { root.mode = "browse"; return true }
    if (key === Qt.Key_J || key === Qt.Key_Down) { root.moveDir(1); return true }
    if (key === Qt.Key_K || key === Qt.Key_Up) { root.moveDir(-1); return true }
    if (key === Qt.Key_Space || key === Qt.Key_L || Util.readingKey(event) === Qt.Key_Right) { root.enterDir(); return true }
    if (key === Qt.Key_Backspace || key === Qt.Key_H || Util.readingKey(event) === Qt.Key_Left) { root.leaveDir(); return true }
    if (key === Qt.Key_Return || key === Qt.Key_Enter) { root.confirmDir(); return true }
    if (event.text === "+" || event.text === "=") { root.startMkdir(); return true }
    return false
  }

  function settingsKey(event) {
    var key = event.key
    if (key === Qt.Key_Escape || key === Qt.Key_Q || event.text === ",") { root.mode = "browse"; return true }
    if (key === Qt.Key_J || key === Qt.Key_Down) { root.settingIndex = Math.min(root.settingRows.length - 1, root.settingIndex + 1); return true }
    if (key === Qt.Key_K || key === Qt.Key_Up) { root.settingIndex = Math.max(0, root.settingIndex - 1); return true }
    if (key === Qt.Key_Return || key === Qt.Key_Enter || key === Qt.Key_Space) { root.activateSetting(); return true }
    if (key === Qt.Key_L || Util.readingKey(event) === Qt.Key_Right) { root.nudgeSetting(1); return true }
    if (key === Qt.Key_H || Util.readingKey(event) === Qt.Key_Left) { root.nudgeSetting(-1); return true }
    return false
  }

  // Keys the text prompt keeps from being typed. Shift+J and Shift+K walk the
  // tag dropdown, which is why tags are lowercase; the arrows do the same.
  function promptKey(event) {
    var key = event.key
    var shift = (event.modifiers & Qt.ShiftModifier) !== 0
    if (key === Qt.Key_Escape) { root.cancelPrompt(); return true }
    if (key === Qt.Key_Return || key === Qt.Key_Enter) { root.submitPrompt(); return true }
    if (root.mode === "tag") {
      if (key === Qt.Key_Down || (shift && key === Qt.Key_J)) { root.moveSuggestion(1); return true }
      if (key === Qt.Key_Up || (shift && key === Qt.Key_K)) { root.moveSuggestion(-1); return true }
      if (key === Qt.Key_Tab && root.suggestions.length > 0) {
        prompt.text = root.suggestions[Math.max(0, root.suggestionIndex)]
        root.updateSuggestions()
        return true
      }
    }
    return false
  }

  // --- window ----------------------------------------------------------------

  OverlayWindow {
    id: panel
    shown: root.opened
    WlrLayershell.namespace: "omarchy-omameme"

    Rectangle {
      anchors.fill: parent
      color: Commons.Color.menu.scrim
    }

    MouseArea {
      anchors.fill: parent
      onClicked: root.dismiss()
    }

    BorderSurface {
      id: card
      width: Math.min(panel.width - Style.gapsOut * 8, Style.space(1500))
      height: Math.min(panel.height - Style.gapsOut * 8, Style.space(940))
      anchors.centerIn: parent
      radius: Style.cornerRadius
      color: root.background
      borderSpec: root.borderSpec
      padding: root.pad

      MouseArea {
        anchors.fill: parent
        onClicked: root.focusNow()
      }

      Item {
        id: keyCatcher
        anchors.fill: parent
        focus: true

        Keys.priority: Keys.BeforeItem
        Keys.onPressed: function(event) {
          if (root.textMode) return
          if (root.mode === "confirm") root.confirmKey(event)
          else if (root.mode === "untag") root.untagKey(event)
          else if (root.mode === "dirs") root.dirsKey(event)
          else if (root.mode === "settings") root.settingsKey(event)
          else root.browseKey(event)
          // Nothing behind the overlay should see a stray key either way.
          event.accepted = true
        }
      }

      Item {
        id: content
        anchors.fill: parent
        anchors.topMargin: card.contentTopInset
        anchors.rightMargin: card.contentRightInset
        anchors.bottomMargin: card.contentBottomInset
        anchors.leftMargin: card.contentLeftInset

        // --- header ---

        Item {
          id: header
          width: parent.width
          height: root.rowHeight

          Label {
            id: title
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            text: strings.t("manager.title")
            font.pixelSize: Style.font.heading
          }

          Label {
            anchors.left: title.right
            anchors.leftMargin: Style.spacing.huge
            anchors.right: headerRight.left
            anchors.rightMargin: Style.spacing.huge
            anchors.verticalCenter: parent.verticalCenter
            visible: root.filterText !== ""
            text: strings.t("manager.filtered").arg(root.filterText)
            color: root.accent
          }

          Label {
            id: headerRight
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            text: root.view.length === 0 ? root.shortPath(root.baseDir)
              : (root.scanning ? strings.t("manager.scanning") + "  ·  " : "") + strings.t("manager.position").arg(Commons.I18n.formatNumber(root.index + 1, 0))
                  .arg(Commons.I18n.formatNumber(root.view.length, 0)).arg(root.shortPath(root.baseDir))
            color: root.dim
          }
        }

        // --- list ---

        Item {
          id: sidebar
          anchors.top: header.bottom
          anchors.topMargin: Style.spacing.xl
          anchors.bottom: footer.top
          anchors.bottomMargin: Style.spacing.xl
          anchors.left: parent.left
          width: Math.min(Style.space(360), parent.width * 0.3)

          ListView {
            id: list
            anchors.fill: parent
            clip: true
            model: root.view
            boundsBehavior: Flickable.StopAtBounds
            spacing: Style.spacing.xxs

            delegate: Rectangle {
              id: row
              required property int index
              required property var modelData

              readonly property bool selected: index === root.index
              readonly property string thumb: modelData.preview !== "" ? modelData.preview
                : (modelData.kind === "image" ? modelData.path : "")

              width: list.width
              height: Style.space(48)
              radius: Style.cornerRadius
              color: selected ? root.selectedFill : "transparent"

              Rectangle {
                id: thumbBox
                anchors.left: parent.left
                anchors.leftMargin: Style.spacing.sm
                anchors.verticalCenter: parent.verticalCenter
                width: Style.space(40)
                height: Style.space(40)
                radius: Style.cornerRadius
                color: root.faint

                Image {
                  anchors.fill: parent
                  visible: row.thumb !== ""
                  source: row.thumb !== "" ? MemeModel.fileUrl(row.thumb) : ""
                  sourceSize.width: 96
                  sourceSize.height: 96
                  fillMode: Image.PreserveAspectCrop
                  asynchronous: true
                  clip: true
                }

                Label {
                  anchors.centerIn: parent
                  visible: row.modelData.kind === "video"
                  text: String.fromCodePoint(0xF040A)
                  style: Text.Outline
                  styleColor: Commons.Color.menu.background
                  font.pixelSize: Style.font.title
                }
              }

              Column {
                anchors.left: thumbBox.right
                anchors.leftMargin: Style.spacing.lg
                anchors.right: parent.right
                anchors.rightMargin: Style.spacing.md
                anchors.verticalCenter: parent.verticalCenter
                spacing: Style.spacing.xxs

                Label {
                  width: parent.width
                  text: row.modelData.name
                  elide: Text.ElideMiddle
                  color: row.selected ? root.accent : root.foreground
                }

                Label {
                  width: parent.width
                  text: (row.modelData.copies > 1 ? String.fromCodePoint(0xF018F) + "  " : "")
                    + (row.modelData.dir !== "" ? root.shortPath(row.modelData.dir) + "/" : "")
                    + (row.modelData.tags.length > 0 ? "  #" + row.modelData.tags.join(" #") : "")
                  color: root.dim
                  font.pixelSize: Style.font.bodySmall
                }
              }

              MouseArea {
                anchors.fill: parent
                onClicked: {
                  root.index = row.index
                  root.focusNow()
                }
              }
            }
          }
        }

        // --- preview ---

        Item {
          id: main
          anchors.top: sidebar.top
          anchors.bottom: sidebar.bottom
          anchors.left: sidebar.right
          anchors.leftMargin: Style.spacing.huge
          anchors.right: parent.right

          Rectangle {
            id: stage
            anchors.top: parent.top
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: info.top
            anchors.bottomMargin: Style.spacing.xl
            radius: Style.cornerRadius
            color: root.faint
            clip: true

            Item {
              id: canvas
              width: stage.width
              height: stage.height
              x: root.panX
              y: root.panY
              scale: root.zoom

              // Eases each zoom and pan step so the picture is not lost.
              Behavior on x { NumberAnimation { duration: Style.duration(110); easing.type: Easing.OutCubic } }
              Behavior on y { NumberAnimation { duration: Style.duration(110); easing.type: Easing.OutCubic } }
              Behavior on scale { NumberAnimation { duration: Style.duration(110); easing.type: Easing.OutCubic } }

              readonly property bool animated: !!root.current && !root.isVideo && root.current.animated
                && root.current.preview === "" && root.animatedFailedId !== root.currentId
              // A video shows its still until the player has a frame.
              readonly property string stillPath: !root.current ? ""
                : root.current.preview !== "" ? root.current.preview
                : (root.isVideo || animated ? "" : root.current.path)

              Image {
                anchors.fill: parent
                visible: canvas.stillPath !== ""
                source: canvas.stillPath !== "" ? MemeModel.fileUrl(canvas.stillPath) : ""
                fillMode: Image.PreserveAspectFit
                asynchronous: true
                autoTransform: true
                mipmap: true
                smooth: true
              }

              AnimatedImage {
                anchors.fill: parent
                visible: canvas.animated
                source: canvas.animated && root.opened ? MemeModel.fileUrl(root.current.path) : ""
                fillMode: Image.PreserveAspectFit
                asynchronous: true
                playing: root.opened
                // Not something QMovie can play after all: show it as a still.
                onStatusChanged: if (status === AnimatedImage.Error) root.animatedFailedId = root.currentId
              }

              Loader {
                id: videoLoader
                anchors.fill: parent
                active: root.opened && root.isVideo && !root.videoUnavailable
                source: Qt.resolvedUrl("VideoPreview.qml")
                onLoaded: {
                  item.muted = Qt.binding(function() { return root.muted })
                  item.path = Qt.binding(function() { return root.videoPath })
                  item.sourceUrl = Qt.binding(function() {
                    return root.videoPath !== "" ? MemeModel.fileUrl(root.videoPath) : ""
                  })
                }
                onStatusChanged: if (status === Loader.Error) root.videoUnavailable = true
              }
            }

            Label {
              anchors.centerIn: parent
              width: parent.width - root.pad * 4
              horizontalAlignment: Text.AlignHCenter
              wrapMode: Text.WordWrap
              elide: Text.ElideNone
              visible: root.loaded && root.view.length === 0
              text: root.memes.length > 0 ? strings.t("manager.noMatches").arg(root.filterText)
                : root.scanning ? strings.t("manager.indexing").arg(root.shortPath(root.baseDir))
                : strings.t("manager.empty").arg(root.shortPath(root.baseDir))
              color: root.dim
              font.pixelSize: Style.font.title
            }

            Label {
              anchors.centerIn: parent
              visible: root.isVideo && (root.videoUnavailable || (videoLoader.item && videoLoader.item.failed))
              text: strings.t("manager.cannotPlay")
              color: root.dim
            }

            // Zoom level, while zoomed.
            Label {
              anchors.top: parent.top
              anchors.right: parent.right
              anchors.margins: Style.spacing.lg
              visible: root.zoom > 1
              text: Commons.I18n.formatNumber(Math.round(root.zoom * 100), 0) + "%"
              style: Text.Outline
              styleColor: Commons.Color.menu.background
            }

            // Where a video is, along the bottom edge.
            Item {
              anchors.left: parent.left
              anchors.right: parent.right
              anchors.bottom: parent.bottom
              height: Style.space(22)
              visible: root.isVideo && !!videoLoader.item && videoLoader.item.duration > 0

              Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                height: Math.max(2, Style.space(3))
                color: root.faint

                Rectangle {
                  anchors.left: parent.left
                  anchors.top: parent.top
                  anchors.bottom: parent.bottom
                  width: videoLoader.item && videoLoader.item.duration > 0
                    ? parent.width * videoLoader.item.position / videoLoader.item.duration : 0
                  color: root.accent
                }
              }

              Label {
                anchors.left: parent.left
                anchors.leftMargin: Style.spacing.lg
                anchors.verticalCenter: parent.verticalCenter
                text: videoLoader.item
                  ? MemeModel.formatTime(videoLoader.item.position) + " / " + MemeModel.formatTime(videoLoader.item.duration)
                    + (videoLoader.item.playing ? "" : "  " + strings.t("manager.paused"))
                    + (root.muted ? "  " + strings.t("manager.muted") : "")
                  : ""
                style: Text.Outline
                styleColor: Commons.Color.menu.background
                font.pixelSize: Style.font.bodySmall
              }
            }
          }

          // --- what this meme is ---

          Column {
            id: info
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            spacing: Style.spacing.sm

            Label {
              width: parent.width
              text: root.current ? root.current.name : " "
              elide: Text.ElideMiddle
              font.pixelSize: Style.font.title
            }

            Label {
              width: parent.width
              text: !root.current ? " "
                : root.shortPath(root.current.inBase ? root.baseDir + (root.current.dir !== "" ? "/" + root.current.dir : "") : root.current.dir)
                  + "   " + MemeModel.formatSize(root.current.size)
                  + (root.current.copies > 1 ? "   " + strings.tn("manager.copies", root.current.copies)
                      .arg(Commons.I18n.formatNumber(root.current.copies, 0)) : "")
                  + (root.current.inBase ? "" : "   " + strings.t("manager.outside"))
              color: root.current && !root.current.inBase ? root.urgent : root.dim
              elide: Text.ElideMiddle
              font.pixelSize: Style.font.bodySmall
            }

            Flow {
              width: parent.width
              spacing: Style.spacing.md

              Repeater {
                model: root.current ? root.current.tags : []

                delegate: Rectangle {
                  required property string modelData
                  radius: Style.cornerRadius
                  color: root.selectedFill
                  width: chip.implicitWidth + Style.spacing.controlPaddingX * 2
                  height: chip.implicitHeight + Style.spacing.sm * 2

                  Label {
                    id: chip
                    anchors.centerIn: parent
                    text: "#" + parent.modelData
                    font.pixelSize: Style.font.bodySmall
                  }
                }
              }

              Label {
                visible: !!root.current && root.current.tags.length === 0
                text: strings.t("manager.noTags")
                color: root.dim
                font.pixelSize: Style.font.bodySmall
              }
            }
          }

          // --- folder picker ---

          BorderSurface {
            id: dirCard
            anchors.centerIn: stage
            width: Math.min(stage.width - root.pad * 2, Style.space(560))
            height: Math.min(stage.height - root.pad * 2, Style.space(520))
            visible: root.mode === "dirs" || root.mode === "mkdir"
            radius: Style.cornerRadius
            color: root.background
            borderSpec: root.borderSpec
            padding: root.pad

            Column {
              id: dirHead
              anchors.top: parent.top
              anchors.left: parent.left
              anchors.right: parent.right
              anchors.margins: dirCard.contentTopInset
              spacing: Style.spacing.sm

              Label {
                width: parent.width
                text: strings.t("dirs.title").arg(root.current ? root.current.name : "")
                elide: Text.ElideMiddle
                color: root.dim
                font.pixelSize: Style.font.bodySmall
              }

              Label {
                width: parent.width
                text: root.shortPath(root.dirPath)
                elide: Text.ElideLeft
                font.pixelSize: Style.font.title
              }

              Label {
                width: parent.width
                visible: !root.dirInBase
                wrapMode: Text.WordWrap
                elide: Text.ElideNone
                text: strings.t("dirs.outside").arg(root.shortPath(root.baseDir))
                color: root.urgent
                font.pixelSize: Style.font.bodySmall
              }
            }

            ListView {
              id: dirList
              anchors.top: dirHead.bottom
              anchors.topMargin: Style.spacing.lg
              anchors.bottom: dirFoot.top
              anchors.bottomMargin: Style.spacing.lg
              anchors.left: dirHead.left
              anchors.right: dirHead.right
              clip: true
              boundsBehavior: Flickable.StopAtBounds
              model: root.dirEntries.length + 1

              delegate: Rectangle {
                id: dirRow
                required property int index
                readonly property bool selected: index === root.dirIndex
                readonly property bool here: index === 0

                width: dirList.width
                height: root.rowHeight
                radius: Style.cornerRadius
                color: selected ? root.selectedFill : "transparent"

                Label {
                  anchors.left: parent.left
                  anchors.leftMargin: Style.spacing.rowPaddingX
                  anchors.right: parent.right
                  anchors.rightMargin: Style.spacing.rowPaddingX
                  anchors.verticalCenter: parent.verticalCenter
                  text: dirRow.here ? strings.t("dirs.here")
                    : String.fromCodePoint(0xF024B) + "  " + root.dirEntries[dirRow.index - 1].name
                  color: dirRow.selected ? root.accent : (dirRow.here ? root.dim : root.foreground)
                  elide: Text.ElideMiddle
                }

                MouseArea {
                  anchors.fill: parent
                  onClicked: root.dirIndex = dirRow.index
                  onDoubleClicked: dirRow.here ? root.confirmDir() : root.enterDir()
                }
              }
            }

            Label {
              id: dirFoot
              anchors.bottom: parent.bottom
              anchors.left: dirHead.left
              anchors.right: dirHead.right
              anchors.bottomMargin: dirCard.contentBottomInset
              text: strings.t("dirs.target").arg(root.shortPath(root.dirTarget))
              elide: Text.ElideLeft
              color: root.dim
              font.pixelSize: Style.font.bodySmall
            }
          }

          // --- settings ---

          BorderSurface {
            id: settingsCard
            anchors.centerIn: stage
            width: Math.min(stage.width - root.pad * 2, Style.space(560))
            height: settingsColumn.implicitHeight + contentTopInset + contentBottomInset
            visible: root.mode === "settings" || root.mode === "setting"
            radius: Style.cornerRadius
            color: root.background
            borderSpec: root.borderSpec
            padding: root.pad

            Column {
              id: settingsColumn
              anchors.top: parent.top
              anchors.left: parent.left
              anchors.right: parent.right
              anchors.margins: settingsCard.contentTopInset
              spacing: Style.spacing.xxs

              Label {
                width: parent.width
                text: strings.t("settings.title")
                font.pixelSize: Style.font.title
                bottomPadding: Style.spacing.lg
              }

              Repeater {
                model: root.settingRows

                delegate: Rectangle {
                  id: settingRow
                  required property int index
                  required property var modelData
                  readonly property bool selected: index === root.settingIndex

                  width: settingsColumn.width
                  height: root.rowHeight
                  radius: Style.cornerRadius
                  color: selected ? root.selectedFill : "transparent"

                  Label {
                    id: settingLabel
                    anchors.left: parent.left
                    anchors.leftMargin: Style.spacing.rowPaddingX
                    anchors.verticalCenter: parent.verticalCenter
                    text: settingRow.modelData.label
                    color: settingRow.selected ? root.accent : root.foreground
                  }

                  Label {
                    anchors.left: settingLabel.right
                    anchors.leftMargin: Style.spacing.huge
                    anchors.right: parent.right
                    anchors.rightMargin: Style.spacing.rowPaddingX
                    anchors.verticalCenter: parent.verticalCenter
                    horizontalAlignment: Text.AlignRight
                    text: settingRow.modelData.value
                    elide: Text.ElideLeft
                    color: root.dim
                  }

                  MouseArea {
                    anchors.fill: parent
                    onClicked: {
                      root.settingIndex = settingRow.index
                      root.activateSetting()
                    }
                  }
                }
              }

              Label {
                width: parent.width
                topPadding: Style.spacing.lg
                wrapMode: Text.WordWrap
                elide: Text.ElideNone
                text: strings.t("settings.note").arg(root.shortPath(root.baseDir))
                color: root.dim
                font.pixelSize: Style.font.bodySmall
              }
            }
          }

          // --- delete? ---

          BorderSurface {
            id: confirmCard
            anchors.centerIn: stage
            width: Math.min(stage.width - root.pad * 2, Style.space(460))
            height: confirmColumn.implicitHeight + contentTopInset + contentBottomInset
            visible: root.mode === "confirm"
            radius: Style.cornerRadius
            color: root.background
            borderSpec: root.borderSpec
            padding: root.pad

            Column {
              id: confirmColumn
              anchors.top: parent.top
              anchors.left: parent.left
              anchors.right: parent.right
              anchors.margins: confirmCard.contentTopInset
              spacing: Style.spacing.lg

              Label {
                width: parent.width
                text: strings.t("confirm.title").arg(root.current ? root.current.name : "")
                elide: Text.ElideMiddle
                font.pixelSize: Style.font.title
              }

              Label {
                width: parent.width
                wrapMode: Text.WordWrap
                elide: Text.ElideNone
                text: root.current && root.current.copies > 1 ? strings.t("confirm.noteCopies") : strings.t("confirm.note")
                color: root.dim
                font.pixelSize: Style.font.bodySmall
              }
            }
          }

          // --- tag dropdown ---

          BorderSurface {
            id: dropdown
            readonly property var rows: root.mode === "untag" ? (root.current ? root.current.tags : []) : root.suggestions
            anchors.left: stage.left
            anchors.leftMargin: root.pad
            anchors.bottom: stage.bottom
            anchors.bottomMargin: root.pad
            width: Math.min(stage.width - root.pad * 2, Style.space(320))
            height: dropdownColumn.implicitHeight + contentTopInset + contentBottomInset
            visible: (root.mode === "tag" && rows.length > 0) || root.mode === "untag"
            radius: Style.cornerRadius
            color: root.background
            borderSpec: root.borderSpec
            padding: Style.spacing.md

            Column {
              id: dropdownColumn
              anchors.top: parent.top
              anchors.left: parent.left
              anchors.right: parent.right
              anchors.margins: dropdown.contentTopInset
              spacing: Style.spacing.xxs

              Label {
                width: parent.width
                leftPadding: Style.spacing.md
                bottomPadding: Style.spacing.sm
                text: root.mode === "untag" ? strings.t("tags.remove") : strings.t("tags.known")
                color: root.dim
                font.pixelSize: Style.font.bodySmall
              }

              Repeater {
                model: dropdown.rows

                delegate: Rectangle {
                  id: tagRow
                  required property int index
                  required property string modelData
                  readonly property bool selected: index === root.suggestionIndex

                  width: dropdownColumn.width
                  height: root.rowHeight
                  radius: Style.cornerRadius
                  color: selected ? root.selectedFill : "transparent"

                  Label {
                    anchors.left: parent.left
                    anchors.leftMargin: Style.spacing.md
                    anchors.right: parent.right
                    anchors.rightMargin: Style.spacing.md
                    anchors.verticalCenter: parent.verticalCenter
                    text: "#" + tagRow.modelData
                    color: tagRow.selected ? root.accent : root.foreground
                  }

                  MouseArea {
                    anchors.fill: parent
                    onClicked: {
                      root.suggestionIndex = tagRow.index
                      if (root.mode === "untag") root.removeSelectedTag()
                      else root.submitPrompt()
                    }
                  }
                }
              }
            }
          }
        }

        // --- footer: prompt, keys, messages ---

        Column {
          id: footer
          anchors.left: parent.left
          anchors.right: parent.right
          anchors.bottom: parent.bottom
          spacing: Style.spacing.md

          Item {
            width: parent.width
            height: prompt.implicitHeight
            visible: root.textMode

            Label {
              id: promptLabel
              anchors.left: parent.left
              anchors.verticalCenter: parent.verticalCenter
              width: Math.min(implicitWidth, parent.width * 0.4)
              text: root.promptLabel
              elide: Text.ElideMiddle
              color: root.accent
            }

            TextField {
              id: prompt
              anchors.left: promptLabel.right
              anchors.leftMargin: Style.spacing.lg
              anchors.right: parent.right
              foreground: root.foreground
              accent: root.accent
              font.family: root.fontFamily
              maximumLength: root.mode === "setting" ? 1024 : 200
              inputMethodHints: root.mode === "tag" ? Qt.ImhNoAutoUppercase | Qt.ImhPreferLowercase : Qt.ImhNone

              Keys.onPressed: function(event) {
                if (root.promptKey(event)) event.accepted = true
              }
              onTextEdited: {
                if (root.mode === "tag") {
                  var lower = text.toLowerCase()
                  if (lower !== text) {
                    var at = cursorPosition
                    text = lower
                    cursorPosition = at
                  }
                  root.updateSuggestions()
                } else if (root.mode === "filter") {
                  root.setFilter(text)
                }
              }
            }
          }

          Item {
            width: parent.width
            height: hint.implicitHeight

            Label {
              id: hint
              anchors.left: parent.left
              anchors.right: flashLabel.left
              anchors.rightMargin: Style.spacing.huge
              text: root.mode === "browse" ? (root.isVideo ? strings.t("hint.video") : strings.t("hint.image"))
                : root.mode === "confirm" ? strings.t("hint.confirm")
                : root.mode === "tag" ? strings.t("hint.tag")
                : root.mode === "untag" ? strings.t("hint.untag")
                : root.mode === "dirs" ? strings.t("hint.dirs")
                : root.mode === "settings" ? strings.t("hint.settings")
                : root.mode === "filter" ? strings.t("hint.filter")
                : strings.t("hint.prompt")
              color: root.dim
              font.pixelSize: Style.font.bodySmall
              wrapMode: Text.WordWrap
              maximumLineCount: 2
            }

            Label {
              id: flashLabel
              anchors.right: parent.right
              width: Math.min(implicitWidth, parent.width * 0.5)
              text: root.flashText
              color: root.flashError ? root.urgent : root.accent
              elide: Text.ElideRight
              font.pixelSize: Style.font.bodySmall
            }
          }
        }
      }
    }
  }
}
