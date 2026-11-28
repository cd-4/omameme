import QtQuick
import QtMultimedia

// A looping video for the manager's preview. Kept in its own file so the
// manager still loads where QtMultimedia is not installed; it then shows the
// video's still instead.
Item {
  id: root

  property string path: ""
  property bool muted: true
  property url sourceUrl: ""

  readonly property int position: player.position
  readonly property int duration: player.duration
  readonly property bool playing: player.playbackState === MediaPlayer.PlayingState
  readonly property bool failed: player.error !== MediaPlayer.NoError
  readonly property bool hasAudio: player.hasAudio

  function togglePlaying() {
    if (root.playing) player.pause()
    else player.play()
  }

  // Step by milliseconds, staying inside the clip.
  function seekBy(ms) {
    if (player.duration <= 0) return
    player.position = Math.max(0, Math.min(player.duration - 1, player.position + ms))
  }

  onSourceUrlChanged: {
    player.stop()
    player.source = root.sourceUrl
    if (String(root.sourceUrl) !== "") player.play()
  }

  MediaPlayer {
    id: player
    videoOutput: output
    loops: MediaPlayer.Infinite
    audioOutput: AudioOutput {
      muted: root.muted
    }
    onErrorOccurred: function(error, errorString) {
      console.warn("omameme: cannot play " + root.path + ": " + errorString)
    }
  }

  VideoOutput {
    id: output
    anchors.fill: parent
    fillMode: VideoOutput.PreserveAspectFit
  }

  Component.onDestruction: player.stop()
}
