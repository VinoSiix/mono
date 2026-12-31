import QtQuick
import Quickshell
import Quickshell.Io

// Mono overlay spawner.
//
// The instance list in ~/.local/state/mono/mono-list.json decides how
// many monos live: one entry per mono, each hosting a MonoCore with its own
// layer surface, state file (position, name), accent color and bound Tern
// session. The first run migrates the legacy single-mono state file into
// instance "0" and seeds the list.
Item {
  id: spawner

  readonly property string home: Quickshell.env("HOME") || ""
  // QFIX_MONO_DIR lets throwaway harnesses point the spawner at a scratch
  // list instead of the live one
  readonly property string dir:
    Quickshell.env("QFIX_MONO_DIR") || (home + "/.local/state/mono")
  readonly property string listPath: dir + "/mono-list.json"
  property var instances: []
  property bool loaded: false

  // Live model for the Repeater: updating a row in place keeps each
  // MonoCore alive, so a colour change morphs the body instead of
  // recreating the overlay (which closed the field and menu and reset
  // the character's position and name tag)
  ListModel { id: monoModel }

  function modelRow(id) {
    for (var i = 0; i < monoModel.count; i++)
      if (String(monoModel.get(i).mid) === String(id)) return i
    return -1
  }

  function loadInstances(list) {
    spawner.instances = list
    monoModel.clear()
    for (var i = 0; i < list.length; i++) monoModel.append({
      mid: String(list[i].id),
      mname: String(list[i].name || "Mono"),
      mcolor: spawner.snapColor(String(list[i].color || "#FFFFFF")),
      msession: String(list[i].session || "")
    })
  }

  // default names for new monos, unitary and up
  readonly property var names: [
    "Mono", "Duo", "Trio", "Quad", "Pent", "Hex",
    "Hept", "Oct", "Non", "Dec"
  ]

  // the user's swatch sheet, row by row: blue, purple, pink, peach, mint,
  // brick, orange, then yellow, olive, lime, teal, sky, white, black.
  // Stored colours that are not in it snap to the nearest entry on load.
  readonly property var monoPalette: [
    "#4f63e0", "#b18cf5", "#ee84a0", "#f5c185", "#85cfaa", "#a84a48", "#e8873a",
    "#e6c545", "#6f7a35", "#86b83f", "#2f7f7c", "#52a7c9", "#FFFFFF", "#0A0A0A"
  ]

  function snapColor(hex) {
    var pal = monoPalette
    var up = String(hex).toUpperCase()
    for (var i = 0; i < pal.length; i++)
      if (pal[i].toUpperCase() === up) return pal[i]
    var h = up.replace("#", "")
    if (h.length !== 6) return "#FFFFFF"
    var r = parseInt(h.slice(0, 2), 16)
    var g = parseInt(h.slice(2, 4), 16)
    var b = parseInt(h.slice(4, 6), 16)
    var best = "#FFFFFF", bestD = 1e12
    for (var j = 0; j < pal.length; j++) {
      var p = pal[j]
      var dr = r - parseInt(p.slice(1, 3), 16)
      var dg = g - parseInt(p.slice(3, 5), 16)
      var db = b - parseInt(p.slice(5, 7), 16)
      var d = dr * dr + dg * dg + db * db
      if (d < bestD) { bestD = d; best = p }
    }
    return best
  }

  function saveList(list) {
    spawner.instances = list
    listWrite.command = [
      "/usr/bin/python3", "-c",
      "import json,sys\n"
      + "json.dump(json.loads(sys.argv[2]), open(sys.argv[1], 'w'))\n",
      listPath, JSON.stringify(list)
    ]
    listWrite.running = true
  }

  function patchInstance(id, props) {
    var list = spawner.instances.map(function(m) {
      if (m.id !== id) return m
      var out = {}
      for (var k in m) out[k] = m[k]
      for (var p in props) out[p] = props[p]
      return out
    })
    spawner.saveList(list)
    // update the live delegate in place; republishing the model array
    // would rebuild every MonoCore and reset its open UI
    var row = spawner.modelRow(id)
    if (row >= 0) {
      if (props.name !== undefined)
        monoModel.setProperty(row, "mname", String(props.name))
      if (props.color !== undefined)
        monoModel.setProperty(row, "mcolor", String(props.color))
      if (props.session !== undefined)
        monoModel.setProperty(row, "msession", String(props.session))
    }
  }

  function setName(id, name) {
    var t = String(name || "").trim().slice(0, 24)
    if (!t) return
    spawner.patchInstance(id, { name: t })
  }

  function cycleColor(id) {
    var list = spawner.instances
    var pal = spawner.monoPalette
    for (var i = 0; i < list.length; i++) {
      if (list[i].id !== id) continue
      var at = pal.indexOf(spawner.snapColor(list[i].color))
      spawner.patchInstance(id, { color: pal[(at + 1) % pal.length] })
      return
    }
  }

  // deleting a mono fades its window out first (MonoCore.fadeOutAndRemove),
  // which calls back here to actually drop the instance once the fade ended;
  // removeInstanceNow is also the fallback when the delegate is unavailable
  function removeInstance(id) {
    if (spawner.instances.length <= 1) return
    var row = spawner.modelRow(id)
    var core = row >= 0 ? monoRepeater.itemAt(row) : null
    if (core && typeof core.fadeOutAndRemove === "function") {
      core.fadeOutAndRemove()
      return
    }
    spawner.removeInstanceNow(id)
  }
  function removeInstanceNow(id) {
    if (spawner.instances.length <= 1) return
    spawner.saveList(spawner.instances.filter(function(m) { return m.id !== id }))
    var row = spawner.modelRow(id)
    if (row >= 0) monoModel.remove(row)
  }

  function addInstance() {
    var list = spawner.instances
    var maxId = 0
    for (var i = 0; i < list.length; i++)
      maxId = Math.max(maxId, Number(list[i].id) || 0)
    var next = list.concat([{
      id: String(maxId + 1),
      name: list.length < spawner.names.length
        ? spawner.names[list.length] : "Mono " + (list.length + 1),
      color: list.length === 0 ? "#FFFFFF"
            : spawner.monoPalette[list.length % spawner.monoPalette.length],
      session: ""
    }])
    spawner.saveList(next)
    var added = next[next.length - 1]
    monoModel.append({
      mid: String(added.id), mname: String(added.name),
      mcolor: String(added.color), msession: ""
    })
  }

  // migration + list read in one pass: seeds the list (folding in the
  // legacy mono.json name) and prints it for the parser below
  Process {
    id: listLoad
    running: true
    command: ["/usr/bin/python3", "-c",
      "import json,os,sys\n"
      + "d, lp = sys.argv[1], sys.argv[2]\n"
      + "os.makedirs(d, exist_ok=True)\n"
      + "if not os.path.exists(lp):\n"
      + "    legacy = os.path.join(d, 'mono.json')\n"
      + "    name = 'Mono'\n"
      + "    if os.path.exists(legacy):\n"
      + "        try: name = json.load(open(legacy)).get('name') or 'Mono'\n"
      + "        except Exception: pass\n"
      + "        tgt = os.path.join(d, 'mono-0.json')\n"
      + "        if not os.path.exists(tgt):\n"
      + "            try: open(tgt, 'w').write(open(legacy).read())\n"
      + "            except Exception: pass\n"
      + "    json.dump([{'id': '0', 'name': name, 'color': '#FFFFFF',\n"
      + "                'session': ''}], open(lp, 'w'))\n"
      + "print(open(lp).read())\n",
      dir, listPath]
    stdout: SplitParser {
      onRead: function(line) {
        // a list file saved with a trailing newline would print an extra
        // blank line and fall through to the default entry below
        if (!String(line).trim()) return
        var d = null
        try { d = JSON.parse(String(line)) } catch (e) { d = null }
        if (Array.isArray(d) && d.length > 0) spawner.loadInstances(d)
        else if (!Array.isArray(d) || d.length === 0)
          spawner.loadInstances([{ id: "0", name: "Mono", color: "#FFFFFF",
                              session: "" }])
        spawner.loaded = true
      }
    }
    onRunningChanged: function() {
      // the reader always prints one line; this is the fallback for a
      // python that could not start at all
      if (!running && !spawner.loaded) {
        spawner.loadInstances([{ id: "0", name: "Mono", color: "#FFFFFF",
                            session: "" }])
        spawner.loaded = true
      }
    }
  }

  Process {
    id: listWrite
    running: false
    command: []
  }

  Repeater {
    id: monoRepeater
    model: monoModel
    delegate: MonoCore {
      required property int index
      required property string mid
      required property string mname
      required property string mcolor
      required property string msession
      instanceId: mid
      accentColor: mcolor
      boundSession: msession
      presetName: mname
      spawnIndex: index
      spawnCount: monoModel.count
      host: spawner
    }
  }
}