import QtQuick
import Quickshell
import Quickshell.Io

// Runs memes.py, one command at a time, and hands each caller the parsed JSON.
// The index lives in SQLite on disk, so the search panel, the manager, and the
// background job each own one of these and never need to share an object.
Item {
  id: root

  visible: false

  readonly property string pluginDir: decodeURIComponent(String(Qt.resolvedUrl(".")).replace(/^file:\/\//, "")).replace(/\/$/, "")
  readonly property string script: pluginDir + "/memes.py"
  readonly property bool busy: proc.running || pending > 0
  property int pending: 0

  property var _queue: []
  property var _current: null

  // args: argv after the script. done(result): result.ok is false on failure,
  // with result.error holding a sentence to show.
  function run(args, done) {
    _queue.push({ args: args.map(String), done: done || null })
    pending = _queue.length
    _next()
  }

  function _next() {
    if (proc.running || _current || _queue.length === 0) return
    _current = _queue.shift()
    pending = _queue.length
    proc.command = ["python3", "-I", "-X", "utf8", root.script].concat(_current.args)
    proc.running = true
  }

  function _finish(text) {
    var job = _current
    _current = null
    var result = null
    try { result = JSON.parse(String(text || "")) } catch (e) { result = null }
    if (!result || typeof result !== "object")
      result = { ok: false, error: "The meme index did not answer" }
    if (job && job.done) {
      try { job.done(result) } catch (e) { console.warn("omameme: " + e) }
    }
    _next()
  }

  Process {
    id: proc
    stdout: StdioCollector {
      id: output
      waitForEnd: true
    }
    onExited: root._finish(output.text)
  }
}
