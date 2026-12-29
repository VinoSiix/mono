import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import Quickshell
import Quickshell.Io
import Quickshell.Wayland

// Mono — floating assistant overlay for Omarchy.
//
// A small black-and-white circle with eyes that follow the cursor (the eye
// icon itself is the summon handle), plus a left-edge toolbar with the
// input toggle and send. Say or type the ask: the send goes to the Tern
// agent pinned to the site under you, with attachments and queued messages
// riding along.
//
// The window is a full-screen layer surface whose input mask only covers the
// icon, the toolbar, the input capsule and the clickable stacks (queued asks,
// answer bubble, slash picker) while they are on screen — so everything else
// stays click-through. Heartbeats to the backend keep the speech model warm
// while Mono is open, like a viewer would.
Item {
  id: root

  // Injected by omarchy-shell's overlay loader.
  property string omarchyPath: Quickshell.env("OMARCHY_PATH")
  property var shell: null
  property var manifest: null

  // ---- multi-mono instance inputs (set by the overlay spawner) ----
  property string instanceId: "0"
  property color accentColor: "#FFFFFF"
  property string boundSession: ""
  property string presetName: ""
  // the spawner: instance-list management (add/remove/patch/save)
  property var host: null
  // one-shot triggers from the desktop tray menu (mono_desktop.py flips
  // these to true; each resets itself and performs the action)
  property bool trayAskRequested: false
  property bool traySettingsRequested: false
  property bool trayAddRequested: false
  onTrayAskRequestedChanged: if (trayAskRequested) {
    trayAskRequested = false
    root.textOpen = true
  }
  onTraySettingsRequestedChanged: if (traySettingsRequested) {
    traySettingsRequested = false
    root.textOpen = true
    root.fetchAgents()
    root.settingsOpen = true
  }
  onTrayAddRequestedChanged: if (trayAddRequested) {
    trayAddRequested = false
    if (root.host) root.host.addInstance()
  }
  // settings popover state: open flag, which row renames, which row picks
  // a session, and the agent list the session picker draws from
  property bool settingsOpen: false
  // deleting this mono: the window content fades out, then the spawner
  // drops the instance from the list (see fadeOutAndRemove)
  property bool closing: false
  function fadeOutAndRemove() {
    if (root.closing) return
    root.closing = true
    if (root.nameEditing) root.commitName()
    if (root.textOpen) root.textOpen = false
    if (root.settingsOpen) root.settingsOpen = false
    closeFade.restart()
  }
  NumberAnimation {
    id: closeFade
    target: win.contentItem
    property: "opacity"
    from: 1
    to: 0
    duration: 220
    easing.type: Easing.OutCubic
    onFinished: if (root.closing && root.host) {
      // the fade is done: drop the instance for real (removeInstanceNow
      // skips the fade; a host without it falls back to removeInstance)
      if (typeof root.host.removeInstanceNow === "function")
        root.host.removeInstanceNow(root.instanceId)
      else if (typeof root.host.removeInstance === "function")
        root.host.removeInstance(root.instanceId)
    }
  }
  // 0 = gear glyph, 1 = close glyph: the gear morphs into the X and back
  property real gearMix: 0
  onSettingsOpenChanged: {
    gearMixAnim.to = root.settingsOpen ? 1 : 0
    gearMixAnim.restart()
    if (settingsOpen) root.fetchAgents()
  }
  NumberAnimation {
    id: gearMixAnim
    target: root
    property: "gearMix"
    duration: 200
    easing.type: Easing.OutCubic
  }
  property string settingsRenaming: ""
  property string settingsSessionFor: ""
  property var agentList: []
  // the harness a brand-new session would open in right now (the backend
  // picks the most recently active one); the picker's "new" row badges it
  property string newHarness: "omp"

  // short labels for the settings panel: an icon-free session title and
  // the one-line session pill text ("new" or the bound session's tag)
  // one line per picker row: session titles can carry newlines (a raw first
  // prompt), which drew rows on top of each other in the picker
  function oneLine(s) {
    return String(s || "").replace(/\s+/g, " ").trim()
  }
  function agentTitle(a) {
    if (!a) return "session"
    // harness sessions carry an already-cleaned title ("FADE: …"); Tern's
    // raw agent titles start with the π / state glyphs, which are stripped
    if (a.ref)
      return root.oneLine(a.title || a.label || a.ref)
    var t = root.oneLine(a.title).replace(/^\S+\s+/, "")
    return t || root.oneLine(a.label) || String(a.pane || "session").slice(0, 8)
  }
  // a binding is a session ref ("omp:<uuid>", "opencode:<id>"); old
  // mono-list entries hold a Tern pane id, which still matches the live
  // entry for that pane
  function sessionMatches(binding, a) {
    if (!binding) return false
    var s = String(binding)
    return String(a.ref || "") === s
      || (a.pane !== null && a.pane !== undefined && String(a.pane) === s)
  }
  function sessionLabel(session) {
    if (!session) return "new"
    for (var i = 0; i < root.agentList.length; i++) {
      var a = root.agentList[i]
      if (root.sessionMatches(session, a)) {
        var t = root.oneLine(a.label || root.agentTitle(a))
        return t.slice(0, 12)
      }
    }
    var at = String(session).indexOf(":")
    return at >= 0 ? String(session).slice(at + 1, at + 9) : "pinned"
  }

  function fetchAgents() {
    root.getJSON("/api/sessions", function(res) {
      var list = res && res.sessions ? res.sessions
        : (Array.isArray(res) ? res : [])
      root.agentList = list
      if (res && res.new_harness) root.newHarness = res.new_harness
    })
  }

  readonly property string home: Quickshell.env("HOME") || ""
  readonly property var primaryScreen: Quickshell.screens.length > 0 ? Quickshell.screens[0] : null
  readonly property real screenW: primaryScreen ? primaryScreen.width : 1200
  readonly property real screenH: primaryScreen ? primaryScreen.height : 750
  // Desktop host (desktop/mono_desktop.py sets MONO_DESKTOP=1): the
  // Linux-only shell helpers below (Hyprland cursor reader, wl-paste
  // clipboard, ffprobe shell one-liners) switch to the host's
  // cross-platform equivalents when these are present.
  readonly property bool desktopApp: Quickshell.env("MONO_DESKTOP") === "1"
  readonly property string pyExe: Quickshell.env("MONO_PYTHON") || "python3"
  readonly property string helpersPath: Quickshell.env("MONO_HELPERS") || ""

  // ---- controls stay monochrome; only the character's body takes the
  // instance colour (see orbBody) ----
  property color ink: "#FFFFFF"
  readonly property color inkDim: Qt.rgba(1, 1, 1, 0.66)
  readonly property color inkFaint: Qt.rgba(1, 1, 1, 0.40)
  readonly property color panelBg: "#0A0A0A"
  readonly property color orbBody: accentColor
  // perceived luminance, not the channel mean: only the genuinely light
  // bodies (white, peach, yellow, mint) take dark pills - on everything
  // else the eyes stay white, which is the look the character is known for
  readonly property color eyeInk:
    (0.2126 * accentColor.r + 0.7152 * accentColor.g + 0.0722 * accentColor.b) > 0.70
      ? "#0A0A0A" : "#FFFFFF"
  readonly property color panelLine: Qt.rgba(1, 1, 1, 0.22)
  // Omarchy ships Inter Variable + JetBrainsMono Nerd Font; Windows and
  // macOS have neither, so fall back to what those systems always have.
  // The macOS fallback must name a real family: an empty family makes
  // Qt's fallback chain paint every glyph through Apple Color Emoji,
  // which turned typed text into a row of colour emoji on mac.
  readonly property bool onWindows: Qt.platform.os === "windows"
  readonly property bool onMac: Qt.platform.os === "osx" || Qt.platform.os === "macos"
  readonly property string bodyFont: onWindows ? "Segoe UI"
    : onMac ? "Helvetica Neue" : "Inter Variable"
  readonly property string iconFont: onWindows ? "Consolas"
    : onMac ? "Menlo" : "JetBrainsMono Nerd Font"

  // ---- backend ----
  property int port: 4182
  readonly property string base: "http://127.0.0.1:" + port
  readonly property string vid: {
    var s = ""
    for (var i = 0; i < 8; i++) s += "0123456789abcdef"[Math.floor(Math.random() * 16)]
    return s
  }

  // ---- live state from the backend ----
  property string mode: "idle"
  property string status: ""
  property string prevMode: "idle"
  // vid of the mono whose ask owns the current backend flow; empty when
  // the flow is a shared typed ask, in which case every mono may show it
  property string stateMonoId: ""
  // Tern run-state of the agent session this mono is tied to: its pinned
  // pane, or the current site target's pane for an unbound (auto) mono
  property string targetPane: ""
  property string sessionState: "idle"
  property string sessionStatus: ""
  readonly property bool sessionWorking: root.sessionState === "working"
  // true between an accepted send and the first state poll that reports
  // the flow: a second Enter inside that 500 ms window must queue, not
  // hit the backend's per-mono busy gate
  property bool ackPending: false
  // a mono that does not own the flow sits idle while the backend works
  // on another one's ask
  property string effMode: {
    if (ackPending) return "sending"
    var base
    if (stateMonoId === "" || stateMonoId === vid) base = mode
    else base = "idle"
    // the session this mono is tied to is running outside its own flow
    // (typed in Tern, an ask from elsewhere): show the working state so
    // the character reports what its session does
    if (root.sessionWorking && base === "idle")
      return "working"
    return base
  }
  property bool sentOnce: false

  property bool panelOpen: false
  property bool textOpen: false
  // agent answer bubble: last reply text shown until it times out
  property string replyShown: ""
  // true while replyShown is local command feedback (say()), not the
  // agent's answer: the state poll clears the agent's answer when a new
  // turn starts, and must not wipe a "/session" reply on the very next
  // poll (it appeared and vanished within a second)
  property bool replyLocal: false
  // typewriter reveal: the answer writes itself out left to right, wrapping
  // down like the agent typed it, with a caret trailing the last glyph
  property int revealCount: 0
  property int revealPause: 0
  // how many glyphs the 4-line bubble can actually show: a longer answer
  // stops at the last full line and ends with "…" instead of typing glyphs
  // nobody sees (the caret used to walk below the bubble for them)
  property int revealTarget: 0
  property real revealCaretX: 8
  property real revealCaretY: 8
  // word widths are measured once per answer: a reveal tick then only
  // measures the one word still being typed instead of every word already
  // written on the bubble
  property var revealWordW: ({})
  property real revealSpaceW: -1
  property real revealLineH: -1
  function resetRevealMetrics() {
    root.revealWordW = ({})
    root.revealSpaceW = -1
    root.revealLineH = -1
  }
  // bottom-edge behaviour: when the room under the head cannot hold the
  // satellite column (status chip, queue stack, answer, capsule), the
  // column flips above the name tag instead of being clipped off the
  // screen bottom (measured at iconY 650 on 720p: the clamped queue and
  // capsule overlapped the orb by 368 and 1196 px²)
  function satHeight() {
    var h = 0
    if (workChip.visible) h += workChip.height + 6
    if (root.queue.length > 0) h += queueStack.height + 6
    if (root.bubbleAlive) h += replyBubble.height + 6
    if (root.capAlive) h += textCapsule.height + 8
    return h
  }
  readonly property bool satAbove:
    root.effIconY + root.iconSize + 6 + satHeight() > root.screenH - 8
  // tracks the answer box size while an answer is on screen; the hide
  // path freezes it so the fade never collapses the geometry mid-flight
  function noteBubbleSize() {
    if (root.replyShown.length === 0) return
    root.bubbleHoldW = Math.min(360, replyText.implicitWidth + 24)
    root.bubbleHoldH = Math.min(110, replyText.implicitHeight + 16)
  }
  function revealLayout() {
    var shown = root.replyShown.slice(0, root.revealCount)
    if (!shown.length) {
      root.revealCaretX = 8
      root.revealCaretY = 8
      return
    }
    if (root.revealSpaceW < 0) {
      measureBub.font = replyText.font
      measureBub.text = " "
      root.revealSpaceW = measureBub.implicitWidth
      measureBub.text = "Ag"
      root.revealLineH = measureBub.implicitHeight
    }
    var words = shown.split(" ")
    var W = replyText.width
    var spaceW = root.revealSpaceW
    var lh = root.revealLineH
    var cache = root.revealWordW
    var lineW = 0, line = 0
    for (var i = 0; i < words.length; i++) {
      // "_" prefix keeps words like "constructor" out of Object.prototype
      var key = "_" + words[i]
      var w = cache[key]
      if (w === undefined) {
        measureBub.text = words[i]
        w = measureBub.implicitWidth
        cache[key] = w
      }
      var add = i === 0 ? w : w + spaceW
      if (lineW + add > W && i !== 0) {
        line++
        lineW = w
      } else {
        lineW += add
      }
    }
    root.revealCaretX = 8 + lineW
    root.revealCaretY = 8 + line * lh
  }
  // longest prefix of the answer whose greedy wrap stays inside the
  // bubble's maximumLineCount lines (same walk as revealLayout, word widths
  // cached): the bubble already elides past 4 lines, so revealing them only
  // moved an invisible caret below the box and kept the tick timer alive
  function computeRevealTarget() {
    var s = root.replyShown
    if (!s.length) { root.revealTarget = 0; return }
    if (root.revealSpaceW < 0) {
      measureBub.font = replyText.font
      measureBub.text = " "
      root.revealSpaceW = measureBub.implicitWidth
      measureBub.text = "Ag"
      root.revealLineH = measureBub.implicitHeight
    }
    // the bubble's text column at its widest (360 - 2 × 8 padding); using
    // replyText.width here would read 8 px while the bubble is still sized
    // for an empty prefix
    var W = Math.min(360, root.screenW - 16) - 16
    var spaceW = root.revealSpaceW
    var maxLines = replyText.maximumLineCount > 0 ? replyText.maximumLineCount : 999
    var cache = root.revealWordW
    var words = s.split(" ")
    var lineW = 0, line = 0, pos = 0
    var cap = s.length
    for (var i = 0; i < words.length; i++) {
      var key = "_" + words[i]
      var w = cache[key]
      if (w === undefined) {
        measureBub.text = words[i]
        w = measureBub.implicitWidth
        cache[key] = w
      }
      var add = i === 0 ? w : w + spaceW
      if (lineW + add > W && i !== 0) {
        line++
        lineW = w
      } else {
        lineW += add
      }
      if (line >= maxLines) {
        // this word opens the first hidden line: drop it and the space
        // before it, the bubble shows "…" in its place
        cap = i > 0 ? pos - 1 : 0
        break
      }
      pos += words[i].length + 1
    }
    root.revealTarget = Math.min(cap, s.length)
  }
  // the typewriter is done (or there was nothing to type): the hold timer
  // starts now, not when the reply arrived, so a long answer is never
  // erased mid-reveal; hovering the bubble pauses it
  function revealDone() {
    if (!root.bubbleAlive || !root.replyShown.length) return
    if (!replyMouse.containsMouse) replyHide.restart()
  }
  property string lastReply: ""
  // keeps the capsule mounted through the fade-out
  property bool capAlive: false
  // same trick for the answer bubble
  property bool bubbleAlive: false
  // last shown box size, frozen while the answer fades out: the reveal
  // empties replyText the moment hiding starts, so without this the box
  // collapses to a pill in one frame and the fade reads as a pop
  property real bubbleHoldW: 360
  property real bubbleHoldH: 46
  onReplyShownChanged: {
    // a new answer restarts the typewriter from glyph zero
    root.revealCount = 0
    root.revealPause = 0
    root.revealTarget = 0
    root.resetRevealMetrics()
    if (root.replyShown.length > 0) {
      replyHide.stop()
      bubbleHide.stop()
      root.bubbleAlive = true
      root.computeRevealTarget()
      root.revealLayout()
    } else {
      replyHide.stop()
      bubbleHide.restart()
      root.replyLocal = false
    }
  }
  onTextOpenChanged: {
    if (root.textOpen) {
      capFadeOut.stop()
      root.capAlive = true
      textCapsule.capLift = 0
      // the toolbar is a menu: once the capsule is open its job is done,
      // and leaving it up kept a 52×142 click-blocking region at the left
      // edge over the app underneath
      root.panelOpen = false
      // every way of opening the capsule (orb click, toolbar "ask" button)
      // puts the caret in the field: without focus the caret is hidden and
      // keys went nowhere until the field was clicked
      textInput.forceActiveFocus()
    } else {
      // the slash picker belongs to the capsule: closing it left the
      // picker box (320x176) and its input-region rect on screen with no
      // field under it, blocking clicks in that rect over the app beneath
      root.pickerOpen = false
      // the settings menu hangs off the capsule: it closes with it
      root.settingsOpen = false
      root.settingsRenaming = ""
      root.settingsSessionFor = ""
      if (root.nameEditing) root.commitName()
      capFadeOut.restart()
      textCapsule.capLift = 8
    }
  }
  property bool textDirty: false
  // files pasted or dropped into the capsule, sent as readable paths
  property var attachments: []
  // entrance progress per stable id, written when a delegate is destroyed
  // by a list rebuild: the Repeater re-creates every delegate whenever
  // root.attachments / root.queue is reassigned, so the re-created chip
  // resumes from where it was instead of fading in again (or popping)
  property var attEnter: ({})
  // asks held while the agent is mid-task: they leave the moment the turn
  // settles, or on a second Enter right after queueing
  property var queue: []
  // ids of asks that left the queue for sending but are still on screen,
  // fading out; reaped once the fade finishes
  property var queueGone: ({})
  property int nextQueueId: 1
  property var queueEnter: ({})
  // slash picker: "/" in the field opens commands + skills below it
  property bool pickerOpen: false
  property string pickerFilter: ""
  property int pickerIndex: 0
  property var skills: []
  property string siteUrl: ""
  property string targetLabel: ""
  property bool sentField: false
  // The chip row is the only reference: "#id" per attachment, blue for
  // images. ids never reuse numbers, so references stay unique even
  // after deletions
  property int nextId: 1
  // one-line probes for card dimensions/sizes, drained in paste order
  property var dimQueue: []
  property string dimCmd: ""
  property string dimPath: ""
  property string dimKind: ""
  property var pendingDim: null
  // thumb probes drain the same way, one ffmpeg at a time: a multi-file
  // paste adds every image in one tick, and a single pending slot used to
  // drop every image between the first and the last
  property var thumbQueue: []
  property string thumbCmd: ""
  property string thumbSrc: ""
  property string thumbOut: ""
  property string thumbKind: ""
  property var pendingThumb: null
  // hover preview state for an attachment chip
  property string previewPath: ""
  property string previewText: ""
  property string previewCmd: ""
  property string previewFile: ""
  // one-line text probes drain in hover order (same shape as dimQueue/
  // thumbQueue): the running probe's entry stays at the head until it
  // exits, so its output can be matched to the chip it was started for
  property var previewQueue: []
  property var pendingPreview: null
  property var previewAtt: root.attFor(root.previewPath)
  // ---- icon & cursor ----
  property real savedIconX: -1
  // tap the name tag to rename (saved with the dragged position, see
  // statePath)
  property string petName: presetName.length > 0 ? presetName : "Mono"
  // instances now live across list edits (colour changes morph in place),
  // so a rename from the settings row reaches the tag via presetName
  onPresetNameChanged: {
    var t = String(presetName || "").trim().slice(0, 24)
    if (t.length > 0 && t !== root.petName) root.petName = t
  }
  property bool nameEditing: false
  property bool nameCaretOn: true
  // rename caret: snaps with text edits (typing, paste) and glides on
  // cursor-only moves (arrow keys, click), same rule as the ask field's
  // caret. A 130 ms glide restarted by every keystroke, together with the
  // name tag's 150 ms width glide, kept the whole overlay rendering ~60 fps
  // while typing a name (230 frames / 4 s, 19.4% CPU in the software-GL
  // harness); snapping both on edits makes a keypress cost one frame.
  property bool nameCaretSnap: false
  property string nameCaretText: ""
  function updateNameCaret() {
    var s = String(nameEdit.text || "")
    root.nameCaretSnap = s !== root.nameCaretText
    root.nameCaretText = s
    root.nameCaretOn = true
    nameBlink.restart()
  }
  function commitName() {
    var t = (nameEdit.text || "").trim().slice(0, 24)
    if (t) {
      root.petName = t
      // the instance list is the name's home once monos are multiply
      if (root.host) root.host.setName(root.instanceId, t)
    }
    root.nameEditing = false
  }
  property real savedIconY: -1
  // drag target the icon eases toward (not 1:1 with the pointer), plus the
  // release glide target and the press-origin snapshot
  property real dragTX: -1
  property real dragTY: -1
  property real pressTX: 0
  property real pressTY: 0
  property real dragVX: 0
  property real dragVY: 0
  property bool iconSettling: false
  property bool iconDragging: false
  // the icon is moving under the pointer (drag or release coast): the stack
  // that tracks it (name tag, chip, queue, answer, capsule) snaps to its
  // offset each frame instead of gliding there — a 200 ms y glide on a
  // moving target lagged the capsule into the orb and swept the name tag
  // across the eyes during a downward drag (measured: tag over eyes 781 px²,
  // capsule 12 px below the icon instead of 56)
  readonly property bool iconMoving: iconDragging || iconSettling
  property real cursorX: screenW / 2
  property real cursorY: screenH / 2
  // gaze is lerped at frame rate (60fps) instead of animating bound steps:
  // exact target direction, no per-poll stepping or animation lag.
  property real gazeX: 0
  property real gazeY: 0
  // 0 = the pair chases the cursor, 1 = all eight eyes form the spinner
  property real thinkMix: 0
  property real spinT: 0
  // per-frame eye state: {x, y, r, o, s} for each of the eight eyes
  property var eyes: []
  // the 16 ms eye driver sleeps once the gaze has settled; cursor motion,
  // icon motion, thinking and dragging wake it, so an idle Mono costs no
  // frame timer and allocates no per-frame eye poses
  property bool gazeAwake: true
  onCursorXChanged: root.wakeGaze()
  onCursorYChanged: root.wakeGaze()
  onSavedIconXChanged: { root.wakeGaze(); root.stateDirtyTick() }
  onSavedIconYChanged: { root.wakeGaze(); root.stateDirtyTick() }
  onPetNameChanged: root.stateDirtyTick()
  function wakeGaze() {
    root.gazeAwake = true
    gazeIdle.restart()
  }

  // ---- persisted state: dragged position + pet name ----
  // Both used to live in memory only, so every shell restart or login
  // snapped the orb back to the top-centre default and the name back to
  // "Mono". They are saved to ~/.local/state/mono/mono.json (debounced
  // 400 ms so a drag's settling frames cost one write, not one per frame).
  readonly property string statePath:
    home + "/.local/state/mono/mono-" + instanceId + ".json"
  property bool stateLoaded: false
  property bool applyingState: false
  property bool stateSaveAgain: false
  function stateDirtyTick() {
    if (root.stateLoaded && !root.applyingState) stateSave.restart()
  }
  function persistState() {
    if (!root.stateLoaded) return
    if (stateWrite.running) { root.stateSaveAgain = true; return }
    stateWrite.command = ["/usr/bin/python3", "-c",
      "import json,os,sys\n"
      + "p=sys.argv[1]\n"
      + "try:\n"
      + "    os.makedirs(os.path.dirname(p),exist_ok=True)\n"
      + "    t=p+'.tmp'\n"
      + "    with open(t,'w') as f: json.dump({'x':float(sys.argv[2]),'y':float(sys.argv[3])},f)\n"
      + "    os.replace(t,p)\n"
      + "except Exception:\n"
      + "    pass\n",
      // hundredths, not whole pixels: rounding the landed position moved
      // the restored orb up to half a pixel and re-rasterised every edge
      // position only: the name lives in mono-list.json alone. The per-
      // instance file used to carry a name copy too, and the reader let
      // it override the list - two sources of truth that drifted and
      // kept stale names (and stale-looking ghosts) alive across restarts
      root.statePath, String(Number(root.savedIconX.toFixed(2))),
      String(Number(root.savedIconY.toFixed(2)))]
    stateWrite.running = true
  }
  // right-click → toolbar → reset: back to the default top-centre resting
  // spot and the default name. The mono.json write rides the same 400 ms
  // debounce as a drag (the property changes trigger stateDirtyTick).
  function resetMonoState() {
    root.nameEditing = false
    root.iconDragging = false
    root.iconSettling = false
    root.dragTX = -1
    root.dragTY = -1
    root.panelOpen = false
    root.savedIconX = -1
    root.savedIconY = -1
    root.petName = "Mono"
  }
  Timer {
    id: stateSave
    interval: 400
    repeat: false
    onTriggered: root.persistState()
  }
  Process {
    id: stateRead
    running: true
    command: ["/usr/bin/python3", "-c",
      "import json,sys\n"
      + "try:\n"
      + "    d=json.load(open(sys.argv[1]))\n"
      + "    print(json.dumps(d))\n"
      + "except Exception:\n"
      + "    print('{}')\n",
      root.statePath]
    stdout: SplitParser {
      onRead: function(line) {
        var d = null
        try { d = JSON.parse(String(line)) } catch (e) { d = null }
        root.applyingState = true
        if (d) {
          if (typeof d.x === "number" && isFinite(d.x)
              && typeof d.y === "number" && isFinite(d.y)) {
            root.savedIconX = d.x
            root.savedIconY = d.y
          }
        }
        root.applyingState = false
        root.stateLoaded = true
      }
    }
    onRunningChanged: function() {
      // the reader always prints one line; this is only the fallback for a
      // python that could not start at all
      if (!running) root.stateLoaded = true
    }
  }
  Process {
    id: stateWrite
    running: false
    onRunningChanged: function() {
      if (!running && root.stateSaveAgain) {
        root.stateSaveAgain = false
        root.persistState()
      }
    }
  }

  readonly property real iconSize: 46
  // slot within the spawn row: fresh monos (no saved position) line up
  // side by side at the top with a slight gap instead of stacking
  property int spawnIndex: 0
  property int spawnCount: 1
  readonly property real effIconX: {
    var slot = spawnIndex - (spawnCount - 1) / 2
    var x = savedIconX < 0
      ? (screenW - iconSize) / 2 + slot * (iconSize + 14)
      : savedIconX
    return Math.max(6, Math.min(screenW - iconSize - 6, x))
  }
  readonly property real effIconY: {
    var y = savedIconY < 0 ? 6 : savedIconY
    return Math.max(6, Math.min(screenH - iconSize - 24, y))
  }

  // "after it has changed it removes the pencil mark": once the agent's
  // turn settles, wipe the screen and the notes.
  onModeChanged: {
    if (sentOnce && sentField && (mode === "done" || mode === "error")
      && prevMode !== "done" && prevMode !== "error") {
      // the send confirmation already emptied the field; this pass only
      // cleans up what is left of it. Text typed or files pasted while
      // the turn was running are the next ask, not leftovers: keep them
      if (!textDirty && attachments.length === 0) {
        textInput.text = ""
        textDirty = false
      }
      sentOnce = false
      sentField = false
    }
    // turn settled: the head of the queue goes out on its own
    if (root.queue.length > 0
        && (mode === "done" || mode === "error")
        && (prevMode === "working" || prevMode === "sending")) {
      root.flushQueued()
    }
    prevMode = mode
  }

  // the bound session ran outside this mono's flow: when it settles back
  // to idle, the head of the queue goes out the same way
  property string prevEffMode: "idle"
  onEffModeChanged: {
    if (root.queue.length > 0 && root.prevEffMode === "working"
        && root.effMode === "idle") {
      root.flushQueued()
    }
    root.prevEffMode = root.effMode
  }

  // double stroke (dark halo + white core) shared by the committed and
  // the live canvas; ox/oy shift committed-screen coords into a canvas
  // that only covers the shape's bounding box
  // ---- backend plumbing ----
  function getJSON(path, cb) {
    var x = new XMLHttpRequest()
    x.open("GET", base + path)
    x.onload = function() {
      if (x.status === 200) {
        try { cb(JSON.parse(x.responseText)) } catch (e) {}
      }
    }
    x.onerror = function() {}
    x.send()
  }

  function postJSON(path, obj, cb) {
    var x = new XMLHttpRequest()
    x.open("POST", base + path)
    x.setRequestHeader("Content-Type", "application/json")
    x.onload = function() {
      if (!cb) return
      var res = null
      try { res = JSON.parse(x.responseText) } catch (e) {}
      cb(x.status, res)
    }
    x.onerror = function() { if (cb) cb(0, null) }
    x.send(JSON.stringify(obj))
  }

  function kindOf(p) {
    var ext = String(p).split(".").pop().toLowerCase()
    var imgs = "png jpg jpeg webp gif bmp svg avif"
    var vids = "mp4 webm mov mkv avi m4v"
    var txts = "txt md json py js ts css html csv log yml yaml sh qml toml"
    if (imgs.split(" ").indexOf(ext) >= 0) return "image"
    if (vids.split(" ").indexOf(ext) >= 0) return "video"
    if (txts.split(" ").indexOf(ext) >= 0) return "text"
    return "file"
  }

  function attFor(path) {
    for (var i = 0; i < root.attachments.length; i++) {
      if (root.attachments[i].path === path) return root.attachments[i]
    }
    return null
  }

  function addAttach(p, kindOverride) {
    if (!p) return
    var label = String(p).split("/").pop()
    if (label.length > 18) label = label.slice(0, 15) + "…"
    var kind = kindOverride ? String(kindOverride) : kindOf(p)
    if (kind === "paste") label = "Pasted text"
    var id = root.nextId
    root.nextId = id + 1
    var att = { path: p, label: label, kind: kind, thumb: "", id: id }
    root.attachments = root.attachments.concat([att])
    // the "#id" reference goes into the text; the overlay below the field
    // paints it blue for images, the field itself stays untinted. The blue
    // tint keys on whole whitespace-delimited tokens, so a chip pasted
    // flush against a word would render white: pad with a space before it
    // when the text runs into it, and a space after it so the next word
    // starts clear
    var cp = textInput.cursorPosition
    var ins = ""
    if (cp > 0 && !/\s$/.test(textInput.text.slice(0, cp))) ins += " "
    ins += root.tokenFor(att) + " "
    textInput.insert(cp, ins)
    // a pasted text block has no media/size card to probe
    if (kind === "paste") return
    // probe dimensions (image/video) or byte size (everything else) so the
    // card can show them
    root.dimQueue = root.dimQueue.concat([{ path: p, kind: kind }])
    root.pumpDims()
    if (kind === "image" || kind === "video") ensureThumb(att)
  }

  // ---- pasted text blocks ----
  // Big clipboard text (long, or spanning several lines) becomes one
  // attachment chip instead of flooding the field, the way Tern shows a
  // pasted block: the text is saved to a file the ask references like any
  // other attachment. Small pastes still land at the caret.
  readonly property int pasteChars: 220
  readonly property int pasteLines: 4
  // reset per paste: when the clipboard carries a file/image, its
  // text/plain form is just the path/URI and must not be pasted alongside
  property bool clipHadFile: false

  function bigPasteText(s) {
    s = String(s || "")
    if (s.length >= root.pasteChars) return true
    var nl = 0
    for (var i = 0; i < s.length; i++) {
      if (s.charCodeAt(i) === 10 && ++nl >= root.pasteLines - 1) return true
    }
    return false
  }

  function insertPasted(s) {
    s = String(s || "")
    if (s.length === 0) return
    // replace the selection like a native paste
    if (textInput.selectionStart !== textInput.selectionEnd)
      textInput.remove(textInput.selectionStart, textInput.selectionEnd)
    textInput.insert(textInput.cursorPosition, s)
  }

  function pasteText(s) {
    s = String(s || "")
    if (s.length === 0) return
    if (root.bigPasteText(s)) {
      // desktop host writes the block; the Linux clip helper already did
      var p = root.desktopApp ? Quickshell.savePaste(s) : ""
      if (p && p.length > 0) {
        root.addAttach(p, "paste")
        return
      }
    }
    root.insertPasted(s)
  }

  function b64decode(s) {
    var map = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
    var out = []
    var buf = 0
    var bits = 0
    s = String(s || "")
    for (var i = 0; i < s.length; i++) {
      var c = s.charAt(i)
      if (c === "=") break
      var v = map.indexOf(c)
      if (v < 0) continue
      buf = (buf << 6) | v
      bits += 6
      if (bits >= 8) {
        bits -= 8
        out.push(String.fromCharCode((buf >> bits) & 255))
      }
    }
    return out.join("")
  }

  function utf8Text(bin) {
    try {
      return decodeURIComponent(String(bin || "").replace(/[\s\S]/g,
        function(c) {
          return "%" + ("0" + c.charCodeAt(0).toString(16)).slice(-2)
        }))
    } catch (e) {
      return bin
    }
  }

  // the reference key: "#id" on the chip and in the agent's map. Never
  // put in the input text: a plain text field cannot tint it, and the
  // white chunk read wrong next to the blue chip number
  function tokenFor(att) {
    return "#" + att.id
  }

  // "646×200" for media, human size for the rest
  function fmtBytes(n) {
    n = Number(n) || 0
    if (n < 1024) return n + " B"
    if (n < 1048576) return Math.round(n / 1024) + " KB"
    if (n < 1073741824) return Math.round(n / 1048576) + " MB"
    return Math.round(n / 1073741824) + " GB"
  }

  function pumpDims() {
    // a probe queued for an attachment that was already removed is skipped
    while (!dimProc.running && root.dimQueue.length > 0
           && root.attFor(root.dimQueue[0].path) === null)
      root.dimQueue = root.dimQueue.slice(1)
    if (dimProc.running || root.dimQueue.length === 0) return
    root.pendingDim = root.dimQueue[0]
    var p = String(root.pendingDim.path).replace(/'/g, "'\\''")
    root.dimPath = String(root.pendingDim.path)
    root.dimKind = String(root.pendingDim.kind || "")
    root.dimCmd
      = root.pendingDim.kind === "image" || root.pendingDim.kind === "video"
        ? "ffprobe -v error -select_streams v:0 "
          + "-show_entries stream=width,height -of csv=p=0 '" + p + "'"
        : "stat -c %s -- '" + p + "'"
    dimProc.running = true
  }

  // 96px-wide cached thumbnail per attachment; videos grab the 0.5 s frame
  function ensureThumb(att) {
    var dir = (root.home || "/tmp") + "/.local/state/mono/thumbs"
    var name = String(att.path).replace(/[^A-Za-z0-9]+/g, "_").slice(-60) + ".png"
    var thumb = dir + "/" + name
    var seek = att.kind === "video" ? "-ss 0.5 " : ""
    var p = String(att.path).replace(/'/g, "'\\''")
    root.thumbQueue = root.thumbQueue.concat([{
      path: att.path,
      thumb: thumb,
      kind: att.kind,
      cmd: "mkdir -p '" + dir + "' && { [ -s '" + thumb + "' ] || "
        + "ffmpeg -y -loglevel error " + seek + "-i '" + p + "' "
        + "-frames:v 1 -vf scale=96:-1 '" + thumb + "'; } && echo THUMB"
    }])
    pumpThumbs()
  }

  function pumpThumbs() {
    // a probe queued for an attachment that was already removed is skipped
    while (!thumbProc.running && root.thumbQueue.length > 0
           && root.attFor(root.thumbQueue[0].path) === null)
      root.thumbQueue = root.thumbQueue.slice(1)
    if (thumbProc.running || root.thumbQueue.length === 0) return
    root.pendingThumb = root.thumbQueue[0]
    root.thumbCmd = root.pendingThumb.cmd
    root.thumbSrc = String(root.pendingThumb.path)
    root.thumbOut = String(root.pendingThumb.thumb)
    root.thumbKind = String(root.pendingThumb.kind || "")
    thumbProc.running = true
  }

  function hoverAttach(att) {
    root.previewPath = att.path
    root.previewText = ""
    if (att.kind !== "text" && att.kind !== "paste") return
    // one queued probe per chip: re-entering the same chip while its probe
    // is still running must not queue a second copy
    var q = root.previewQueue
    var dup = false
    for (var i = 0; i < q.length; i++) {
      if (q[i].path === att.path) dup = true
    }
    if (!dup) {
      var p = String(att.path).replace(/'/g, "'\\''")
      root.previewQueue = q.concat([{
        path: att.path,
        cmd: "head -c 400 -- '" + p + "'"
      }])
    }
    pumpPreview()
  }

  function pumpPreview() {
    // a probe queued for a chip no longer hovered is skipped
    while (!prevProc.running && root.previewQueue.length > 0
           && root.previewQueue[0].path !== root.previewPath)
      root.previewQueue = root.previewQueue.slice(1)
    if (prevProc.running || root.previewQueue.length === 0) return
    root.pendingPreview = root.previewQueue[0]
    root.previewText = ""
    root.previewCmd = root.pendingPreview.cmd
    root.previewFile = String(root.pendingPreview.path)
    prevProc.running = true
  }

  function unhoverAttach(path) {
    if (root.previewPath !== path) return
    root.previewPath = ""
    root.previewText = ""
  }

  function removeAttach(p) {
    var oldIdx = -1
    for (var i = 0; i < root.attachments.length; i++) {
      if (root.attachments[i].path === p) { oldIdx = i; break }
    }
    if (oldIdx < 0) return
    var tok = root.tokenFor(root.attachments[oldIdx])
    root.attachments = root.attachments.filter(function(a) { return a.path !== p })
    // take this attachment's exact token out of the text
    var s = String(textInput.text || "")
    var pos = s.indexOf(tok)
    // TextInput.remove takes (start, end), not (start, len)
    if (pos >= 0) textInput.remove(pos, pos + tok.length)
  }

  // backspace over a token deletes the attachment with it: the text is the
  // source of truth for which references still live
  function syncAttachmentsFromText() {
    var s = String(textInput.text || "")
    var dead = []
    for (var i = 0; i < root.attachments.length; i++) {
      if (s.indexOf(root.tokenFor(root.attachments[i])) < 0) dead.push(root.attachments[i])
    }
    if (!dead.length) return
    root.attachments = root.attachments.filter(function(a) {
      return dead.indexOf(a) < 0
    })
  }

  // ---- caret + tinted tokens ----
  // The native caret snaps a whole glyph per keystroke and cannot
  // animate, and Qt rich text lays its first line out unpredictably
  // inside a fixed rect, so neither is used: the overlay paints plain
  // ink glyphs with the field's metrics, blue #id chips are positioned
  // Texts placed by the same walk, and the caret eases toward its
  // measured target.
  property real caretX: 0
  property real caretY: 0
  property real caretLineH: 16
  property bool caretOn: true
  // the caret glides for pointer/arrow moves but snaps while the text itself
  // changes: a 130 ms glide restarted by every keystroke kept the whole
  // overlay rendering ~60 fps while typing (241 frames / 4 s, 23.0% CPU in
  // the software-GL harness vs 56 frames / 6.3% with the snap)
  property bool caretSnap: false
  property string caretText: ""
  property var caretRuns: []
  property var caretPos: ({ x: 0, y: 0 })

  function measureTok(t) {
    measureText.text = t
    return measureText.implicitWidth
  }

  function rebuildCaretToks() {
    measureText.text = "Mg"
    root.caretLineH = measureText.implicitHeight
    measureText.text = ""
    caretLayout()
  }

  // Qt's own layout places every glyph (wrapped lines, kerning across
  // tokens): positionToRectangle gives the exact origin of the cursor
  // and of each image #id token, so the overlay never drifts from the
  // native glyphs the way a hand-rolled wrap walk did.
  function caretLayout() {
    var s = String(textInput.text || "")
    var runs = []
    for (var i = 0; i < root.attachments.length; i++) {
      var a = root.attachments[i]
      if (a.kind !== "image" && a.kind !== "video"
          && a.kind !== "paste") continue
      var tok = root.tokenFor(a)
      var idx = s.indexOf(tok)
      if (idx < 0) continue
      // whole token only: #1 must not match inside #10
      var next = s.charAt(idx + tok.length)
      if (next >= "0" && next <= "9") continue
      var r = textInput.positionToRectangle(idx)
      runs.push({ t: tok, x: textInput.x + r.x, y: textInput.y + r.y })
    }
    root.caretRuns = runs
    var cr = textInput.positionToRectangle(textInput.cursorPosition)
    root.caretPos = { x: textInput.x + cr.x, y: textInput.y + cr.y }
  }

  function updateCaret() {
    if (!root.textOpen) return
    var s = String(textInput.text || "")
    // text edits land the caret at once; a cursor-only move (arrow key,
    // click, Home/End) keeps the 130 ms glide
    root.caretSnap = s !== root.caretText
    root.caretText = s
    root.caretX = root.caretPos.x
    root.caretY = root.caretPos.y + 2
  }

  onAttachmentsChanged: root.caretLayout()

  // Enter sends; Shift+Enter breaks the line so long prompts stay readable.
  function keyReturn(event) {
    console.log("[mono] keyReturn", root.mode,
      JSON.stringify(String(textInput.text || "").slice(0, 40)))
    if (event.modifiers & Qt.ShiftModifier) {
      textInput.insert(textInput.cursorPosition, "\n")
      event.accepted = true
      return
    }
    // while the picker is open Enter picks the highlighted entry - unless
    // the token already spells that entry's name exactly: then Enter is a
    // commit (send / run) instead of re-completing the same text
    if (root.pickerOpen && root.pickerRows.length > 0) {
      var sat = root.slashAtCursor()
      var exact = sat !== null && sat.filter.length > 0
        && sat.end === textInput.cursorPosition
        && root.pickerRows[root.pickerIndex].name === sat.filter
      if (!exact) {
        root.pickIndex(root.pickerIndex)
        event.accepted = true
        return
      }
    }
    var t = String(textInput.text || "").trim()
    if (!t) {
      // Enter on the emptied field: the oldest queued ask goes out now,
      // interrupting the agent's current turn (Tern's send-now). No arming
      // flag: typing then clearing a draft, or an auto-flush sending the
      // head, must not silently disarm the quick-send
      if (root.queue.length > 0) root.forceSendQueued()
      event.accepted = true
      return
    }
    if (root.handleSlash(t)) {
      event.accepted = true
      return
    }
    // only queue while THIS mono's own flow is busy: another mono's ask
    // running on its own agent must never hold this one's message back
    if (root.effMode === "working" || root.effMode === "sending"
      || root.effMode === "needs_input") {
      root.queueNow(t)
    } else {
      root.sendText()
    }
    event.accepted = true
  }

  // the "/name" token the caret sits in, anywhere in the field: it must
  // start the text or follow whitespace, so paths and URLs never trip
  // the picker. Returns null when the caret is not in one.
  function slashAtCursor() {
    var s = String(textInput.text || "")
    var pos = textInput.cursorPosition
    var m = /(^|\s)\/([A-Za-z0-9_-]*)$/.exec(s.slice(0, pos))
    if (m === null) return null
    var tail = /^[A-Za-z0-9_-]*/.exec(s.slice(pos))[0]
    return { start: pos - m[2].length - 1, end: pos + tail.length,
             filter: m[2] }
  }

  function slashToken() {
    var m = root.slashAtCursor()
    if (m === null) {
      root.pickerOpen = false
      return null
    }
    root.pickerFilter = m.filter
    root.pickerIndex = 0
    root.pickerOpen = true
    return m.filter
  }

  readonly property var pickerRows: {
    var f = root.pickerFilter.toLowerCase()
    var rows = []
    for (var i = 0; i < root.commands.length; i++) {
      var c = root.commands[i]
      if (c.name.indexOf(f) === 0) rows.push({ kind: "cmd", name: c.name, desc: c.desc })
    }
    for (var j = 0; j < root.skills.length; j++) {
      var s = root.skills[j]
      if (String(s.name).toLowerCase().indexOf(f) === 0)
        rows.push({ kind: "skill", name: s.name, desc: s.desc })
    }
    return rows
  }

  // Enter or Tab on the highlighted row: commands run at once, skills
  // land in the field so the ask can be typed after them
  function pickIndex(i) {
    var rows = root.pickerRows
    if (i < 0 || i >= rows.length) return
    var r = rows[i]
    root.pickerOpen = false
    var at = root.slashAtCursor()
    var s = String(textInput.text || "")
    // the field is nothing but the bare token (or the picker was opened
    // from /help with no token): a command runs at once
    var whole = at === null || (at.start === 0 && at.end === s.length)
    if (r.kind === "cmd" && whole) {
      textInput.text = ""
      root.runCommand(r.name, "")
      return
    }
    // otherwise splice the picked name over just the token, keeping the
    // sentence around it
    var insert = "/" + r.name + " "
    if (at === null) {
      textInput.text = s + insert
      textInput.cursorPosition = textInput.text.length
    } else {
      textInput.remove(at.start, at.end)
      textInput.insert(at.start, insert)
      textInput.cursorPosition = at.start + insert.length
    }
    textInput.forceActiveFocus()
  }

  function skillByName(name) {
    for (var i = 0; i < root.skills.length; i++)
      if (root.skills[i].name === name) return root.skills[i]
    return null
  }

  // "/name" tokens work anywhere in the ask: commands run at once, skills
  // expand their body into the message, and whatever is left of the
  // sentence rides along as the ask. A token naming neither stays plain
  // text, so paths never error.
  function handleSlash(t) {
    var re = /(^|\s)\/([A-Za-z0-9_-]+)(?=\s|$)/g
    var hits = []
    var m
    while ((m = re.exec(t)) !== null)
      hits.push({ start: m.index + m[1].length, end: m.index + m[0].length,
                  name: m[2] })
    if (hits.length === 0) return false

    var cmds = []
    var skills = []
    var strip = []
    for (var i = 0; i < hits.length; i++) {
      var h = hits[i]
      var isCmd = false
      for (var j = 0; j < root.commands.length; j++)
        if (root.commands[j].name === h.name) isCmd = true
      if (isCmd) { cmds.push(h.name); strip.push(h); continue }
      var sk = root.skillByName(h.name)
      if (sk !== null) { skills.push(sk); strip.push(h) }
    }
    if (cmds.length === 0 && skills.length === 0) {
      // only a bare whole-field "/name" is a typo; inside a sentence the
      // slash is just text
      if (hits.length !== 1 || hits[0].start !== 0 || hits[0].end !== t.length)
        return false
      root.pickerOpen = false
      textInput.text = ""
      root.say("No command or skill /" + hits[0].name + ". /help lists them.")
      return true
    }

    // the sentence minus its tokens is the ask that rides along
    var rest = ""
    var pos = 0
    for (var k = 0; k < strip.length; k++) {
      rest += t.slice(pos, strip[k].start)
      pos = strip[k].end
    }
    rest = (rest + t.slice(pos)).replace(/\s+/g, " ").trim()

    root.pickerOpen = false
    for (var c = 0; c < cmds.length; c++) root.runCommand(cmds[c], "")
    if (skills.length > 0) {
      // the skill body rides along so the agent follows it without hunting
      var body = ""
      for (var s = 0; s < skills.length; s++)
        body += (body ? "\n\n---\n\n" : "") + String(skills[s].body || "").trim()
      root.sendPayload(rest ? body + "\n\n---\n\nUser ask: " + rest : body,
                       root.attachments, true)
      return true
    }
    if (rest) {
      // only commands: whatever else the sentence said still goes out
      if (root.effMode === "working" || root.effMode === "sending"
        || root.effMode === "needs_input") {
        root.queueNow(rest)
      } else {
        textInput.text = rest
        root.sendText()
      }
    } else {
      textInput.text = ""
    }
    return true
  }

  readonly property var commands: [
    { name: "undo", desc: "undo the agent's last change" },
    { name: "cancel", desc: "stop the running request" },
    { name: "clear", desc: "clear the change history" },
    { name: "session", desc: "show the session and site mono is tied to" },
    { name: "help", desc: "list commands and skills" },
  ]

  function runCommand(name, rest) {
    if (name === "undo") {
      root.postJSON("/api/undo", {}, function(st, res) {
        root.say(st === 200 ? "Undoing the last change…"
              : "Undo failed: " + (((res || {}).error) || st))
      })
    } else if (name === "cancel") {
      root.postJSON("/api/cancel", {}, function(st) {
        root.say(st === 200 ? "Stopped the running request." : "Cancel failed: " + st)
      })
    } else if (name === "clear") {
      root.postJSON("/api/history/clear", {}, function(st) {
        root.say(st === 200 ? "History cleared." : "Clear failed: " + st)
      })
    } else if (name === "session") {
      root.say("Session: "
               + (root.boundSession.length > 0 ? root.boundSession
                  : (root.targetLabel || "new"))
               + (root.siteUrl ? " · " + root.siteUrl : ""))
    } else if (name === "help") {
      root.pickerOpen = true
      root.pickerFilter = ""
      root.pickerIndex = 0
      root.say("Type / to browse commands and skills.")
    }
  }

  function say(text) {
    root.replyLocal = true
    // local command feedback holds for a fixed 9 s whatever the last
    // agent reply's hold was
    replyHide.interval = 9000
    // the same status word arriving again refreshes the hold instead of
    // silently keeping the old countdown (no replyShown change to restart)
    if (root.replyShown === text) { root.revealDone(); return }
    root.replyShown = text
  }

  // the agent is mid-task: hold the ask instead of dropping it
  function queueNow(t) {
    root.queue = root.queue.concat([{ id: root.nextQueueId++, text: t,
      attachments: root.attachments.slice() }])
    textInput.text = ""
    textDirty = false
    root.attachments = []
  }

  // tap a queued chip: it comes back into the field to edit and resend.
  // The delegate's modelData is a copy of the queued object, so match the
  // stable id instead of object identity
  function takeBackQueued(item) {
    unmarkGone(item.id)
    root.queue = root.queue.filter(function(q) { return q.id !== item.id })
    textInput.text = item.text
    root.attachments = item.attachments
    root.textOpen = true
    textInput.forceActiveFocus()
  }

  function firstLiveQueued() {
    for (var i = 0; i < root.queue.length; i++)
      if (root.queueGone[root.queue[i].id] === undefined)
        return root.queue[i]
    return null
  }

  function lastLiveQueued() {
    for (var i = root.queue.length - 1; i >= 0; i--)
      if (root.queueGone[root.queue[i].id] === undefined)
        return root.queue[i]
    return null
  }

  // the chip leaves the queue the moment its ask is dispatched: it stays
  // in the list, marked, so the delegate can fade it out in place; the
  // reap timer drops it once the fade is done. A refused send unmarks it
  // and the chip fades back in on the same property
  function markGone(id) {
    // a fresh object: mutating and reassigning the same one changes
    // nothing for QML, and the delegate's leave binding never re-runs
    var g = Object.assign({}, root.queueGone)
    g[id] = true
    root.queueGone = g
    goneReap.restart()
  }

  function unmarkGone(id) {
    if (root.queueGone[id] === undefined) return
    var g = Object.assign({}, root.queueGone)
    delete g[id]
    root.queueGone = g
    if (Object.keys(g).length === 0) goneReap.stop()
  }

  Timer {
    id: goneReap
    interval: 220
    onTriggered: {
      root.queue = root.queue.filter(function(q) {
        return root.queueGone[q.id] === undefined
      })
      root.queueGone = ({})
    }
  }

  // quick-send: Enter on the empty field sends the OLDEST queued ask now
  // (Tern's send-now) — the backend interrupts the running turn and
  // delivers this ask immediately. The chip stays in the stack until the
  // backend accepts it, so a refused send never vanishes.
  function forceSendQueued() {
    var item = firstLiveQueued()
    if (!item) return
    root.sendPayload(item.text, item.attachments, false,
                     function(status) { /* refused: chip stays queued */ },
                     function() { root.markGone(item.id) },
                     true)
  }

  function flushQueued() {
    var item = firstLiveQueued()
    if (!item) return
    markGone(item.id)
    var back = function() { unmarkGone(item.id) }
    root.sendPayload(item.text, item.attachments, false, back)
  }

  // Ctrl+V keeps pasting text natively; this side-channel also picks up
  // images and file lists from the clipboard and turns them into chips.
  function clipPaste() {
    root.clipHadFile = false
    if (root.desktopApp) {
      // no wl-paste on macOS/Windows: the desktop host reads the system
      // clipboard (image / local file URLs / plain text) and returns the
      // same lines
      var items = Quickshell.clipboardItems()
      if (items) {
        for (var i = 0; i < items.length; i++) root.handleClipLine(items[i])
      }
      if (!root.clipHadFile && typeof Quickshell.clipboardText === "function") {
        var txt = Quickshell.clipboardText()
        if (txt && String(txt).length > 0) root.pasteText(txt)
      }
      return
    }
    if (!clipProc.running) clipProc.running = true
  }
  function handleClipLine(line) {
    var s = String(line)
    if (s.indexOf("ATTACH ") === 0) {
      root.clipHadFile = true
      root.addAttach(s.slice(7).trim())
    } else if (s.indexOf("URIF ") === 0) {
      root.clipHadFile = true
      var u = s.slice(5).trim()
      if (u.indexOf("file://") === 0) {
        try { u = decodeURIComponent(u.slice(7)) } catch (e) {}
      }
      root.addAttach(u)
    } else if (s.indexOf("PASTEFILE ") === 0) {
      // Linux clip helper already saved a big pasted block to a file
      var pf = s.slice(9).trim()
      if (pf.length > 0) root.addAttach(pf, "paste")
    } else if (s.indexOf("TEXTB64 ") === 0) {
      // small plain text: land it at the caret like a native paste
      if (root.clipHadFile) return
      root.insertPasted(root.utf8Text(root.b64decode(s.slice(8).trim())))
    }
  }

  function sendPayload(t, atts, clearField, onRefuse, onSent, forceNow) {
    if (atts && atts.length > 0) {
      // tokens are unique, so a flat token=path map is unambiguous
      t = (t ? t + "\n\n" : "")
        + "Attachments (my tokens, read them first with your read tool): "
        + atts
            .map(function(a) { return root.tokenFor(a) + "=" + a.path })
            .join(" ")
    }
    if (!t) return false
    sentOnce = true
    console.log("[mono] post", JSON.stringify(t.slice(0, 40)))
    // Enter was pressed: fold the capsule away right now; if the backend
    // refuses it reopens so the ask and its status stay on screen.
    // Only the foreground send folds it: a queued ask flushing on turn
    // end and the busy hold retrying every second are background traffic
    // and must not close a capsule the user has open to type the next
    // ask (the 1 s hold retry made the field flash open and shut).
    if (clearField) root.textOpen = false
    // a local command message must not linger over the new ask
    if (root.replyLocal) root.replyShown = ""
    var x = new XMLHttpRequest()
    x.open("POST", base + "/api/mono")
    x.setRequestHeader("Content-Type", "application/json")
    x.onload = function() {
      console.log("[mono] resp", x.status)
      if (x.status === 200) {
        if (clearField) {
          textInput.text = ""
          textDirty = false
          root.attachments = []
          sentField = true
          root.ackPending = true
        }
        root.lastReply = ""
        // the turn is about to be moving: poll fast from here (same 500 ms
        // cadence as before) instead of waiting out a backed-off interval
        pollTimer.interval = 500
        pollTimer.restart()
        if (onSent) onSent()
      } else {
        // busy or refused: bring the ask back with its status
        sentOnce = false
        if (onRefuse) onRefuse(x.status)
        else root.textOpen = true
      }
    }
    x.onerror = function() {
      console.log("[mono] xerr")
      sentOnce = false
      // the item was taken out of the queue before sending: put it back
      if (onRefuse) onRefuse(0)
      else root.textOpen = true
    }
    x.send(JSON.stringify({
      text: t,
      // the vid attributes the reply, the session picks the agent
      id: root.vid,
      session: root.boundSession.length > 0 ? root.boundSession : null,
      // quick-send: interrupt the running turn and deliver this ask now
      now: forceNow === true
    }))
    return true
  }

  function sendText() {
    root.sendPayload(String(textInput.text || "").trim(),
                     root.attachments, true)
  }

    // scans the skill dirs once at launch and every minute after:
    // name, description and full body of each skill as one JSON line
    Process {
      id: skillProc
      running: true
      command: ["/usr/bin/python3", "-c", [
        "import json,pathlib\n",
        "h=pathlib.Path.home()\n",
        "def parse(p,flat=False):\n",
        "    t=p.read_text(errors='replace')\n",
        "    name=p.stem if flat else p.parent.name\n",
        "    desc=''\n",
        "    if t.startswith('---'):\n",
        "        e=t.find('\\n---',3)\n",
        "        if e>0:\n",
        "            cur=None\n",
        "            for ln in t[3:e].splitlines():\n",
        "                if ln and not ln[0].isspace() and ':' in ln:\n",
        "                    k,v=ln.split(':',1);cur=k.strip();v=v.strip()\n",
        "                    if cur=='name' and v:name=v\n",
        "                    if cur=='description':desc=v if v not in ('>','|','>-','|-') else ''\n",
        "                elif cur=='description' and ln.strip():\n",
        "                    desc=(desc+' '+ln.strip()).strip()\n",
        "    if not desc:\n",
        "        for ln in t.splitlines():\n",
        "            s=ln.strip()\n",
        "            if s and not s.startswith(('#','---')):desc=s;break\n",
        "    return {'name':name,'desc':desc[:110],'path':str(p),'body':t}\n",
        "out=[]\n",
        "for d in (h/'.agents/skills',h/'.config/mono/skills'):\n",
        "    if not d.is_dir():continue\n",
        "    for c in sorted(d.iterdir()):\n",
        "        if c.is_dir() and (c/'SKILL.md').is_file():out.append(parse(c/'SKILL.md'))\n",
        "    for p in sorted(d.glob('*.md')):out.append(parse(p,flat=True))\n",
        "print(json.dumps(out))\n",
      ].join("")]
      stdout: SplitParser {
        onRead: function(line) {
          try { root.skills = JSON.parse(line) } catch (e) {}
        }
      }
    }

    Timer {
      interval: 60000
      repeat: true
      running: true
      onTriggered: skillProc.running = true
    }
  Process {
    id: portProc
    command: ["/usr/bin/python3", "-c",
      "import json,os;print(json.load(open(os.path.expanduser('~/.config/mono/config.json'))).get('port',4182))"]
    running: true
    stdout: SplitParser {
      onRead: function(line) {
        var p = parseInt(String(line).trim())
        if (p > 0 && p < 65536) root.port = p
      }
    }
  }

  Process {
    id: clipProc
    command: ["/bin/sh", "-c",
      "t=$(wl-paste --list-types 2>/dev/null); "
      + "if printf '%s\\n' \"$t\" | grep -q '^image/'; then "
      + "f=\"$HOME/.local/state/mono/clip-$(date +%s%N).png\"; "
      + "wl-paste --type image/png > \"$f\" 2>/dev/null "
      + "&& echo ATTACH \"$f\"; fi; "
      + "wl-paste --type text/uri-list 2>/dev/null | grep '^file:' "
      + "| while read -r p; do echo URIF \"$p\"; done; "
      + "if printf '%s\\n' \"$t\" | grep -qE '^text/plain|^UTF8_STRING'; then "
      + "d=\"$HOME/.local/state/mono/pastes\"; mkdir -p \"$d\"; "
      + "f=\"$d/paste-$(date +%s%N).txt\"; "
      + "wl-paste -n --type text/plain > \"$f\" 2>/dev/null "
      + "|| wl-paste -n --type UTF8_STRING > \"$f\" 2>/dev/null; "
      + "n=$(wc -c < \"$f\" 2>/dev/null | tr -d ' '); "
      + "l=$(wc -l < \"$f\" 2>/dev/null | tr -d ' '); "
      + "if [ \"${n:-0}\" -ge 220 ] || [ \"${l:-0}\" -ge 3 ]; then "
      + "echo PASTEFILE \"$f\"; "
      + "elif [ \"${n:-0}\" -gt 0 ]; then "
      + "printf 'TEXTB64 '; base64 -w0 < \"$f\"; echo; rm -f \"$f\"; "
      + "else rm -f \"$f\"; fi; fi"]
    running: false
    stdout: SplitParser {
      onRead: function(line) {
        root.handleClipLine(line)
      }
    }
  }

  Process {
    id: dimProc
    command: root.desktopApp
      ? [root.pyExe, root.helpersPath, "dim", root.dimPath, root.dimKind]
      : ["/bin/sh", "-c", root.dimCmd]
    running: false
    stdout: SplitParser {
      onRead: function(line) {
        var v = String(line).trim()
        if (!v || !root.pendingDim) return
        var dim = v
        if (root.pendingDim.kind === "image"
            || root.pendingDim.kind === "video") {
          var wh = v.split(",")
          if (wh.length === 2) dim = wh[0] + "×" + wh[1]
        } else {
          dim = root.fmtBytes(v)
        }
        var path = root.pendingDim.path
        root.attachments = root.attachments.map(function(a) {
          return a.path === path
            ? Object.assign({}, a, { dim: dim })
            : a
        })
      }
    }
    onRunningChanged: function() {
      if (!running) {
        root.dimQueue.shift()
        root.pendingDim = null
        root.pumpDims()
      }
    }
  }

  Process {
    id: thumbProc
    command: root.desktopApp
      ? [root.pyExe, root.helpersPath, "thumb", root.thumbSrc, root.thumbOut, root.thumbKind]
      : ["/bin/sh", "-c", root.thumbCmd]
    running: false
    stdout: SplitParser {
      onRead: function(line) {
        // the command only echoes THUMB when the thumb exists and is
        // non-empty; the running probe's queue entry names the attachment
        // (paths with spaces or quotes never travel through the line)
        if (String(line).indexOf("THUMB") !== 0 || !root.pendingThumb) return
        var path = root.pendingThumb.path
        var thumb = root.pendingThumb.thumb
        // keep every field: rebuilding the object drops `id`, and the chip
        // and the agent's map key off it
        root.attachments = root.attachments.map(function(a) {
          return a.path === path ? Object.assign({}, a, { thumb: thumb }) : a
        })
      }
    }
    onRunningChanged: function() {
      if (!running) {
        if (root.pendingThumb) root.thumbQueue = root.thumbQueue.slice(1)
        root.pendingThumb = null
        root.pumpThumbs()
      }
    }
  }

  Process {
    id: prevProc
    command: root.desktopApp
      ? [root.pyExe, root.helpersPath, "preview", root.previewFile]
      : ["/bin/sh", "-c", root.previewCmd]
    running: false
    stdout: SplitParser {
      onRead: function(line) {
        // a probe whose chip is no longer the hovered one is dropped: a
        // fast A->B hover used to paint A's text into B's preview and
        // never run B's probe (the new command was set while A's process
        // was still running)
        if (!root.pendingPreview
            || root.previewPath !== root.pendingPreview.path) return
        root.previewText = root.previewText
          + (root.previewText.length ? "\n" : "") + String(line)
      }
    }
    onRunningChanged: function() {
      if (!running) {
        if (root.pendingPreview) root.previewQueue = root.previewQueue.slice(1)
        root.pendingPreview = null
        root.pumpPreview()
      }
    }
  }

  Timer {
    id: capFadeOut
    interval: 300
    onTriggered: root.capAlive = false
  }

  Timer {
    id: bubbleHide
    interval: 340
    onTriggered: root.bubbleAlive = false
  }

  // safety net: 800 ms after the last cursor/icon move the gaze has long
  // converged (0.82^50 residual), so the eye timer can sleep. A settled
  // gaze usually puts it to sleep earlier (see gazeTimer's settle snap).
  Timer {
    id: gazeIdle
    interval: 800
    repeat: false
    onTriggered: root.gazeAwake = false
  }
  Component.onCompleted: gazeIdle.restart()

  // answer hold: started by revealDone once the typewriter lands, paused
  // while the pointer rests on the bubble (reading it), reset per reply
  Timer {
    id: replyHide
    interval: 9000
    onTriggered: root.replyShown = ""
  }

  // While an agent works the only motion is the eight-eye ring and the
  // status shimmer, so the driver below ticks at 32 ms (30 fps): half the
  // frames and the same angular speed. Pointer motion or a drag/settle
  // needs the 16 ms cadence, so those keep it.
  readonly property bool gazeFast: root.gazeAwake || root.iconDragging
    || root.iconSettling

  Timer {
    id: gazeTimer
    interval: root.gazeFast ? 16 : 32
    repeat: true
    running: root.gazeAwake || root.iconDragging || root.iconSettling
      || root.effMode === "working" || root.effMode === "sending"
      || root.thinkMix > 0.0005
    onTriggered: {
      // every lerp below is tuned per 16 ms tick; a 32 ms tick advances two
      // steps at once (1 - (1 - a)^2) so the time constants and the spinner
      // speed stay identical to the 16 ms cadence
      var slow = !root.gazeFast
      var dt = slow ? 32 : 16
      var working = root.effMode === "working" || root.effMode === "sending"
      root.thinkMix += ((working ? 1 : 0) - root.thinkMix)
        * (slow ? 0.1536 : 0.08)
      // snap the residual to zero so the sleeping timer leaves the eyes in
      // their exact idle pose rather than a fraction off home
      if (!working && root.thinkMix < 0.0005) root.thinkMix = 0
      var m = root.thinkMix
      // the spinner keeps turning while it fades out so the return lands on
      // a moving frame, not a frozen one; ~2.7s per revolution
      if (m > 0.001) root.spinT = (root.spinT + (slow ? 0.012 : 0.006)) % 1
      // drag follow: the icon chases the pointer target instead of gluing
      // to it, so jerky pointer moves read as one smooth glide
      if (root.iconDragging) {
        var kd = slow ? 0.6975 : 0.45
        root.savedIconX += (root.dragTX - root.savedIconX) * kd
        root.savedIconY += (root.dragTY - root.savedIconY) * kd
      } else if (root.iconSettling) {
        // after release it coasts to a stop on the throw velocity
        var ks = slow ? 0.36 : 0.2
        root.savedIconX += (root.dragTX - root.savedIconX) * ks
        root.savedIconY += (root.dragTY - root.savedIconY) * ks
        if (Math.abs(root.dragTX - root.savedIconX) < 0.4
          && Math.abs(root.dragTY - root.savedIconY) < 0.4) {
          root.savedIconX = root.dragTX
          root.savedIconY = root.dragTY
          root.iconSettling = false
        }
      }
      // eye target, computed once for both axes
      var tx = root.eyeOX()
      var ty = root.eyeOY()
      var dx = tx - root.gazeX
      var dy = ty - root.gazeY
      // rest snap: once the remaining travel is under a tenth of a pixel the
      // pills are visually at rest; the exponential tail would otherwise
      // keep rendering sub-pixel frames until the 800 ms safety timer. Snap
      // onto the target, paint that pose once, and sleep the timer now.
      // Only in the idle pair (thinkMix 0) and not mid drag/settle.
      if (m === 0 && !root.iconDragging && !root.iconSettling
          && dx * dx + dy * dy < 0.01) {
        root.gazeX = tx
        root.gazeY = ty
        root.gazeAwake = false
        gazeIdle.stop()
      } else {
        var kg = slow ? 0.3276 : 0.18
        root.gazeX += dx * kg
        root.gazeY += dy * kg
      }
      root.buildEyes()
      // the working status shimmer rides this same tick (see SweepText)
      workText.step(dt)
    }
  }

  // Viewer heartbeat: a fresh beat counts as a live overlay viewer for the
  // backend (TTL 10 s), keeping the speech model warm while Mono is open.
  // 3 s leaves three beats of margin, so the heartbeat no longer has to
  // ride every state poll.
  Timer {
    id: beatTimer
    interval: 3000
    repeat: true
    running: true
    triggeredOnStart: true
    onTriggered: root.postJSON("/api/mono/beat", { id: root.vid })
  }

  // State poll cadence: fast while a turn is moving, 1 s when quiescent
  // (a speech clip can finish at any moment, and the mono must notice its
  // bound session starting in Tern within a second to show the working
  // state). Each received state re-applies its interval, so a turn enters
  // the 500 ms path as soon as it is seen, and a send kicks the poll (see
  // sendPayload) instead of waiting out a backed-off interval.
  function pollIntervalFor(m) {
    if (m === "working" || m === "sending" || m === "needs_input") return 500
    return 1000
  }

  Timer {
    id: pollTimer
    interval: 500
    repeat: true
    running: true
    onTriggered: {
      root.getJSON("/api/state", function(s) {
        // this mono's own flow slot: the backend runs one flow per mono
        // vid so two monos can work at the same time; a quiet slot falls
        // back to the shared typed flow the way it always did
        var slot = (s.monos && s.monos[root.vid]) ? s.monos[root.vid] : null
        var sm = slot ? String(slot.mode || "idle") : ""
        var ownSlot = slot !== null && (sm === "sending" || sm === "working"
          || sm === "needs_input" || sm === "done" || sm === "error")
        var st = ownSlot ? slot : s
        // auto binding: the backend just started a fresh session for this
        // mono — bind to it so the chat continues there (and the pill shows it)
        if (ownSlot && slot.auto_session) {
          var autoRef = String(slot.auto_session)
          if (autoRef.length > 0 && autoRef !== String(root.boundSession)
              && root.host && typeof root.host.patchInstance === "function") {
            root.host.patchInstance(root.instanceId, { session: autoRef })
            root.fetchAgents()
          }
        }
        var smode = st.mode || "idle"
        root.ackPending = false
        root.stateMonoId = ownSlot ? root.vid : String(s.mono_id || "")
        root.mode = smode
        // the session this mono is tied to: its pinned pane, or the site
        // target's pane when unbound
        root.targetPane = (s.target && s.target.pane !== undefined
          && s.target.pane !== null) ? String(s.target.pane) : ""
        var pane = root.boundSession.length > 0
          ? String(root.boundSession) : root.targetPane
        // a mono looks up its bound session by ref ("omp:<uuid>" or
        // "opencode:<id>"); the auto path and legacy pane pins fall back
        // to the pane-keyed mirror
        var sess = null
        if (s.sessions) {
          if (root.boundSession.length > 0
              && s.sessions[String(root.boundSession)])
            sess = s.sessions[String(root.boundSession)]
          else if (pane && s.sessions[pane])
            sess = s.sessions[pane]
        }
        root.sessionState = sess ? String(sess.state || "idle") : "idle"
        root.sessionStatus = sess ? String(sess.status || "") : ""
        var flowBusyNow = (root.stateMonoId === "" || root.stateMonoId === root.vid)
          && (smode === "working" || smode === "sending")
        root.status = (root.sessionWorking && !flowBusyNow)
          ? (root.sessionStatus || "Working…") : (st.status || "")
        root.siteUrl = (s.site && s.site.url) || ""
        root.targetLabel = (st.target && st.target.label) || ""
        if (smode === "done") {
          var r = st.reply || ""
          // own slot is always ours; a shared flow (no mono id) lands on
          // every mono
          var own = ownSlot || root.stateMonoId === "" || root.stateMonoId === root.vid
          if (r && r !== root.lastReply && own) {
            root.lastReply = r
            root.replyLocal = false
            root.replyShown = r
            // the longer the question took, the longer the answer stays:
            // 4 s base + a quarter second per second of agent time, 4-20 s
            var secs = Number(st.elapsed) || 0
            replyHide.interval = Math.min(20000,
              Math.max(4000, 4000 + secs * 250))
            // the hold starts when the reveal lands (revealDone)
          }
        } else if (smode === "error") {
          // a failed turn must not vanish silently: show the reason in the
          // answer bubble, and hand a failed ask back to the reopened field
          // so it is not lost and can be fixed (e.g. a stale session pin)
          var e = String(st.error || "Something went wrong.")
          var ownErr = ownSlot || root.stateMonoId === ""
            || root.stateMonoId === root.vid
          if (e !== root.lastReply && ownErr) {
            root.lastReply = e
            root.replyLocal = false
            root.replyShown = e
            replyHide.interval = 9000
            var cmd = String(st.command || "")
            if (ownSlot && cmd && !root.textDirty
                && root.attachments.length === 0) {
              textInput.text = cmd
              root.textOpen = true
            }
          }
        }
        // a local command message holds for its own timer; only a real
        // turn moving on replaces it
        if (root.replyLocal && (smode === "working" || smode === "sending"
            || smode === "needs_input")) {
          root.replyShown = ""
        }
        var iv = root.pollIntervalFor(root.effMode)
        if (pollTimer.interval !== iv) pollTimer.interval = iv
      })
    }
  }

  // Cursor position for the eyes: Hyprland's command socket is the only
  // global source, read at ~25 Hz (the 60 Hz gaze lerp smooths between
  // samples). cursor-reader.sh (next to this file) compiles the C helper
  // cursor-reader.c on first use and exec's it: forking `hyprctl cursorpos`
  // every poll cost ~3.5 ms of CPU per call (~10% of a core), the python
  // fallback cost 0.23% / 12 MB, the C reader 0.10% / 2 MB. Its output
  // carries a line only when the cursor moved.
  readonly property string cursorReader: String(Qt.resolvedUrl("cursor-reader.sh"))
    .replace(/^file:\/\//, "")
  Process {
    id: cursorProc
    // "x, y" lines, emitted only when the cursor actually moved. No -j:
    // pretty-printed JSON is multiline and SplitParser is line-based.
    // The reader's PPID guard kills it when this shell dies: a TERM to
    // quickshell leaves Process children orphaned (reparented to systemd),
    // and a leftover poll loop burns the machine. If HYPRLAND_INSTANCE_
    // SIGNATURE goes stale (Hyprland restarted) the newest runtime socket
    // that answers is used instead.
    command: ["/bin/sh", root.cursorReader]
    // the desktop host feeds cursorX/cursorY itself (QCursor polling in
    // the PanelWindow shim) and has no Hyprland command socket
    running: !root.desktopApp
    stdout: SplitParser {
      onRead: function(line) {
        var parts = String(line).split(",")
        if (parts.length < 2) return
        var x = parseFloat(parts[0])
        var y = parseFloat(parts[1])
        if (!isNaN(x) && !isNaN(y)) {
          if (root.cursorX !== x) root.cursorX = x
          if (root.cursorY !== y) root.cursorY = y
        }
      }
    }
  }

  // ---- overlay window ----
  PanelWindow {
    id: win
    visible: true
    screen: root.primaryScreen
    color: "transparent"
    // Omarchy's Quickshell PanelWindow is anchored to every screen edge
    // through the compositor; the standalone desktop host sizes its own
    // window instead and has no compositor anchors. Set from JS so the
    // same QML parses and runs on both hosts.
    Component.onCompleted: {
      if (win.anchors) {
        win.anchors.top = true
        win.anchors.bottom = true
        win.anchors.left = true
        win.anchors.right = true
      }
      // desktop host: hand the root Item over for the cursor feed
      if (win.attachDesktop) win.attachDesktop(root)
    }
    WlrLayershell.namespace: "mono-" + root.instanceId
    WlrLayershell.layer: WlrLayer.Overlay
    // Typing owns the keyboard while the field is open (or while a name is
    // being renamed): Exclusive keeps it through pointer movement
    // (Hyprland's follow_mouse would otherwise hand it to the window under
    // the cursor the moment you move away). With neither open we hold
    // nothing, so the keyboard is the apps'.
    WlrLayershell.keyboardFocus: (root.textOpen || root.nameEditing)
      ? WlrKeyboardFocus.Exclusive
      : WlrKeyboardFocus.None
    exclusionMode: ExclusionMode.Ignore
    mask: Region {
      // while the field (or a rename) is active the surface catches presses
      // anywhere so a click outside can end it (see dismissArea)
      Region {
        x: 0
        y: 0
        width: (root.textOpen || root.nameEditing) ? root.screenW : 0
        height: (root.textOpen || root.nameEditing) ? root.screenH : 0
      }
      Region { item: nameTag }
      Region { item: iconItem }
      // a little forgiveness around the body: the click and drag target
      // reaches 8 px past the circle on every side
      Region {
        x: root.effIconX - 8
        y: root.effIconY - 8
        width: root.iconSize + 16
        height: root.iconSize + 16
      }
      Region { item: panelOpen ? panelBox : null }
      Region { item: textOpen ? textCapsule : null }
      Region { item: root.settingsOpen ? settingsPanel : null }
      // queued asks (tap to take back, ✕ to drop), the answer bubble (tap to
      // dismiss) and the slash picker rows sit outside the icon and capsule;
      // without their own regions the compositor routes those clicks to the
      // window underneath and the MouseAreas never fire
      Region { item: root.queue.length > 0 ? queueStack : null }
      Region { item: root.bubbleAlive ? replyBubble : null }
      Region { item: root.pickerOpen && root.pickerRows.length > 0 ? pickerBox : null }
    }

    // click-away dismissal while typing: any press that misses the field
    // (and the controls above this layer) ends the ask. Controls live at
    // z >= 0 so they win their own presses.
    MouseArea {
      id: dismissArea
      anchors.fill: parent
      enabled: root.textOpen || root.nameEditing
      acceptedButtons: Qt.AllButtons
      z: -1
      onPressed: {
        if (root.nameEditing) root.commitName()
        if (root.textOpen) root.textOpen = false
      }
    }

    // ---------- working state ----------
    // While the agent works, a small chip under the icon says so; with the
    // capsule open the same line gets a pill in the input slot. The status
    // word carries a shimmer over its glyphs only; the eyes drift while
    // working and go back to following the cursor when idle.
    Rectangle {
      id: workChip
      visible: root.effMode === "working" || root.effMode === "sending"
      x: root.effIconX + (root.iconSize - width) / 2
      // steps down when the name tag moved below the character; tracks the
      // tag's eased flip instead of testing a threshold (that test jumped
      // the chip 23 px in one frame mid-drag). Gap of 4 under the dropped
      // tag (the height alone left the two pills touching).
      y: root.satAbove
        ? Math.max(8, nameTag.y - 6 - satHeight())
        : root.effIconY + root.iconSize + 6
          + (nameTag.height + 2) * nameTag.below
      Behavior on y {
        enabled: !root.iconMoving
        NumberAnimation {
          duration: 200
          easing.type: Easing.OutCubic
        }
      }
      width: workText.implicitWidth + 16
      height: 22
      radius: 8
      color: Qt.rgba(0, 0, 0, 0.55)
      clip: true
      z: 6
      SweepText {
        id: workText
        label: root.status || "Working…"
        size: 11
        sweep: workChip.visible
        anchors.centerIn: parent
      }
    }

    // ---------- toolbar (left edge) ----------
    Rectangle {
      id: panelBox
      visible: root.panelOpen
      width: 52
      height: panelCol.implicitHeight + 14
      x: 10
      y: Math.max(8, Math.min(root.screenH - height - 8, (root.screenH - height) / 2))
      radius: 26
      color: root.panelBg
      border.width: 1
      border.color: root.panelLine
      z: 3

      Column {
        id: panelCol
        anchors.centerIn: parent
        spacing: 4

        ToolButton {
          kind: "text"
          active: root.textOpen
          onTapped: root.textOpen = !root.textOpen
        }
        ToolButton {
          kind: "send"
          active: false
          onTapped: {
            root.panelOpen = false
            root.sendText()
          }
        }
        ToolButton {
          kind: "reset"
          active: false
          onTapped: root.resetMonoState()
        }
      }
    }

    // ---------- ask capsule ----------
    Rectangle {
      id: textCapsule
      visible: root.capAlive
      opacity: root.textOpen ? 1 : 0
      scale: root.textOpen ? 1 : 0.985
      transformOrigin: Item.Center
      // 8 px of rise/sink rides with the fade so the box glides in and out
      // instead of blinking at a fixed spot
      property real capLift: 0
      Behavior on capLift {
        NumberAnimation {
          duration: 260
          easing.type: Easing.OutCubic
        }
      }
      Behavior on opacity {
        NumberAnimation {
          duration: 260
          easing.type: Easing.OutCubic
        }
      }
      Behavior on scale {
        NumberAnimation {
          duration: 260
          easing.type: Easing.OutCubic
        }
      }
      // grows with the chip rows so nothing ever crosses the capsule edge;
      // 340 stays the floor for the bare field
      width: Math.max(340, Math.min(root.screenW - 16,
        chipsRow.implicitWidth + 20))
      height: capCol.height + 14
      // chip rows grow the column; the box glides vertically to the new
      // footprint. Width stays instant: animating it re-wrapped the
      // glyphs every frame, which read as jitter during a paste
      clip: true
      Behavior on height {
        NumberAnimation {
          duration: 220
          easing.type: Easing.OutCubic
        }
      }
      radius: 18
      x: Math.max(8, Math.min(root.screenW - width - 8,
        root.effIconX + root.iconSize / 2 - width / 2))
      // an answer on screen pushes the input below it; when the name tag
      // dropped below the head (icon pinned high) the capsule clears it too;
      // the working chip stacks in the same column, so the capsule yields
      // to it as well
      y: {
        var top
        if (root.satAbove) {
          // flipped column above the tag: the capsule closes the column,
          // sitting directly over the name tag
          if (root.queue.length > 0)
            top = queueStack.y + queueStack.height + 6
          else if (root.bubbleAlive)
            top = replyBubble.y + replyBubble.height + 6
          else if (workChip.visible)
            top = workChip.y + workChip.height + 6
          else top = nameTag.y - 6 - height - 8
          return Math.max(8, top + (root.textOpen ? 0 : capLift))
        }
        top = root.replyShown.length > 0
          ? replyBubble.y + replyBubble.height + 8
          : root.effIconY + root.iconSize + 10
        if (workChip.visible)
          top = Math.max(top, workChip.y + workChip.height + 8)
        // a queue stack that had to drop below the head keeps its slot;
        // max() against the tag and the queue whatever side they are on:
        // above the head they sit clear of this baseline already, and a
        // side flip in progress eases the capsule down with them instead
        // of jumping when the stack crosses the orb
        top = Math.max(top, nameTag.y + nameTag.height + 8)
        if (root.queue.length > 0)
          top = Math.max(top, queueStack.y + queueStack.height + 8)
        // the rise rides the fade on the way out only; opening lands on
        // the final spot instead of gliding up after the fade starts
        return Math.max(8, Math.min(root.screenH - height - 8,
          top + (root.textOpen ? 0 : capLift)))
      }
      Behavior on y {
        enabled: !root.iconMoving
        NumberAnimation {
          duration: 200
          easing.type: Easing.OutCubic
        }
      }
      color: root.panelBg
      border.width: 1
      border.color: root.panelLine
      z: 3

      // presses on the capsule itself belong to the field, not to the
      // click-away layer behind it: put the caret back instead of closing
      MouseArea {
        anchors.fill: parent
        acceptedButtons: Qt.AllButtons
        hoverEnabled: true
        onClicked: textInput.forceActiveFocus()
      }

      DropArea {
        anchors.fill: parent
        onDropped: function(drop) {
          for (var i = 0; i < drop.urls.length; i++) {
            var u = String(drop.urls[i])
            if (u.indexOf("file://") === 0) {
              try { u = decodeURIComponent(u.slice(7)) } catch (e) {}
            }
            root.addAttach(u)
          }
        }
      }

      Column {
        id: capCol
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        anchors.leftMargin: 12
        anchors.rightMargin: 8
        spacing: 6
      height: inputRow.height
        + (chipsRow.visible ? chipsRow.height + spacing : 0)

      Item {
        id: inputRow
          width: parent.width
          // slack so the wrapped last line is never clipped by the row
          height: Math.min(240, Math.max(28, textInput.contentHeight + 12))

          // the settings mark: three sliders with knobs, drawn in ink so an
          // accented mono tints it too
          Rectangle {
            id: gearBtn
            width: 26
            height: 26
            radius: 13
            anchors.right: parent.right
            anchors.rightMargin: 8
            anchors.verticalCenter: parent.verticalCenter
            color: "transparent"
            Item {
              id: glyphBox
              width: 16
              height: 16
              x: (parent.width - width) / 2
              y: (parent.height - height) / 2
              // plain Image + Rectangles only: canvases and transform
              // lists on canvases misrendered on the live bar
              Item {
                id: gearGlyph
                width: 16
                height: 16
                // a touch off pure white so the mark reads as ink, not glare
                opacity: (1 - root.gearMix) * 0.72
                transform: Rotation {
                  origin.x: 8
                  origin.y: 8
                  angle: -50 * root.gearMix
                }
                // their gear icon, recolored white once at build time:
                // plain Image, no canvas, so the live bar cannot misdraw it
                Image {
                  anchors.fill: parent
                  source: "gear-white.png"
                  cache: true
                  fillMode: Image.PreserveAspectFit
                }
              }
              Item {
                id: xGlyph
                width: 16
                height: 16
                opacity: root.gearMix * 0.72
                transform: Rotation {
                  origin.x: 8
                  origin.y: 8
                  angle: 50 * (1 - root.gearMix)
                }
                Rectangle {
                  x: 2
                  y: 7.1
                  width: 12
                  height: 1.8
                  radius: 0.9
                  color: root.ink
                  transform: Rotation {
                    origin.x: 6
                    origin.y: 0.9
                    angle: 45
                  }
                }
                Rectangle {
                  x: 2
                  y: 7.1
                  width: 12
                  height: 1.8
                  radius: 0.9
                  color: root.ink
                  transform: Rotation {
                    origin.x: 6
                    origin.y: 0.9
                    angle: -45
                  }
                }
              }
            }
            MouseArea {
              id: gearArea
              anchors.fill: parent
              onClicked: {
                root.settingsOpen = !root.settingsOpen
                if (root.settingsOpen) root.fetchAgents()
                else {
                  root.settingsRenaming = ""
                  root.settingsSessionFor = ""
                }
              }
            }
          }

          TextArea {
            id: textInput
            // centered in the row: the row carries 12 px of slack so the
            // wrapped last line is never clipped, and padding 0 on the
            // field put every glyph hard against the top edge
            anchors.left: parent.left
            anchors.right: parent.right
            // clear of the settings gear on the right edge
            anchors.rightMargin: 46
            anchors.verticalCenter: parent.verticalCenter
            height: contentHeight
            // QQC2 styles give TextArea 4 px of padding of their own; the
            // blue #id chips and the smooth caret are positioned by
            // measuring text, so the field's content must start at 0,0
            // (with padding left on, the overlay sat 4 px left of the
            // real glyphs and the caret covered the previous character)
            padding: 0
            leftPadding: 0
            rightPadding: 0
            topPadding: 0
            bottomPadding: 0
            wrapMode: Text.Wrap
            // the field paints its own glyphs so native selection (drag /
            // shift+arrows) highlights and recolours them the way Qt does;
            // the blue #id chips and the smooth caret are painted on top
            color: root.ink
            selectionColor: Qt.rgba(1, 1, 1, 0.28)
            font.family: root.bodyFont
            font.pixelSize: 13
            clip: true
            background: null
            onTextChanged: {
              if (activeFocus) root.textDirty = true
              root.slashToken()
              root.syncAttachmentsFromText()
              root.rebuildCaretToks()
              root.updateCaret()
            }
            onCursorPositionChanged: {
              root.caretOn = true
              caretBlink.restart()
              root.caretLayout()
              root.updateCaret()
            }
            onActiveFocusChanged: function() {
              console.log("[mono] focus", activeFocus)
              if (activeFocus && root.nameEditing) root.commitName()
              root.updateCaret()
            }
            onWidthChanged: {
              root.caretLayout()
              root.updateCaret()
            }
            Keys.onEscapePressed: {
              if (root.pickerOpen) root.pickerOpen = false
              else root.textOpen = false
            }
            Keys.onReturnPressed: root.keyReturn(event)
            Keys.onEnterPressed: root.keyReturn(event)
            Keys.onUpPressed: function(e) {
              if (!root.pickerOpen || root.pickerRows.length === 0) return
              root.pickerIndex = (root.pickerIndex - 1 + root.pickerRows.length) % root.pickerRows.length
              e.accepted = true
            }
            Keys.onDownPressed: function(e) {
              if (!root.pickerOpen || root.pickerRows.length === 0) return
              root.pickerIndex = (root.pickerIndex + 1) % root.pickerRows.length
              e.accepted = true
            }
            Keys.onTabPressed: function(e) {
              if (!root.pickerOpen || root.pickerRows.length === 0) return
              root.pickIndex(root.pickerIndex)
              e.accepted = true
            }
            Keys.onPressed: function(event) {
              // one backspace takes the whole "#id" reference out of the
              // text, the way the single glyph char it replaced did
              if (event.key === Qt.Key_Backspace) {
                // with a selection the native delete runs instead
                if (textInput.selectionStart === textInput.selectionEnd) {
                  var s = String(textInput.text || "")
                  var pos = textInput.cursorPosition
                  var m = /#\d+$/.exec(s.slice(0, pos))
                  if (m) {
                    // remove() takes (start, end) and keeps the cursor at
                    // the cut, unlike assigning text, which resets it
                    // to the start
                    textInput.remove(pos - m[0].length, pos)
                    event.accepted = true
                    return
                  }
                }
              }
              // paste is handled here (not natively) so a big clipboard
              // block becomes one chip instead of flooding the field;
              // Ctrl/Cmd+V and Shift+Insert
              if (((event.modifiers & Qt.ControlModifier)
                   && event.key === Qt.Key_V)
                  || (event.modifiers === Qt.ShiftModifier
                      && event.key === Qt.Key_Insert)) {
                root.clipPaste()
                event.accepted = true
              }
            }
          }
          // TextInput always paints its own caret beside the smooth one;
          // this panel-coloured slat tracks the native cursor rect and
          // paints that caret out, so only one caret ever shows. Under
          // the glyph and chip layers so it never notches them.
          Rectangle {
            visible: textInput.activeFocus
              && textInput.selectionStart === textInput.selectionEnd
            x: textInput.x + textInput.cursorRectangle.x - 1
            y: textInput.y + textInput.cursorRectangle.y - 1
            width: textInput.cursorRectangle.width + 2
            height: textInput.cursorRectangle.height + 2
            color: root.panelBg
          }

          // blue #id chips: positioned Texts laid over the white token
          // glyphs at the offsets caretLayout() measured
          Repeater {
            model: root.caretRuns
            Text {
              text: modelData.t
              x: modelData.x
              y: modelData.y
              color: "#4d9eff"
              font.family: root.bodyFont
              font.pixelSize: 13
            }
          }
          // the smooth caret: glides toward its measured target on cursor
          // moves (arrow keys, click); snaps on text edits so it never
          // trails the glyphs being typed; blinks like a native one
          Rectangle {
            id: smoothCaret
            width: 2
            radius: 1
            height: root.caretLineH * 0.8
            color: root.ink
            // slight blink: a 170 ms fade between fully lit and nearly
            // gone per cycle instead of a hard toggle
            opacity: root.caretOn ? 1 : 0.06
            Behavior on opacity {
              NumberAnimation {
                duration: 170
                easing.type: Easing.InOutSine
              }
            }
            visible: root.textOpen && textInput.activeFocus
              && textInput.selectionStart === textInput.selectionEnd
            x: root.caretX
            y: root.caretY
            Behavior on x {
              enabled: !root.caretSnap
              NumberAnimation { duration: 130; easing.type: Easing.OutCubic }
            }
            Behavior on y {
              enabled: !root.caretSnap
              NumberAnimation { duration: 130; easing.type: Easing.OutCubic }
            }
            // hard blink, like a native caret: a 160 ms opacity fade twice
            // per 530 ms cycle kept the whole open capsule rendering ~25 fps
            // at idle (measured 102 frames / 4 s); a hard toggle is ~2 fps
            // and the caret also reappears the instant a key moves it
          }
          Timer {
            id: caretBlink
            interval: 530
            repeat: true
            running: root.textOpen && textInput.activeFocus
              && textInput.selectionStart === textInput.selectionEnd
            onTriggered: root.caretOn = !root.caretOn
          }
          // hidden yardstick for token/prefix/line-height measurement
          Text {
            id: measureText
            opacity: 0
            font.family: root.bodyFont
            font.pixelSize: 13
          }
          Text {
            anchors.fill: parent
            verticalAlignment: Text.AlignVCenter
            visible: !textInput.text.length && !textInput.activeFocus
                && root.mode !== "working" && root.mode !== "sending"
              text: "Ask…"
              color: root.inkFaint
              font.family: root.bodyFont
              font.pixelSize: 12
            }
        }

        // one minimal black-and-white card per attachment: kind icon, its
        // #n reference and dimensions; the ✕ is the only delete and it
        // takes the whole card with it
        Item {
          id: chipsRow
          visible: root.attachments.length > 0
          // past three chips the row no longer fits the capsule: they stack
          // as a deck, each card tucked under the one above it
          property bool stacked: root.attachments.length > 3
          readonly property real step: 16
          // tick bumps on every chip width change (dims resolve late); an
          // Item has no implicitWidth of its own, and the capsule width
          // binding reads this one
          property real tick: 0
          height: visible ? (stacked ? 24 + (root.attachments.length - 1) * step : 24) : 0
          implicitWidth: {
            root.attachments.length
            chipsRow.tick
            var w = 0
            for (var i = 0; i < root.attachments.length; i++) {
              var it = chipsRep.itemAt(i)
              if (!it) continue
              if (stacked) w = Math.max(w, it.width)
              else w += it.width + (i ? 6 : 0)
            }
            return w
          }
          Repeater {
            id: chipsRep
            model: root.attachments
            Rectangle {
              id: chip
              height: 24
              radius: 7
              z: chipsRow.stacked ? index : 0
              onWidthChanged: chipsRow.tick++
              // the length read keeps the chain re-evaluated when chips are
              // removed, since itemAt() itself is not a dependency
              x: chipsRow.stacked ? 0
                 : index === 0 ? 0
                 : (root.attachments.length,
                    chipsRep.itemAt(index - 1).x + chipsRep.itemAt(index - 1).width + 6)
              y: chipsRow.stacked ? index * chipsRow.step : 0
              // width follows the row's implicit width, so a dim that arrives
              // late (probe resolves after the chip appears) can never spill
              // outside the capsule
              width: row.implicitWidth + 10 + 6 + 10 + 8
              color: Qt.rgba(1, 1, 1, 0.10)
              // a new chip fades and lifts in instead of popping; the
              // Repeater re-creates every chip when root.attachments is
              // reassigned (add, dim probe, thumb probe, delete), so a chip
              // already on screen starts settled instead of replaying its
              // entrance (and its 5 px lift), and one still fading in
              // resumes from where it was
              property real enter: root.attEnter[modelData.id] !== undefined
                ? root.attEnter[modelData.id] : 0
              opacity: enter
              Component.onCompleted: enter = 1
              Component.onDestruction: root.attEnter[modelData.id] = enter
              Behavior on enter {
                NumberAnimation {
                  duration: 180
                  easing.type: Easing.OutCubic
                }
              }
              transform: Translate {
                y: (1 - enter) * 5
              }

              MouseArea {
                anchors.fill: parent
                hoverEnabled: true
                acceptedButtons: Qt.NoButton
                onContainsMouseChanged: {
                  if (containsMouse) root.hoverAttach(modelData)
                  else root.unhoverAttach(modelData.path)
                }
              }

              // row layout: thumb slot collapses to zero when there is no
              // thumb, and implicitWidth tracks every child including a dim
              // that resolves after the chip first appears
              Row {
                id: row
                spacing: 4
                anchors.left: parent.left
                anchors.leftMargin: 10
                anchors.verticalCenter: parent.verticalCenter

                // left slot: the attachment's own look when a thumb exists
                // (cached 96px frame, cropped here); empty otherwise
                Rectangle {
                  id: thumbSlot
                  width: modelData.thumb.length > 0 ? 18 : 0
                  Behavior on width {
                    NumberAnimation {
                      duration: 180
                      easing.type: Easing.OutCubic
                    }
                  }
                  height: 18
                  radius: 5
                  clip: true
                  color: "transparent"
                  Image {
                    visible: modelData.thumb.length > 0
                    // the thumb crossfades in when its probe resolves
                    opacity: modelData.thumb.length > 0 ? 1 : 0
                    Behavior on opacity {
                      NumberAnimation {
                        duration: 200
                        easing.type: Easing.InOutCubic
                      }
                    }
                    anchors.fill: parent
                    fillMode: Image.PreserveAspectCrop
                    cache: false
                    source: modelData.thumb
                  }
                }
                // pasted text block: a small outline document glyph next to
                // the blue #id, like Tern's paste chip
                Item {
                  visible: modelData.kind === "paste"
                  width: visible ? 13 : 0
                  height: 16
                  anchors.verticalCenter: parent.verticalCenter
                  Rectangle {
                    x: 1
                    y: 1
                    width: 10
                    height: 14
                    radius: 2
                    color: "transparent"
                    border.width: 1.1
                    border.color: "#4d9eff"
                  }
                  Rectangle { x: 3.2; y: 5; width: 5.6; height: 1; radius: 0.5; color: "#4d9eff" }
                  Rectangle { x: 3.2; y: 8; width: 5.6; height: 1; radius: 0.5; color: "#4d9eff" }
                  Rectangle { x: 3.2; y: 11; width: 3.6; height: 1; radius: 0.5; color: "#4d9eff" }
                }
                Text {
                  id: refText
                  text: "#" + modelData.id
                  // image and pasted-text references read in blue; other
                  // kinds keep the ink
                  color: modelData.kind === "image" || modelData.kind === "paste"
                    ? "#4d9eff" : root.ink
                  font.family: root.bodyFont
                  font.pixelSize: 11
                  anchors.verticalCenter: parent.verticalCenter
                }
                Text {
                  id: dimText
                  text: modelData.kind === "paste" ? "" : (modelData.dim || "")
                  visible: text.length > 0
                  color: root.inkFaint
                  font.family: root.bodyFont
                  font.pixelSize: 10
                  anchors.verticalCenter: parent.verticalCenter
                }
              }
              Text {
                anchors.right: parent.right
                anchors.rightMargin: 8
                anchors.verticalCenter: parent.verticalCenter
                text: "✕"
                color: root.inkFaint
                font.pixelSize: 10
                MouseArea {
                  anchors.fill: parent
                  onClicked: root.removeAttach(modelData.path)
                }
              }
            }
          }
        }
      }
    }

    // ---------- monos settings ----------
    Rectangle {
      id: settingsPanel
      // stays in the scene while fading so the close animation is visible
      visible: root.settingsOpen || settingsPanel.opacity > 0.02
      opacity: root.settingsOpen ? 1 : 0
      // opens out of the capsule: a short lift, a whisper of scale and a
      // fade; height glides whenever the content changes (picker open, the
      // agent list arriving) so the panel never snaps to a new size
      property real panelDrop: root.settingsOpen ? 0 : -10
      Behavior on panelDrop {
        NumberAnimation { duration: 240; easing.type: Easing.OutCubic }
      }
      transform: Translate { y: settingsPanel.panelDrop }
      scale: root.settingsOpen ? 1 : 0.97
      transformOrigin: Item.Top
      Behavior on scale {
        NumberAnimation { duration: 240; easing.type: Easing.OutCubic }
      }
      // exactly as wide as the input field it hangs off
      width: textCapsule.width
      height: setCol.implicitHeight + 18
      Behavior on height {
        NumberAnimation { duration: 220; easing.type: Easing.OutCubic }
      }
      // the picker card is revealed by the growing box, not spilled past it
      clip: true
      radius: 16
      color: root.panelBg
      border.width: 1
      border.color: Qt.rgba(1, 1, 1, 0.10)
      z: 12
      // same left edge and width as the capsule: one column with it
      x: textCapsule.x
      y: Math.min(root.screenH - height - 8,
        textCapsule.y + textCapsule.height + 8)
      Behavior on opacity {
        NumberAnimation {
          duration: 220
          easing.type: Easing.OutCubic
        }
      }

      // the panel's own surface swallows presses so adjusting settings
      // never reads as a click-away that would close the field
      MouseArea {
        anchors.fill: parent
        acceptedButtons: Qt.AllButtons
        hoverEnabled: true
        z: -1
      }

      // hairline catchlight along the top edge
      Rectangle {
        x: 1
        y: 1
        width: settingsPanel.width - 2
        height: 1
        radius: 1
        color: Qt.rgba(1, 1, 1, 0.07)
      }

      Column {
        id: setCol
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.leftMargin: 10
        anchors.rightMargin: 10
        anchors.topMargin: 10
        spacing: 4

        // header: quiet tracked caps and the add-mono plus on the right
        Item {
          width: parent.width
          height: 18
          Text {
            text: "MONOS"
            color: root.inkFaint
            font.family: root.bodyFont
            font.pixelSize: 8
            font.letterSpacing: 1.5
            font.weight: Font.DemiBold
            anchors.left: parent.left
            anchors.leftMargin: 2
            anchors.verticalCenter: parent.verticalCenter
          }
          // add mono: a small round plus in the header
          Rectangle {
            width: 18
            height: 18
            radius: 9
            anchors.right: parent.right
            color: addMa.containsMouse ? Qt.rgba(1, 1, 1, 0.12)
              : Qt.rgba(1, 1, 1, 0.055)
            Behavior on color { ColorAnimation { duration: 120 } }
            Rectangle {
              anchors.centerIn: parent
              width: 7
              height: 1.3
              radius: 0.65
              color: addMa.containsMouse ? root.ink : root.inkDim
            }
            Rectangle {
              anchors.centerIn: parent
              width: 1.3
              height: 7
              radius: 0.65
              color: addMa.containsMouse ? root.ink : root.inkDim
            }
            MouseArea {
              id: addMa
              anchors.fill: parent
              hoverEnabled: true
              onClicked: root.host.addInstance()
            }
          }
        }

        // one tile per mono: dot cycles colour, name renames in place,
        // the pill picks the session, x removes
        Repeater {
          model: root.host ? root.host.instances : []
          delegate: Column {
            width: parent.width
            spacing: 3

            Rectangle {
              id: monoTile
              width: parent.width
              height: 36
              radius: 10
              property string monoId: modelData.id
              property string monoSession: modelData.session || ""
              property bool active: modelData.id === root.instanceId
              property bool picking: root.settingsSessionFor === modelData.id
              // no box behind the row at rest; the tile only tints under
              // the cursor, while picking a session or renaming
              color: rowMa.containsMouse || monoTile.picking
                || root.settingsRenaming === modelData.id
                ? Qt.rgba(1, 1, 1, 0.065) : "transparent"
              Behavior on color { ColorAnimation { duration: 120 } }

              // the tile itself toggles the session picker
              MouseArea {
                id: rowMa
                anchors.fill: parent
                hoverEnabled: true
                onClicked: {
                  if (monoTile.picking) {
                    root.settingsSessionFor = ""
                  } else {
                    root.fetchAgents()
                    root.settingsSessionFor = modelData.id
                  }
                }
              }

              // colour dot: one circle with a little grey ring, tap cycles
              // the palette
              Item {
                x: 4
                y: 6
                width: 24
                height: 24
                Rectangle {
                  anchors.centerIn: parent
                  width: 14
                  height: 14
                  radius: 7
                  color: modelData.color
                  border.width: 1
                  border.color: Qt.rgba(1, 1, 1, 0.32)
                }
                MouseArea {
                  anchors.fill: parent
                  onClicked: root.host.cycleColor(monoTile.monoId)
                }
              }

              // name: tap to rename in place
              Text {
                visible: root.settingsRenaming !== modelData.id
                x: 32
                text: modelData.name
                color: monoTile.active ? root.ink : root.inkDim
                font.family: root.bodyFont
                font.pixelSize: 11
                font.weight: Font.Medium
                anchors.verticalCenter: parent.verticalCenter
                MouseArea {
                  anchors.fill: parent
                  anchors.margins: -5
                  onClicked: root.settingsRenaming = modelData.id
                }
              }
              TextField {
                id: rowNameEdit
                visible: root.settingsRenaming === modelData.id
                x: 32
                width: 84
                height: 20
                text: modelData.name
                color: root.ink
                font.family: root.bodyFont
                font.pixelSize: 11
                font.weight: Font.Medium
                padding: 0
                background: null
                anchors.verticalCenter: parent.verticalCenter
                // the field appears on a click that leaves an open capsule
                // holding QML focus; without this the typed name landed in
                // the capsule and Enter sent it as an ask
                onVisibleChanged: if (visible) {
                  forceActiveFocus()
                  selectAll()
                }
                onAccepted: {
                  root.host.setName(modelData.id, text)
                  root.settingsRenaming = ""
                }
                onActiveFocusChanged: function() {
                  if (!activeFocus && root.settingsRenaming === modelData.id) {
                    root.host.setName(modelData.id, text)
                    root.settingsRenaming = ""
                  }
                }
              }

              // session pill: "new" or the pinned agent's tag
              Rectangle {
                id: sessPill
                width: sessLabel.implicitWidth + 16
                height: 18
                radius: 9
                anchors.verticalCenter: parent.verticalCenter
                anchors.right: parent.right
                anchors.rightMargin: 6
                color: monoTile.picking ? Qt.rgba(1, 1, 1, 0.14)
                  : sessMa.containsMouse ? Qt.rgba(1, 1, 1, 0.10)
                  : Qt.rgba(1, 1, 1, 0.055)
                Behavior on color { ColorAnimation { duration: 120 } }
                Text {
                  id: sessLabel
                  text: root.sessionLabel(monoTile.monoSession)
                  color: monoTile.picking ? root.ink : root.inkDim
                  font.family: root.bodyFont
                  font.pixelSize: 8
                  font.weight: Font.Medium
                  anchors.centerIn: parent
                }
                MouseArea {
                  id: sessMa
                  anchors.fill: parent
                  hoverEnabled: true
                  onClicked: {
                    if (monoTile.picking) {
                      root.settingsSessionFor = ""
                    } else {
                      root.fetchAgents()
                      root.settingsSessionFor = monoTile.monoId
                    }
                  }
                }
              }

              // remove: appears on tile hover, only when more than one mono
              Rectangle {
                visible: (root.host ? root.host.instances.length : 0) > 1
                width: 18
                height: 18
                radius: 9
                anchors.verticalCenter: parent.verticalCenter
                anchors.right: sessPill.left
                anchors.rightMargin: 2
                color: remMa.containsMouse ? Qt.rgba(1, 1, 1, 0.10)
                  : "transparent"
                opacity: rowMa.containsMouse || remMa.containsMouse ? 1 : 0
                Behavior on opacity { NumberAnimation { duration: 120 } }
                Text {
                  text: "×"
                  color: remMa.containsMouse ? root.ink : root.inkDim
                  font.family: root.bodyFont
                  font.pixelSize: 12
                  anchors.centerIn: parent
                }
                MouseArea {
                  id: remMa
                  anchors.fill: parent
                  hoverEnabled: true
                  onClicked: root.host.removeInstance(monoTile.monoId)
                }
              }
            }

            // session picker: new (starts a fresh session), or any live agent, as a quiet inset card
            Rectangle {
              visible: monoTile.picking
              width: parent.width
              height: pickCol.implicitHeight + 8
              radius: 10
              color: Qt.rgba(1, 1, 1, 0.03)
              border.width: 1
              border.color: Qt.rgba(1, 1, 1, 0.07)

              Column {
                id: pickCol
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: parent.top
                anchors.leftMargin: 4
                anchors.rightMargin: 4
                anchors.topMargin: 4
                spacing: 1

                Rectangle {
                  width: parent.width
                  height: 22
                  radius: 7
                  color: autoMa.containsMouse ? Qt.rgba(1, 1, 1, 0.08)
                    : "transparent"
                  Behavior on color { ColorAnimation { duration: 100 } }
                  Text {
                    text: "new"
                    color: monoTile.monoSession ? root.inkDim : root.ink
                    font.family: root.bodyFont
                    font.pixelSize: 9
                    anchors.left: parent.left
                    anchors.leftMargin: 8
                    anchors.verticalCenter: parent.verticalCenter
                  }
                  // badge the harness a new session would actually open in
                  Text {
                    text: root.newHarness
                    color: root.inkFaint
                    font.family: root.bodyFont
                    font.pixelSize: 8
                    anchors.right: parent.right
                    anchors.rightMargin: 18
                    anchors.verticalCenter: parent.verticalCenter
                  }
                  Rectangle {
                    visible: !monoTile.monoSession
                    width: 4
                    height: 4
                    radius: 2
                    color: root.ink
                    anchors.right: parent.right
                    anchors.rightMargin: 8
                    anchors.verticalCenter: parent.verticalCenter
                  }
                  MouseArea {
                    id: autoMa
                    anchors.fill: parent
                    hoverEnabled: true
                    onClicked: {
                      root.host.patchInstance(monoTile.monoId, { session: "" })
                      root.settingsSessionFor = ""
                    }
                  }
                }

                Text {
                  visible: root.agentList.length === 0
                  width: parent.width
                  height: 20
                  text: "no sessions"
                  color: root.inkFaint
                  font.family: root.bodyFont
                  font.pixelSize: 9
                  horizontalAlignment: Text.AlignHCenter
                  verticalAlignment: Text.AlignVCenter
                }

                // every connectable harness session: live Tern panes first,
                // then recent omp sessions on disk and opencode sessions;
                // scrolls once the list outgrows the card
                Flickable {
                  id: pickFlick
                  visible: root.agentList.length > 0
                  width: parent.width
                  height: Math.min(pickListCol.implicitHeight, 198)
                  contentWidth: width
                  contentHeight: pickListCol.implicitHeight
                  clip: true
                  boundsBehavior: Flickable.StopAtBounds

                  Column {
                    id: pickListCol
                    width: parent.width
                    spacing: 1

                    Repeater {
                      model: root.agentList
                      delegate: Rectangle {
                        width: parent.width
                        height: 22
                        radius: 7
                        property bool current: root.sessionMatches(monoTile.monoSession, modelData)
                        color: agMa.containsMouse ? Qt.rgba(1, 1, 1, 0.08)
                          : "transparent"
                        Behavior on color { ColorAnimation { duration: 100 } }
                        Text {
                          text: root.agentTitle(modelData)
                          color: agMa.containsMouse || current
                            ? root.ink
                            : (modelData.live ? root.inkDim : root.inkFaint)
                          font.family: root.bodyFont
                          font.pixelSize: 9
                          elide: Text.ElideRight
                          // the full harness name has its own column; the
                          // title gives it exactly the room it needs
                          width: parent.width - agHarness.implicitWidth - 30
                          anchors.left: parent.left
                          anchors.leftMargin: 8
                          anchors.verticalCenter: parent.verticalCenter
                        }
                        Text {
                          id: agHarness
                          text: String(modelData.harness || "omp")
                          color: root.inkFaint
                          font.family: root.bodyFont
                          font.pixelSize: 8
                          anchors.right: agDot.left
                          anchors.rightMargin: 6
                          anchors.verticalCenter: parent.verticalCenter
                        }
                        // state marker: bright while that session works,
                        // dim for a live idle session, faint for one on disk
                        Rectangle {
                          id: agDot
                          width: 4
                          height: 4
                          radius: 2
                          color: current
                            ? root.ink
                            : (String(modelData.state || "") === "working"
                               ? root.ink
                               : (modelData.live ? root.inkDim
                                  : Qt.rgba(1, 1, 1, 0.18)))
                          anchors.right: parent.right
                          anchors.rightMargin: 8
                          anchors.verticalCenter: parent.verticalCenter
                        }
                        MouseArea {
                          id: agMa
                          anchors.fill: parent
                          hoverEnabled: true
                          onClicked: {
                            root.host.patchInstance(monoTile.monoId, {
                              session: String(modelData.ref || modelData.pane)
                            })
                            root.settingsSessionFor = ""
                          }
                        }
                      }
                    }
                  }
                }
              }
            }
          }
        }

      }
    }

    // ---------- agent answer bubble ----------
    Rectangle {
      id: replyBubble
      visible: root.bubbleAlive
      width: root.replyShown.length > 0
        ? Math.min(360, replyText.implicitWidth + 24)
        : root.bubbleHoldW
      height: root.replyShown.length > 0
        ? Math.min(110, replyText.implicitHeight + 16)
        : root.bubbleHoldH
      // the box grows a line at a time as the reveal wraps; the growth
      // glides instead of stepping
      Behavior on height {
        NumberAnimation {
          duration: 160
          easing.type: Easing.OutCubic
        }
      }
      radius: 14
      x: Math.max(8, Math.min(root.screenW - width - 8,
        root.effIconX + root.iconSize / 2 - width / 2))
      // sits below the working chip while the agent is still on the next
      // task, so a finished answer never lands on top of "Applying…"; and
      // below the name tag whenever the tag dropped under the character
      y: {
        var top = workChip.visible
          ? workChip.y + workChip.height + 6
          : root.effIconY + root.iconSize + 10
        // same yield as the capsule: max() against the tag and the queue
        // whatever side they are on (above the head they clear the
        // baseline; a flip in progress eases the answer with them)
        top = Math.max(top, nameTag.y + nameTag.height + 6)
        if (root.satAbove) {
          var colTop = nameTag.y - 6 - satHeight()
          if (workChip.visible) colTop += workChip.height + 6
          return Math.max(8, colTop)
        }
        return Math.max(8, Math.min(root.screenH - height - 8, top))
      }
      Behavior on y {
        enabled: !root.iconMoving
        NumberAnimation {
          duration: 200
          easing.type: Easing.OutCubic
        }
      }
      color: root.panelBg
      border.width: 1
      border.color: root.panelLine
      z: 3
      opacity: root.replyShown.length > 0 ? 1 : 0
      Behavior on opacity {
        NumberAnimation {
          duration: 300
          easing.type: Easing.OutCubic
        }
      }

      Text {
        id: replyText
        anchors.fill: parent
        anchors.margins: 8
        wrapMode: Text.Wrap
        maximumLineCount: 4
        elide: Text.ElideRight
        color: root.ink
        font.family: root.bodyFont
        font.pixelSize: 12
        // past the last full line the answer is elided: say so with "…"
        // rather than typing glyphs the 4-line bubble cannot show
        text: root.replyShown.slice(0, root.revealCount)
          + (root.revealCount >= root.revealTarget
            && root.replyShown.length > root.revealTarget ? "…" : "")
        onImplicitWidthChanged: root.noteBubbleSize()
        onImplicitHeightChanged: root.noteBubbleSize()
        onTextChanged: root.revealLayout()
      }
      // hidden yardstick matching the reply font, for caret placement
      Text {
        id: measureBub
        opacity: 0
      }
      // the trailing caret: glides to the end of the revealed text and
      // disappears once the last glyph lands
      Rectangle {
        id: revealCaret
        width: 2
        height: 12
        radius: 1
        color: root.ink
        visible: root.bubbleAlive && root.revealCount < root.revealTarget
        // no glide here: the caret rides the end of the text that is
        // actually on screen, so it moves the instant the glyphs land. A
        // 60/90 ms Behavior made the caret lag behind and, restarted every
        // reveal tick, kept an animation alive that forced ~60 fps renders
        // for the whole reveal (238 frames / 4 s even with 2 glyphs/tick)
        x: root.revealCaretX
        y: root.revealCaretY
      }
      Timer {
        id: revealTimer
        // two glyphs per tick: a 14 ms timer ticking once meant the whole
        // layer surface re-rendered at ~60 fps and replyText relaid out the
        // answer for every single character (measured 239 frames / 23.8%
        // CPU over 4 s in the software-GL harness). Two glyphs every 28 ms
        // types at the same pace with fewer frames and relayouts (186
        // frames / 19.6% CPU over 4 s, and more text shown); the caret
        // rides the end of the revealed text and the final text is identical
        interval: 28
        repeat: true
        running: root.bubbleAlive && root.revealCount < root.revealTarget
        onTriggered: {
          if (root.revealPause > 0) {
            root.revealPause--
            return
          }
          var from = root.revealCount
          var to = Math.min(root.revealTarget, from + 2)
          root.revealCount = to
          // pauses match the previous single-glyph timing (3 ticks for a
          // full stop, 1 for a comma)
          var seg = root.replyShown.slice(from, to)
          if (seg.indexOf(".") >= 0 || seg.indexOf("!") >= 0) root.revealPause = 3
          else if (seg.indexOf(",") >= 0 || seg.indexOf(";") >= 0) root.revealPause = 1
          if (to >= root.revealTarget) root.revealDone()
        }
      }

      MouseArea {
        id: replyMouse
        anchors.fill: parent
        hoverEnabled: true
        // keep a reply on screen while it is being read: the hold timer
        // stops under the pointer and starts again when it leaves
        onContainsMouseChanged: {
          if (containsMouse) replyHide.stop()
          else if (root.revealCount >= root.revealTarget) root.revealDone()
        }
        onClicked: root.replyShown = ""
      }
    }

    // ---------- slash picker ----------
    // commands and skills matching the slash token, under the capsule
    Rectangle {
      id: pickerBox
      visible: root.pickerOpen && root.pickerRows.length > 0
      width: 320
      // every row the filter leaves, clamped to the space under the
      // capsule; clip keeps stray rows from painting outside the panel
      height: Math.min(root.pickerRows.length * 28 + 8,
        Math.max(120, root.screenH - (textCapsule.y + textCapsule.height + 6) - 16))
      x: Math.max(8, Math.min(root.screenW - width - 8,
        textCapsule.x + (textCapsule.width - width) / 2))
      y: Math.max(8, Math.min(root.screenH - height - 8,
        textCapsule.y + textCapsule.height + 6))
      radius: 14
      color: root.panelBg
      border.width: 1
      border.color: root.panelLine
      z: 4
      clip: true

      Column {
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        spacing: 0
        clip: true

        Repeater {
          model: root.pickerRows
          delegate: Rectangle {
            required property var modelData
            required property int index
            width: parent.width
            height: 28
            color: index === root.pickerIndex
              ? Qt.rgba(1, 1, 1, 0.10) : "transparent"

            Row {
              anchors.fill: parent
              anchors.leftMargin: 10
              anchors.rightMargin: 10
              spacing: 8

              Text {
                width: 130
                height: parent.height
                verticalAlignment: Text.AlignVCenter
                text: "/" + modelData.name
                color: root.ink
                font.family: root.iconFont
                font.pixelSize: 12
                elide: Text.ElideRight
              }
              Text {
                width: parent.width - 148
                height: parent.height
                verticalAlignment: Text.AlignVCenter
                text: modelData.desc
                color: root.inkFaint
                font.family: root.bodyFont
                font.pixelSize: 11
                elide: Text.ElideRight
              }
            }

            MouseArea {
              anchors.fill: parent
              onClicked: root.pickIndex(index)
            }
          }
        }
      }
    }

    // ---------- attachment hover preview ----------
    Rectangle {
      id: previewBubble
      visible: root.previewPath.length > 0 && root.previewAtt !== null
      property bool textLike: root.previewAtt !== null
        && (root.previewAtt.kind === "text" || root.previewAtt.kind === "paste")
      width: Math.min(320, (textLike ? 260 : 200) + 16)
      height: {
        if (root.previewAtt === null) return 0
        if (textLike) return 78
        if (root.previewAtt.kind === "image"
          || (root.previewAtt.kind === "video" && root.previewAtt.thumb.length > 0))
          return 128
        return 30
      }
      radius: 12
      x: Math.max(8, Math.min(root.screenW - width - 8,
        textCapsule.x + textCapsule.width / 2 - width / 2))
      y: {
        var above = textCapsule.y - height - 8
        if (above < 8) above = textCapsule.y + textCapsule.height + 8
        return Math.max(8, Math.min(root.screenH - height - 8, above))
      }
      color: root.panelBg
      border.width: 1
      border.color: root.panelLine
      z: 4
      opacity: visible ? 1 : 0
      Behavior on opacity {
        NumberAnimation {
          duration: 120
          easing.type: Easing.OutCubic
        }
      }

      Image {
        visible: root.previewAtt !== null
          && (root.previewAtt.kind === "image"
            || (root.previewAtt.kind === "video"
              && root.previewAtt.thumb.length > 0))
        anchors.centerIn: parent
        width: Math.min(parent.width - 12, 280)
        height: parent.height - 12
        fillMode: Image.PreserveAspectFit
        cache: false
        source: root.previewAtt === null ? ""
          : (root.previewAtt.kind === "image"
            ? root.previewAtt.path : root.previewAtt.thumb)
      }

      Text {
        visible: previewBubble.textLike && root.previewText.length > 0
        anchors.fill: parent
        anchors.margins: 8
        wrapMode: Text.Wrap
        maximumLineCount: 4
        elide: Text.ElideRight
        color: root.ink
        font.family: root.bodyFont
        font.pixelSize: 11
        text: root.previewText
      }

      Text {
        visible: root.previewAtt !== null
          && (root.previewAtt.kind === "file"
            || (root.previewAtt.kind === "video" && root.previewAtt.thumb.length === 0)
            || (previewBubble.textLike && root.previewText.length === 0))
        anchors.fill: parent
        anchors.margins: 8
        verticalAlignment: Text.AlignVCenter
        wrapMode: Text.Wrap
        maximumLineCount: 2
        elide: Text.ElideRight
        color: root.inkFaint
        font.family: root.bodyFont
        font.pixelSize: 11
        text: root.previewAtt === null ? "" : root.previewAtt.path
      }
    }

    // name tag above the head — sibling of the icon, not a child: a child
    // poking past the icon bounds broke the overlay's input mask
    Rectangle {
      id: nameTag
      x: root.effIconX + (root.iconSize - width) / 2
      // flipped state: 0 above the orb, 1 below it. Pinned against the top
      // edge there is no room above, so the tag drops below the character
      // instead of colliding with the bar. The side offset eases (`below`)
      // while the orb tracking stays rigid: a whole-y glide lagged the
      // stack into the orb mid-drag (781 px² tag over eyes), but a hard
      // flip teleported the tag 74 px (rel +50 -> -24) and yanked the
      // chip/queue/answer/capsule 23..60 px with it between two 25 ms
      // samples.
      property real below: root.effIconY - height - 3 >= 0 ? 0 : 1
      Behavior on below {
        // boot: the saved position lands in one step; easing the side then
        // would smear the whole path on mac's never-cleared present
        enabled: !root.applyingState
        NumberAnimation {
          duration: 200
          easing.type: Easing.InOutCubic
        }
      }
      y: root.effIconY - height - 3
        + (root.iconSize + height + 7) * below
      // above the orb normally (z 6); while sliding across it during a
      // flip it tucks behind the orb (z 3) so the pill never covers the eyes
      z: (y + height > root.effIconY && y < root.effIconY + root.iconSize)
        ? 3 : 6
      width: (root.nameEditing ? nameEdit.implicitWidth
        : nameText.implicitWidth) + 14
      // glides when the name changes outside edit mode; while editing the
      // width lands with each keystroke instead, so the glide is not
      // continuously restarted by fast typing (which rendered every frame)
      Behavior on width {
        enabled: !root.nameEditing
        NumberAnimation {
          duration: 150
          easing.type: Easing.OutCubic
        }
      }
      height: nameText.implicitHeight + 6
      radius: 7
      color: Qt.rgba(0, 0, 0, 0.55)
      MouseArea {
        anchors.fill: parent
        cursorShape: Qt.IBeamCursor
        onClicked: {
          if (!root.nameEditing) {
            root.nameEditing = true
            root.nameCaretOn = true
            nameBlink.restart()
            nameEdit.text = root.petName
            nameEdit.forceActiveFocus()
            nameEdit.selectAll()
          }
        }
      }
      TextInput {
        id: nameEdit
        anchors.centerIn: parent
        visible: root.nameEditing
        text: root.petName
        color: "#FFFFFF"
        font.family: root.iconFont
        font.pixelSize: 11
        selectionColor: Qt.rgba(1, 1, 1, 0.25)
        selectByMouse: true
        // the native caret is replaced by the smooth one below; Qt flips
        // cursorVisible on focus gain, so it is re-asserted on every change
        cursorVisible: false
        // the field can lose focus for a frame while the layer surface
        // takes keyboard focus after the click (keyboardFocus flips to
        // Exclusive), so a blur must not commit the rename; Enter, Escape
        // and clicking outside (dismissArea) end editing instead
        onActiveFocusChanged: function() {
          cursorVisible = false
        }
        onTextChanged: root.updateNameCaret()
        onCursorPositionChanged: root.updateNameCaret()
        Rectangle {
          id: nameCaret
          width: 2
          radius: 1
          // ride the text line, not the top of the field box: 80% of the
          // line height, centred on the glyphs, same rule as the ask caret
          height: Math.round(nameEdit.cursorRectangle.height * 0.8)
          color: "#FFFFFF"
          opacity: root.nameCaretOn ? 1 : 0.06
          Behavior on opacity {
            NumberAnimation {
              duration: 170
              easing.type: Easing.InOutSine
            }
          }
          visible: root.nameEditing && nameEdit.activeFocus
          x: nameEdit.cursorRectangle.x
          y: nameEdit.cursorRectangle.y
            + (nameEdit.cursorRectangle.height - height) / 2
          Behavior on x {
            enabled: !root.nameCaretSnap
            NumberAnimation { duration: 130; easing.type: Easing.OutCubic }
          }
          // hard blink, same as the ask caret
        }
        Timer {
          id: nameBlink
          interval: 530
          repeat: true
          running: root.nameEditing && nameEdit.activeFocus
          onTriggered: root.nameCaretOn = !root.nameCaretOn
        }
        Keys.onReturnPressed: root.commitName()
        Keys.onEnterPressed: root.commitName()
        Keys.onEscapePressed: {
          nameEdit.text = root.petName
          root.nameEditing = false
        }
      }
      Text {
        id: nameText
        anchors.centerIn: parent
        visible: !root.nameEditing
        text: root.petName
        color: "#FFFFFF"
        font.family: root.iconFont
        font.pixelSize: 11
      }
    }

    // ---------- queued asks: floating stack ----------
    // Queued asks wait directly above the input box for the turn to settle,
    // and stay on screen whether the field is open or shut: tap one to
    // take it back into the field for edits, the ✕ drops it for good
    Column {
      id: queueStack
      visible: root.queue.length > 0
      spacing: 6
      // the stack draws at most `maxRows` asks (oldest first: the head is
      // the next to go out). Anything past the cap folds into one
      // "+N more queued" row so the stack can never run off the screen,
      // land on the orb at the top edge or push the capsule off the bottom
      // (before: 20 asks + capsule overlapped by 1630 px², 30 asks covered
      // the orb by 2024 px² and ran 182 px off a 720p screen)
      readonly property int maxRows: 5
      // `page` is the row index the shown window starts at; `start` clamps
      // it inside the queue so the window never starts past the end and the
      // last page is always full. The bottom "+N more queued" row and the
      // top "‹ N earlier" row page it — before this, asks past the cap were
      // unreachable until they drained into the shown five. The stack is at
      // most 7 rows (204 px) in any state.
      property int page: 0
      readonly property int start: Math.max(0,
        Math.min(page, Math.max(0, root.queue.length - maxRows)))
      readonly property var shown: root.queue.slice(start, start + maxRows)
      readonly property int earlier: start
      readonly property int extra: Math.max(0,
        root.queue.length - start - maxRows)
      readonly property int rows: shown.length + (earlier > 0 ? 1 : 0)
        + (extra > 0 ? 1 : 0)
      // a Column does not size itself: the widest ask (or paging row) sets
      // the width, the count sets the height, and both feed the x/y
      // bindings above
      width: {
        root.queue.length
        var w = 0
        for (var i = 0; i < shown.length; i++) {
          var it = qRep.itemAt(i)
          if (it) w = Math.max(w, it.width)
        }
        if (earlier > 0) w = Math.max(w, 10 + qEarlierText.implicitWidth + 10)
        if (extra > 0) w = Math.max(w, 10 + qMoreText.implicitWidth + 10)
        return w
      }
      height: rows > 0 ? rows * 24 + (rows - 1) * spacing : 0
      x: Math.max(8, Math.min(root.screenW - width - 8,
        root.effIconX + root.iconSize / 2 - width / 2))
      // always below the head column: the orb, the tag only when it
      // dropped under the head, the working chip when shown - then this
      // stack, then the capsule (which max()es against the stack bottom),
      // so a queued ask sits directly over the field it sends from
      function belowY() {
        var top = root.effIconY + root.iconSize + 6
        if (nameTag.y > root.effIconY)
          top = Math.max(top, nameTag.y + nameTag.height + 6)
        if (workChip.visible)
          top = Math.max(top, workChip.y + workChip.height + 6)
        if (root.bubbleAlive)
          top = Math.max(top, replyBubble.y + replyBubble.height + 6)
        return Math.max(8, Math.min(root.screenH - height - 8, top))
      }
      y: root.satAbove
        ? Math.max(8, nameTag.y - 6 - satHeight()
          + (workChip.visible ? workChip.height + 6 : 0)
          + (root.bubbleAlive ? replyBubble.height + 6 : 0))
        : belowY()
      z: 5
      Behavior on y {
        enabled: !root.iconMoving
        NumberAnimation {
          duration: 200
          easing.type: Easing.OutCubic
        }
      }
      // keep `page` canonical when asks drain/drop: the window clamps to
      // the new length now instead of snapping one row later when a new
      // ask arrives and reopens the gap
      Connections {
        target: root
        function onQueueChanged() { queueStack.page = queueStack.start }
      }
      // paging row above the window: asks before `start` are still queued
      // (they drain first); tap to step the window back one page
      Rectangle {
        visible: queueStack.earlier > 0
        height: 24
        radius: 7
        width: 10 + qEarlierText.implicitWidth + 10
        color: root.panelBg
        border.width: 1
        border.color: root.panelLine
        Text {
          id: qEarlierText
          anchors.centerIn: parent
          text: "‹ " + queueStack.earlier + " earlier"
          color: root.inkFaint
          font.family: root.bodyFont
          font.pixelSize: 11
        }
        MouseArea {
          anchors.fill: parent
          onClicked: queueStack.page = Math.max(
            0, queueStack.start - queueStack.maxRows)
        }
      }
      Repeater {
        id: qRep
        model: queueStack.shown
        Rectangle {
          id: qChip
          height: 24
          radius: 7
          width: 10 + Math.min(qText.implicitWidth, 220) + 6 + 10 + 8
          color: root.panelBg
          border.width: 1
          border.color: root.panelLine
          // #id tokens for images and videos read in blue here too, the
          // field's overlay rule; positioned by prefix measurement and
          // dropped when the elision cut would hide them
          property var segRuns: []
          function layoutSegs() {
            var t = String(modelData.text || "")
            var out = []
            var re = /#\d+/g
            var m
            var limit = Math.min(qText.implicitWidth, 220)
            // the reserve only exists when the text actually elides
            var reserve = qText.implicitWidth > 220 ? 8 : 0
            var atts = modelData.attachments || []
            while ((m = re.exec(t)) !== null) {
              var kind = ""
              for (var j = 0; j < atts.length; j++)
                if (String(atts[j].id) === m[0].slice(1))
                  kind = atts[j].kind
              if (kind !== "image" && kind !== "video" && kind !== "paste")
                continue
              segText.text = t.slice(0, m.index)
              var px = segText.implicitWidth
              segText.text = m[0]
              if (px + segText.implicitWidth > limit - reserve) break
              out.push({ t: m[0], x: px })
            }
            qChip.segRuns = out
          }
          // a new ask fades and lifts in instead of popping; the Repeater
          // re-creates every delegate when root.queue is reassigned, so an
          // ask already on screen starts settled instead of replaying its
          // entrance (and its 5 px lift) whenever the list changes
          property real enter: root.queueEnter[modelData.id] !== undefined
            ? root.queueEnter[modelData.id] : 0
          // sent asks fade out in place before the reap drops them
          property real leave: root.queueGone[modelData.id] !== undefined
            ? 1 : 0
          Behavior on leave {
            NumberAnimation {
              duration: 160
              easing.type: Easing.InOutSine
            }
          }
          opacity: enter * (1 - leave)
          Component.onCompleted: {
            enter = 1
            qChip.layoutSegs()
          }
          Component.onDestruction: root.queueEnter[modelData.id] = enter
          Behavior on enter {
            NumberAnimation {
              duration: 180
              easing.type: Easing.OutCubic
            }
          }
          transform: Translate {
            y: (1 - enter) * 5
          }
          MouseArea {
            anchors.fill: parent
            onClicked: root.takeBackQueued(modelData)
          }
          Text {
            id: qText
            text: modelData.text
            anchors.left: parent.left
            anchors.leftMargin: 10
            anchors.verticalCenter: parent.verticalCenter
            color: root.ink
            font.family: root.bodyFont
            font.pixelSize: 11
            elide: Text.ElideRight
            width: Math.min(implicitWidth, 220)
          }
          Repeater {
            model: qChip.segRuns
            Text {
              text: modelData.t
              x: 10 + modelData.x
              anchors.verticalCenter: qChip.verticalCenter
              color: "#4d9eff"
              font.family: root.bodyFont
              font.pixelSize: 11
            }
          }
          Text {
            id: segText
            visible: false
            font.family: root.bodyFont
            font.pixelSize: 11
          }
          Text {
            anchors.right: parent.right
            anchors.rightMargin: 8
            anchors.verticalCenter: parent.verticalCenter
            text: "✕"
            color: root.inkFaint
            font.pixelSize: 10
            MouseArea {
              anchors.fill: parent
              // modelData is a copy: compare ids, not identities
              onClicked: root.queue = root.queue.filter(
                function(q) { return q.id !== modelData.id })
            }
          }
        }
      }
      // overflow row: asks after the shown window stay queued behind it
      // and drain in order; tapping steps the window forward one page
      Rectangle {
        visible: queueStack.extra > 0
        height: 24
        radius: 7
        width: 10 + qMoreText.implicitWidth + 10
        color: root.panelBg
        border.width: 1
        border.color: root.panelLine
        Text {
          id: qMoreText
          anchors.centerIn: parent
          text: "+" + queueStack.extra + " more queued"
          color: root.inkFaint
          font.family: root.bodyFont
          font.pixelSize: 11
        }
        MouseArea {
          anchors.fill: parent
          onClicked: queueStack.page = Math.min(
            queueStack.start + queueStack.maxRows,
            Math.max(0, root.queue.length - queueStack.maxRows))
        }
      }
    }

    // ---------- Mono: the circle with pill eyes ----------
    Item {
      id: iconItem
      x: root.effIconX
      y: root.effIconY
      width: root.iconSize
      height: root.iconSize
      z: 4

      Rectangle {
        anchors.fill: parent
        radius: width / 2
        color: root.orbBody
        // colour changes morph instead of snapping
        Behavior on color {
          ColorAnimation {
            duration: 340
            easing.type: Easing.InOutCubic
          }
        }
      }

      // Eyes: idle, a pair of capsules sliding toward the cursor and
      // rolling tangent near the rim; while the agent works all eight
      // gather onto a ring and spin as a loading icon (see buildEyes).
        Repeater {
          model: 8
          Rectangle {
            width: 6
            height: 11
            radius: 3
            // eyes morph with the body: dark on a light body, white on a
            // deep one
            color: root.eyeInk
            Behavior on color {
              ColorAnimation {
                duration: 240
                easing.type: Easing.InOutCubic
              }
            }
            property var e: root.eyes[index]
              || { x: 0, y: 0, r: 0, o: 0, s: 0 }
            x: e.x
            y: e.y
            rotation: e.r
            opacity: e.o
            scale: e.s
          }
        }

      MouseArea {
        id: iconMouse
        anchors.fill: parent
        // hit target a bit bigger than the body (see the mask region)
        anchors.margins: -8
        hoverEnabled: true
        // right-click toggles the toolbar below; MouseArea only delivers
        // non-left buttons when they are in acceptedButtons (default is
        // LeftButton only, so right-click never reached onClicked)
        acceptedButtons: Qt.LeftButton | Qt.RightButton
        cursorShape: iconMouse.pressed ? Qt.ClosedHandCursor : Qt.PointingHandCursor
        // screen coords, not icon-relative: the icon moves under the
        // cursor while dragging, so mouse.x (icon-relative) feeds the
        // icon's own movement back into the target and pins it in place
        property real startX: 0
        property real startY: 0
        property real lastMX: 0
        property real lastMY: 0
        onPressed: mouse => {
          // cursor position = icon origin + icon-relative point: constant
          // parent offsets cancel in the deltas, and the icon's own
          // movement cancels against mouse.x changing under it
          startX = root.effIconX + mouse.x
          startY = root.effIconY + mouse.y
          root.iconDragging = false
          root.iconSettling = false
          // snapshot the origin so the target never drifts against the
          // eased position the way effIconX + dx did mid-drag
          root.pressTX = root.effIconX
          root.pressTY = root.effIconY
          root.dragVX = 0
          root.dragVY = 0
          iconMouse.lastMX = startX
          iconMouse.lastMY = startY
        }
        onPositionChanged: mouse => {
          if (!iconMouse.pressed) return
          var sx = root.effIconX + mouse.x
          var sy = root.effIconY + mouse.y
          var dx = sx - startX
          var dy = sy - startY
          if (!root.iconDragging && dx * dx + dy * dy < 25) return
          // materialize the un-dragged default only when a drag actually
          // starts: easing from the -1 sentinel would teleport the icon on
          // the first drag, but a plain click (left = capsule, right =
          // toolbar) must not pin the default spot into mono.json (it
          // wrote {x:617, y:6} on every click and stopped the default
          // following the screen size / monitor layout)
          if (!root.iconDragging) {
            if (root.savedIconX < 0) root.savedIconX = root.effIconX
            if (root.savedIconY < 0) root.savedIconY = root.effIconY
          }
          root.iconDragging = true
          root.dragVX = sx - iconMouse.lastMX
          root.dragVY = sy - iconMouse.lastMY
          iconMouse.lastMX = sx
          iconMouse.lastMY = sy
          root.dragTX = root.pressTX + dx
          root.dragTY = root.pressTY + dy
        }
        onReleased: mouse => {
          if (root.iconDragging) {
            // coast a short way in the throw direction, then settle
            root.iconDragging = false
            var gx = Math.max(-40, Math.min(40, root.dragVX * 2.5))
            var gy = Math.max(-40, Math.min(40, root.dragVY * 2.5))
            root.dragTX = Math.max(6, Math.min(screenW - root.iconSize - 6,
              root.savedIconX + gx))
            root.dragTY = Math.max(6, Math.min(screenH - root.iconSize - 24,
              root.savedIconY + gy))
            root.iconSettling = true
            return
          }
          if (mouse.button === Qt.RightButton) {
            root.panelOpen = !root.panelOpen
            return
          }
          // a left click is about the capsule: drop the toolbar either way
          root.panelOpen = false
          root.textOpen = !root.textOpen
          if (root.textOpen) textInput.forceActiveFocus()
        }
        onCanceled: root.iconDragging = false
      }
    }
  }

  // Idle pose of eye i: slid toward the gaze, never past the sphere rim
  // (radius 18.5 it glides ALONG the rim) and leaning with the gaze so the
  // pair wraps around the circle instead of tilting.
  function idleEye(i) {
    var cs = root.iconSize / 2
    // rim clamp for the pill CENTRE: 15 leaves room for the 6×11 pill's
    // half-extent (3/5.5) inside the 23px radius — 18.5 let an up-glance
    // push the pill top past the crown of the circle
    var maxr = 15
    // symmetric about the sphere centre (±6): the pair leans into the
    // gaze the same way left or right — off-centre bases made the left
    // look sit short of the rim while the right rode it
    var bases = [[cs - 6, 19], [cs + 6, 19]]
    var mag = Math.sqrt(root.gazeX * root.gazeX + root.gazeY * root.gazeY)
    var t = Math.min(1, mag / 12)
    // one shared lean for the pair, tipped away from the glance direction
    // (a right glance leans the tops left, like the reference pose).
    // cos() is odd under the horizontal mirror (cos(π-θ) = -cos θ), so a
    // left glance is the exact mirror of a right glance — position, rim
    // glide and lean all flip together.
    var gAng = Math.atan2(root.gazeY, root.gazeX)
    // down glances mirror the lean: cos() is even in the vertical axis, so
    // a bottom glance would otherwise reuse the top glance's tilt and read
    // backwards. The mirror blends through a 6px band around the horizon
    // (passes through upright, never jumps), keeping the sideways lean at
    // eye level intact
    var w = root.gazeY <= 0 ? 0 : root.gazeY / 6
    if (w > 1) w = 1
    w = w * w * (3 - 2 * w)
    var rot = -t * 10 * Math.cos(gAng) * (1 - 2 * w)
    // gaze travel scaled per axis: 0.35 across, 0.5 up, 0.9 down. Across
    // the pair barely shifts because a face reads bilaterally: a wide
    // sideways slide left the far side of the face empty and read as
    // lopsided — the shared lean carries the direction instead. Vertically
    // the circle narrows toward the crown, so up travel stays small
    var px = bases[i][0] + root.gazeX * 0.35 - cs
    // down travels further than up: the bases sit high in the sphere, so a
    // full down-glance keeps the pill corners well clear of the lower rim
    // while the same travel up would ride the crown
    var py = bases[i][1] + root.gazeY * (root.gazeY < 0 ? 0.5 : 0.9) - cs
    var d = Math.sqrt(px * px + py * py) || 1
    if (d > maxr) {
      px = px / d * maxr
      py = py / d * maxr
    }
    return { x: px + cs - 3, y: py + cs - 5.5, r: rot }
  }

  // Eight eyes, two poses blended by thinkMix: idle (the pair at home, the
  // other six collapsed onto them at zero scale) and working (all eight on
  // a ring, spinning with a brightness wave — a loading icon). Every value
  // is a lerp through the same smoothed mix, so the morph in and out is
  // one continuous glide: the ring condenses back into the pair.
  function buildEyes() {
    var n = 8
    var m = root.thinkMix
    var cs = root.iconSize / 2
    var spinRad = root.spinT * Math.PI * 2
    var idle = [idleEye(0), idleEye(1)]
    var out = []
    for (var i = 0; i < n; i++) {
      var ang = (i / n) * Math.PI * 2 + spinRad
      var rx = cs + Math.cos(ang) * 12 - 3
      var ry = cs + Math.sin(ang) * 12 - 5.5
      var rr = ang * 180 / Math.PI + 90
      var phase = (i / n - root.spinT) % 1
      if (phase < 0) phase += 1
      var wave = Math.pow(0.5 + 0.5 * Math.cos(phase * Math.PI * 2), 1.6)
      var home = idle[i % 2]
      var ix = i < 2 ? idle[i].x : home.x
      var iy = i < 2 ? idle[i].y : home.y
      var ir = i < 2 ? idle[i].r : 0
      var is = i < 2 ? 1 : 0
      var io = i < 2 ? 1 : 0
      out.push({
        x: ix + (rx - ix) * m,
        y: iy + (ry - iy) * m,
        r: ir + (rr - ir) * m,
        s: is + (1 - is) * m,
        o: io + (0.25 + 0.75 * wave - io) * m
      })
    }
    root.eyes = out
  }

  function oxFor(px, py) {
    var cx = root.effIconX + root.iconSize / 2
    var cy = root.effIconY + root.iconSize / 2
    var dx = px - cx
    var dy = py - cy
    var d = Math.sqrt(dx * dx + dy * dy) || 1
    var k = Math.min(1, d / 140)
    return dx / d * 12 * k
  }

  function oyFor(px, py) {
    var cx = root.effIconX + root.iconSize / 2
    var cy = root.effIconY + root.iconSize / 2
    var dx = px - cx
    var dy = py - cy
    var d = Math.sqrt(dx * dx + dy * dy) || 1
    var k = Math.min(1, d / 140)
    return dy / d * 12 * k
  }

  function eyeOX() {
    return root.oxFor(root.cursorX, root.cursorY)
  }

  function eyeOY() {
    return root.oyFor(root.cursorX, root.cursorY)
  }

  // The status word: while the agent works, a bright band with soft
  // shoulders glides across the glyphs as a gradient sweep (see onPaint).
  component SweepText: Canvas {
    id: st
    property string label: ""
    property bool sweep: false
    property int size: 12
    property real sweepP: -0.4
    // Text.gradient does not exist in this Qt build, so the sweep is
    // painted: a Canvas fills the glyphs with a horizontal gradient whose
    // bright band and soft shoulders glide across the word, and the whole
    // word repaints as sweepP animates. Idle, the fill is flat ink.
    // sweepP advances on gazeTimer's shared tick (step) instead of its own
    // Infinite NumberAnimation: a separate 60 fps animation here kept the
    // whole layer surface re-rendering at 60 fps even when the ring ran at
    // 30 fps.
    FontMetrics {
      id: fm
      font.family: root.bodyFont
      font.pixelSize: st.size
    }
    implicitWidth: fm.advanceWidth(st.label)
    implicitHeight: Math.ceil(st.size * 1.35)
    onLabelChanged: requestPaint()
    onSweepChanged: {
      if (st.sweep) st.sweepP = -0.4
      requestPaint()
    }
    onSweepPChanged: requestPaint()
    // one glide across the word per 1800 ms, independent of tick size
    function step(ms) {
      if (!st.sweep) return
      st.sweepP += 1.8 * ms / 1800
      if (st.sweepP > 1.4) st.sweepP = -0.4
    }
    onPaint: {
      var ctx = getContext("2d")
      ctx.clearRect(0, 0, width, height)
      ctx.font = st.size + "px '" + root.bodyFont + "'"
      ctx.textBaseline = "middle"
      var w = ctx.measureText(st.label).width
      if (st.sweep) {
        var g = ctx.createLinearGradient(0, 0, w, 0)
        var clamp = function(v) { return Math.max(0, Math.min(1, v)) }
        g.addColorStop(clamp(st.sweepP - 0.3), "rgba(255,255,255,0.5)")
        g.addColorStop(clamp(st.sweepP), root.ink)
        g.addColorStop(clamp(st.sweepP + 0.3), "rgba(255,255,255,0.5)")
        ctx.fillStyle = g
      } else {
        ctx.fillStyle = root.ink
      }
      ctx.fillText(st.label, 0, height / 2)
    }
  }

  component ToolButton: Item {
    id: tb
    property string kind: ""
    property bool active: false
    signal tapped()
    implicitWidth: 40
    implicitHeight: 40

    Rectangle {
      anchors.fill: parent
      radius: 20
      color: tb.active ? Qt.rgba(1, 1, 1, 0.20)
        : tmb.pressed ? Qt.rgba(1, 1, 1, 0.24)
        : tmb.containsMouse ? Qt.rgba(1, 1, 1, 0.12) : "transparent"
      border.width: tb.active ? 1 : 0
      border.color: Qt.rgba(1, 1, 1, 0.5)
    }

    Canvas {
      anchors.fill: parent
      anchors.margins: 10
      onPaint: {
        var ctx = getContext("2d")
        ctx.reset()
        ctx.strokeStyle = "rgba(255,255,255,0.92)"
        ctx.fillStyle = "rgba(255,255,255,0.92)"
        ctx.lineCap = "round"
        ctx.lineJoin = "round"
        // Everything below is drawn in a 20x20 design space, scaled to fit.
        var s = Math.min(width, height) / 20
        ctx.lineWidth = 2 / s
        ctx.scale(s, s)
        function rrectPath(ctx, x, y, ww, hh, rr) {
          rr = Math.max(0, Math.min(rr, Math.min(ww, hh) / 2))
          ctx.beginPath()
          ctx.moveTo(x + rr, y)
          ctx.arcTo(x + ww, y, x + ww, y + hh, rr)
          ctx.arcTo(x + ww, y + hh, x, y + hh, rr)
          ctx.arcTo(x, y + hh, x, y, rr)
          ctx.arcTo(x, y, x + ww, y, rr)
          ctx.closePath()
        }
        if (tb.kind === "send") {
          ctx.beginPath()
          ctx.moveTo(4, 3)
          ctx.lineTo(17, 10)
          ctx.lineTo(4, 17)
          ctx.closePath()
          ctx.fill()
        }
        if (tb.kind === "reset") {
          // circular arrow: 270° stroke with a gap at the top right and a
          // filled head at the stroke end pointing along the tangent
          var a0 = Math.PI * 0.25, a1 = Math.PI * 1.75, rr = 5.6
          ctx.beginPath()
          ctx.arc(10, 10, rr, a0, a1)
          ctx.stroke()
          var ex = 10 + rr * Math.cos(a1)
          var ey = 10 + rr * Math.sin(a1)
          var tx = -Math.sin(a1), ty = Math.cos(a1)
          var nx = Math.cos(a1), ny = Math.sin(a1)
          ctx.beginPath()
          ctx.moveTo(ex + tx * 3.4, ey + ty * 3.4)
          ctx.lineTo(ex - tx * 0.8 + nx * 2.7, ey - ty * 0.8 + ny * 2.7)
          ctx.lineTo(ex - tx * 0.8 - nx * 2.7, ey - ty * 0.8 - ny * 2.7)
          ctx.closePath()
          ctx.fill()
        }
      }
      onWidthChanged: requestPaint()
      onHeightChanged: requestPaint()
      visible: tb.kind !== "text"
    }

    Text {
      anchors.centerIn: parent
      visible: tb.kind === "text"
      text: "A"
      color: Qt.rgba(1, 1, 1, 0.92)
      font.family: root.bodyFont
      font.pixelSize: 14
      font.weight: Font.Medium
    }

    MouseArea {
      id: tmb
      anchors.fill: parent
      hoverEnabled: true
      cursorShape: Qt.PointingHandCursor
      onClicked: tb.tapped()
    }
  }

}
