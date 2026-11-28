import QtQuick
import Quickshell
import Quickshell.Io

// The background job. Every few hours (six unless changed) it has memes.py
// compare the index with the disk: files added to the meme folder are indexed,
// and a meme that was moved or renamed outside the plugin is found again by
// its content hash and keeps its tags. The walk never leaves the meme folder.
//
// It sleeps on a single timer until the next run is due rather than polling,
// and re-reads its settings when config.json changes. Turn it off, or change
// how often it runs, from the manager's settings (`,`) or with
//   memes.py config set repair_enabled off
Item {
  id: root

  property var shell: null
  property var manifest: null

  readonly property string configHome: {
    var xdg = String(Quickshell.env("XDG_CONFIG_HOME") || "")
    return (xdg.charAt(0) === "/" ? xdg : String(Quickshell.env("HOME")) + "/.config") + "/omameme"
  }

  // Seconds. A failed or busy run is retried after the back-off, not at once.
  readonly property int minimumWait: 60
  readonly property int failureBackoff: 3600
  readonly property int longestWait: 7 * 24 * 3600

  property bool enabled: false
  property var lastRun: null

  function wait(seconds) {
    due.interval = Math.max(minimumWait, Math.min(longestWait, Math.round(seconds))) * 1000
    due.restart()
  }

  function schedule() {
    backend.run(["job-status"], function(status) {
      due.stop()
      if (!status.ok) { root.wait(root.failureBackoff); return }
      root.enabled = status.enabled === true
      // Off: nothing is scheduled until the setting changes.
      if (root.enabled) root.wait(Number(status.due_in_sec) || 0)
    })
  }

  function runJob() {
    backend.run(["scan", "--job"], function(result) {
      root.lastRun = result
      if (!result.ok || result.busy) root.wait(root.failureBackoff)
      else root.schedule()
    })
  }

  Backend { id: backend }

  Timer {
    id: due
    repeat: false
    onTriggered: root.runJob()
  }

  // Let the desktop finish starting before the first look at the index.
  Timer {
    interval: 20000
    running: true
    repeat: false
    onTriggered: {
      root.schedule()
      settingsFile.path = root.configHome + "/config.json"
    }
  }

  // memes.py replaces config.json when a setting changes.
  FileView {
    id: settingsFile
    watchChanges: true
    printErrors: false
    onFileChanged: {
      reload()
      root.schedule()
    }
  }
}
