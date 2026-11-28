import QtQuick
import Quickshell
import Quickshell.Hyprland
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "MemeModel.js" as MemeModel

// The bar icon and its search popout: type to filter memes by file name or
// tag, then drag one straight into a browser (or any window that takes
// files). Summon it from the keyboard with `omarchy-shell omameme search`.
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

  // A drag is a nested event loop inside the dragged tile. While one runs the
  // panel is closed but its window stays mapped and click-through, and
  // nothing may rebuild the grid under it.
  property bool dragging: false
  property bool closingHold: false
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
    root.memes = data.memes
    root.baseDir = data.baseDir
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

  // Puts the file itself on the clipboard, the way a file manager's copy does.
  function copyCurrent() {
    if (!root.current) return
    Quickshell.execDetached(["wl-copy", "--type", "text/uri-list", MemeModel.fileUrl(root.current.path)])
    root.close()
  }

  function openManager(meme) {
    var payload = meme ? JSON.stringify({ id: meme.id }) : "{}"
    root.close()
    if (root.bar && root.bar.shell && typeof root.bar.shell.summon === "function"
        && root.bar.shell.summon(root.pluginId, payload)) return
    Quickshell.execDetached(["omarchy-shell", "shell", "summon", root.pluginId, payload])
  }

  function beginDrag() {
    root.dragging = true
    root.close()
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

  onOpenedChanged: {
    if (opened) {
      closingHold = false
      holdTimer.stop()
      filterInput.text = ""
      filterText = ""
      rebuild(-1)
      refresh()
      Qt.callLater(function() { filterInput.forceActiveFocus() })
    } else {
      closingHold = true
      holdTimer.restart()
    }
  }

  // Covers the card's fade-out, which KeyboardPanel otherwise times itself.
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

  // --- popout ----------------------------------------------------------------

  Region { id: noInput }
  Region {
    id: wholeScreen
    width: panel.screenW
    height: panel.screenH
  }

  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: filterInput
    contentWidth: panel.fittedContentWidth(Style.space(560))
    contentHeight: panel.fittedContentHeight(Style.space(560), Style.space(620))

    // Stay mapped through a drag so the drag keeps its origin surface, and
    // let the pointer through so the drop lands on the window underneath.
    visible: open || popoutSwitching || root.closingHold || root.dragging
    mask: root.dragging ? noInput : wholeScreen

    Item {
      id: keys
      anchors.fill: parent

      Keys.onPressed: function(event) {
        var ctrl = (event.modifiers & Qt.ControlModifier) !== 0
        if (event.key === Qt.Key_Escape) {
          if (root.filterText !== "") filterInput.text = ""
          else root.close()
          event.accepted = true
        } else if (event.key === Qt.Key_Tab || event.key === Qt.Key_Backtab) {
          root.switchPanel((event.modifiers & Qt.ShiftModifier) || event.key === Qt.Key_Backtab ? -1 : 1)
          event.accepted = true
        } else if ((event.key === Qt.Key_Return || event.key === Qt.Key_Enter) && ctrl
                   || (ctrl && event.key === Qt.Key_E)) {
          root.openManager(root.current)
          event.accepted = true
        } else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
          root.copyCurrent()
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
            // Dragging a tile is for carrying it out of the panel, so the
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
                    root.beginDrag()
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
              text: root.notice !== "" ? root.notice
                : root.memes.length > 0 ? strings.t("search.noMatches").arg(root.filterText)
                : root.scanning ? strings.t("search.indexing") : strings.t("search.empty").arg(root.shortBaseDir)
              color: root.notice !== "" ? Commons.Color.urgent : root.foreground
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
            text: root.current ? root.current.name : " "
            color: root.foreground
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
