/* OmniDL v3.5 — Shared UI State, Bridge Wrapper, Toasts, Modals & Navigation */

window.OmniApp = (() => {
  "use strict";

  const state = {
    theme: "dark",
    mode: "video",
    quality: "best",
    autoBestApplied: false,
    audioFormat: "mp3",
    audioBitrate: "192",
    imageFormat: "original",
    cookiesFile: null,
    playlistEnabled: false,
    playlistMode: "all",
    playlistEntries: [],
    selectedPlaylistIndices: new Set(),
    clipEnabled: false,
    clipDuration: 600,
    preferredSubLangs: ["en", "ar"],
    videoSelectedSubLangs: null,
    lastInfo: null,
    lastInspectUrl: "",
    inspectSeq: 0,
    estimateSeq: 0,
    historySeq: 0,
    userOverrodeMode: false,
    downloading: false,
    queueRunning: false,
    lastSavedFiles: [],
    logs: [],
    histStatus: "",
    histSearchTimer: null,
    inspectTimer: null,
    activeTab: "download",
    settings: {},
  };

  const $ = (id) => document.getElementById(id);

  function api() {
    return window.pywebview && window.pywebview.api;
  }

  function showToast(message, kind = "info") {
    const container = $("toastContainer");
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = message;
    el.style.cursor = "pointer";
    el.title = "Click to dismiss";
    const durationMs = kind === "warn" || kind === "err" ? 6000 : 3200;
    const timer = setTimeout(() => el.remove(), durationMs);
    el.addEventListener("click", () => {
      clearTimeout(timer);
      el.remove();
    });
    container.appendChild(el);
  }

  function appendLog(line) {
    state.logs.push(line);
    if (state.logs.length > 400) state.logs.shift();
    $("activityLog").textContent = state.logs.join("\n");
    $("activityLog").scrollTop = $("activityLog").scrollHeight;
    $("logCountBadge").textContent = `(${state.logs.length})`;
  }

  function showConfirm(title, body, confirmLabel = "Confirm") {
    return new Promise((resolve) => {
      const overlay = $("modalOverlay");
      const prevFocus = document.activeElement;
      const cancelBtn = $("modalCancelBtn");
      const confirmBtn = $("modalConfirmBtn");
      $("modalTitle").textContent = title;
      $("modalBody").textContent = body;
      confirmBtn.textContent = confirmLabel;
      overlay.classList.remove("hidden");
      cancelBtn.focus();

      const focusables = [cancelBtn, confirmBtn];
      const onKeyDown = (e) => {
        if (e.key === "Escape") {
          e.preventDefault();
          cleanup(false);
          return;
        }
        if (e.key === "Tab") {
          const idx = focusables.indexOf(document.activeElement);
          if (e.shiftKey) {
            e.preventDefault();
            focusables[(idx <= 0 ? focusables.length : idx) - 1].focus();
          } else {
            e.preventDefault();
            focusables[(idx + 1) % focusables.length].focus();
          }
        }
      };
      const onBackdrop = (e) => {
        if (e.target === overlay) cleanup(false);
      };
      const cleanup = (ans) => {
        overlay.classList.add("hidden");
        confirmBtn.onclick = null;
        cancelBtn.onclick = null;
        overlay.removeEventListener("click", onBackdrop);
        document.removeEventListener("keydown", onKeyDown);
        if (prevFocus && typeof prevFocus.focus === "function") {
          prevFocus.focus();
        }
        resolve(ans);
      };

      confirmBtn.onclick = () => cleanup(true);
      cancelBtn.onclick = () => cleanup(false);
      overlay.addEventListener("click", onBackdrop);
      document.addEventListener("keydown", onKeyDown);
    });
  }

  function applyTheme(theme) {
    state.theme = theme === "light" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", state.theme);
    $("themeIconSun").classList.toggle("hidden", state.theme !== "dark");
    $("themeIconMoon").classList.toggle("hidden", state.theme === "dark");
    if ($("setTheme")) $("setTheme").value = state.theme;
  }

  function switchTab(tab) {
    state.activeTab = tab;
    document.querySelectorAll(".nav-item").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === tab);
    });
    document.querySelectorAll(".view").forEach((v) => {
      v.classList.toggle("active", v.id === `view-${tab}`);
    });
    if (tab === "history" && window.OmniApp.loadHistory) window.OmniApp.loadHistory();
    if (tab === "queue" && window.OmniApp.loadQueue) window.OmniApp.loadQueue();
    if (tab === "system" && window.OmniApp.loadDiagnostics) window.OmniApp.loadDiagnostics();
  }

  return {
    state,
    $,
    api,
    showToast,
    appendLog,
    showConfirm,
    applyTheme,
    switchTab,
  };
})();
