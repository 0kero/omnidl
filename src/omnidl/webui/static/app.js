/* OmniDL v3.0.0 — Modern Desktop WebUI Controller */

(() => {
  "use strict";

  const state = {
    theme: "dark",
    palette: "indigo",
    mode: "video",
    quality: "best",
    audioFormat: "mp3",
    audioBitrate: "192",
    cookiesFile: null,
    playlistEnabled: false,
    playlistMode: "all",
    playlistEntries: [],
    selectedPlaylistIndices: new Set(),
    clipEnabled: false,
    clipDuration: 600,
    lastInfo: null,
    lastInspectUrl: "",
    inspectSeq: 0,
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

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function fmtDuration(sec) {
    if (sec === null || sec === undefined || Number.isNaN(Number(sec))) return "—";
    const total = Math.max(0, Math.round(Number(sec)));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    return h > 0
      ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`
      : `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  }

  function parseTimestamp(str) {
    const cleaned = String(str || "").trim();
    if (/^\d+(\.\d+)?$/.test(cleaned)) return Math.round(Number(cleaned));
    const parts = cleaned.split(":").map((p) => Number(p));
    if (parts.some(Number.isNaN)) return null;
    if (parts.length === 2) return Math.round(parts[0] * 60 + parts[1]);
    if (parts.length === 3) return Math.round(parts[0] * 3600 + parts[1] * 60 + parts[2]);
    return null;
  }

  function fmtSpeed(bps) {
    if (!bps || bps <= 0) return "";
    let v = bps;
    for (const u of ["B/s", "KB/s", "MB/s", "GB/s"]) {
      if (v < 1024) return `${v.toFixed(1)} ${u}`;
      v /= 1024;
    }
    return `${v.toFixed(1)} TB/s`;
  }

  function fmtBytes(bytes) {
    if (!bytes || bytes <= 0) return "—";
    let v = bytes;
    for (const u of ["B", "KB", "MB", "GB"]) {
      if (v < 1024) return `${v.toFixed(1)} ${u}`;
      v /= 1024;
    }
    return `${v.toFixed(2)} TB`;
  }

  function showToast(message, kind = "info") {
    const container = $("toastContainer");
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = message;
    container.appendChild(el);
    setTimeout(() => el.remove(), 3200);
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
      $("modalTitle").textContent = title;
      $("modalBody").textContent = body;
      $("modalConfirmBtn").textContent = confirmLabel;
      overlay.classList.remove("hidden");

      const onKeyDown = (e) => {
        if (e.key === "Escape") {
          e.preventDefault();
          cleanup(false);
        }
      };
      const onBackdrop = (e) => {
        if (e.target === overlay) cleanup(false);
      };
      const cleanup = (ans) => {
        overlay.classList.add("hidden");
        $("modalConfirmBtn").onclick = null;
        $("modalCancelBtn").onclick = null;
        overlay.removeEventListener("click", onBackdrop);
        document.removeEventListener("keydown", onKeyDown);
        resolve(ans);
      };

      $("modalConfirmBtn").onclick = () => cleanup(true);
      $("modalCancelBtn").onclick = () => cleanup(false);
      overlay.addEventListener("click", onBackdrop);
      document.addEventListener("keydown", onKeyDown);
    });
  }

  // ------------------------------------------------------------------
  // Theme & Navigation
  // ------------------------------------------------------------------
  function applyTheme(theme) {
    state.theme = theme === "light" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", state.theme);
    $("themeIconSun").classList.toggle("hidden", state.theme !== "dark");
    $("themeIconMoon").classList.toggle("hidden", state.theme === "dark");
    if ($("setTheme")) $("setTheme").value = state.theme;
  }

  function applyPalette(palette) {
    const valid = ["indigo", "nordic", "sage", "onyx"];
    state.palette = valid.includes(palette) ? palette : "indigo";
    document.documentElement.setAttribute("data-palette", state.palette);
    document.querySelectorAll("[data-palette-pick]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.palettePick === state.palette);
    });
  }

  function switchTab(tab) {
    state.activeTab = tab;
    document.querySelectorAll(".nav-item").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === tab);
    });
    document.querySelectorAll(".view").forEach((v) => {
      v.classList.toggle("active", v.id === `view-${tab}`);
    });
    if (tab === "history") loadHistory();
    if (tab === "queue") loadQueue();
    if (tab === "system") loadDiagnostics();
  }

  // ------------------------------------------------------------------
  // Download Mode, Quality, Clip & Playlist Controls
  // ------------------------------------------------------------------
  function setMode(mode) {
    state.mode = mode === "audio" ? "audio" : "video";
    $("modeVideoBtn").classList.toggle("active", state.mode === "video");
    $("modeAudioBtn").classList.toggle("active", state.mode === "audio");
    $("param1Label").textContent = state.mode === "video" ? "Max Video Quality" : "Audio Format";
    $("qualityChips").classList.toggle("hidden", state.mode !== "video");
    $("audioFormatChips").classList.toggle("hidden", state.mode === "video");
    $("bitrateRow").classList.toggle("hidden", state.mode === "video");
    $("compatWrap").classList.toggle("hidden", state.mode !== "video");
    $("subsWrap").classList.toggle("hidden", state.mode !== "video");
    refreshSizeEstimate();
  }

  function setQuality(q) {
    state.quality = q;
    document.querySelectorAll("#qualityChips .chip").forEach((c) => {
      c.classList.toggle("active", c.dataset.quality === q);
    });
    refreshSizeEstimate();
  }

  function setAudioFormat(fmt) {
    state.audioFormat = fmt;
    document.querySelectorAll("#audioFormatChips .chip").forEach((c) => {
      c.classList.toggle("active", c.dataset.audiofmt === fmt);
    });
    refreshSizeEstimate();
  }

  function setAudioBitrate(br) {
    state.audioBitrate = String(br);
    document.querySelectorAll("#bitrateRow .chip").forEach((c) => {
      c.classList.toggle("active", c.dataset.bitrate === state.audioBitrate);
    });
    refreshSizeEstimate();
  }

  function getClipSpec() {
    if (!state.clipEnabled) return null;
    const s = Number($("clipStartSlider").value);
    const e = Number($("clipEndSlider").value);
    if (e <= s) return null;
    return `${s}-${e}`;
  }

  function syncClipUI() {
    const maxD = Math.max(10, Math.round(state.clipDuration || 600));
    $("clipStartSlider").max = String(maxD - 1);
    $("clipEndSlider").max = String(maxD);
    let s = Math.max(0, Math.min(maxD - 1, Number($("clipStartSlider").value)));
    let e = Math.max(s + 1, Math.min(maxD, Number($("clipEndSlider").value)));
    $("clipStartSlider").value = String(s);
    $("clipEndSlider").value = String(e);
    $("clipStartText").value = fmtDuration(s);
    $("clipEndText").value = fmtDuration(e);
    $("clipSummaryBadge").textContent = `(${fmtDuration(s)} → ${fmtDuration(e)} • ${e - s}s)`;
    refreshSizeEstimate();
  }

  function setPlaylistEnabled(enabled, autoProbe = true) {
    state.playlistEnabled = Boolean(enabled);
    $("togglePlaylistBtn").classList.toggle("active", state.playlistEnabled);
    $("playlistPanel").classList.toggle("hidden", !state.playlistEnabled);
    if (state.playlistEnabled && state.clipEnabled) {
      setClipEnabled(false);
    }
    const url = $("urlInput").value.trim();
    if (autoProbe && url && url.includes(".") && !state.downloading) {
      runInspect(url);
    } else {
      refreshSizeEstimate();
    }
  }

  function setClipEnabled(enabled) {
    state.clipEnabled = Boolean(enabled);
    $("toggleClipBtn").classList.toggle("active", state.clipEnabled);
    $("clipPanel").classList.toggle("hidden", !state.clipEnabled);
    if (state.clipEnabled && state.playlistEnabled) {
      setPlaylistEnabled(false, false);
    }
    if (state.clipEnabled) syncClipUI();
    else refreshSizeEstimate();
  }

  function indicesToRangeSpec(indices) {
    const sorted = [...new Set(indices)].filter((n) => n >= 1).sort((a, b) => a - b);
    if (!sorted.length) return "";
    const parts = [];
    let start = sorted[0], prev = sorted[0];
    for (let i = 1; i < sorted.length; i++) {
      if (sorted[i] === prev + 1) {
        prev = sorted[i];
      } else {
        parts.push(start === prev ? `${start}` : `${start}-${prev}`);
        start = prev = sorted[i];
      }
    }
    parts.push(start === prev ? `${start}` : `${start}-${prev}`);
    return parts.join(",");
  }

  function getPlaylistItemsSpec() {
    if (!state.playlistEnabled) return null;
    if (state.playlistMode === "all") return null;
    if (state.playlistMode === "range") {
      const f = Math.max(1, parseInt($("plFromInput").value, 10) || 1);
      const t = Math.max(f, parseInt($("plToInput").value, 10) || f);
      return `${f}-${t}`;
    }
    const spec = indicesToRangeSpec([...state.selectedPlaylistIndices]);
    return spec || null;
  }

  function renderPlaylistEntries() {
    const q = ($("plSearchInput").value || "").trim().toLowerCase();
    const list = $("plEntriesList");
    if (!state.playlistEntries.length) {
      list.innerHTML = '<div class="muted small">Click "Load Videos" or Inspect a playlist link.</div>';
      return;
    }
    const filtered = state.playlistEntries.filter(
      (e) => !q || e.title.toLowerCase().includes(q) || String(e.index) === q
    );
    list.innerHTML = filtered
      .map((e) => {
        const checked = state.selectedPlaylistIndices.has(e.index) ? "checked" : "";
        const dur = e.duration_seconds ? ` (${fmtDuration(e.duration_seconds)})` : "";
        return `
          <label class="pl-entry-item">
            <input type="checkbox" data-pl-idx="${e.index}" ${checked} />
            <span dir="auto">${String(e.index).padStart(2, "0")}. ${escapeHtml(e.title)}${dur}</span>
          </label>
        `;
      })
      .join("");
    list.querySelectorAll("input[data-pl-idx]").forEach((cb) => {
      cb.addEventListener("change", () => {
        const idx = Number(cb.dataset.plIdx);
        if (cb.checked) state.selectedPlaylistIndices.add(idx);
        else state.selectedPlaylistIndices.delete(idx);
        refreshSizeEstimate();
      });
    });
  }

  // ------------------------------------------------------------------
  // Inspect & Live Size Estimation
  // ------------------------------------------------------------------
  async function runInspect(rawUrl, forceRefresh = false) {
    const url = (rawUrl ?? $("urlInput").value).trim();
    if (!url || !api()) return;

    const seq = ++state.inspectSeq;

    $("emptyPreviewState").classList.add("hidden");
    $("previewCard").classList.remove("hidden");
    $("previewTitle").textContent = "Inspecting link...";
    $("previewMeta").textContent = "Fetching metadata & available formats";
    $("sizeValue").textContent = "...";
    $("sizeDetail").textContent = "";

    const cookieChoice = $("cookiesSelect").value;
    const cookiesBrowser = !["none", "file"].includes(cookieChoice) ? cookieChoice : null;
    const cookiesFile = cookieChoice === "file" ? state.cookiesFile : null;

    const res = await api().inspect_url(
      url,
      state.playlistEnabled,
      cookiesBrowser,
      cookiesFile,
      Boolean(forceRefresh)
    );
    if (seq !== state.inspectSeq) return;

    if (!res || !res.ok) {
      $("previewTitle").textContent = "Inspection unavailable";
      $("previewMeta").textContent = (res && res.error) || "Could not inspect link";
      $("sizeValue").textContent = "Unavailable";
      $("sizeDetail").textContent = "";
      appendLog(`[Inspect Error] ${(res && res.error) || "Unknown error"}`);
      return;
    }

    const info = res.info;
    state.lastInfo = info;
    state.lastInspectUrl = url;

    $("previewPlatform").textContent = info.platform || "Web";
    $("previewUploader").textContent = info.uploader || "";
    $("previewTitle").textContent = info.title || url;
    $("previewDurBadge").textContent = info.is_live ? "LIVE" : fmtDuration(info.duration_seconds);

    const thumbImg = $("previewThumbImg");
    const thumbFb = $("previewThumbFallback");
    if (info.thumbnail_url) {
      thumbImg.src = info.thumbnail_url;
      thumbImg.onload = () => {
        thumbImg.classList.remove("hidden");
        thumbFb.classList.add("hidden");
      };
      thumbImg.onerror = () => {
        thumbImg.classList.add("hidden");
        thumbFb.classList.remove("hidden");
      };
    } else {
      thumbImg.classList.add("hidden");
      thumbFb.classList.remove("hidden");
    }

    const heights = (info.video_heights || []).slice(0, 6).map((h) => `${h}p`).join(", ");
    const plText = info.is_playlist && info.playlist_count ? ` • Playlist (${info.playlist_count} items)` : "";
    $("previewMeta").textContent = `Resolutions: ${heights || "Standard"}${plText}`;

    // Auto-switch Video vs Audio based on platform on fresh URL
    if (!res.from_cache && info.suggested_mode) {
      setMode(info.suggested_mode);
    }

    if (info.duration_seconds && info.duration_seconds > 1 && !info.is_playlist) {
      const dur = Math.max(10, Math.round(info.duration_seconds));
      state.clipDuration = dur;
      // Set slider .max BEFORE .value so videos > 10 minutes are never clamped to 600s!
      $("clipStartSlider").max = String(dur - 1);
      $("clipEndSlider").max = String(dur);
      $("clipStartSlider").value = "0";
      $("clipEndSlider").value = String(dur);
      if (state.clipEnabled) syncClipUI();
    }

    if (info.is_playlist && Array.isArray(info.playlist_entries) && info.playlist_entries.length) {
      state.playlistEntries = info.playlist_entries;
      state.selectedPlaylistIndices = new Set(info.playlist_entries.map((e) => e.index));
      $("plToInput").max = String(info.playlist_entries.length);
      $("plToInput").value = String(Math.min(5, info.playlist_entries.length));
      $("plRangeHint").textContent = `of ${info.playlist_entries.length} videos`;
      renderPlaylistEntries();
    } else if (info.is_pure_playlist_url && !state.playlistEnabled) {
      setPlaylistEnabled(true, false);
    }

    if (!res.from_cache) {
      appendLog(`[Inspect] ${info.platform} — ${info.title}`);
    }
    await refreshSizeEstimate();
  }

  async function refreshSizeEstimate() {
    const url = $("urlInput").value.trim();
    if (!url || !state.lastInfo || !api()) return;
    const res = await api().estimate_size(
      url,
      state.playlistEnabled,
      state.mode,
      state.quality,
      state.audioFormat,
      state.audioBitrate,
      $("compatChk").checked,
      getClipSpec(),
      getPlaylistItemsSpec()
    );
    if (res && res.ok) {
      $("sizeValue").textContent = res.label || "—";
      $("sizeDetail").textContent = res.detail || "";
    }
  }

  function buildPayloadFromUI() {
    const url = $("urlInput").value.trim();
    const cookieChoice = $("cookiesSelect").value;
    const cookiesBrowser = !["none", "file"].includes(cookieChoice) ? cookieChoice : null;
    const cookiesFile = cookieChoice === "file" ? state.cookiesFile : null;
    return {
      url,
      mode: state.mode,
      quality: state.quality,
      audio_format: state.audioFormat,
      audio_bitrate: state.audioBitrate,
      compat_mp4: $("compatChk").checked,
      subtitles: $("subsChk").checked,
      organize_by_platform: $("byPlatformChk").checked,
      output_dir: $("saveToInput").value.trim(),
      allow_playlist: state.playlistEnabled,
      playlist_items: getPlaylistItemsSpec(),
      playlist_subfolder: $("plSubfolderChk").checked,
      clip: getClipSpec(),
      cookies_from_browser: cookiesBrowser,
      cookies_file: cookiesFile,
      auto_delete_cookies_file: cookiesFile ? $("deleteCookiesChk").checked : false,
    };
  }

  function setBusy(busy) {
    state.downloading = busy;
    $("downloadBtn").disabled = busy;
    $("cancelBtn").disabled = !busy;
  }

  // ------------------------------------------------------------------
  // Queue Rendering & Actions
  // ------------------------------------------------------------------
  function renderQueue(snapshot) {
    const items = (snapshot && snapshot.items) || [];
    state.queueRunning = Boolean(snapshot && snapshot.running);
    $("navQueueBadge").textContent = String(snapshot.pending_count ?? 0);
    $("queueStartBtn").disabled = state.queueRunning || (snapshot.pending_count ?? 0) === 0;
    $("queueStopBtn").disabled = !state.queueRunning;

    const container = $("queueList");
    if (!items.length) {
      container.innerHTML = '<div class="empty-list">Queue is empty. Add links from the Download tab or paste multiple URLs above.</div>';
      return;
    }

    const pillClass = {
      completed: "ok",
      running: "accent",
      pending: "accent",
      skipped: "warn",
      cancelled: "warn",
      failed: "err",
    };

    container.innerHTML = items
      .map((it, idx) => {
        const cls = pillClass[it.status] || "accent";
        const pct = it.status === "running" && it.progress_percent ? ` (${it.progress_percent}%)` : "";
        const disabled = it.status === "running" ? "disabled" : "";
        return `
          <div class="item-card" data-qid="${escapeHtml(it.item_id)}">
            <div class="item-main">
              <div class="item-title" dir="auto">${idx + 1}. ${escapeHtml(it.title)}</div>
              <div class="item-meta" data-qmsg="${escapeHtml(it.item_id)}">
                ${escapeHtml(it.platform)} &bull; ${escapeHtml(it.mode === "audio" ? it.audio_format.toUpperCase() : it.quality)} &bull; ${escapeHtml(it.progress_message)}${pct}
              </div>
            </div>
            <div class="item-actions">
              <span class="pill ${cls}">${escapeHtml(it.status.toUpperCase())}</span>
              <button class="mini-btn" data-qmove="-1" data-id="${escapeHtml(it.item_id)}" ${disabled} title="Move Up">&uarr;</button>
              <button class="mini-btn" data-qmove="1" data-id="${escapeHtml(it.item_id)}" ${disabled} title="Move Down">&darr;</button>
              <button class="mini-btn danger-mini" data-qdel="${escapeHtml(it.item_id)}" ${disabled} title="Remove">&times;</button>
            </div>
          </div>
        `;
      })
      .join("");

    container.querySelectorAll("[data-qmove]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const res = await api().queue_move(btn.dataset.id, Number(btn.dataset.qmove));
        if (res) renderQueue(res);
      });
    });
    container.querySelectorAll("[data-qdel]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const res = await api().queue_remove(btn.dataset.qdel);
        if (res) renderQueue(res);
      });
    });
  }

  async function loadQueue() {
    if (!api()) return;
    const res = await api().queue_list();
    if (res && res.ok) renderQueue(res);
  }

  // ------------------------------------------------------------------
  // History Rendering & Actions
  // ------------------------------------------------------------------
  function renderHistory(items, totalCount) {
    if (typeof totalCount === "number") {
      $("navHistoryBadge").textContent = String(totalCount);
    }
    const container = $("historyList");
    if (!items || !items.length) {
      container.innerHTML = '<div class="empty-list">No download history records found.</div>';
      return;
    }

    const pillClass = { completed: "ok", skipped: "warn", cancelled: "warn", failed: "err" };
    container.innerHTML = items
      .map((e) => {
        const cls = pillClass[e.status] || "accent";
        const sizeStr = fmtBytes(e.total_size_bytes);
        const errPart = e.status === "failed" && e.error_message ? ` • ${e.error_message.slice(0, 60)}` : "";
        const hasFile = Boolean(e.first_existing_file);
        return `
          <div class="item-card">
            <div class="item-main">
              <div class="item-title" dir="auto">${escapeHtml(e.title)}</div>
              <div class="item-meta">
                ${escapeHtml(e.created_at)} &bull; ${escapeHtml(e.platform)} &bull; ${escapeHtml(e.format_summary)} &bull; ${sizeStr}${escapeHtml(errPart)}
              </div>
            </div>
            <div class="item-actions">
              <span class="pill ${cls}">${escapeHtml(e.status.toUpperCase())}</span>
              ${hasFile ? `<button class="mini-btn primary-mini" data-hopen="${escapeHtml(e.first_existing_file)}">Open</button>` : ""}
              ${hasFile ? `<button class="mini-btn" data-hfolder="${escapeHtml(e.first_existing_file)}">Folder</button>` : ""}
              <button class="mini-btn" data-hreuse="${escapeHtml(e.url)}">Reuse</button>
              <button class="mini-btn danger-mini" data-hdel="${e.id}" title="Delete record">&times;</button>
            </div>
          </div>
        `;
      })
      .join("");

    container.querySelectorAll("[data-hopen]").forEach((btn) => {
      btn.addEventListener("click", () => api().open_path(btn.dataset.hopen, false));
    });
    container.querySelectorAll("[data-hfolder]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const p = btn.dataset.hfolder;
        const idx = Math.max(p.lastIndexOf("\\"), p.lastIndexOf("/"));
        api().open_path(idx > 0 ? p.slice(0, idx) : p, true);
      });
    });
    container.querySelectorAll("[data-hreuse]").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("urlInput").value = btn.dataset.hreuse;
        $("clearUrlBtn").classList.remove("hidden");
        switchTab("download");
        runInspect(btn.dataset.hreuse);
      });
    });
    container.querySelectorAll("[data-hdel]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const res = await api().history_delete(Number(btn.dataset.hdel));
        if (res && res.ok) {
          showToast("Removed 1 history record", "info");
          loadHistory();
        }
      });
    });
  }

  async function loadHistory() {
    if (!api()) return;
    const search = $("historySearchInput").value.trim();
    const res = await api().history_list(80, search || null, state.histStatus || null);
    if (res && res.ok) renderHistory(res.items, res.total_count);
  }

  // ------------------------------------------------------------------
  // Settings & Diagnostics
  // ------------------------------------------------------------------
  function hydrateSettings(s) {
    state.settings = s || {};
    applyTheme(s.theme || "dark");
    applyPalette(s.palette || "indigo");
    $("saveToInput").value = s.output_dir || "";
    $("setOutputDirText").textContent = s.output_dir || "";
    $("byPlatformChk").checked = Boolean(s.organize_by_platform);
    $("setByPlatform").checked = Boolean(s.organize_by_platform);
    $("compatChk").checked = s.compat_mp4 !== false;
    $("setCompatMp4").checked = s.compat_mp4 !== false;
    setQuality(s.default_quality || "best");
    setAudioFormat(s.default_audio_format || "mp3");
    setAudioBitrate(s.default_audio_bitrate || "192");
    setMode(s.default_mode || "video");
    $("setQuality").value = s.default_quality || "best";
    $("setAudioFmt").value = s.default_audio_format || "mp3";
    $("setAudioBitrate").value = String(s.default_audio_bitrate ?? "192");
    $("setEmbedMeta").checked = s.embed_metadata !== false;
    $("setSubLangs").value = Array.isArray(s.default_subtitle_langs)
      ? s.default_subtitle_langs.join(", ")
      : "en, en-orig, ar";
    $("setFragments").value = String(s.concurrent_fragments || 4);
    $("setRateLimit").value = s.default_rate_limit || "";
    $("setProxy").value = s.default_proxy || "";
    $("setAutoUpdate").checked = s.auto_update_engine !== false;
    $("setCheckAppUpdates").checked = s.check_app_updates !== false;
    if (s.cookies_from_browser) {
      $("cookiesSelect").value = s.cookies_from_browser;
    } else if (!state.cookiesFile) {
      $("cookiesSelect").value = "none";
    }
  }

  function hydrateAppInfo(app) {
    if (!app) return;
    $("brandVersion").textContent = `v${app.version}`;
    $("ytdlpVersionText").textContent = `v${app.ytdlp_version}`;
    const ff = $("ffmpegStatusPill");
    if (app.ffmpeg_available) {
      ff.textContent = "Ready";
      ff.className = "dot-status ok";
    } else {
      ff.textContent = "Auto-Fetch";
      ff.className = "dot-status warn";
    }
  }

  async function loadDiagnostics() {
    if (!api()) return;
    const res = await api().get_diagnostics(false);
    if (!res || !res.ok) return;
    hydrateAppInfo(res.app);
    const grid = $("diagnosticsGrid");
    const statusMap = { ok: "ok", warn: "warn", missing: "err" };
    grid.innerHTML = (res.diagnostics.checks || [])
      .map(
        (c) => `
        <div class="diag-card">
          <div class="item-main">
            <div class="item-title">${escapeHtml(c.name)}</div>
            <div class="item-meta">${escapeHtml(c.detail)}</div>
            ${c.fix_hint ? `<div class="small warn-text">${escapeHtml(c.fix_hint)}</div>` : ""}
          </div>
          <span class="pill ${statusMap[c.status] || "accent"}">${escapeHtml(c.status.toUpperCase())}</span>
        </div>
      `
      )
      .join("");
  }

  async function runUpdateCheck(manual = true) {
    if (!api()) return;
    $("sidebarUpdateBtn").disabled = true;
    $("sidebarUpdateLabel").textContent = "Checking...";
    $("sysCheckUpdatesBtn").disabled = true;
    const res = await api().check_updates(true);
    $("sidebarUpdateBtn").disabled = false;
    $("sidebarUpdateLabel").textContent = "Check Updates";
    $("sysCheckUpdatesBtn").disabled = false;

    if (!res || !res.ok) {
      if (manual) showToast((res && res.error) || "Update check failed", "err");
      return;
    }
    hydrateAppInfo(res.app_info);
    const eng = res.engine || {};
    const app = res.app || {};

    if (eng.message) appendLog(`[Update] ${eng.message}`);
    if (app.update_available && app.release_url) {
      const msg = `New OmniDL v${app.latest_version} is available on GitHub!`;
      $("updateBanner").classList.remove("hidden");
      $("updateBannerText").textContent = msg;
      $("updateBannerLinkBtn").classList.remove("hidden");
      $("updateBannerLinkBtn").onclick = () => api().open_external_url(app.release_url);
      showToast(msg, "warn");
    } else if (manual) {
      showToast(eng.message || "Everything is up to date!", eng.success ? "ok" : "err");
    }
  }

  // ------------------------------------------------------------------
  // Python -> JS Live Event Receiver
  // ------------------------------------------------------------------
  window.__omnidlEvent = (name, data) => {
    if (name === "log") {
      appendLog(data.message || "");
      return;
    }
    if (name === "download_progress") {
      if (data.percent !== null && data.percent !== undefined) {
        $("progressFill").style.width = `${Math.max(0, Math.min(100, data.percent))}%`;
      }
      const speed = fmtSpeed(data.speed_bytes_per_sec);
      const eta = data.eta_seconds ? `ETA ${Math.round(data.eta_seconds)}s` : "";
      const pct = data.percent !== null && data.percent !== undefined ? `${data.percent}%` : "";
      $("progressStatus").textContent = data.filename || data.message || "Downloading...";
      $("progressStats").textContent = [pct, speed, eta].filter(Boolean).join(" • ");
      return;
    }
    if (name === "download_done") {
      setBusy(false);
      hydrateAppInfo(data.app);
      if (data.history) renderHistory(data.history, data.history_count);

      if (data.cookies_deleted) {
        state.cookiesFile = null;
        $("cookiesSelect").value = "none";
        $("deleteCookiesChk").checked = false;
        $("cookieSecurityRow").classList.add("hidden");
        showToast("cookies.txt deleted automatically for security", "warn");
      }

      const r = data.result;
      if (r.success) {
        $("progressFill").style.width = "100%";
        const countNote = r.output_files.length > 1 ? ` (${r.output_files.length} files)` : "";
        $("progressStatus").textContent = `Done${countNote} in ${r.elapsed_seconds}s: ${r.title || r.url}`;
        $("progressStats").textContent = "";
        state.lastSavedFiles = r.output_files || [];
        if (state.lastSavedFiles.length) {
          $("doneQuickActions").classList.remove("hidden");
          for (const p of state.lastSavedFiles.slice(0, 8)) appendLog(`[Saved] ${p}`);
        }
        showToast(`Saved ${r.title || "media"}`, "ok");
      } else if (r.error_category === "cancelled") {
        $("progressFill").style.width = "0%";
        $("progressStatus").textContent = "Download cancelled (partial files cleaned up).";
        $("progressStats").textContent = "";
        $("doneQuickActions").classList.add("hidden");
        appendLog("[Cancelled] Download stopped and partial files removed.");
        showToast("Download cancelled", "warn");
      } else {
        $("progressFill").style.width = "0%";
        $("progressStatus").textContent = `Failed: ${r.error_message || "Error"}`;
        $("progressStats").textContent = "";
        $("doneQuickActions").classList.add("hidden");
        appendLog(`[Failed] ${r.error_message}`);
        if (r.suggestion) appendLog(`[Tip] ${r.suggestion}`);
        showToast(r.error_message || "Download failed", "err");
      }
      return;
    }
    if (name === "queue_changed" || name === "queue_idle") {
      renderQueue(data);
      if (name === "queue_idle") showToast("Queue finished", "ok");
      return;
    }
    if (name === "queue_progress") {
      const el = document.querySelector(`[data-qmsg="${CSS.escape(data.item_id)}"]`);
      if (el) {
        const pct = data.percent !== null && data.percent !== undefined ? ` (${data.percent}%)` : "";
        el.textContent = `${data.message || "Downloading..."}${pct}`;
      }
      return;
    }
    if (name === "queue_item_finished") {
      if (data.history) renderHistory(data.history, data.history_count);
      return;
    }
    if (name === "weekly_update_result") {
      hydrateAppInfo(data.app_info);
      if (data.engine && data.engine.updated) showToast(data.engine.message, "ok");
      if (data.app && data.app.update_available) {
        showToast(`New OmniDL v${data.app.latest_version} available on GitHub!`, "warn");
      }
    }
  };

  // ------------------------------------------------------------------
  // Event Bindings & Bootstrap
  // ------------------------------------------------------------------
  function bindEvents() {
    document.querySelectorAll(".nav-item").forEach((b) => {
      b.addEventListener("click", () => switchTab(b.dataset.tab));
    });

    $("themeToggleBtn").addEventListener("click", async () => {
      const next = state.theme === "dark" ? "light" : "dark";
      applyTheme(next);
      if (api()) await api().set_theme(next);
    });

    // URL input & Auto-Inspect on paste
    $("urlInput").addEventListener("input", () => {
      const val = $("urlInput").value.trim();
      $("clearUrlBtn").classList.toggle("hidden", !val);
      if (!val) {
        state.inspectSeq += 1;
        state.lastInfo = null;
        $("previewCard").classList.add("hidden");
        $("emptyPreviewState").classList.remove("hidden");
      }
    });
    $("urlInput").addEventListener("paste", () => {
      clearTimeout(state.inspectTimer);
      state.inspectTimer = setTimeout(() => runInspect(), 120);
    });
    $("urlInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        runInspect(undefined, true);
      }
    });
    $("clearUrlBtn").addEventListener("click", () => {
      state.inspectSeq += 1;
      $("urlInput").value = "";
      $("clearUrlBtn").classList.add("hidden");
      state.lastInfo = null;
      $("previewCard").classList.add("hidden");
      $("emptyPreviewState").classList.remove("hidden");
    });

    // Global Paste Anywhere on Download View (Refinement #6!)
    document.addEventListener("paste", (e) => {
      if (state.activeTab !== "download") return;
      const tag = (document.activeElement && document.activeElement.tagName) || "";
      if (tag === "INPUT" || tag === "TEXTAREA") return;
      const text = (e.clipboardData && e.clipboardData.getData("text")) || "";
      if (text.trim() && text.includes(".")) {
        $("urlInput").value = text.trim();
        $("clearUrlBtn").classList.remove("hidden");
        runInspect(text.trim());
      }
    });

    $("pasteBtn").addEventListener("click", async () => {
      try {
        const text = (await navigator.clipboard.readText()).trim();
        if (text) {
          $("urlInput").value = text;
          $("clearUrlBtn").classList.remove("hidden");
          runInspect(text);
        }
      } catch {
        $("urlInput").focus();
        showToast("Press Ctrl+V to paste link", "info");
      }
    });
    $("inspectBtn").addEventListener("click", () => runInspect(undefined, true));

    // Mode, Quality, Format, Bitrate Chips
    $("modeVideoBtn").addEventListener("click", () => setMode("video"));
    $("modeAudioBtn").addEventListener("click", () => setMode("audio"));
    document.querySelectorAll("#qualityChips .chip").forEach((c) => {
      c.addEventListener("click", () => setQuality(c.dataset.quality));
    });
    document.querySelectorAll("#audioFormatChips .chip").forEach((c) => {
      c.addEventListener("click", () => setAudioFormat(c.dataset.audiofmt));
    });
    document.querySelectorAll("#bitrateRow .chip").forEach((c) => {
      c.addEventListener("click", () => setAudioBitrate(c.dataset.bitrate));
    });
    $("compatChk").addEventListener("change", refreshSizeEstimate);

    // Cookies selector + security auto-delete
    $("cookiesSelect").addEventListener("change", async (e) => {
      if (e.target.value === "file") {
        const res = await api().browse_cookies_file();
        if (res && res.ok && res.path) {
          state.cookiesFile = res.path;
          const name = res.path.split(/[\\/]/).pop();
          $("cookieFileLabel").textContent = name;
          $("cookieSecurityRow").classList.remove("hidden");
          appendLog(`[Cookies] Selected file: ${name}`);
        } else {
          state.cookiesFile = null;
          e.target.value = "none";
          $("cookieSecurityRow").classList.add("hidden");
        }
      } else {
        state.cookiesFile = null;
        $("deleteCookiesChk").checked = false;
        $("cookieSecurityRow").classList.add("hidden");
      }
    });
    $("clearCookiesFileBtn").addEventListener("click", () => {
      state.cookiesFile = null;
      $("cookiesSelect").value = "none";
      $("deleteCookiesChk").checked = false;
      $("cookieSecurityRow").classList.add("hidden");
    });

    // Clip Panel
    $("toggleClipBtn").addEventListener("click", () => setClipEnabled(!state.clipEnabled));
    $("clipStartSlider").addEventListener("input", syncClipUI);
    $("clipEndSlider").addEventListener("input", syncClipUI);
    $("clipStartText").addEventListener("change", () => {
      const sec = parseTimestamp($("clipStartText").value);
      if (sec !== null) { $("clipStartSlider").value = String(sec); syncClipUI(); }
    });
    $("clipEndText").addEventListener("change", () => {
      const sec = parseTimestamp($("clipEndText").value);
      if (sec !== null) { $("clipEndSlider").value = String(sec); syncClipUI(); }
    });
    document.querySelectorAll("[data-clip-step]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const [which, deltaStr] = btn.dataset.clipStep.split(":");
        const el = which === "start" ? $("clipStartSlider") : $("clipEndSlider");
        el.value = String(Number(el.value) + Number(deltaStr));
        syncClipUI();
      });
    });
    document.querySelectorAll("[data-clip-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const d = Math.max(10, state.clipDuration);
        const p = btn.dataset.clipPreset;
        if (p === "first30") { $("clipStartSlider").value = "0"; $("clipEndSlider").value = String(Math.min(30, d)); }
        else if (p === "first60") { $("clipStartSlider").value = "0"; $("clipEndSlider").value = String(Math.min(60, d)); }
        else if (p === "last30") { $("clipStartSlider").value = String(Math.max(0, d - 30)); $("clipEndSlider").value = String(d); }
        else { $("clipStartSlider").value = "0"; $("clipEndSlider").value = String(d); }
        syncClipUI();
      });
    });

    // Playlist Panel
    $("togglePlaylistBtn").addEventListener("click", () => setPlaylistEnabled(!state.playlistEnabled));
    document.querySelectorAll("[data-pl-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.playlistMode = btn.dataset.plMode;
        document.querySelectorAll("[data-pl-mode]").forEach((b) => b.classList.toggle("active", b === btn));
        $("plRangeBox").classList.toggle("hidden", state.playlistMode !== "range");
        $("plPickBox").classList.toggle("hidden", state.playlistMode !== "pick");
        refreshSizeEstimate();
      });
    });
    $("plFromInput").addEventListener("input", refreshSizeEstimate);
    $("plToInput").addEventListener("input", refreshSizeEstimate);
    $("plSearchInput").addEventListener("input", renderPlaylistEntries);
    $("plSelectAllBtn").addEventListener("click", () => {
      state.selectedPlaylistIndices = new Set(state.playlistEntries.map((e) => e.index));
      renderPlaylistEntries();
      refreshSizeEstimate();
    });
    $("plSelectNoneBtn").addEventListener("click", () => {
      state.selectedPlaylistIndices.clear();
      renderPlaylistEntries();
      refreshSizeEstimate();
    });
    $("plReloadBtn").addEventListener("click", () => runInspect(undefined, true));

    // Save To & Folder Open
    $("browseFolderBtn").addEventListener("click", async () => {
      const res = await api().browse_folder($("saveToInput").value);
      if (res && res.ok && res.path) {
        $("saveToInput").value = res.path;
        $("setOutputDirText").textContent = res.path;
      }
    });
    $("openFolderBtn").addEventListener("click", () => api().open_path($("saveToInput").value, true));
    $("doneOpenFileBtn").addEventListener("click", () => {
      if (state.lastSavedFiles.length) api().open_path(state.lastSavedFiles[0], false);
    });
    $("doneOpenFolderBtn").addEventListener("click", () => {
      if (state.lastSavedFiles.length) {
        const p = state.lastSavedFiles[0];
        const idx = Math.max(p.lastIndexOf("\\"), p.lastIndexOf("/"));
        api().open_path(idx > 0 ? p.slice(0, idx) : $("saveToInput").value, true);
      } else {
        api().open_path($("saveToInput").value, true);
      }
    });

    // Primary Download / Queue / Cancel
    $("downloadBtn").addEventListener("click", async () => {
      const payload = buildPayloadFromUI();
      if (!payload.url) { showToast("Paste a URL first", "warn"); return; }
      $("doneQuickActions").classList.add("hidden");
      $("progressFill").style.width = "0%";
      $("progressStatus").textContent = "Starting download...";
      $("progressStats").textContent = "";
      setBusy(true);
      const res = await api().start_download(payload);
      if (!res || !res.ok) {
        setBusy(false);
        $("progressStatus").textContent = (res && res.error) || "Could not start download";
        showToast((res && res.error) || "Error starting download", "err");
      }
    });
    $("cancelBtn").addEventListener("click", () => api().cancel_download());
    $("addToQueueBtn").addEventListener("click", async () => {
      const payload = buildPayloadFromUI();
      if (!payload.url) { showToast("Paste a URL first", "warn"); return; }
      const title = state.lastInfo ? state.lastInfo.title : "";
      const res = await api().queue_add(payload, title);
      if (res && res.ok) {
        renderQueue(res);
        showToast(`Added to queue (${res.pending_count} pending)`, "ok");
      } else {
        showToast((res && res.error) || "Could not add to queue", "err");
      }
    });

    // Collapsible Activity Log
    $("toggleLogBtn").addEventListener("click", () => {
      const hidden = $("activityLog").classList.toggle("hidden");
      $("logChevron").innerHTML = hidden ? "&#9656;" : "&#9662;";
      $("copyLogBtn").classList.toggle("hidden", hidden);
      $("clearLogBtn").classList.toggle("hidden", hidden);
    });
    $("copyLogBtn").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(state.logs.join("\n"));
        showToast("Log copied to clipboard", "ok");
      } catch {
        showToast("Could not copy log", "err");
      }
    });
    $("clearLogBtn").addEventListener("click", () => {
      state.logs = [];
      $("activityLog").textContent = "";
      $("logCountBadge").textContent = "(0)";
    });

    // Queue Buttons
    $("bulkAddBtn").addEventListener("click", async () => {
      const raw = $("bulkQueueInput").value;
      const res = await api().queue_add_bulk(raw, buildPayloadFromUI());
      if (res && res.ok) {
        $("bulkQueueInput").value = "";
        renderQueue(res);
        const rej = Array.isArray(res.rejected) ? res.rejected : [];
        if (rej.length > 0) {
          for (const item of rej) {
            appendLog(`[Queue Rejected] ${item.url} — ${item.error}`);
          }
          showToast(
            `Added ${res.added_count} link(s); ${rej.length} skipped (see Activity Log)`,
            "warn"
          );
        } else {
          showToast(`Added ${res.added_count} link(s) to queue`, "ok");
        }
      } else {
        showToast((res && res.error) || "No valid URLs", "warn");
      }
    });
    $("queueStartBtn").addEventListener("click", async () => {
      const res = await api().queue_start();
      if (res && res.ok) renderQueue(res);
      else showToast((res && res.error) || "Cannot start queue", "warn");
    });
    $("queueStopBtn").addEventListener("click", async () => {
      const res = await api().queue_stop();
      if (res) renderQueue(res);
    });
    $("queueRetryBtn").addEventListener("click", async () => {
      const res = await api().queue_retry_failed();
      if (res) { renderQueue(res); showToast(`Re-queued ${res.retried} item(s)`, "info"); }
    });
    $("queueClearDoneBtn").addEventListener("click", async () => {
      const res = await api().queue_clear_finished();
      if (res) renderQueue(res);
    });
    $("queueClearAllBtn").addEventListener("click", async () => {
      const ok = await showConfirm("Clear Queue", "Remove all pending and finished items from the queue?", "Clear Queue");
      if (!ok) return;
      const res = await api().queue_clear_all();
      if (res) renderQueue(res);
    });

    // History Controls (180ms debounced search + export + confirmed clear)
    $("historySearchInput").addEventListener("input", () => {
      clearTimeout(state.histSearchTimer);
      state.histSearchTimer = setTimeout(loadHistory, 180);
    });
    document.querySelectorAll("[data-hist-status]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.histStatus = btn.dataset.histStatus;
        document.querySelectorAll("[data-hist-status]").forEach((b) => b.classList.toggle("active", b === btn));
        loadHistory();
      });
    });
    $("exportJsonBtn").addEventListener("click", async () => {
      const res = await api().export_history_dialog("json");
      if (res && res.ok) showToast(`Exported ${res.count} record(s) to JSON`, "ok");
    });
    $("exportCsvBtn").addEventListener("click", async () => {
      const res = await api().export_history_dialog("csv");
      if (res && res.ok) showToast(`Exported ${res.count} record(s) to CSV`, "ok");
    });
    $("clearHistoryBtn").addEventListener("click", async () => {
      const ok = await showConfirm(
        "Clear Download History",
        "Delete all recorded download history?\n\n(Your downloaded media files on disk will NOT be deleted.)",
        "Clear History"
      );
      if (!ok) return;
      const res = await api().history_clear();
      if (res && res.ok) {
        renderHistory([], 0);
        showToast("Cleared all download history", "info");
      }
    });

    // Settings Controls (Instant palette & theme preview)
    document.querySelectorAll("[data-palette-pick]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const nextPal = btn.dataset.palettePick;
        applyPalette(nextPal);
        if (nextPal === "onyx" && state.theme !== "dark") {
          applyTheme("dark");
          if (api()) await api().set_theme("dark");
        }
        if (api()) await api().set_palette(nextPal);
      });
    });
    $("setTheme").addEventListener("change", async () => {
      applyTheme($("setTheme").value);
      if (api()) await api().set_theme($("setTheme").value);
    });
    $("setBrowseOutputBtn").addEventListener("click", async () => {
      const res = await api().browse_folder($("saveToInput").value);
      if (res && res.ok && res.path) {
        $("saveToInput").value = res.path;
        $("setOutputDirText").textContent = res.path;
      }
    });
    $("saveSettingsBtn").addEventListener("click", async () => {
      const patch = {
        theme: $("setTheme").value,
        palette: state.palette,
        organize_by_platform: $("setByPlatform").checked,
        compat_mp4: $("setCompatMp4").checked,
        default_quality: $("setQuality").value,
        default_audio_format: $("setAudioFmt").value,
        default_audio_bitrate: $("setAudioBitrate").value,
        embed_metadata: $("setEmbedMeta").checked,
        default_subtitle_langs: $("setSubLangs").value,
        concurrent_fragments: Math.max(1, Math.min(16, parseInt($("setFragments").value, 10) || 4)),
        default_rate_limit: $("setRateLimit").value.trim() || null,
        default_proxy: $("setProxy").value.trim() || null,
        auto_update_engine: $("setAutoUpdate").checked,
        check_app_updates: $("setCheckAppUpdates").checked,
      };
      const res = await api().update_settings(patch);
      if (res && res.ok) {
        hydrateSettings(res.settings);
        showToast("Settings saved", "ok");
      } else {
        showToast((res && res.error) || "Failed to save settings", "err");
      }
    });
    $("resetSettingsBtn").addEventListener("click", async () => {
      const ok = await showConfirm("Reset Settings", "Restore all OmniDL settings back to their default values?", "Reset");
      if (!ok) return;
      const res = await api().reset_settings();
      if (res && res.ok) {
        hydrateSettings(res.settings);
        showToast("Settings reset to defaults", "info");
      }
    });

    // System & Update Buttons
    $("sidebarUpdateBtn").addEventListener("click", () => runUpdateCheck(true));
    $("sysCheckUpdatesBtn").addEventListener("click", () => runUpdateCheck(true));
    $("sysRefreshDiagBtn").addEventListener("click", loadDiagnostics);
    $("sysOpenLogBtn").addEventListener("click", () => api().open_log_file());
  }

  let initialized = false;

  async function init() {
    if (initialized) return;
    initialized = true;
    bindEvents();
    if (!api()) return;
    const boot = await api().get_bootstrap();
    if (!boot || !boot.ok) return;
    hydrateAppInfo(boot.app);
    hydrateSettings(boot.settings);
    renderQueue(boot.queue);
    renderHistory(boot.history, boot.history_count);
    setBusy(Boolean(boot.downloading));
  }

  window.addEventListener("pywebviewready", init);
  if (window.pywebview && window.pywebview.api) {
    init();
  }
})();
