/* OmniDL v3.5 — Download Screen Controller, Mode Switching (Video/Audio/Image) & Bootstrap */

(() => {
  "use strict";

  const App = window.OmniApp;
  const { state, $, api, showToast, appendLog, applyTheme, switchTab } = App;
  const {
    escapeHtml,
    formatLangLabel,
    parentDir,
    isPurePlaylistUrl,
    isValidLinkOrShorthand,
    isImageFirstUrl,
    isAudioFirstUrl,
    isVideoOnlyUrl,
    fmtDuration,
    parseTimestamp,
    fmtSpeed,
  } = window.OmniUtils;

  // ------------------------------------------------------------------
  // Mode, Quality, Audio, Image & Clip Controls
  // ------------------------------------------------------------------
  function updateModeAvailability() {
    const vidBtn = $("modeVideoBtn");
    const audBtn = $("modeAudioBtn");
    const imgBtn = $("modeImageBtn");
    if (!vidBtn || !audBtn || !imgBtn) return;

    const url = ($("urlInput") && $("urlInput").value.trim()) || "";
    const info = state.lastInfo;
    const isPureImage = Boolean(info && info.media_kind === "image");
    const isVideoOrAudio =
      (!isPureImage && Boolean(info && (info.media_kind === "video" || info.media_kind === "audio"))) ||
      (Boolean(url) && !isImageFirstUrl(url) && isVideoOnlyUrl(url));

    imgBtn.disabled = isVideoOrAudio;
    imgBtn.title = isVideoOrAudio
      ? "Image mode is unavailable for video, reel, or audio links"
      : "Download photos, albums, or galleries";

    vidBtn.disabled = isPureImage;
    vidBtn.title = isPureImage ? "This link contains photos only" : "Download video";

    audBtn.disabled = isPureImage;
    audBtn.title = isPureImage ? "This link contains photos only" : "Extract audio only";

    if (isVideoOrAudio && state.mode === "image") {
      setMode(isAudioFirstUrl(url) ? "audio" : "video");
    } else if (isPureImage && state.mode !== "image") {
      setMode("image");
    }
  }

  function setMode(mode) {
    const clean = mode === "audio" ? "audio" : mode === "image" ? "image" : "video";
    state.mode = clean;
    $("modeVideoBtn").classList.toggle("active", clean === "video");
    $("modeAudioBtn").classList.toggle("active", clean === "audio");
    if ($("modeImageBtn")) $("modeImageBtn").classList.toggle("active", clean === "image");

    const labelMap = {
      video: "Max Video Quality",
      audio: "Audio Format",
      image: "Image Format",
    };
    $("param1Label").textContent = labelMap[clean];
    $("qualityChips").classList.toggle("hidden", clean !== "video");
    $("audioFormatChips").classList.toggle("hidden", clean !== "audio");
    if ($("imageFormatChips")) $("imageFormatChips").classList.toggle("hidden", clean !== "image");
    $("bitrateRow").classList.toggle("hidden", clean !== "audio");
    $("compatWrap").classList.toggle("hidden", clean !== "video");
    $("subsWrap").classList.toggle("hidden", clean !== "video");

    App.updateClipAvailability();
    App.updatePlaylistAllSummary();
    renderCompatHighResNotice();
    renderVideoSubtitlesBar();
    refreshSizeEstimate();
  }

  function renderCompatHighResNotice() {
    const banner = $("compatHighResNotice");
    if (!banner) return;
    if (state.mode !== "video" || !$("compatChk").checked) {
      banner.classList.add("hidden");
      return;
    }
    const explicitHighRes = state.quality === "2160p" || state.quality === "1440p";
    const inspectedHighRes =
      state.quality === "best" &&
      Boolean(
        state.lastInfo &&
          Array.isArray(state.lastInfo.video_heights) &&
          state.lastInfo.video_heights.some((h) => Number(h) > 1080)
      );
    banner.classList.toggle("hidden", !(explicitHighRes || inspectedHighRes));
  }

  function setQuality(q, fromAutoBest = false) {
    state.quality = q;
    state.autoBestApplied = Boolean(fromAutoBest);
    document.querySelectorAll("#qualityChips .chip").forEach((c) => {
      c.classList.toggle("active", c.dataset.quality === q);
    });
    renderCompatHighResNotice();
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

  function setImageFormat(fmt) {
    state.imageFormat = String(fmt || "original").toLowerCase();
    document.querySelectorAll("#imageFormatChips .chip").forEach((c) => {
      c.classList.toggle("active", c.dataset.imagefmt === state.imageFormat);
    });
    refreshSizeEstimate();
  }

  function getClipSpec() {
    if (!state.clipEnabled || state.mode === "image") return null;
    const s = Number($("clipStartSlider").value);
    const e = Number($("clipEndSlider").value);
    if (e <= s) return null;
    return `${s}-${e}`;
  }

  function syncClipUI() {
    const maxD = Math.max(10, Math.round(state.clipDuration || 600));
    $("clipStartSlider").max = String(maxD - 1);
    $("clipEndSlider").max = String(maxD);
    const s = Math.max(0, Math.min(maxD - 1, Number($("clipStartSlider").value)));
    const e = Math.max(s + 1, Math.min(maxD, Number($("clipEndSlider").value)));
    $("clipStartSlider").value = String(s);
    $("clipEndSlider").value = String(e);
    $("clipStartText").value = fmtDuration(s);
    $("clipEndText").value = fmtDuration(e);
    $("clipSummaryBadge").textContent = `(${fmtDuration(s)} → ${fmtDuration(e)} • ${e - s}s)`;
    refreshSizeEstimate();
  }

  function setClipEnabled(enabled) {
    if (enabled && $("toggleClipBtn") && $("toggleClipBtn").disabled) {
      return;
    }
    state.clipEnabled = Boolean(enabled);
    $("toggleClipBtn").classList.toggle("active", state.clipEnabled);
    $("clipPanel").classList.toggle("hidden", !state.clipEnabled);
    if (state.clipEnabled && state.playlistEnabled) {
      App.setPlaylistEnabled(false, false);
    }
    if (state.clipEnabled) syncClipUI();
    else refreshSizeEstimate();
  }

  // ------------------------------------------------------------------
  // Per-Video Smart Subtitles Bar
  // ------------------------------------------------------------------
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

    for (const c of manual) addTrack(c, "manual");
    for (const c of nativeAuto) addTrack(c, "auto");
    for (const pref of state.preferredSubLangs) {
      const hit = allAuto.find(
        (c) => c.toLowerCase() === pref || c.toLowerCase().startsWith(`${pref}-`)
      );
      if (hit) addTrack(hit, "auto-tr");
    }
    const baseTracks = tracks.slice(0, 18);
    if (state.videoSelectedSubLangs) {
      const baseSeen = new Set(baseTracks.map((t) => String(t.code).toLowerCase()));
      for (const chosen of state.videoSelectedSubLangs) {
        const low = String(chosen).toLowerCase();
        if (low && !baseSeen.has(low)) {
          const kind = manual.includes(chosen)
            ? "manual"
            : nativeAuto.includes(chosen)
              ? "auto"
              : "auto-tr";
          baseSeen.add(low);
          baseTracks.push({ code: chosen, kind });
        }
      }
    }
    return baseTracks;
  }

  function matchPreferredAgainstVideo(info) {
    const tracks = getAvailableTracksForVideo(info);
    if (!tracks.length) return [];
    const selected = [];
    for (const pref of state.preferredSubLangs) {
      const p = pref.toLowerCase();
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
    const autoSel = $("videoAutoSubAddSelect");
    const cookieNotice = $("autoSubCookieNotice");
    if (!bar) return;

    const show = state.mode === "video" && $("subsChk").checked && Boolean(state.lastInfo);
    bar.classList.toggle("hidden", !show);
    if (!show) {
      if (cookieNotice) cookieNotice.classList.add("hidden");
      return;
    }

    const tracks = getAvailableTracksForVideo(state.lastInfo);
    const allAuto = Array.isArray(state.lastInfo.auto_subtitles) ? state.lastInfo.auto_subtitles : [];
    if (!tracks.length && !allAuto.length) {
      statusEl.textContent = "No subtitles available on this video — video will download cleanly without subtitles.";
      chipsEl.innerHTML = "";
      if (autoSel) autoSel.classList.add("hidden");
      if (cookieNotice) cookieNotice.classList.add("hidden");
      return;
    }

    if (state.videoSelectedSubLangs === null) {
      state.videoSelectedSubLangs = new Set(matchPreferredAgainstVideo(state.lastInfo));
    }

    // Populate '+ Auto-Translate...' dropdown with remaining YouTube auto-translated languages
    if (autoSel) {
      const shownLower = new Set(tracks.map((t) => String(t.code).toLowerCase()));
      const extraAuto = allAuto.filter((c) => {
        const low = String(c).toLowerCase();
        return low && low !== "live_chat" && !shownLower.has(low);
      });
      if (extraAuto.length > 0) {
        const priority = ["ar", "en", "fr", "es", "de", "tr", "it", "pt", "ru", "ja", "ko", "zh-Hans", "hi"];
        const ordered = [
          ...priority.filter((p) => extraAuto.some((c) => c.toLowerCase() === p.toLowerCase())).map((p) => extraAuto.find((c) => c.toLowerCase() === p.toLowerCase())),
          ...extraAuto.filter((c) => !priority.some((p) => p.toLowerCase() === c.toLowerCase())),
        ];
        autoSel.innerHTML =
          '<option value="">+ Auto-Translate...</option>' +
          ordered
            .map((code) => `<option value="${escapeHtml(code)}">${escapeHtml(formatLangLabel(code))}</option>`)
            .join("");
        autoSel.classList.remove("hidden");
        autoSel.onchange = () => {
          const picked = autoSel.value;
          if (picked) {
            state.videoSelectedSubLangs.add(picked);
            autoSel.value = "";
            renderVideoSubtitlesBar();
          }
        };
      } else {
        autoSel.classList.add("hidden");
      }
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

    if (cookieNotice) {
      const hasAutoTransSelected = tracks.some(
        (t) => t.kind === "auto-tr" && state.videoSelectedSubLangs.has(t.code)
      );
      const cookieVal = ($("cookiesSelect") && $("cookiesSelect").value) || "none";
      const hasCookies =
        (cookieVal === "file" && Boolean(state.cookiesFile)) ||
        (cookieVal !== "none" && cookieVal !== "file");
      cookieNotice.classList.toggle("hidden", !(hasAutoTransSelected && !hasCookies));
    }
  }

  // ------------------------------------------------------------------
  // URL Handling, Inspect & Live Size Estimation
  // ------------------------------------------------------------------
  function handleNewUrl(rawUrl) {
    const url = String(rawUrl || "").trim();
    if (!url) return;

    if (state.clipEnabled) {
      state.clipEnabled = false;
      $("toggleClipBtn").classList.remove("active");
      $("clipPanel").classList.add("hidden");
    }
    state.playlistEntries = [];
    state.selectedPlaylistIndices.clear();
    App.clearPlaylistSearch();
    state.playlistMode = "all";
    document.querySelectorAll("[data-pl-mode]").forEach((b) => {
      b.classList.toggle("active", b.dataset.plMode === "all");
    });
    $("plAllBox").classList.remove("hidden");
    $("plRangeBox").classList.add("hidden");
    $("plPickBox").classList.add("hidden");
    $("plEntriesList").innerHTML = '<div class="muted small">Click "Load Videos" or Inspect a playlist link.</div>';
    if ($("plPickCountBadge")) $("plPickCountBadge").textContent = "0 / 0";
    App.updatePlaylistAllSummary();
    state.videoSelectedSubLangs = null;
    $("videoSubsBar").classList.add("hidden");
    $("previewLoadPlaylistBtn").classList.add("hidden");

    // Always reset mode cleanly for each newly pasted link (never stay stuck in Image mode from a prior photo)
    state.lastInfo = null;
    state.userOverrodeMode = false;
    state.clipDuration = 600;
    if (isImageFirstUrl(url)) {
      setMode("image");
    } else if (isAudioFirstUrl(url)) {
      setMode("audio");
    } else {
      setMode("video");
    }
    updateModeAvailability();
    renderCompatHighResNotice();

    const purePl = isPurePlaylistUrl(url);
    state.playlistEnabled = purePl;
    $("togglePlaylistBtn").classList.toggle("active", purePl);
    $("playlistPanel").classList.toggle("hidden", !purePl);
    App.updateClipAvailability();

    runInspect(url);
  }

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
      Boolean(forceRefresh),
      state.mode === "image"
    );
    if (seq !== state.inspectSeq) return;

    if (!res || !res.ok) {
      $("previewThumbImg").classList.add("hidden");
      $("previewThumbImg").removeAttribute("src");
      $("previewThumbFallback").classList.remove("hidden");
      $("previewDurBadge").textContent = "—";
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
    const isNewUrl = url !== state.lastInspectUrl;
    state.lastInfo = info;
    state.lastInspectUrl = url;

    $("previewPlatform").textContent = info.platform || "Web";
    $("previewUploader").textContent = info.uploader || "";
    $("previewTitle").textContent = info.title || url;

    const isImageMedia = info.media_kind === "image";
    if (isImageMedia) {
      const cnt = info.playlist_count || 1;
      $("previewDurBadge").textContent = cnt > 1 ? `${cnt} IMG` : "IMG";
    } else {
      $("previewDurBadge").textContent = info.is_live ? "LIVE" : fmtDuration(info.duration_seconds);
    }

    const thumbImg = $("previewThumbImg");
    const thumbFb = $("previewThumbFallback");
    const safeThumbUrl =
      typeof info.thumbnail_url === "string" && /^https?:\/\//i.test(info.thumbnail_url.trim())
        ? info.thumbnail_url.trim()
        : "";
    if (safeThumbUrl) {
      thumbImg.src = safeThumbUrl;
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
    const plText =
      info.is_playlist && info.playlist_count
        ? isImageMedia
          ? ` • Gallery (${info.playlist_count} photos)`
          : ` • Playlist (${info.playlist_count} items)`
        : "";
    const manualCount = (info.manual_subtitles || []).length;
    const subNote = manualCount
      ? ` • ${manualCount} Sub${manualCount > 1 ? "s" : ""}`
      : info.has_subtitles
        ? " • Auto Captions"
        : "";
    const baseSpec = isImageMedia
      ? `Image • ${info.extractor || "gallery-dl"}`
      : isAudioOnlySource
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

    // Auto-switch Video / Audio / Image only when inspecting a new URL and the user hasn't manually switched mode mid-inspect
    if (!state.userOverrodeMode && isNewUrl && info.suggested_mode) {
      setMode(info.suggested_mode);
    }
    updateModeAvailability();
    renderCompatHighResNotice();

    // Auto-Best quality for short social videos & Reels (< 5 minutes) — also applies on cached re-paste of a new URL
    if (
      (isNewUrl || !res.from_cache) &&
      state.mode === "video" &&
      !info.is_playlist &&
      state.settings.short_video_best_quality !== false
    ) {
      if (info.is_short_video) {
        setQuality("best", true);
        if (!res.from_cache) appendLog("[Auto-Quality] Short video (<5 min) -> Best quality");
      } else if (state.settings.default_quality) {
        setQuality(state.settings.default_quality, false);
      }
    }

    if (info.duration_seconds && info.duration_seconds > 1 && !info.is_playlist) {
      const dur = Math.max(10, Math.round(info.duration_seconds));
      state.clipDuration = dur;
      $("clipStartSlider").max = String(dur - 1);
      $("clipEndSlider").max = String(dur);
      $("clipStartSlider").value = "0";
      $("clipEndSlider").value = String(dur);
      if (state.clipEnabled) syncClipUI();
    } else if (!info.is_playlist) {
      state.clipDuration = 600;
      $("clipStartSlider").max = "599";
      $("clipEndSlider").max = "600";
      $("clipStartSlider").value = "0";
      $("clipEndSlider").value = "60";
      if (state.clipEnabled) syncClipUI();
    }

    if (info.is_playlist) {
      state.playlistEnabled = true;
      $("togglePlaylistBtn").classList.add("active");
      $("playlistPanel").classList.remove("hidden");
      $("previewLoadPlaylistBtn").classList.add("hidden");
      if (Array.isArray(info.playlist_entries) && info.playlist_entries.length) {
        state.playlistEntries = info.playlist_entries;
        state.selectedPlaylistIndices = new Set();
        $("plFromInput").max = String(info.playlist_entries.length);
        $("plToInput").max = String(info.playlist_entries.length);
        $("plFromInput").value = "1";
        $("plToInput").value = String(Math.min(5, info.playlist_entries.length));
        App.syncPlaylistRange("from", true);
        App.renderPlaylistEntries();
      }
      App.updatePlaylistAllSummary();
    } else if (info.is_video_in_playlist_url && !state.playlistEnabled) {
      $("previewLoadPlaylistBtn").classList.remove("hidden");
    } else {
      $("previewLoadPlaylistBtn").classList.add("hidden");
    }

    App.updateClipAvailability();
    // Preserve user-picked subtitle languages (e.g. Auto-Translate) when re-inspecting the same URL (e.g. after selecting cookies)
    if (isNewUrl || state.videoSelectedSubLangs === null) {
      state.videoSelectedSubLangs = null;
    }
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
      $("sizeDetail").textContent = `Pick at least 1 ${App.playlistUnit(false)}`;
      return;
    }
    const seq = ++state.estimateSeq;
    const res = await api().estimate_size(
      url,
      state.playlistEnabled,
      state.mode,
      state.quality,
      state.audioFormat,
      state.audioBitrate,
      $("compatChk").checked,
      getClipSpec(),
      App.getPlaylistItemsSpec(),
      state.imageFormat
    );
    if (seq !== state.estimateSeq) return;
    if (res && res.ok) {
      $("sizeValue").textContent = res.label || "—";
      $("sizeDetail").textContent = res.detail || "";
    }
  }

  function buildQueueTemplatePayload() {
    const cookieChoice = $("cookiesSelect").value;
    const cookiesBrowser = !["none", "file"].includes(cookieChoice) ? cookieChoice : null;
    const cookiesFile = cookieChoice === "file" ? state.cookiesFile : null;
    return {
      url: "",
      mode: state.mode,
      quality: state.quality,
      audio_format: state.audioFormat,
      audio_bitrate: state.audioBitrate,
      image_format: state.imageFormat,
      compat_mp4: $("compatChk").checked,
      subtitles: state.mode === "video" ? $("subsChk").checked : false,
      subtitle_langs: [...state.preferredSubLangs],
      organize_by_platform: $("byPlatformChk").checked,
      output_dir: $("saveToInput").value.trim(),
      allow_playlist: false,
      playlist_items: null,
      playlist_subfolder: $("plSubfolderChk").checked,
      clip: null,
      cookies_from_browser: cookiesBrowser,
      cookies_file: cookiesFile,
      auto_delete_cookies_file: false,
    };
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
      preserve_default_quality: Boolean(state.autoBestApplied),
      audio_format: state.audioFormat,
      audio_bitrate: state.audioBitrate,
      image_format: state.imageFormat,
      compat_mp4: $("compatChk").checked,
      subtitles: state.mode === "video" ? effectiveSubs : false,
      subtitle_langs: chosenSubLangs,
      organize_by_platform: $("byPlatformChk").checked,
      output_dir: $("saveToInput").value.trim(),
      allow_playlist: state.playlistEnabled,
      playlist_items: App.getPlaylistItemsSpec(),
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
      const isWaitMsg = typeof data.message === "string" && /^waiting\b/i.test(data.message);
      const itemPrefix =
        data.item_index && data.item_total
          ? `[${data.item_index}/${data.item_total}] `
          : data.item_index
            ? `[#${data.item_index}] `
            : "";
      if (isWaitMsg) {
        $("progressStatus").textContent = data.filename
          ? `${itemPrefix}${data.filename} — ${data.message}`
          : data.message;
      } else {
        const baseLabel = data.filename || data.message || "Downloading...";
        $("progressStatus").textContent =
          itemPrefix && !baseLabel.startsWith("[") ? `${itemPrefix}${baseLabel}` : baseLabel;
      }
      $("progressStats").textContent = [pct, speed, eta].filter(Boolean).join(" • ");
      return;
    }
    if (name === "download_done") {
      setBusy(false);
      App.hydrateAppInfo(data.app);
      if (data.settings) state.settings = data.settings;
      if (data.history) App.renderHistory(data.history, data.history_count);

      if (data.cookies_deleted) {
        state.cookiesFile = null;
        $("cookiesSelect").value = "none";
        $("deleteCookiesChk").checked = false;
        $("cookieSecurityRow").classList.add("hidden");
        renderVideoSubtitlesBar();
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
        $("progressStatus").textContent = "Download cancelled (partial files discarded; completed items kept).";
        $("progressStats").textContent = "";
        $("doneQuickActions").classList.add("hidden");
        appendLog("[Cancelled] Download stopped; uncommitted partial files discarded.");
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
      App.renderQueue(data);
      if (name === "queue_idle") showToast("Queue finished", "ok");
      return;
    }
    if (name === "queue_progress") {
      const el = document.querySelector(`[data-qmsg="${CSS.escape(data.item_id)}"]`);
      if (el) {
        const pct = data.percent !== null && data.percent !== undefined ? ` (${data.percent}%)` : "";
        const prefix = el.dataset.qprefix ? `${el.dataset.qprefix} • ` : "";
        el.textContent = `${prefix}${data.message || "Downloading..."}${pct}`;
      }
      return;
    }
    if (name === "queue_item_finished") {
      if (data.history) App.renderHistory(data.history, data.history_count);
      if (data.result && data.result.warning_message) {
        appendLog(`[Warning] ${data.result.warning_message}`);
        showToast(data.result.warning_message, "warn");
      }
      return;
    }
    if (name === "weekly_update_result") {
      App.hydrateAppInfo(data.app_info);
      if (data.engine && data.engine.updated) {
        showToast(data.engine.message, "ok");
      } else if (data.engine && data.engine.update_available) {
        const msg = "Engine update available — click Install Engine Update in System.";
        $("updateBanner").classList.remove("hidden");
        $("updateBannerText").textContent = msg;
        if ($("updateInstallBtn")) {
          $("updateInstallBtn").classList.remove("hidden");
          $("updateInstallBtn").onclick = () => App.runUpdateCheck(true, true);
        }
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
  // Download Tab Event Bindings & Bootstrap
  // ------------------------------------------------------------------
  function bindPrimaryEvents() {
    document.querySelectorAll(".nav-item").forEach((b) => {
      b.addEventListener("click", () => switchTab(b.dataset.tab));
    });

    $("themeToggleBtn").addEventListener("click", async () => {
      const next = state.theme === "dark" ? "light" : "dark";
      applyTheme(next);
      if (api()) await api().set_theme(next);
    });

    function resetUrlInspectionState() {
      state.inspectSeq += 1;
      state.lastInfo = null;
      state.lastInspectUrl = "";
      state.videoSelectedSubLangs = null;
      if (state.autoBestApplied && state.settings.default_quality) {
        setQuality(state.settings.default_quality, false);
      } else {
        state.autoBestApplied = false;
      }
      setClipEnabled(false);
      App.setPlaylistEnabled(false, false);
      updateModeAvailability();
    renderCompatHighResNotice();
      App.updateClipAvailability();
      $("videoSubsBar").classList.add("hidden");
      $("previewNoticeBanner").classList.add("hidden");
      $("previewLoadPlaylistBtn").classList.add("hidden");
      $("previewCard").classList.add("hidden");
      $("emptyPreviewState").classList.remove("hidden");
    }

    // URL input & Auto-Inspect on paste
    $("urlInput").addEventListener("input", () => {
      const val = $("urlInput").value.trim();
      $("clearUrlBtn").classList.toggle("hidden", !val);
      if (!val || (state.lastInspectUrl && val !== state.lastInspectUrl)) {
        resetUrlInspectionState();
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
        const typed = $("urlInput").value.trim();
        if (typed && typed !== state.lastInspectUrl) handleNewUrl(typed);
        else runInspect(undefined, true);
      }
    });
    $("clearUrlBtn").addEventListener("click", () => {
      $("urlInput").value = "";
      $("clearUrlBtn").classList.add("hidden");
      resetUrlInspectionState();
    });

    document.addEventListener("paste", (e) => {
      if (state.activeTab !== "download") return;
      if ($("modalOverlay") && !$("modalOverlay").classList.contains("hidden")) return;
      const tag = (document.activeElement && document.activeElement.tagName) || "";
      if (tag === "INPUT" || tag === "TEXTAREA") return;
      const text = (e.clipboardData && e.clipboardData.getData("text")) || "";
      if (isValidLinkOrShorthand(text)) {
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
    $("previewLoadPlaylistBtn").addEventListener("click", () => App.setPlaylistEnabled(true, true));

    // Mode, Quality, Audio Format, Image Format, Bitrate Chips
    $("modeVideoBtn").addEventListener("click", () => {
      if (!$("modeVideoBtn").disabled) {
        state.userOverrodeMode = true;
        setMode("video");
      }
    });
    $("modeAudioBtn").addEventListener("click", () => {
      if (!$("modeAudioBtn").disabled) {
        state.userOverrodeMode = true;
        setMode("audio");
      }
    });
    if ($("modeImageBtn")) {
      $("modeImageBtn").addEventListener("click", () => {
        if ($("modeImageBtn").disabled) return;
        const wasImage = state.mode === "image";
        state.userOverrodeMode = true;
        setMode("image");
        if (!wasImage && $("urlInput").value.trim()) {
          runInspect(undefined, true);
        }
      });
    }
    document.querySelectorAll("#qualityChips .chip").forEach((c) => {
      c.addEventListener("click", () => setQuality(c.dataset.quality));
    });
    document.querySelectorAll("#audioFormatChips .chip").forEach((c) => {
      c.addEventListener("click", () => setAudioFormat(c.dataset.audiofmt));
    });
    document.querySelectorAll("#imageFormatChips .chip").forEach((c) => {
      c.addEventListener("click", () => setImageFormat(c.dataset.imagefmt));
    });
    document.querySelectorAll("#bitrateRow .chip").forEach((c) => {
      c.addEventListener("click", () => setAudioBitrate(c.dataset.bitrate));
    });
    $("compatChk").addEventListener("change", () => {
      renderCompatHighResNotice();
      refreshSizeEstimate();
    });
    if ($("disableCompatFor4kBtn")) {
      $("disableCompatFor4kBtn").addEventListener("click", () => {
        $("compatChk").checked = false;
        renderCompatHighResNotice();
        refreshSizeEstimate();
        appendLog("[Quality] Turned off WhatsApp MP4 for fast native 1440p/4K download.");
        showToast("WhatsApp MP4 off — ready for native 1440p/4K", "info");
      });
    }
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
      renderVideoSubtitlesBar();
    });
    $("clearCookiesFileBtn").addEventListener("click", () => {
      state.cookiesFile = null;
      $("cookiesSelect").value = "none";
      $("deleteCookiesChk").checked = false;
      $("cookieSecurityRow").classList.add("hidden");
      renderVideoSubtitlesBar();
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

    // Playlist / Gallery Panel
    $("togglePlaylistBtn").addEventListener("click", () => {
      const url = $("urlInput").value.trim();
      const purePl =
        isPurePlaylistUrl(url) || Boolean(state.lastInfo && state.lastInfo.is_pure_playlist_url);
      if (state.playlistEnabled && purePl) {
        showToast("This link is a playlist — choose All, Range, or Pick", "info");
        return;
      }
      App.setPlaylistEnabled(!state.playlistEnabled);
    });
    document.querySelectorAll("[data-pl-mode]").forEach((btn) => {
      btn.addEventListener("click", () => App.setPlaylistMode(btn.dataset.plMode));
    });
    document.querySelectorAll("[data-pl-jump]").forEach((btn) => {
      btn.addEventListener("click", () => App.setPlaylistMode(btn.dataset.plJump));
    });
    $("plFromInput").addEventListener("input", () => App.syncPlaylistRange("from", false));
    $("plFromInput").addEventListener("change", () => App.syncPlaylistRange("from", true));
    $("plToInput").addEventListener("input", () => App.syncPlaylistRange("to", false));
    $("plToInput").addEventListener("change", () => App.syncPlaylistRange("to", true));
    $("plSearchInput").addEventListener("input", App.renderPlaylistEntries);
    $("plSearchInput").addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        App.clearPlaylistSearch();
        App.renderPlaylistEntries();
      }
    });
    $("plSearchClearBtn").addEventListener("click", () => {
      App.clearPlaylistSearch();
      App.renderPlaylistEntries();
      $("plSearchInput").focus();
    });
    $("plSelectAllBtn").addEventListener("click", () => {
      state.selectedPlaylistIndices = new Set(state.playlistEntries.map((e) => e.index));
      App.renderPlaylistEntries();
      refreshSizeEstimate();
    });
    $("plSelectNoneBtn").addEventListener("click", () => {
      state.selectedPlaylistIndices.clear();
      App.renderPlaylistEntries();
      refreshSizeEstimate();
    });
    $("plReloadBtn").addEventListener("click", () => {
      App.clearPlaylistSearch();
      runInspect(undefined, true);
    });

    // Save To & Folder Open (Download tab Browse is one-off for the current session; does not overwrite Settings default)
    $("browseFolderBtn").addEventListener("click", async () => {
      const res = await api().browse_folder($("saveToInput").value, false);
      if (res && res.ok && res.path) {
        $("saveToInput").value = res.path;
      } else if (res && res.error) {
        showToast(res.error, "err");
      }
    });
    $("openFolderBtn").addEventListener("click", async () => {
      const res = await api().open_path($("saveToInput").value, true);
      if (!res || !res.ok) showToast((res && res.error) || "Could not open folder", "err");
    });
    $("doneOpenFileBtn").addEventListener("click", async () => {
      if (state.lastSavedFiles.length) {
        const res = await api().open_path(state.lastSavedFiles[0], false);
        if (!res || !res.ok) showToast((res && res.error) || "Could not open file", "err");
      }
    });
    $("doneOpenFolderBtn").addEventListener("click", async () => {
      const target = state.lastSavedFiles.length
        ? parentDir(state.lastSavedFiles[0]) || $("saveToInput").value
        : $("saveToInput").value;
      const res = await api().open_path(target, true);
      if (!res || !res.ok) showToast((res && res.error) || "Could not open folder", "err");
    });

    // Primary Download / Queue / Cancel
    $("downloadBtn").addEventListener("click", async () => {
      if (state.playlistEnabled && state.playlistMode === "range") {
        App.syncPlaylistRange("from", true);
      }
      if (
        state.playlistEnabled &&
        state.playlistMode === "pick" &&
        state.playlistEntries.length > 0 &&
        state.selectedPlaylistIndices.size === 0
      ) {
        showToast(`Select at least one ${App.playlistUnit(false)} first`, "warn");
        return;
      }
      const payload = buildPayloadFromUI();
      if (!payload.url) { showToast("Paste a URL first", "warn"); return; }
      App.clearPlaylistSearch();
      $("doneQuickActions").classList.add("hidden");
      $("progressFill").style.width = "0%";
      $("progressStatus").textContent = "Starting download...";
      $("progressStats").textContent = "";
      setBusy(true);
      let res = null;
      try {
        res = await api().start_download(payload);
      } catch (err) {
        setBusy(false);
        const msg = (err && err.message) || "Error starting download";
        $("progressStatus").textContent = msg;
        showToast(msg, "err");
        return;
      }
      if (!res || !res.ok) {
        setBusy(false);
        $("progressStatus").textContent = (res && res.error) || "Could not start download";
        showToast((res && res.error) || "Error starting download", "err");
      } else if (res.settings) {
        state.settings = res.settings;
      }
    });
    $("cancelBtn").addEventListener("click", async () => {
      if (!state.downloading) return;
      $("cancelBtn").disabled = true;
      $("progressStatus").textContent = "Cancelling download...";
      $("progressStats").textContent = "";
      await api().cancel_download();
    });
    $("addToQueueBtn").addEventListener("click", async () => {
      if (state.playlistEnabled && state.playlistMode === "range") {
        App.syncPlaylistRange("from", true);
      }
      if (
        state.playlistEnabled &&
        state.playlistMode === "pick" &&
        state.playlistEntries.length > 0 &&
        state.selectedPlaylistIndices.size === 0
      ) {
        showToast(`Select at least one ${App.playlistUnit(false)} first`, "warn");
        return;
      }
      const payload = buildPayloadFromUI();
      if (!payload.url) { showToast("Paste a URL first", "warn"); return; }
      App.clearPlaylistSearch();
      const title = state.lastInfo ? state.lastInfo.title : "";
      const res = await api().queue_add(payload, title);
      if (res && res.ok) {
        App.renderQueue(res);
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
  }

  Object.assign(App, {
    setMode,
    setQuality,
    setAudioFormat,
    setAudioBitrate,
    setImageFormat,
    renderVideoSubtitlesBar,
    handleNewUrl,
    runInspect,
    refreshSizeEstimate,
    buildPayloadFromUI,
    buildQueueTemplatePayload,
  });

  let initialized = false;

  async function init() {
    if (initialized) return;
    initialized = true;
    bindPrimaryEvents();
    App.bindSecondaryTabEvents();
    if (!api()) return;
    const boot = await api().get_bootstrap();
    if (!boot || !boot.ok) return;
    App.hydrateAppInfo(boot.app);
    App.hydrateSettings(boot.settings);
    App.renderQueue(boot.queue);
    App.renderHistory(boot.history, boot.history_count);
    setBusy(Boolean(boot.downloading));
  }

  window.addEventListener("pywebviewready", init);
  if (window.pywebview && window.pywebview.api) {
    init();
  }
})();
