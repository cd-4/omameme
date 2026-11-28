import QtQuick
import Quickshell
import Quickshell.Hyprland
import Quickshell.Io
import Quickshell.Wayland
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "MemeModel.js" as MemeModel

// The bar icon and its search popout: type to filter memes by file name or
// tag, then drag one straight into a browser (or any window that takes
// files). Summon it from the keyboard with `omarchy-shell omameme search`.
//
// The popout is its own window rather than a bar panel hanging off the icon,
// so it can sit in whichever corner of the screen the settings name.
Panel {
  id: root

  moduleName: "cd-4.omameme"
  ipcTarget: "omameme"
  manageIpc: false

  property var memes: []
  property var view: []
  property string filterText: ""
  property int selectedIndex: 0
  property bool loaded: false
  property bool scanning: false
  property string baseDir: ""
  property string notice: ""
  property string corner: "top-right"

  // A drag is a nested event loop inside the dragged tile. While one runs the
  // popout is closed but its window stays mapped and click-through, and
  // nothing may rebuild the grid under it.
  property bool dragging: false
  property bool closingHold: false
  property bool focusPrimed: false
  property var pendingResult: null

  readonly property var current: view.length > 0 ? view[Math.min(selectedIndex, view.length - 1)] : null
  readonly property color foreground: Commons.Color.popups.text
  readonly property color dim: Util.alpha(foreground, 0.6)
  readonly property string fontFamily: Style.font.family
  readonly property int columns: 4
  readonly property string screenName: {
    var window = root.QsWindow.window
    return window && window.screen ? String(window.screen.name) : ""
  }
  readonly property string pluginId: "cd-4.omameme"
  readonly property string shortBaseDir: {
    var home = String(Quickshell.env("HOME") || "")
    return home !== "" && baseDir.indexOf(home + "/") === 0 ? "~" + baseDir.slice(home.length) : baseDir
  }

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }
  Backend { id: backend }

  // The corner is a setting the manager changes; reading it from the settings
  // file as it changes means the popout never opens in the old place first.
  readonly property string configFile: {
    var xdg = String(Quickshell.env("XDG_CONFIG_HOME") || "")
    return (xdg.charAt(0) === "/" ? xdg : String(Quickshell.env("HOME")) + "/.config") + "/omameme/config.json"
  }

  function useCorner(name) {
    var wanted = String(name || "")
    if (["top-right", "top-left", "bottom-right", "bottom-left"].indexOf(wanted) !== -1) root.corner = wanted
  }

  FileView {
    path: root.configFile
    watchChanges: true
    printErrors: false
    onFileChanged: reload()
    onLoaded: {
      try { root.useCorner(JSON.parse(text()).popout_corner) } catch (e) {}
    }
  }

  // --- data ------------------------------------------------------------------

  // Shows what the index already holds at once, then again once the meme
  // folder has been rescanned.
  function refresh() {
    root.scanning = true
    backend.run(["list"], function(result) { root.receive(result, false) })
    backend.run(["sync"], function(result) {
      root.scanning = false
      root.receive(result, true)
    })
  }

  function receive(result, last) {
    if (!result.ok && !last) return
    if (root.dragging) root.pendingResult = result
    else root.apply(result)
  }

  function apply(result) {
    if (!result || !result.ok) {
      root.notice = result && result.error ? String(result.error).slice(0, 200) : ""
      root.loaded = true
      return
    }
    var keep = root.current ? root.current.id : -1
    var data = MemeModel.sanitize(result)
    // Recently used first: this is where a meme gets picked to send.
    root.memes = MemeModel.byUse(data.memes)
    root.baseDir = data.baseDir
    if (result.config) root.useCorner(result.config.popout_corner)
    root.notice = ""
    root.loaded = true
    root.rebuild(keep)
  }

  function rebuild(keepId) {
    root.view = MemeModel.filter(root.memes, root.filterText, 400)
    var at = keepId >= 0 ? MemeModel.indexOfId(root.view, keepId) : -1
    root.selectedIndex = at >= 0 ? at : 0
    Qt.callLater(root.reveal)
  }

  function setFilter(text) {
    if (text === root.filterText) return
    root.filterText = text
    root.rebuild(-1)
  }

  function reveal() {
    if (root.view.length > 0) grid.positionViewAtIndex(root.selectedIndex, GridView.Contain)
  }

  function move(dx, dy) {
    if (root.view.length === 0) return
    var next = root.selectedIndex + dx + dy * root.columns
    root.selectedIndex = Math.max(0, Math.min(root.view.length - 1, next))
    root.reveal()
  }

  // --- actions ---------------------------------------------------------------

  function notify(title, body) {
    Quickshell.execDetached(["notify-send", "-a", "Omameme", "-t", "4000",
      "-i", backend.pluginDir + "/browser/extension/icon-128.png", "--",
      String(title), MemeModel.escapeMarkup(String(body || "").slice(0, 200))])
  }

  // Enter: a still goes to the clipboard as image data, anything that moves
  // as a file. The popout is gone before the copy lands.
  function copyCurrent() {
    if (!root.current) return
    var id = root.current.id
    root.close()
    backend.run(["copy", id], function(result) {
      if (!result.ok) root.notify(strings.t("notify.copyFailed"), result.error)
    })
  }

  function openManager(meme) {
    var payload = meme ? JSON.stringify({ id: meme.id }) : "{}"
    root.close()
    if (root.bar && root.bar.shell && typeof root.bar.shell.summon === "function"
        && root.bar.shell.summon(root.pluginId, payload)) return
    Quickshell.execDetached(["omarchy-shell", "shell", "summon", root.pluginId, payload])
  }

  // What an import did, as the words to show for it.
  function importSummary(result) {
    if (!result.ok) return { title: strings.t("notify.notSaved"), body: String(result.error || "") }
    var name = result.meme ? String(result.meme.name || "") : ""
    if (result.added > 1) return { title: strings.t("notify.saved"),
      body: strings.tn("notify.files", result.added).arg(Commons.I18n.formatNumber(result.added, 0)) }
    if (result.added === 1) return { title: strings.t("notify.saved"), body: name }
    return { title: strings.t("notify.duplicate"), body: name }
  }

  // Ctrl+V in the popout: save what is on the clipboard and show it selected.
  function pasteIn() {
    backend.run(["import-clipboard"], function(result) {
      var summary = root.importSummary(result)
      root.notice = result.ok && result.added > 0 ? "" : summary.title + (summary.body ? ": " + summary.body : "")
      if (!result.ok || !result.meme) return
      filterInput.text = ""
      var saved = Number(result.meme.id) || -1
      backend.run(["list"], function(listing) {
        if (!listing.ok || root.dragging) return
        root.apply(listing)
        root.rebuild(saved)
      })
    })
  }

  // The global hotkeys: save without opening anything, and say what happened.
  function saveFrom(command) {
    backend.run([command], function(result) {
      var summary = root.importSummary(result)
      root.notify(summary.title, summary.body)
      if (result.ok && root.opened) root.refresh()
    })
  }

  function beginDrag(meme) {
    root.dragging = true
    root.close()
    backend.run(["use", meme.id], null)
  }

  function endDrag() {
    if (!root.dragging) return
    root.dragging = false
    if (root.pendingResult) {
      var result = root.pendingResult
      root.pendingResult = null
      root.apply(result)
    }
  }

  // --- opening ---------------------------------------------------------------

  function openPanel() {
    root.open()
  }

  function togglePanel() {
    if (root.opened) root.close()
    else root.openPanel()
  }

  // The copy of this widget on the monitor with keyboard focus. Every monitor's
  // bar has one, but an IPC call reaches only the first.
  function focusedInstance() {
    var items = root.bar && typeof root.bar.moduleWidgets === "function"
      ? root.bar.moduleWidgets(root.moduleName) : []
    var focused = Hyprland.focusedMonitor ? String(Hyprland.focusedMonitor.name) : ""
    for (var i = 0; i < items.length; i++) {
      if (items[i] && items[i].screenName === focused && typeof items[i].togglePanel === "function") return items[i]
    }
    return root
  }

  // Layer-shell grants this window the keyboard as it maps only while it asks
  // for it exclusively; once it has it, on-demand focus lets clicks on other
  // monitors through again. The same two steps as Omarchy's KeyboardPanel.
  function primeFocus() {
    if (root.opened && popup.backingWindowVisible) focusPrimeTimer.restart()
  }

  onOpenedChanged: {
    if (opened) {
      closingHold = false
      holdTimer.stop()
      focusPrimed = false
      primeFocus()
      filterInput.text = ""
      filterText = ""
      notice = ""
      rebuild(-1)
      refresh()
      // The bar closes whichever of its panels was open, and marks this icon.
      if (bar) bar.requestPopout(root)
      publishCard()
      Qt.callLater(function() { filterInput.forceActiveFocus() })
    } else {
      focusPrimeTimer.stop()
      focusPrimed = false
      closingHold = true
      holdTimer.restart()
      if (bar && bar.activePopout === root) bar.releasePopout(root)
    }
  }

  // Tells the bar where this card stands, so a bar panel opened next in the
  // same section can grow out of it as it would out of another panel.
  function publishCard() {
    if (!opened || !bar || !popup.screen || typeof bar.notePopoutCard !== "function") return
    bar.notePopoutCard({ screen: popup.screen.name, x: root.cardX, y: root.cardY,
                         width: root.cardWidth, height: root.cardHeight })
  }

  Timer {
    id: focusPrimeTimer
    interval: 75
    onTriggered: if (root.opened) root.focusPrimed = true
  }

  // Keeps the window mapped while the card fades out.
  Timer {
    id: holdTimer
    interval: 200
    onTriggered: root.closingHold = false
  }

  ShellIpc {
    target: root.ipcTarget
    function search(): void { root.focusedInstance().togglePanel() }
    function manage(): void { root.openManager(null) }
    function rescan(): string { root.refresh(); return "ok" }
    function saveClipboard(): void { root.saveFrom("import-clipboard") }
    function saveSelection(): void { root.saveFrom("import-selection") }
  }

  // --- bar icon --------------------------------------------------------------

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    tooltipText: ""
    // Drawn below rather than handed to the button, which fits an icon by
    // measuring a font glyph's ink.
    iconComponent: Component { Item {} }

    FrogIcon {
      // Exact, not anchored: centerIn snaps to a whole pixel.
      x: (button.width - width) / 2
      y: (button.height - height) / 2
      size: Math.max(12, Math.round(Style.bar.iconCanvas))
      color: root.barForeground
      scale: button.pressScale
    }

    onPressed: function(buttonCode) {
      if (buttonCode === Qt.RightButton) root.openManager(null)
      else root.togglePanel()
    }
  }

  // --- where the card goes -----------------------------------------------------

  readonly property string barSide: bar ? String(bar.position || "top") : "top"
  readonly property real barDepth: bar ? Number(bar.barSize) || 0 : 0
  readonly property real edge: Style.gapsOut
  readonly property real screenW: popup.screen ? popup.screen.width : 0
  readonly property real screenH: popup.screen ? popup.screen.height : 0
  // Clear of the bar on its side, and a gap from the screen edge elsewhere.
  readonly property real insetTop: barSide === "top" ? barDepth + edge : edge
  readonly property real insetBottom: barSide === "bottom" ? barDepth + edge : edge
  readonly property real insetLeft: barSide === "left" ? barDepth + edge : edge
  readonly property real insetRight: barSide === "right" ? barDepth + edge : edge
  readonly property bool atRight: corner.indexOf("right") !== -1
  readonly property bool atBottom: corner.indexOf("bottom") === 0
  readonly property real cardWidth: Math.round(Math.max(240, Math.min(Style.space(560), screenW - insetLeft - insetRight)))
  readonly property real cardHeight: Math.round(Math.max(240, Math.min(Style.space(590), screenH - insetTop - insetBottom)))
  readonly property real cardX: Math.round(atRight ? screenW - cardWidth - insetRight : insetLeft)
  readonly property real cardY: Math.round(atBottom ? screenH - cardHeight - insetBottom : insetTop)

  // --- popout ----------------------------------------------------------------

  PanelWindow {
    id: popup

    screen: root.QsWindow.window ? root.QsWindow.window.screen : null
    // Mapped through the fade-out, and through a drag so the drag keeps the
    // surface it started from.
    visible: root.opened || root.closingHold || root.dragging
    color: "transparent"
    exclusionMode: ExclusionMode.Ignore

    WlrLayershell.namespace: "omarchy-omameme-search"
    WlrLayershell.layer: WlrLayer.Overlay
    WlrLayershell.keyboardFocus: root.opened
      ? (root.focusPrimed ? WlrKeyboardFocus.OnDemand : WlrKeyboardFocus.Exclusive)
      : WlrKeyboardFocus.None

    anchors {
      top: true
      bottom: true
      left: true
      right: true
    }

    onBackingWindowVisibleChanged: root.primeFocus()

    // Takes clicks everywhere but the bar, so a click outside the card closes
    // the popout while the bar's own icons stay clickable. During a drag it
    // takes none: the drop has to land on the window underneath.
    mask: root.dragging ? noInput : clickable

    Region { id: noInput }
    Region {
      id: clickable
      width: popup.width
      height: popup.height

      Region {
        intersection: Intersection.Subtract
        x: root.barSide === "right" ? popup.width - root.barDepth : 0
        y: root.barSide === "bottom" ? popup.height - root.barDepth : 0
        width: root.barSide === "left" || root.barSide === "right" ? root.barDepth : popup.width
        height: root.barSide === "left" || root.barSide === "right" ? popup.height : root.barDepth
      }
    }

    MouseArea {
      anchors.fill: parent
      enabled: root.opened
      acceptedButtons: Qt.AllButtons
      onClicked: root.close()
    }

    BorderSurface {
      id: card
      x: root.cardX
      y: root.cardY
      width: root.cardWidth
      height: root.cardHeight
      radius: Style.cornerRadius
      color: Commons.Color.popups.background
      borderSpec: Border.surfaceSpec("popups", "border", Commons.Color.popups.border, Math.max(1, Style.space(2)))
      padding: Style.spacing.popupPadding

      onXChanged: root.publishCard()
      onYChanged: root.publishCard()

      // Fades in while growing out of its corner from just under full size,
      // and leaves in two thirds of the time.
      property real shown: root.opened ? 1 : 0
      Behavior on shown {
        id: showing
        NumberAnimation {
          duration: Style.duration(showing.targetValue > 0 ? 180 : 120)
          easing.type: Easing.Bezier
          easing.bezierCurve: Style.easeOut
        }
      }
      opacity: shown
      transform: Scale {
        origin.x: root.atRight ? card.width : 0
        origin.y: root.atBottom ? card.height : 0
        xScale: 0.97 + 0.03 * card.shown
        yScale: 0.97 + 0.03 * card.shown
      }

      // Clicks on the card are not clicks outside it.
      MouseArea {
        anchors.fill: parent
        acceptedButtons: Qt.AllButtons
      }

      Item {
        id: keys
        anchors.fill: parent
        anchors.topMargin: card.contentTopInset
        anchors.rightMargin: card.contentRightInset
        anchors.bottomMargin: card.contentBottomInset
        anchors.leftMargin: card.contentLeftInset
        // Right-to-left languages read the card mirrored; the card itself
        // stays in the corner it was given.
        LayoutMirroring.enabled: Commons.I18n.rightToLeft
        LayoutMirroring.childrenInherit: true

        Keys.onPressed: function(event) {
          var ctrl = (event.modifiers & Qt.ControlModifier) !== 0
          if (event.key === Qt.Key_Escape) {
            if (root.filterText !== "") filterInput.text = ""
            else root.close()
            event.accepted = true
          } else if ((event.key === Qt.Key_Return || event.key === Qt.Key_Enter) && ctrl
                     || (ctrl && event.key === Qt.Key_E)) {
            root.openManager(root.current)
            event.accepted = true
          } else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
            root.copyCurrent()
            event.accepted = true
          } else if (ctrl && event.key === Qt.Key_V) {
            root.pasteIn()
            event.accepted = true
          } else if (event.key === Qt.Key_Down || (ctrl && event.key === Qt.Key_J)) {
            root.move(0, 1); event.accepted = true
          } else if (event.key === Qt.Key_Up || (ctrl && event.key === Qt.Key_K)) {
            root.move(0, -1); event.accepted = true
          } else if (Util.readingKey(event) === Qt.Key_Right || (ctrl && event.key === Qt.Key_L)) {
            root.move(1, 0); event.accepted = true
          } else if (Util.readingKey(event) === Qt.Key_Left || (ctrl && event.key === Qt.Key_H)) {
            root.move(-1, 0); event.accepted = true
          } else if (event.key === Qt.Key_PageDown) {
            root.move(0, 3); event.accepted = true
          } else if (event.key === Qt.Key_PageUp) {
            root.move(0, -3); event.accepted = true
          } else if (ctrl && event.key === Qt.Key_U) {
            filterInput.text = ""
            event.accepted = true
          } else if (ctrl) {
            // No other Ctrl chord types into the search line.
            event.accepted = true
          }
        }

        Column {
          id: body
          anchors.fill: parent
          spacing: Style.spacing.lg

          // Search line.
          Item {
            width: parent.width
            height: Math.max(Style.space(30), Style.font.heading + Style.spacing.controlPaddingY * 2)

            Text {
              id: searchGlyph
              anchors.left: parent.left
              anchors.verticalCenter: parent.verticalCenter
              textFormat: Text.PlainText
              text: String.fromCodePoint(0xF0349)
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.heading
            }

            FilterInput {
              id: filterInput
              anchors.left: searchGlyph.right
              anchors.leftMargin: Style.spacing.lg
              anchors.right: countLabel.left
              anchors.rightMargin: Style.spacing.lg
              anchors.verticalCenter: parent.verticalCenter
              keyHandler: keys
              color: root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.heading
              maximumLength: 120
              onTextChanged: root.setFilter(text)
            }

            Text {
              anchors.fill: filterInput
              verticalAlignment: Text.AlignVCenter
              visible: filterInput.text === ""
              textFormat: Text.PlainText
              text: strings.t("search.placeholder")
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.heading
              elide: Text.ElideRight
            }

            Text {
              id: countLabel
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              textFormat: Text.PlainText
              text: Commons.I18n.formatNumber(root.view.length, 0)
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.bodySmall
            }
          }

          // Results.
          Item {
            id: gridArea
            width: parent.width
            height: parent.height - y - footer.height - body.spacing

            GridView {
              id: grid
              anchors.fill: parent
              clip: true
              model: root.view
              cellWidth: Math.floor(width / root.columns)
              cellHeight: cellWidth
              boundsBehavior: Flickable.StopAtBounds
              // Dragging a tile is for carrying it out of the popout, so the
              // grid does not flick; the wheel and the keyboard scroll it.
              interactive: false

              delegate: Item {
                id: tile
                required property int index
                required property var modelData

                readonly property bool selected: index === root.selectedIndex
                readonly property string thumb: modelData.preview !== "" ? modelData.preview
                  : (modelData.kind === "image" ? modelData.path : "")

                width: grid.cellWidth
                height: grid.cellHeight

                Drag.dragType: Drag.Automatic
                Drag.supportedActions: Qt.CopyAction
                Drag.proposedAction: Qt.CopyAction
                Drag.mimeData: ({ "text/uri-list": MemeModel.fileUrl(modelData.path) })
                Drag.onDragFinished: root.endDrag()

                Rectangle {
                  id: frame
                  anchors.fill: parent
                  anchors.margins: Style.spacing.xs
                  radius: Style.cornerRadius
                  color: tile.selected ? Style.selectedFill : Style.normalFill
                  border.width: tile.selected ? Math.max(1, Style.space(2)) : 0
                  border.color: Commons.Color.accent

                  Image {
                    anchors.fill: parent
                    anchors.margins: Style.spacing.sm
                    visible: tile.thumb !== ""
                    source: tile.thumb !== "" ? MemeModel.fileUrl(tile.thumb) : ""
                    sourceSize.width: 256
                    sourceSize.height: 256
                    fillMode: Image.PreserveAspectFit
                    asynchronous: true
                    smooth: true
                  }

                  // No still to show for this one.
                  Text {
                    anchors.centerIn: parent
                    visible: tile.thumb === ""
                    textFormat: Text.PlainText
                    text: String.fromCodePoint(0xF0567)
                    color: root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.displayLarge
                  }

                  // Marks a video.
                  Text {
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                    anchors.margins: Style.spacing.md
                    visible: tile.modelData.kind === "video" && tile.thumb !== ""
                    textFormat: Text.PlainText
                    text: String.fromCodePoint(0xF040A)
                    color: root.foreground
                    style: Text.Outline
                    styleColor: Commons.Color.popups.background
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.heading
                  }
                }

                MouseArea {
                  anchors.fill: parent
                  hoverEnabled: true
                  acceptedButtons: Qt.LeftButton | Qt.RightButton
                  cursorShape: Qt.OpenHandCursor
                  onPressed: root.selectedIndex = tile.index
                  onClicked: function(mouse) {
                    if (mouse.button === Qt.RightButton) root.openManager(tile.modelData)
                  }
                  onDoubleClicked: root.copyCurrent()
                }

                DragHandler {
                  target: null
                  acceptedButtons: Qt.LeftButton
                  onActiveChanged: {
                    if (!active) { tile.Drag.active = false; return }
                    root.selectedIndex = tile.index
                    frame.grabToImage(function(result) {
                      tile.Drag.imageSource = result.url
                      tile.Drag.hotSpot = Qt.point(frame.width / 2, frame.height / 2)
                      root.beginDrag(tile.modelData)
                      tile.Drag.active = true
                    })
                  }
                }
              }
            }

            WheelHandler {
              target: null
              onWheel: function(event) {
                var limit = Math.max(0, grid.contentHeight - grid.height)
                grid.contentY = Math.max(0, Math.min(limit, grid.contentY - event.angleDelta.y))
              }
            }

            Column {
              anchors.centerIn: parent
              width: parent.width - Style.spacing.panelPadding * 2
              spacing: Style.spacing.lg
              visible: root.view.length === 0 && root.loaded

              Text {
                width: parent.width
                horizontalAlignment: Text.AlignHCenter
                textFormat: Text.PlainText
                text: String.fromCodePoint(0xF02E9)
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.displayLarge
              }

              Text {
                width: parent.width
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.WordWrap
                textFormat: Text.PlainText
                text: root.memes.length > 0 ? strings.t("search.noMatches").arg(root.filterText)
                  : root.scanning ? strings.t("search.indexing") : strings.t("search.empty").arg(root.shortBaseDir)
                color: root.foreground
                opacity: 0.8
                font.family: root.fontFamily
                font.pixelSize: Style.font.title
              }
            }
          }

          // What is selected, and what the keys do.
          Column {
            id: footer
            width: parent.width
            spacing: Style.spacing.xs

            Text {
              width: parent.width
              elide: Text.ElideMiddle
              textFormat: Text.PlainText
              text: root.notice !== "" ? root.notice : (root.current ? root.current.name : " ")
              color: root.notice !== "" ? Commons.Color.urgent : root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.body
            }

            Text {
              width: parent.width
              elide: Text.ElideRight
              textFormat: Text.PlainText
              text: root.current && root.current.tags.length > 0
                ? "#" + root.current.tags.join("  #") : strings.t("search.noTags")
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.bodySmall
            }

            Text {
              width: parent.width
              elide: Text.ElideRight
              textFormat: Text.PlainText
              text: strings.t("search.hint")
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
            }
          }
        }
      }
    }
  }

  // The popout's window spans only its own screen, so a click on another
  // monitor needs something there to catch it. These never take the keyboard.
  Variants {
    model: root.opened ? Quickshell.screens : []

    delegate: Component {
      PanelWindow {
        required property var modelData

        screen: modelData
        visible: root.opened && !!popup.screen && modelData.name !== popup.screen.name
        color: "transparent"
        exclusionMode: ExclusionMode.Ignore

        WlrLayershell.namespace: "omarchy-omameme-dismiss"
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.keyboardFocus: WlrKeyboardFocus.None

        anchors {
          top: true
          bottom: true
          left: true
          right: true
        }

        MouseArea {
          anchors.fill: parent
          acceptedButtons: Qt.AllButtons
          onPressed: root.close()
        }
      }
    }
  }
}
