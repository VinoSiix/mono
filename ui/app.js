(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const hud = $("hud");
  const site = $("site");
  const empty = $("empty");
  const eyebrow = $("eyebrow");
  const primary = $("primary");
  const secondary = $("secondary");
  const secondaryTextEl = $("secondaryText");
  const targetChip = $("targetChip");
  const retryBtn = $("retryBtn");
  const targetChipText = $("targetChipText");
  const picker = $("picker");
  const pickerSite = $("pickerSite");
  const pickerList = $("pickerList");
  const pickerClose = $("pickerClose");
  const pickerAuto = $("pickerAuto");
  const timer = $("timer");
  const typebar = $("typebar");
  const typeInput = $("typeInput");
  const typeBtn = $("typeBtn");
  const ternBtn = $("ternBtn");
  const reloadBtn = $("reloadBtn");
  const historyBtn = $("historyBtn");
  const historyPanel = $("history");
  const historyList = $("historyList");
  const historySite = $("historySite");
  const historyClose = $("historyClose");
  const historyClear = $("historyClear");
  const toastEl = $("toast");
  const warnLine = $("warnLine");
  const warnTern = $("warnTern");
  const warnSite = $("warnSite");
  const offlineBadge = $("offline");
  const panelBackdrop = $("panelBackdrop");
  const srLive = $("srLive");

  let state = null;
  let fingerprint = "";
  let currentSiteUrl = "";
  let lastReloadSeq = null;
  let lastSiteSeq = null;
  let lastSeenSiteSeq = 0;
  let pendingSiteSeq = null;
  let siteReloadTimer = null;
  let siteUserNavigated = false;
  let lastSiteSrcAt = 0;
  let toastTimer = null;
  let reloadTimer = null;
  let lastAnnounced = "";
  let loadedUiVersion = "";
  let pendingUiVersion = "";
  let uiReloadTimer = null;
  let historyOpen = false;
  let historyFetchSeq = 0;
  let historyLoadedSeq = -1;
  let historyRenderKey = "";
  let historyNeedFocus = false;

  // ---------- helpers ----------
  function truncate(text, n) {
    text = String(text || "");
    return text.length > n ? text.slice(0, n - 1).trimEnd() + "…" : text;
  }

  function plain(text, max = 700) {
    let s = String(text || "");
    s = s.replace(/```[\s\S]*?```/g, (m) => m.replace(/```[a-zA-Z0-9_-]*\n?/g, "").replace(/\n/g, " "));
    s = s.replace(/[*_`#>]/g, "");
    s = s.replace(/\s+/g, " ").trim();
    if (s.length > max) s = s.slice(0, max - 1).trimEnd() + "…";
    return s;
  }

  function fmtElapsed(sec) {
    sec = Math.max(0, Number(sec) || 0);
    const m = Math.floor(sec / 60);
    const s = sec % 60;
    return `${m}:${String(s).padStart(2, "0")}`;
  }

  function hostOf(url) {
    try { return new URL(url).host; } catch { return ""; }
  }

  function targetLine(s) {
    const t = s.target;
    if (t) {
      const parts = [t.label || "Agent"];
      if (t.project) parts.push(t.project);
      return parts.join(" · ");
    }
    if (s.site && (s.site.project || s.site.title)) return s.site.project || s.site.title;
    return "matching agent";
  }

  function siteSub(s) {
    const siteInfo = s.site || {};
    return siteInfo.title || siteInfo.project || hostOf(siteInfo.url) || "your website";
  }

  function changedSummary(files) {
    if (!Array.isArray(files)) return "";
    const names = files
      .map((p) => String(p || "").split("/").pop())
      .filter(Boolean);
    if (!names.length) return "";
    if (names.length === 1) return `Changed ${truncate(names[0], 32)}`;
    const shown = names.slice(0, 2).map((n) => truncate(n, 24)).join(", ");
    const extra = names.length > 2 ? ` +${names.length - 2}` : "";
    return `Changed ${names.length} files (${shown}${extra})`;
  }

  function showToast(message) {
    if (!message) return;
    toastEl.textContent = truncate(message, 160);
    toastEl.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toastEl.hidden = true; }, 3400);
  }

  let lastMode = "";
  function setIconState(mode) {
    const next = mode || "idle";
    const changed = next !== lastMode;
    lastMode = next;
    hud.dataset.mode = next;
  }

  function syncBackdrop() {
    panelBackdrop.hidden = !(pickerOpen || historyOpen);
  }

  function announce(message) {
    if (!message || message === lastAnnounced) return;
    lastAnnounced = message;
    srLive.textContent = message;
  }

  // ---------- site iframe ----------
  // Loads we initiate happen within a moment of setSiteSrc(); a load that
  // arrives much later is the user clicking around inside the site, so we
  // stop auto-refreshing over their navigation until the next explicit reload.
  const SITE_SELF_LOAD_MS = 2000;

  site.addEventListener("load", () => {
    const src = site.src || "";
    if (currentSiteUrl && !src.startsWith("about:")) {
      site.classList.add("ready");
      if (lastSiteSrcAt && Date.now() - lastSiteSrcAt > SITE_SELF_LOAD_MS) {
        siteUserNavigated = true;
      }
    }
  });

  function setSiteSrc(url) {
    lastSiteSrcAt = Date.now();
    site.src = url;
  }

  function loadSite(url) {
    if (!url) return;
    clearTimeout(reloadTimer);
    site.classList.remove("ready");
    empty.hidden = true;
    reloadTimer = setTimeout(() => {
      setSiteSrc(url);
    }, 30);
  }

  function bumpSite(url) {
    if (!url) return;
    clearTimeout(reloadTimer);
    site.classList.remove("ready");
    // An explicit reload shows the current files, so any pending site change
    // is handled and a manual navigation flag is cleared.
    lastSiteSeq = lastSeenSiteSeq;
    pendingSiteSeq = null;
    siteUserNavigated = false;
    reloadTimer = setTimeout(() => {
      setSiteSrc("about:blank");
      reloadTimer = setTimeout(() => { setSiteSrc(url); }, 60);
    }, 140);
  }

  function maybeRefreshForSite() {
    if (pendingSiteSeq === null) return;
    if (!currentSiteUrl || siteUserNavigated) return;
    if (reloadSafe()) {
      const seq = pendingSiteSeq;
      const quiet = state && (state.mode || "idle") === "idle";
      lastSiteSeq = seq;
      pendingSiteSeq = null;
      bumpSite(currentSiteUrl);
      if (quiet) showToast("Site changed · reloaded");
      return;
    }
    if (!siteReloadTimer) {
      siteReloadTimer = setTimeout(() => {
        siteReloadTimer = null;
        maybeRefreshForSite();
      }, 400);
    }
  }

  function syncSite(s) {
    const url = (s.site && s.site.url) || "";
    if (!url) {
      if (currentSiteUrl) {
        currentSiteUrl = "";
        site.classList.remove("ready");
        site.src = "about:blank";
      }
      empty.hidden = false;
      return;
    }
    empty.hidden = true;
    const siteSeq = Number(s.site_seq) || 0;
    lastSeenSiteSeq = siteSeq;
    if (url !== currentSiteUrl) {
      currentSiteUrl = url;
      pendingSiteSeq = null;
      siteUserNavigated = false;
      lastSiteSeq = siteSeq;
      loadSite(url);
    }
    if (lastSiteSeq === null) lastSiteSeq = siteSeq;
    if (lastReloadSeq === null) {
      lastReloadSeq = s.reload_seq || 0;
    } else if ((s.reload_seq || 0) !== lastReloadSeq) {
      lastReloadSeq = s.reload_seq || 0;
      bumpSite(url);
    }
    if (siteSeq !== lastSiteSeq) {
      pendingSiteSeq = siteSeq;
      maybeRefreshForSite();
    }
  }

  // ---------- rendering ----------
  function render(s) {
    // An always-on-top Omarchy shell overlay owns the HUD when connected; the
    // viewer then shows only the site preview.
    if (s.hud_active) {
      if (pickerOpen) setPicker(false);
      if (historyOpen) setHistory(false);
      if (!typebar.hidden) setTypebar(false);
      hud.hidden = true;
      panelBackdrop.hidden = true;
      return;
    }
    hud.hidden = false;
    const mode = s.mode || "idle";
    const target = targetLine(s);
    const label = s.target && s.target.label ? s.target.label : "The agent";
    let eyebrowText = mode.toUpperCase().replace("_", " ");
    let primaryText = "";
    let secondaryText = "";
    let clamp = false;
    let subtle = false;
    let wrapSecondary = false;

    switch (mode) {
      case "idle":
        eyebrowText = "IDLE";
        primaryText = "Ready";
        secondaryText = "Type what should change — dictate with your own tool if you like.";
        subtle = true;
        break;
      case "sending": {
        const status = String(s.status || "").trim();
        eyebrowText = "SENDING";
        primaryText = status || `Sending to ${label}…`;
        secondaryText = `→ ${target} · Esc to cancel`;
        wrapSecondary = true;
        subtle = true;
        break;
      }
      case "working":
        eyebrowText = "WORKING";
        primaryText = `${label} is making the change`;
        secondaryText = s.activity
          ? `${truncate(s.activity, 72)} · ${siteSub(s)}`
          : `${siteSub(s)} · reloads when done`;
        break;
      case "needs_input":
        eyebrowText = "NEEDS YOU";
        primaryText = plain(s.reply || "The agent needs your input.", 420);
        secondaryText = "Answer in the agent window — the preview updates when it finishes";
        clamp = true;
        break;
      case "done": {
        eyebrowText = "UPDATED";
        primaryText = plain(s.reply || "Updated", 700);
        const changed = changedSummary(s.changed);
        secondaryText = `${changed ? changed + " · " : ""}Preview refreshed · type another change to keep going`;
        wrapSecondary = true;
        clamp = true;
        break;
      }
      case "error":
        eyebrowText = "COULDN'T DO THAT";
        primaryText = plain(s.error || "Something went wrong.", 420);
        secondaryText = "Type it again, or press Retry to resend the request";
        wrapSecondary = true;
        clamp = true;
        break;
      default:
        primaryText = "Ready";
        secondaryText = "";
        subtle = true;
    }

    setIconState(mode);
    eyebrow.textContent = eyebrowText;
    primary.textContent = primaryText;
    primary.classList.toggle("clamp", clamp);
    primary.classList.toggle("subtle", subtle);

    let liveMessage = "";
    switch (mode) {
      case "sending": liveMessage = `${primaryText.replace(/…$/, "")}. Press Escape to cancel.`; break;
      case "working": liveMessage = `${label} is making the change`; break;
      case "needs_input": liveMessage = "Agent needs your input"; break;
      case "done": liveMessage = `Updated: ${truncate(primaryText, 120)}`; break;
      case "error": liveMessage = `Couldn't do that: ${truncate(primaryText, 120)}`; break;
      default: liveMessage = "";
    }
    announce(liveMessage);

    // The chip stays available after a result or error so a wrong target can
    // be fixed (and Retry pressed) right away; when routing found no agent it
    // becomes a "Choose agent" picker trigger.
    const chipModes = ["idle", "done", "error"];
    const hasSite = !!(s.site && s.site.url);
    const canChoose = hasSite;
    const showChip = chipModes.includes(mode) && (!!s.target || canChoose);
    targetChip.hidden = !showChip;
    if (showChip) {
      const pinned = !!s.target && !!s.target.pinned;
      const chipLabel = s.target ? targetLine(s) : "Choose agent";
      targetChipText.textContent = chipLabel;
      targetChip.classList.toggle("pinned", pinned);
      targetChip.setAttribute(
        "aria-label",
        s.target
          ? `Target agent ${chipLabel} (${pinned ? "pinned" : "selected"}). Change target`
          : "Choose which agent handles this site",
      );
      targetChip.title = !s.target
        ? "No agent routed yet — click to choose one"
        : pinned
          ? "Pinned target — click to change"
          : "Click to choose which agent handles this site";
      // done / error keep their result or recovery detail below the chip;
      // idle keeps its status hint after the chip.
    }
    secondaryTextEl.textContent = secondaryText;
    secondaryTextEl.classList.toggle("wrap", wrapSecondary);
    if (!chipModes.includes(mode) && pickerOpen) setPicker(false);

    const showTern = !!s.target && ["sending", "working", "needs_input", "done", "error"].includes(mode);
    ternBtn.hidden = !showTern;
    ternBtn.title = `Open ${label} in its window`;

    const showTimer = ["sending", "working", "needs_input"].includes(mode);
    timer.hidden = !showTimer;
    timer.textContent = fmtElapsed(s.elapsed || 0);

    const showRetry = mode === "error" && !!(s.command && s.command.trim());
    retryBtn.hidden = !showRetry;

    const idleish = mode === "idle";
    const siteDown = idleish && !!(s.site && s.site.url) && s.site.reachable === false;
    const ternDown = idleish && s.tern_ok === false;
    warnTern.hidden = !ternDown;
    warnSite.hidden = !siteDown;
    warnLine.hidden = !(ternDown || siteDown);
  }

  // ---------- live UI updates ----------
  // The backend fingerprints the static UI files and includes ui_version in
  // every state. When it changes, reload this viewer once it is safe: no
  // half-typed request, no open picker, and no agent turn in progress.
  const UI_RELOAD_SAFE_MODES = ["idle", "done", "error"];

  function reloadSafe() {
    if (pickerOpen || historyOpen) return false;
    if (!typebar.hidden && typeInput.value.trim()) return false;
    return !state || UI_RELOAD_SAFE_MODES.includes(state.mode || "idle");
  }

  function maybeReloadForUi() {
    if (!pendingUiVersion) return;
    if (reloadSafe()) {
      clearTimeout(uiReloadTimer);
      uiReloadTimer = null;
      location.reload();
      return;
    }
    if (!uiReloadTimer) {
      uiReloadTimer = setTimeout(() => {
        uiReloadTimer = null;
        maybeReloadForUi();
      }, 400);
    }
  }

  function trackUiVersion(s) {
    const v = String(s.ui_version || "");
    if (!v) return;
    if (!loadedUiVersion) {
      loadedUiVersion = v;
      return;
    }
    if (v === loadedUiVersion) return;
    pendingUiVersion = v;
    maybeReloadForUi();
  }

  function applyState(s) {
    state = s;
    trackUiVersion(s);
    const hSeq = Number(s.history_seq) || 0;
    if (historyOpen && hSeq !== historyLoadedSeq) loadHistory();
    hud.dataset.ready = "1";
    const fp = JSON.stringify([
      s.mode, s.site, s.target, s.command, s.reply,
      s.error, s.status, s.activity, s.changed, s.elapsed, s.reload_seq,
      s.tern_ok,
    ]);
    if (fp !== fingerprint) {
      fingerprint = fp;
      render(s);
    }
    syncSite(s);
  }

  // ---------- target picker ----------
  let pickerOpen = false;
  let pickerSeq = 0;

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function shortCwd(cwd) {
    const s = String(cwd || "");
    if (!s) return "";
    return truncate(s.startsWith("/home/") ? "~" + s.slice(5) : s, 26);
  }

  function setPicker(open) {
    if (open === pickerOpen) {
      picker.hidden = !open;
      return;
    }
    if (open && historyOpen) setHistory(false);
    pickerOpen = open;
    picker.hidden = !open;
    targetChip.setAttribute("aria-expanded", open ? "true" : "false");
    if (open) {
      openPicker();
    } else {
      pickerSeq += 1;
      if (document.activeElement && picker.contains(document.activeElement)) targetChip.focus();
    }
    syncBackdrop();
  }

  function renderPicker(data) {
    pickerList.textContent = "";
    const agents = (data.agents || []).filter((a) => a.routable !== false);
    agents.sort((a, b) => {
      if (!!b.current !== !!a.current) return b.current ? 1 : -1;
      if (!!b.pinned !== !!a.pinned) return b.pinned ? 1 : -1;
      return (Number(b.score) || 0) - (Number(a.score) || 0);
    });
    if (!agents.length) {
      pickerList.appendChild(el("div", "picker-empty", "No agents are reachable right now."));
      pickerAuto.hidden = true;
      return;
    }
    for (const a of agents) {
      const btn = el("button", "picker-item");
      btn.type = "button";
      btn.id = `picker-opt-${a.pane}`;
      btn.setAttribute("role", "option");
      btn.setAttribute("aria-selected", a.current ? "true" : "false");
      if (a.current) btn.classList.add("current");
      if (a.pinned) btn.classList.add("pinned");
      btn.dataset.pane = String(a.pane);

      const main = el("span", "pi-main");
      const head = el("span", "pi-head");
      const label = a.label || "Agent";
      let title = (a.title || "").replace(/^[^A-Za-z0-9]+/, "").trim();
      if (title.toLowerCase().startsWith(label.toLowerCase() + ":")) {
        title = title.slice(label.length + 1).trim();
      }
      head.appendChild(el("span", "pi-label", label));
      head.appendChild(el("span", "pi-title", title || "Untitled agent"));
      main.appendChild(head);
      const metaParts = [];
      if (a.state) metaParts.push(String(a.state).replace("_", " "));
      const cwd = shortCwd(a.cwd);
      if (cwd) metaParts.push(cwd);
      if (typeof a.score === "number" && a.score > 0) metaParts.push(`score ${a.score}`);
      main.appendChild(el("span", "pi-meta", metaParts.join(" · ")));
      btn.appendChild(main);

      const side = el("span", "pi-side");
      if (a.current && a.pinned) side.appendChild(el("span", "pi-badge pin", "Pinned"));
      else if (a.current) side.appendChild(el("span", "pi-badge cur", "Current"));
      else if (a.pinned) side.appendChild(el("span", "pi-badge pin", "Pinned"));
      btn.appendChild(side);

      btn.addEventListener("click", () => chooseTarget(a.pane, a.label || "agent"));
      pickerList.appendChild(btn);
    }
    const current = agents.find((a) => a.current);
    pickerAuto.hidden = !(current && (current.pinned || (state && state.target && state.target.sticky)));
    const focusTarget = pickerList.querySelector(".picker-item.current") || pickerList.querySelector(".picker-item");
    if (pickerOpen && focusTarget) focusTarget.focus();
  }

  async function openPicker() {
    const seq = ++pickerSeq;
    const siteInfo = (state && state.site) || {};
    pickerSite.textContent = siteInfo.title || siteInfo.project || hostOf(siteInfo.url) || "this site";
    pickerList.textContent = "";
      pickerList.appendChild(el("div", "picker-empty", "Looking for agents…"));
    pickerAuto.hidden = true;
    try {
      const res = await fetch("/api/agents");
      if (!res.ok) throw new Error("bad status");
      const data = await res.json();
      if (seq !== pickerSeq || !pickerOpen) return;
      renderPicker(data);
    } catch {
      if (seq !== pickerSeq || !pickerOpen) return;
      pickerList.textContent = "";
      pickerList.appendChild(el("div", "picker-empty", "Couldn’t reach the shell bridge. Try again."));
    }
  }

  async function chooseTarget(pane, label) {
    try {
      const res = await post("/api/target", { pane });
      if (!res.ok || !res.data.ok) {
        showToast((res.data && res.data.error) || "Couldn't set the target");
        return;
      }
      showToast(`Pinned ${label} for this site`);
      setPicker(false);
    } catch {
      showToast("Mono is not responding");
    }
  }

  async function chooseAuto() {
    try {
      const res = await post("/api/target", { auto: true });
      if (!res.ok || !res.data.ok) {
        showToast((res.data && res.data.error) || "Couldn't reset routing");
        return;
      }
      showToast("Using automatic routing");
      setPicker(false);
    } catch {
      showToast("Mono is not responding");
    }
  }

  targetChip.addEventListener("click", () => setPicker(!pickerOpen));
  pickerClose.addEventListener("click", () => setPicker(false));
  pickerAuto.addEventListener("click", chooseAuto);
  picker.addEventListener("keydown", (e) => {
    if (!pickerOpen) return;
    const items = Array.from(pickerList.querySelectorAll(".picker-item"));
    if (!items.length) return;
    const idx = items.indexOf(document.activeElement);
    let next = -1;
    if (e.key === "ArrowDown") next = idx === -1 ? 0 : (idx + 1) % items.length;
    else if (e.key === "ArrowUp") next = idx === -1 ? items.length - 1 : (idx - 1 + items.length) % items.length;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = items.length - 1;
    if (next >= 0) {
      e.preventDefault();
      items[next].focus();
    }
  });
  document.addEventListener("mousedown", (e) => {
    if (pickerOpen && !picker.contains(e.target) && !targetChip.contains(e.target)) {
      setPicker(false);
    }
    if (historyOpen && !historyPanel.contains(e.target) && !historyBtn.contains(e.target)) {
      setHistory(false);
    }
  });

  // ---------- recent changes ----------
  function pad2(n) {
    return String(n).padStart(2, "0");
  }

  function historyTime(ts) {
    const d = new Date(ts);
    if (Number.isNaN(d.getTime())) return "";
    return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  }

  function siteLabel(info) {
    const s = info || {};
    return s.title || s.project || hostOf(s.url) || "this site";
  }

  const HISTORY_STATUS = { done: "Done", error: "Failed", running: "Working", cancelled: "Cancelled" };

  function setHistory(open) {
    if (open === historyOpen) {
      historyPanel.hidden = !open;
      return;
    }
    if (open) {
      if (pickerOpen) setPicker(false);
      if (!typebar.hidden) setTypebar(false);
    }
    historyOpen = open;
    historyPanel.hidden = !open;
    historyBtn.setAttribute("aria-expanded", open ? "true" : "false");
    syncBackdrop();
    if (open) {
      historyNeedFocus = true;
      historySite.textContent = siteLabel(state && state.site);
      loadHistory();
    } else {
      historyFetchSeq += 1;
      if (document.activeElement && historyPanel.contains(document.activeElement)) historyBtn.focus();
    }
  }

  async function loadHistory() {
    const seq = ++historyFetchSeq;
    try {
      const res = await fetch("/api/history");
      if (!res.ok) throw new Error("bad status");
      const data = await res.json();
      if (seq !== historyFetchSeq || !historyOpen) return;
      historyLoadedSeq = Number(data.seq) || 0;
      historySite.textContent = siteLabel(state && state.site);
      renderHistory(data.entries || []);
    } catch {
      if (seq !== historyFetchSeq || !historyOpen) return;
      historyRenderKey = "";
      historyList.textContent = "";
      const li = el("li", "history-empty", "Couldn’t load recent changes. Try again.");
      historyList.appendChild(li);
      historyClear.hidden = true;
      if (historyNeedFocus) {
        historyNeedFocus = false;
        historyClose.focus();
      }
    }
  }

  function firstHistoryAction() {
    return historyList.querySelector(".history-undo, .history-retry") || historyClose;
  }

  function renderHistory(entries) {
    const active = document.activeElement;
    const focusedRetry = active && active.dataset ? active.dataset.historyRetry || "" : "";
    const focusedUndo = active && active.dataset ? active.dataset.historyUndo || "" : "";
    const key = JSON.stringify(
      entries.map((e) => [e.id, e.status, e.error, e.command, e.target, e.elapsed, !!e.can_undo, !!e.undone, e.changed])
    );
    if (key === historyRenderKey) {
      if (historyNeedFocus) {
        historyNeedFocus = false;
        const first = firstHistoryAction();
        if (first) first.focus();
      }
      return;
    }
    historyRenderKey = key;
    historyList.textContent = "";
    historyClear.hidden = entries.length === 0;
    if (!entries.length) {
      historyList.appendChild(
        el("li", "history-empty", "Nothing yet — type a change to get started.")
      );
      if (historyNeedFocus) {
        historyNeedFocus = false;
        historyClose.focus();
      }
      return;
    }
    for (const e of entries) {
      const li = el("li", "history-item");
      li.dataset.historyId = e.id || "";
      const top = el("div", "history-top");
      const status = e.status === "done" ? "done"
        : e.status === "error" ? "error"
        : e.status === "cancelled" ? "cancelled"
        : "running";
      top.appendChild(el("span", `history-status ${status}`, HISTORY_STATUS[status] || "Working"));
      if (e.target) top.appendChild(el("span", "history-target", truncate(e.target, 24)));
      if (e.undone) top.appendChild(el("span", "history-undone", "Undone"));
      top.appendChild(el("span", "history-time", historyTime(e.ts)));
      if (status !== "running" && e.can_undo) {
        const undoBtn = el("button", "history-undo", "Undo");
        undoBtn.type = "button";
        undoBtn.dataset.historyUndo = e.id || "";
        undoBtn.title = "Undo this change";
        undoBtn.setAttribute("aria-label", `Undo: ${truncate(e.command || "", 70)}`);
        undoBtn.addEventListener("click", () => undoHistory(e));
        top.appendChild(undoBtn);
      }
      if (status !== "running") {
        const retry = el("button", "history-retry", "Retry");
        retry.type = "button";
        retry.dataset.historyRetry = e.id || "";
        retry.title = "Send this request again";
        retry.setAttribute("aria-label", `Retry: ${truncate(e.command || "", 70)}`);
        retry.addEventListener("click", () => retryHistory(e));
        top.appendChild(retry);
      }
      li.appendChild(top);
      li.appendChild(el("div", "history-command", e.command || ""));
      if (status === "done") {
        const changed = changedSummary(e.changed);
        if (changed) li.appendChild(el("div", "history-changed", changed));
      }
      if (status === "error" && e.error) li.appendChild(el("div", "history-error", e.error));
      historyList.appendChild(li);
    }
    if (historyNeedFocus) {
      historyNeedFocus = false;
      const first = firstHistoryAction();
      if (first) first.focus();
    } else if (focusedRetry && historyOpen) {
      const again = historyList.querySelector(`[data-history-retry="${CSS.escape(focusedRetry)}"]`);
      if (again) again.focus();
    } else if (focusedUndo && historyOpen) {
      const again = historyList.querySelector(`[data-history-undo="${CSS.escape(focusedUndo)}"]`);
      if (again) again.focus();
    }
  }

  async function undoHistory(entry) {
    const id = entry && entry.id;
    if (!id) return;
    try {
      const res = await post("/api/undo", { id });
      if (!res.ok) {
        showToast(res.data && res.data.error === "busy"
          ? "Already working on a change…"
          : (res.data && res.data.error) || "Couldn't undo that change");
        return;
      }
      setHistory(false);
    } catch {
      showToast("Mono is not responding");
    }
  }

  async function retryHistory(entry) {
    const cmd = String(entry.command || "").trim();
    if (!cmd) return;
    try {
      const res = await post("/api/command", { text: cmd });
      if (!res.ok) {
        showToast(res.data && res.data.error === "busy"
          ? "Already working on a change…"
          : (res.data && res.data.error) || "Couldn't send that");
        return;
      }
      setHistory(false);
    } catch {
      showToast("Mono is not responding");
    }
  }

  historyBtn.addEventListener("click", () => setHistory(!historyOpen));
  historyClose.addEventListener("click", () => setHistory(false));
  historyClear.addEventListener("click", async () => {
    try {
      const res = await post("/api/history/clear", {});
      if (!res.ok) {
        showToast("Couldn't clear history");
        return;
      }
      historyRenderKey = "";
      if (historyOpen) loadHistory();
    } catch {
      showToast("Mono is not responding");
    }
  });

  // ---------- network ----------
  async function post(path, payload) {
    const res = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload || {}),
    });
    let data = {};
    try { data = await res.json(); } catch {}
    return { ok: res.ok, status: res.status, data };
  }

  reloadBtn.addEventListener("click", () => {
    if (currentSiteUrl) bumpSite(currentSiteUrl);
  });

  retryBtn.addEventListener("click", async () => {
    const cmd = state && state.command ? state.command.trim() : "";
    if (!cmd) return;
    try {
      const res = await post("/api/command", { text: cmd });
      if (!res.ok) {
        showToast(res.data && res.data.error === "busy" ? "Already working on a change…" : (res.data && res.data.error) || "Couldn't send that");
      }
    } catch { showToast("Mono is not responding"); }
  });

  ternBtn.addEventListener("click", async () => {
    try {
      const res = await post("/api/focus", {});
      if (!res.ok || !res.data.ok) {
        showToast((res.data && res.data.error) || "Couldn't open that agent in Tern");
        return;
      }
      const label = state && state.target && state.target.label ? state.target.label : "Agent";
      showToast(`Opened ${label} in Tern`);
    } catch {
      showToast("Mono is not responding");
    }
  });

  function setTypebar(open, restoreFocus) {
    if (open && historyOpen) setHistory(false);
    typebar.hidden = !open;
    typeBtn.setAttribute("aria-expanded", open ? "true" : "false");
    if (open) {
      typeInput.focus();
    } else if (restoreFocus) {
      typeBtn.focus();
    }
  }

  typeBtn.addEventListener("click", () => setTypebar(typebar.hidden));

  typebar.addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = typeInput.value.trim();
    if (!text) return;
    try {
      const res = await post("/api/command", { text });
      if (!res.ok) {
        showToast(res.data && res.data.error === "busy" ? "Already working on a change…" : (res.data && res.data.error) || "Couldn't send that");
        return;
      }
      typeInput.value = "";
      setTypebar(false, true);
    } catch {
      showToast("Mono is not responding");
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (pickerOpen) {
        setPicker(false);
        return;
      }
      if (historyOpen) {
        setHistory(false);
        return;
      }
      if (!typebar.hidden) {
        setTypebar(false, true);
        return;
      }
      if (state && state.mode === "sending") {
        post("/api/cancel", {}).catch(() => {});
      }
    }
  });

  // ---------- events ----------
  let es = null;
  function connect() {
    try { if (es) es.close(); } catch {}
    es = new EventSource("/api/events");
    es.onopen = () => { offlineBadge.hidden = true; };
    es.onmessage = (ev) => {
      try { applyState(JSON.parse(ev.data)); } catch {}
    };
    es.onerror = () => { offlineBadge.hidden = false; };
  }

  fetch("/api/state")
    .then((r) => r.json())
    .then((s) => { applyState(s); offlineBadge.hidden = true; })
    .catch(() => { offlineBadge.hidden = false; })
    .finally(connect);
})();
