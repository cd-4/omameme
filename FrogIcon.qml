import QtQuick
import QtQuick.Shapes

// A frog's head, drawn rather than taken from an icon font so it stays one
// crisp shape at any bar scale. One filled path on a 24-unit grid: the head
// and the two eye bumps wind one way and fill as a single silhouette, while
// the pupils and the smile wind the other way and are left open, so whatever
// is behind the bar shows through them.
Item {
  id: root

  property real size: 16
  property color color: "white"

  implicitWidth: size
  implicitHeight: size
  width: size
  height: size

  Shape {
    anchors.fill: parent
    preferredRendererType: Shape.CurveRenderer

    ShapePath {
      strokeColor: "transparent"
      strokeWidth: 0
      fillColor: root.color
      fillRule: ShapePath.WindingFill
      scale: Qt.size(root.size / 24, root.size / 24)

      PathSvg {
        path: "M1.5,15 a10.5,7 0 1,1 21,0 a10.5,7 0 1,1 -21,0 Z"
          + " M1.8,7 a4.4,4.4 0 1,1 8.8,0 a4.4,4.4 0 1,1 -8.8,0 Z"
          + " M13.4,7 a4.4,4.4 0 1,1 8.8,0 a4.4,4.4 0 1,1 -8.8,0 Z"
          + " M4.2,7 a2,2 0 1,0 4,0 a2,2 0 1,0 -4,0 Z"
          + " M15.8,7 a2,2 0 1,0 4,0 a2,2 0 1,0 -4,0 Z"
          + " M5.5,15 Q12,22.4 18.5,15 Q12,17.8 5.5,15 Z"
      }
    }
  }
}
