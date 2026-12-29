import QtQuick

// Quickshell's Region (desktop shim copy of the mask tree type).
//
// MonoCore builds its input mask from a tree of Regions. On Omarchy the
// compositor applies it as the layer-surface input region; the standalone
// desktop host grabs the rectangles via rects() and toggles
// Qt.WindowTransparentForInput so clicks fall through wherever no region
// covers the pointer (and are caught by the full-screen region while the
// capsule is open, for click-away dismissal).
QtObject {
    id: root

    property real x: 0
    property real y: 0
    property real width: 0
    property real height: 0
    // a child item whose on-screen rectangle forms this region (null = none)
    property Item item: null
    default property list<Region> regions: []

    function collectRects(out) {
        var it = root.item
        if (it) {
            if (it.visible && it.opacity > 0 && it.width > 0 && it.height > 0) {
                var p = it.mapToItem(null, 0, 0)
                out.push([p.x, p.y, it.width, it.height])
            }
        } else if (root.width > 0 && root.height > 0) {
            out.push([root.x, root.y, root.width, root.height])
        }
        for (var i = 0; i < root.regions.length; i++)
            root.regions[i].collectRects(out)
    }

    function rects() {
        var out = []
        collectRects(out)
        return out
    }
}
