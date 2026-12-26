/* OmniDL v3.1.1 — Modern Desktop WebUI Controller */

(() => {
  "use strict";

  const {
    escapeHtml,
    formatLangLabel,
    isPurePlaylistUrl,
    fmtDuration,
    parseTimestamp,
    fmtSpeed,
    fmtBytes,
    indicesToRangeSpec,
  } = window.OmniUtils;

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
    preferredSubLangs: ["en", "ar"],
    videoSelectedSubLangs: null,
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
    updatePlaylistAllSummary();
    renderVideoSubtitlesBar();
    refreshSizeEstimate();
  }

  // ------------------------------------------------------------------
  // Smart Subtitle Language Picker (Settings) & Per-Video Subtitles Bar
  // ------------------------------------------------------------------
  function renderSettingsSubLangChips() {
    const tray = $("setSubLangChips");
    if (!tray) return;
    if (!state.preferredSubLangs.length) {
      state.preferredSubLangs = ["en"];
    }
    tray.innerHTML = state.preferredSubLangs
      .map(
        (code) => `
        <span class="lang-tag">
          <span>${escapeHtml(formatLangLabel(code))}</span>
          <button type="button" class="lang-tag-remove" data-rm-sublang="${escapeHtml(code)}" title="Remove ${escapeHtml(code)}">&times;</button>
        </span>
      `
      )
      .join("");
    tray.querySelectorAll("[data-rm-sublang]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (state.preferredSubLangs.length <= 1) {
          showToast("Keep at least one preferred subtitle language", "warn");
          return;
        }
        const rm = btn.dataset.rmSublang;
        state.preferredSubLangs = state.preferredSubLangs.filter((c) => c !== rm);
        renderSettingsSubLangChips();
      });
    });
  }

  function addPreferredSubLang(rawCode) {
    const code = String(rawCode || "").trim().toLowerCase();
    if (!code) return false;
    if (!/^[a-z]{2,3}(-[a-z0-9]{2,8})*$/.test(code)) {
      showToast(`Invalid language code "${code}" (use e.g. en, ar, fr, pt-BR)`, "err");
      return false;
    }
    if (state.preferredSubLangs.includes(code)) {
      showToast(`${formatLangLabel(code)} is already added`, "info");
      return false;
    }
    state.preferredSubLangs.push(code);
    renderSettingsSubLangChips();
    return true;
  }

  function getAvailableTracksForVideo(info) {
    if (!info) return [];
    const manual = Array.isArray(info.manual_subtitles) ? info.manual_subtitles : [];
    const nativeAuto = Array.isArray(info.native_auto_subtitles) ? info.native_auto_subtitles : [];
    const allAuto = Array.isArray(info.auto_subtitles) ? info.auto_subtitles : [];
    const tracks = [];
    const seen = new Set();

    const addTrack = (code, kind) => {
      const key = String(code).toLowerCase();
      if (!key || key === "live_chat" || seen.has(key)) return;
      seen.add(key);
      tracks.push({ code, kind });
    };

    // 1. All human/manual subtitles first
    for (const c of manual) addTrack(c, "manual");
    // 2. Native original-language auto-captions
    for (const c of nativeAuto) addTrack(c, "auto");
    // 3. Any user-preferred languages that exist only as auto-translations
    for (const pref of state.preferredSubLangs) {
      const hit = allAuto.find(
        (c) => c.toLowerCase() === pref || c.toLowerCase().startsWith(`${pref}-`)
      );
      if (hit) addTrack(hit, "auto-tr");
    }
    return tracks.slice(0, 14);
  }

  function matchPreferredAgainstVideo(info) {
    const tracks = getAvailableTracksForVideo(info);
    if (!tracks.length) return [];
    const selected = [];
    for (const pref of state.preferredSubLangs) {
      const p = pref.toLowerCase();
      // Prefer manual -> native auto -> auto-translated
      const hit =
        tracks.find((t) => t.kind === "manual" && (t.code.toLowerCase() === p || t.code.toLowerCase().startsWith(`${p}-`))) ||
        tracks.find((t) => t.kind === "auto" && (t.code.toLowerCase() === p || t.code.toLowerCase() === `${p}-orig` || t.code.toLowerCase().startsWith(`${p}-`))) ||
        tracks.find((t) => t.code.toLowerCase() === p || t.code.toLowerCase().startsWith(`${p}-`));
      if (hit && !selected.includes(hit.code)) {
        selected.push(hit.code);
      }
    }
    return selected;
  }

  function renderVideoSubtitlesBar() {
    const bar = $("videoSubsBar");
    const statusEl = $("videoSubsStatus");
    const chipsEl = $("videoSubsChips");
    if (!bar) return;

    const show = state.mode === "video" && $("subsChk").checked && Boolean(state.lastInfo);
    bar.classList.toggle("hidden", !show);
    if (!show) return;

    const tracks = getAvailableTracksForVideo(state.lastInfo);
    if (!tracks.length) {
      statusEl.textContent = "No subtitles available on this video — video will download cleanly without subtitles.";
      chipsEl.innerHTML = "";
      return;
    }

    if (state.videoSelectedSubLangs === null) {
      state.videoSelectedSubLangs = new Set(matchPreferredAgainstVideo(state.lastInfo));
    }

    const activeCount = state.videoSelectedSubLangs.size;
    statusEl.textContent =
      activeCount > 0
        ? `Available subtitles on this video (${activeCount} selected):`
        : "Available subtitles on this video (none of your preferred languages matched — click any to include):";

    const kindLabel = { manual: "Manual", auto: "Auto", "auto-tr": "Auto-Trans" };
    chipsEl.innerHTML = tracks
      .map((t) => {
        const active = state.videoSelectedSubLangs.has(t.code) ? "active" : "";
        return `
          <button type="button" class="sub-track-chip ${active}" data-vsub="${escapeHtml(t.code)}">
            <span>${escapeHtml(formatLangLabel(t.code))}</span>
            <span class="sub-track-kind">${kindLabel[t.kind] || ""}</span>
          </button>
        `;
      })
      .join("");

    chipsEl.querySelectorAll("[data-vsub]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const code = btn.dataset.vsub;
        if (state.videoSelectedSubLangs.has(code)) state.videoSelectedSubLangs.delete(code);
        else state.videoSelectedSubLangs.add(code);
        renderVideoSubtitlesBar();
      });
    });
  }

  function handleNewUrl(rawUrl) {
    const url = String(rawUrl || "").trim();
    if (!url) return;

    // Close Clip & Playlist panels and clear stale per-video state for every newly pasted link
    if (state.clipEnabled) {
      state.clipEnabled = false;
      $("toggleClipBtn").classList.remove("active");
      $("clipPanel").classList.add("hidden");
    }
    state.playlistEntries = [];
    state.selectedPlaylistIndices.clear();
    clearPlaylistSearch();
    state.playlistMode = "all";
    document.querySelectorAll("[data-pl-mode]").forEach((b) => {
      b.classList.toggle("active", b.dataset.plMode === "all");
    });
    $("plAllBox").classList.remove("hidden");
    $("plRangeBox").classList.add("hidden");
    $("plPickBox").classList.add("hidden");
    $("plEntriesList").innerHTML = '<div class="muted small">Click "Load Videos" or Inspect a playlist link.</div>';
    if ($("plPickCountBadge")) $("plPickCountBadge").textContent = "0 / 0";
    updatePlaylistAllSummary();
    state.videoSelectedSubLangs = null;
    $("videoSubsBar").classList.add("hidden");
    $("previewLoadPlaylistBtn").classList.add("hidden");

    // Auto-enable Playlist immediately if the pasted URL is a pure playlist/album/channel
    const purePl = isPurePlaylistUrl(url);
    state.playlistEnabled = purePl;
    $("togglePlaylistBtn").classList.toggle("active", purePl);
    $("playlistPanel").classList.toggle("hidden", !purePl);
    updateClipAvailability();

    runInspect(url);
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

  function clearPlaylistSearch() {
    if ($("plSearchInput")) $("plSearchInput").value = "";
    if ($("plSearchClearBtn")) $("plSearchClearBtn").classList.add("hidden");
  }

  function setPlaylistMode(mode) {
    state.playlistMode = mode;
    document.querySelectorAll("[data-pl-mode]").forEach((b) => {
      b.classList.toggle("active", b.dataset.plMode === mode);
    });
    $("plAllBox").classList.toggle("hidden", mode !== "all");
    $("plRangeBox").classList.toggle("hidden", mode !== "range");
    $("plPickBox").classList.toggle("hidden", mode !== "pick");
    if (mode !== "pick") {
      clearPlaylistSearch();
    } else {
      renderPlaylistEntries();
    }
    refreshSizeEstimate();
  }

  function playlistUnit(plural = true) {
    const isAudio =
      state.mode === "audio" || Boolean(state.lastInfo && state.lastInfo.platform === "Spotify");
    if (isAudio) return plural ? "tracks" : "track";
    return plural ? "videos" : "video";
  }

  function updatePlaylistAllSummary() {
    const el = $("plAllSummaryText");
    const durBadge = $("plAllDurBadge");
    if (!el) return;
    const isAudio =
      state.mode === "audio" || Boolean(state.lastInfo && state.lastInfo.platform === "Spotify");
    const unitPlural = playlistUnit(true);
    const titleCap = isAudio ? "Tracks" : "Videos";
    if ($("plPickTabBtn")) $("plPickTabBtn").textContent = `Pick ${titleCap}`;
    if ($("plJumpPickBtn")) $("plJumpPickBtn").textContent = `Pick ${titleCap}`;
    if ($("plReloadBtn")) $("plReloadBtn").textContent = `Load ${titleCap}`;

    const count = state.playlistEntries.length || (state.lastInfo && state.lastInfo.playlist_count) || 0;
    if (count > 0) {
      const totalSec = state.playlistEntries.reduce(
        (acc, e) => acc + (e.duration_seconds ? Number(e.duration_seconds) : 0),
        0
      );
      el.textContent = `All ${count} ${unitPlural} selected`;
      if (durBadge) {
        if (totalSec > 0) {
          durBadge.textContent = `${fmtDuration(totalSec)} total`;
          durBadge.classList.remove("hidden");
        } else {
          durBadge.classList.add("hidden");
        }
      }
    } else {
      el.textContent = `All playlist ${unitPlural} selected`;
      if (durBadge) durBadge.classList.add("hidden");
    }
  }

  function syncPlaylistRange(changed = "from", commit = false) {
    const maxCount =
      state.playlistEntries.length || (state.lastInfo && state.lastInfo.playlist_count) || 0;
    const fromEl = $("plFromInput");
    const toEl = $("plToInput");
    if (!fromEl || !toEl) return;

    if (maxCount > 0) {
      fromEl.max = String(maxCount);
      toEl.max = String(maxCount);
    }

    const rawFrom = parseInt(fromEl.value, 10);
    const rawTo = parseInt(toEl.value, 10);

    // Allow temporary blank while typing unless committing (change/blur)
    if (!commit && (Number.isNaN(rawFrom) || Number.isNaN(rawTo))) {
      return;
    }

    let f = Number.isNaN(rawFrom) ? 1 : Math.max(1, rawFrom);
    let t = Number.isNaN(rawTo) ? f : Math.max(1, rawTo);

    if (maxCount > 0) {
      f = Math.min(f, maxCount);
      t = Math.min(t, maxCount);
    }

    if (changed === "from") {
      if (f > t) t = f;
    } else if (changed === "to") {
      // On commit (blur/spinner/enter) or whenever To drops below From after finishing edit
      if (commit && t < f) f = t;
      else if (!commit && t < f && String(toEl.value).length >= String(f).length) f = t;
    } else if (f > t) {
      t = f;
    }

    fromEl.value = String(f);
    toEl.value = String(t);

    const selectedCount = Math.max(1, t - f + 1);
    const unit = playlistUnit(selectedCount !== 1);
    $("plRangeHint").textContent = maxCount > 0
      ? `${selectedCount} ${unit} selected (of ${maxCount})`
      : `${selectedCount} ${unit} selected`;
    refreshSizeEstimate();
  }

  function updateClipAvailability() {
    const clipBtn = $("toggleClipBtn");
    if (!clipBtn) return;
    const url = ($("urlInput") && $("urlInput").value.trim()) || "";
    const isPlaylist =
      state.playlistEnabled ||
      Boolean(state.lastInfo && state.lastInfo.is_playlist) ||
      isPurePlaylistUrl(url);
    const isLive = Boolean(state.lastInfo && state.lastInfo.is_live);
    const shouldDisable = isPlaylist || isLive;

    clipBtn.disabled = shouldDisable;
    if (isPlaylist) {
      clipBtn.title = "Clipping is only available for a single video or audio item";
    } else if (isLive) {
      clipBtn.title = "Clipping is not available for live streams";
    } else {
      clipBtn.title = "Download a specific time section";
    }

    if (shouldDisable && state.clipEnabled) {
      state.clipEnabled = false;
      clipBtn.classList.remove("active");
      $("clipPanel").classList.add("hidden");
    }
  }

  function setPlaylistEnabled(enabled, autoProbe = true) {
    state.playlistEnabled = Boolean(enabled);
    $("togglePlaylistBtn").classList.toggle("active", state.playlistEnabled);
    $("playlistPanel").classList.toggle("hidden", !state.playlistEnabled);
    if (!state.playlistEnabled) {
      clearPlaylistSearch();
    }
    updateClipAvailability();
    updatePlaylistAllSummary();
    const url = $("urlInput").value.trim();
    if (autoProbe && url && url.includes(".") && !state.downloading) {
      runInspect(url);
    } else {
      refreshSizeEstimate();
    }
  }

  function setClipEnabled(enabled) {
    if (enabled && $("toggleClipBtn") && $("toggleClipBtn").disabled) {
      return;
    }
    state.clipEnabled = Boolean(enabled);
    $("toggleClipBtn").classList.toggle("active", state.clipEnabled);
    $("clipPanel").classList.toggle("hidden", !state.clipEnabled);
    if (state.clipEnabled && state.playlistEnabled) {
      setPlaylistEnabled(false, false);
    }
    if (state.clipEnabled) syncClipUI();
    else refreshSizeEstimate();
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
    const rawQ = $("plSearchInput").value || "";
    const q = rawQ.trim().toLowerCase();
    $("plSearchClearBtn").classList.toggle("hidden", !rawQ.length);
    const total = state.playlistEntries.length;
    if ($("plPickCountBadge")) {
      $("plPickCountBadge").textContent = `${state.selectedPlaylistIndices.size} / ${total}`;
    }
    const list = $("plEntriesList");
    if (!total) {
      list.innerHTML = '<div class="muted small">Click "Load Videos" or Inspect a playlist link.</div>';
      return;
    }
    const filtered = state.playlistEntries.filter(
      (e) => !q || e.title.toLowerCase().includes(q) || String(e.index) === q
    );
    if (!filtered.length) {
      list.innerHTML = `
        <div class="pl-empty-match">
          <span dir="auto">No videos match "${escapeHtml(rawQ.trim())}"</span>
          <button type="button" class="mini-btn" id="plEmptyClearSearchBtn">Clear search</button>
        </div>
      `;
      const btn = $("plEmptyClearSearchBtn");
      if (btn) {
        btn.addEventListener("click", () => {
          clearPlaylistSearch();
          renderPlaylistEntries();
          $("plSearchInput").focus();
        });
      }
      return;
    }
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
        if ($("plPickCountBadge")) {
          $("plPickCountBadge").textContent = `${state.selectedPlaylistIndices.size} / ${state.playlistEntries.length}`;
        }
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
    $("previewNoticeBanner").classList.add("hidden");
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
      $("previewPlatform").textContent = (res && res.platform) || "Web";
      $("previewUploader").textContent = "";
      $("previewTitle").textContent = "Inspection unavailable";
      const errText = (res && res.error) || "Could not inspect link";
      const tipText = res && res.suggestion ? ` — ${res.suggestion}` : "";
      $("previewMeta").textContent = `${errText}${tipText}`;
      $("sizeValue").textContent = "Unavailable";
      $("sizeDetail").textContent = "";
      appendLog(`[Inspect Error] ${errText}`);
      if (res && res.suggestion) appendLog(`[Tip] ${res.suggestion}`);
      return;
    }

    if (res.cookie_warning) {
      showToast(res.cookie_warning, "warn");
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
    const isAudioOnlySource = info.platform === "Spotify";
    const plText = info.is_playlist && info.playlist_count ? ` • Playlist (${info.playlist_count} items)` : "";
    const manualCount = (info.manual_subtitles || []).length;
    const subNote = manualCount
      ? ` • ${manualCount} Sub${manualCount > 1 ? "s" : ""}`
      : info.has_subtitles
        ? " • Auto Captions"
        : "";
    const baseSpec = isAudioOnlySource
      ? "Audio • Matched via YouTube Music"
      : `Resolutions: ${heights || "Standard"}`;
    $("previewMeta").textContent = `${baseSpec}${plText}${subNote}`;
    if (info.warning_note) {
      $("previewNoticePill").textContent = info.platform === "Spotify" ? "100 Limit" : "Notice";
      $("previewNoticeText").textContent = info.warning_note;
      $("previewNoticeBanner").classList.remove("hidden");
      if (!res.from_cache) {
        appendLog(`[Notice] ${info.warning_note}`);
      }
    } else {
      $("previewNoticeBanner").classList.add("hidden");
      $("previewNoticeText").textContent = "";
    }

    // Auto-switch Video vs Audio based on platform on fresh URL
    if (!res.from_cache && info.suggested_mode) {
      setMode(info.suggested_mode);
    }

    // Auto-Best quality for short social videos & Reels (< 5 minutes) when enabled in Settings
    if (
      !res.from_cache &&
      state.mode === "video" &&
      !info.is_playlist &&
      state.settings.short_video_best_quality !== false
    ) {
      if (info.is_short_video) {
        setQuality("best");
        appendLog("[Auto-Quality] Short video (<5 min) -> Best quality");
      } else if (state.settings.default_quality) {
        setQuality(state.settings.default_quality);
      }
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

    // Auto-open Playlist panel whenever the inspected link resolves to a playlist
    if (info.is_playlist) {
      state.playlistEnabled = true;
      $("togglePlaylistBtn").classList.add("active");
      $("playlistPanel").classList.remove("hidden");
      $("previewLoadPlaylistBtn").classList.add("hidden");
      if (Array.isArray(info.playlist_entries) && info.playlist_entries.length) {
        state.playlistEntries = info.playlist_entries;
        // Start Pick mode with None selected so the user picks only the items they want
        state.selectedPlaylistIndices = new Set();
        $("plFromInput").max = String(info.playlist_entries.length);
        $("plToInput").max = String(info.playlist_entries.length);
        $("plFromInput").value = "1";
        $("plToInput").value = String(Math.min(5, info.playlist_entries.length));
        syncPlaylistRange("from", true);
        renderPlaylistEntries();
      }
      updatePlaylistAllSummary();
    } else if (info.is_video_in_playlist_url && !state.playlistEnabled) {
      $("previewLoadPlaylistBtn").classList.remove("hidden");
    } else {
      $("previewLoadPlaylistBtn").classList.add("hidden");
    }

    // Refresh Clip availability & per-video smart subtitles bar
    updateClipAvailability();
    state.videoSelectedSubLangs = null;
    renderVideoSubtitlesBar();

    if (!res.from_cache) {
      appendLog(`[Inspect] ${info.platform} — ${info.title}`);
    }
    await refreshSizeEstimate();
  }

  async function refreshSizeEstimate() {
    const url = $("urlInput").value.trim();
    if (!url || !state.lastInfo || !api()) return;
    if (
      state.playlistEnabled &&
      state.playlistMode === "pick" &&
      state.playlistEntries.length > 0 &&
      state.selectedPlaylistIndices.size === 0
    ) {
      $("sizeValue").textContent = "0 selected";
      $("sizeDetail").textContent = `Pick at least 1 ${playlistUnit(false)}`;
      return;
    }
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
    const subsChecked = $("subsChk").checked;
    let effectiveSubs = subsChecked;
    let chosenSubLangs = state.preferredSubLangs;
    if (subsChecked && state.videoSelectedSubLangs !== null) {
      if (state.videoSelectedSubLangs.size > 0) {
        chosenSubLangs = [...state.videoSelectedSubLangs];
      } else {
        effectiveSubs = false;
      }
    }
    return {
      url,
      mode: state.mode,
      quality: state.quality,
      audio_format: state.audioFormat,
      audio_bitrate: state.audioBitrate,
      compat_mp4: $("compatChk").checked,
      subtitles: effectiveSubs,
      subtitle_langs: chosenSubLangs,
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

    const authCount = Number(snapshot.needs_auth_reattach_count || 0);
    const authBanner = $("queueAuthWarnBanner");
    if (authBanner) {
      authBanner.classList.toggle("hidden", authCount <= 0);
      if (authCount > 0) {
        $("queueAuthWarnText").textContent =
          `${authCount} restored queue item(s) originally used cookies.txt or an authenticated proxy (not saved on disk for security). Re-select cookies if private links fail.`;
      }
    }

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
        const errPart = e.error_message ? ` • ${e.error_message.slice(0, 80)}` : "";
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
        handleNewUrl(btn.dataset.hreuse);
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
    $("setShortBestQuality").checked = s.short_video_best_quality !== false;
    $("setAudioFmt").value = s.default_audio_format || "mp3";
    $("setAudioBitrate").value = String(s.default_audio_bitrate ?? "192");
    $("setEmbedMeta").checked = s.embed_metadata !== false;
    $("setDefaultSubs").checked = Boolean(s.default_subtitles);
    if ($("setSponsorBlock")) $("setSponsorBlock").value = s.sponsorblock || "";
    $("subsChk").checked = Boolean(s.default_subtitles);
    state.preferredSubLangs =
      Array.isArray(s.default_subtitle_langs) && s.default_subtitle_langs.length
        ? s.default_subtitle_langs.map((c) => String(c).trim().toLowerCase()).filter(Boolean)
        : ["en", "ar"];
    renderSettingsSubLangChips();
    state.videoSelectedSubLangs = null;
    renderVideoSubtitlesBar();
    $("setFragments").value = String(s.concurrent_fragments || 4);
    $("setRateLimit").value = s.default_rate_limit || "";
    $("setProxy").value = s.default_proxy || "";
    $("setAutoUpdate").checked = Boolean(s.auto_update_engine);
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
        $("progressStatus").textContent = r.warning_message
          ? r.warning_message
          : `Done${countNote} in ${r.elapsed_seconds}s: ${r.title || r.url}`;
        $("progressStats").textContent = "";
        state.lastSavedFiles = r.output_files || [];
        if (state.lastSavedFiles.length) {
          $("doneQuickActions").classList.remove("hidden");
          for (const p of state.lastSavedFiles.slice(0, 8)) appendLog(`[Saved] ${p}`);
        }
        if (r.warning_message) {
          appendLog(`[Warning] ${r.warning_message}`);
          for (const missed of (r.failed_items || []).slice(0, 20)) {
            appendLog(`[Missing Track] ${missed}`);
          }
          showToast(r.warning_message, "warn");
        } else {
          showToast(`Saved ${r.title || "media"}`, "ok");
        }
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
      if (data.result && data.result.warning_message) {
        appendLog(`[Warning] ${data.result.warning_message}`);
        showToast(data.result.warning_message, "warn");
      }
      return;
    }
    if (name === "weekly_update_result") {
      hydrateAppInfo(data.app_info);
      if (data.engine && data.engine.updated) {
        showToast(data.engine.message, "ok");
      } else if (data.engine && data.engine.update_available) {
        const msg = `yt-dlp v${data.engine.latest_version} is available (open System -> Check & Update Now).`;
        $("updateBanner").classList.remove("hidden");
        $("updateBannerText").textContent = msg;
        showToast(msg, "info");
      }
      if (data.app && data.app.update_available) {
        const msg = `New OmniDL v${data.app.latest_version} available on GitHub!`;
        $("updateBanner").classList.remove("hidden");
        $("updateBannerText").textContent = msg;
        if (data.app.release_url) {
          $("updateBannerLinkBtn").classList.remove("hidden");
          $("updateBannerLinkBtn").onclick = () => api().open_external_url(data.app.release_url);
        }
        showToast(msg, "warn");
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
        state.videoSelectedSubLangs = null;
        setClipEnabled(false);
        setPlaylistEnabled(false, false);
        updateClipAvailability();
        $("videoSubsBar").classList.add("hidden");
        $("previewNoticeBanner").classList.add("hidden");
        $("previewLoadPlaylistBtn").classList.add("hidden");
        $("previewCard").classList.add("hidden");
        $("emptyPreviewState").classList.remove("hidden");
      }
    });
    $("urlInput").addEventListener("paste", () => {
      clearTimeout(state.inspectTimer);
      state.inspectTimer = setTimeout(() => {
        const pasted = $("urlInput").value.trim();
        if (pasted) handleNewUrl(pasted);
      }, 80);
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
      state.videoSelectedSubLangs = null;
      setClipEnabled(false);
      setPlaylistEnabled(false, false);
      $("videoSubsBar").classList.add("hidden");
      $("previewNoticeBanner").classList.add("hidden");
      $("previewLoadPlaylistBtn").classList.add("hidden");
      $("previewCard").classList.add("hidden");
      $("emptyPreviewState").classList.remove("hidden");
    });

    // Global Paste Anywhere on Download View (blocked when Confirm Modal is open)
    document.addEventListener("paste", (e) => {
      if (state.activeTab !== "download") return;
      if ($("modalOverlay") && !$("modalOverlay").classList.contains("hidden")) return;
      const tag = (document.activeElement && document.activeElement.tagName) || "";
      if (tag === "INPUT" || tag === "TEXTAREA") return;
      const text = (e.clipboardData && e.clipboardData.getData("text")) || "";
      if (text.trim() && text.includes(".")) {
        $("urlInput").value = text.trim();
        $("clearUrlBtn").classList.remove("hidden");
        handleNewUrl(text.trim());
      }
    });

    $("pasteBtn").addEventListener("click", async () => {
      try {
        const text = (await navigator.clipboard.readText()).trim();
        if (text) {
          $("urlInput").value = text;
          $("clearUrlBtn").classList.remove("hidden");
          handleNewUrl(text);
        }
      } catch {
        $("urlInput").focus();
        showToast("Press Ctrl+V to paste link", "info");
      }
    });
    $("inspectBtn").addEventListener("click", () => runInspect(undefined, true));
    $("previewLoadPlaylistBtn").addEventListener("click", () => setPlaylistEnabled(true, true));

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
    $("subsChk").addEventListener("change", renderVideoSubtitlesBar);

    // Cookies selector + Netscape validation + Auto Re-Inspect
    $("cookiesSelect").addEventListener("change", async (e) => {
      if (e.target.value === "file") {
        const res = await api().browse_cookies_file();
        if (res && res.ok && res.path) {
          state.cookiesFile = res.path;
          const name = res.path.split(/[\\/]/).pop();
          $("cookieFileLabel").textContent = name;
          $("cookieSecurityRow").classList.remove("hidden");
          appendLog(`[Cookies] Selected file: ${name}`);
          if ($("urlInput").value.trim()) runInspect(undefined, true);
        } else {
          if (res && res.warning) {
            showToast(res.warning, "err");
            appendLog(`[Cookies Error] ${res.warning}`);
          }
          state.cookiesFile = null;
          e.target.value = "none";
          $("cookieSecurityRow").classList.add("hidden");
        }
      } else {
        state.cookiesFile = null;
        $("deleteCookiesChk").checked = false;
        $("cookieSecurityRow").classList.add("hidden");
        if ($("urlInput").value.trim()) runInspect(undefined, true);
      }
    });
    $("clearCookiesFileBtn").addEventListener("click", () => {
      state.cookiesFile = null;
      $("cookiesSelect").value = "none";
      $("deleteCookiesChk").checked = false;
      $("cookieSecurityRow").classList.add("hidden");
      if ($("urlInput").value.trim()) runInspect(undefined, true);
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
    $("togglePlaylistBtn").addEventListener("click", () => {
      const url = $("urlInput").value.trim();
      const purePl =
        isPurePlaylistUrl(url) || Boolean(state.lastInfo && state.lastInfo.is_pure_playlist_url);
      if (state.playlistEnabled && purePl) {
        showToast("This link is a playlist — choose All, Range, or Pick Videos", "info");
        return;
      }
      setPlaylistEnabled(!state.playlistEnabled);
    });
    document.querySelectorAll("[data-pl-mode]").forEach((btn) => {
      btn.addEventListener("click", () => setPlaylistMode(btn.dataset.plMode));
    });
    document.querySelectorAll("[data-pl-jump]").forEach((btn) => {
      btn.addEventListener("click", () => setPlaylistMode(btn.dataset.plJump));
    });
    $("plFromInput").addEventListener("input", () => syncPlaylistRange("from", false));
    $("plFromInput").addEventListener("change", () => syncPlaylistRange("from", true));
    $("plToInput").addEventListener("input", () => syncPlaylistRange("to", false));
    $("plToInput").addEventListener("change", () => syncPlaylistRange("to", true));
    $("plSearchInput").addEventListener("input", renderPlaylistEntries);
    $("plSearchInput").addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        clearPlaylistSearch();
        renderPlaylistEntries();
      }
    });
    $("plSearchClearBtn").addEventListener("click", () => {
      clearPlaylistSearch();
      renderPlaylistEntries();
      $("plSearchInput").focus();
    });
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
    $("plReloadBtn").addEventListener("click", () => {
      clearPlaylistSearch();
      runInspect(undefined, true);
    });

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
      if (state.playlistEnabled && state.playlistMode === "range") {
        syncPlaylistRange("from", true);
      }
      if (
        state.playlistEnabled &&
        state.playlistMode === "pick" &&
        state.playlistEntries.length > 0 &&
        state.selectedPlaylistIndices.size === 0
      ) {
        showToast("Select at least one video from the playlist first", "warn");
        return;
      }
      const payload = buildPayloadFromUI();
      if (!payload.url) { showToast("Paste a URL first", "warn"); return; }
      clearPlaylistSearch();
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
      if (state.playlistEnabled && state.playlistMode === "range") {
        syncPlaylistRange("from", true);
      }
      if (
        state.playlistEnabled &&
        state.playlistMode === "pick" &&
        state.playlistEntries.length > 0 &&
        state.selectedPlaylistIndices.size === 0
      ) {
        showToast("Select at least one video from the playlist first", "warn");
        return;
      }
      const payload = buildPayloadFromUI();
      if (!payload.url) { showToast("Paste a URL first", "warn"); return; }
      clearPlaylistSearch();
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
    $("setSubLangQuickSelect").addEventListener("change", () => {
      const val = $("setSubLangQuickSelect").value;
      if (val) {
        addPreferredSubLang(val);
        $("setSubLangQuickSelect").value = "";
      }
    });
    $("setSubLangAddBtn").addEventListener("click", () => {
      if (addPreferredSubLang($("setSubLangCustomInput").value)) {
        $("setSubLangCustomInput").value = "";
      }
    });
    $("setSubLangCustomInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        if (addPreferredSubLang($("setSubLangCustomInput").value)) {
          $("setSubLangCustomInput").value = "";
        }
      }
    });
    $("saveSettingsBtn").addEventListener("click", async () => {
      const patch = {
        theme: $("setTheme").value,
        palette: state.palette,
        organize_by_platform: $("setByPlatform").checked,
        compat_mp4: $("setCompatMp4").checked,
        default_quality: $("setQuality").value,
        short_video_best_quality: $("setShortBestQuality").checked,
        default_audio_format: $("setAudioFmt").value,
        default_audio_bitrate: $("setAudioBitrate").value,
        embed_metadata: $("setEmbedMeta").checked,
        default_subtitles: $("setDefaultSubs").checked,
        sponsorblock: ($("setSponsorBlock") && $("setSponsorBlock").value) || null,
        default_subtitle_langs: [...state.preferredSubLangs],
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
