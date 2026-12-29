/* OmniDL v3.5 — Queue, History, Settings & System Diagnostics Views */

(() => {
  "use strict";

  const App = window.OmniApp;
  const { state, $, api, showToast, appendLog, showConfirm, applyTheme, switchTab } = App;
  const { escapeHtml, formatLangLabel, fmtBytes, parentDir } = window.OmniUtils;

  let settingsSaveBadgeTimer = null;
  let settingsTextDebounce = null;

  function setSettingsSaveBadge(text, kind) {
    const el = $("settingsAutoSaveStatus");
    if (!el) return;
    el.textContent = text;
    el.className = `pill ${kind || "ok"}`;
  }

  async function autoSaveSettingsPatch(patch) {
    if (!api()) return false;
    clearTimeout(settingsSaveBadgeTimer);
    setSettingsSaveBadge("Saving...", "accent");
    let res = null;
    try {
      res = await api().update_settings(patch);
    } catch (err) {
      setSettingsSaveBadge("Save Failed", "err");
      showToast((err && err.message) || "Failed to save setting", "err");
      return false;
    }
    if (res && res.ok) {
      hydrateSettings(res.settings, true);
      setSettingsSaveBadge("Saved", "ok");
      settingsSaveBadgeTimer = setTimeout(() => {
        setSettingsSaveBadge("Auto-Saved", "ok");
      }, 1800);
      return true;
    }
    setSettingsSaveBadge("Invalid", "err");
    showToast((res && res.error) || "Invalid setting value", "err");
    return false;
  }

  // ------------------------------------------------------------------
  // Settings Subtitle Language Chips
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
        autoSaveSettingsPatch({ default_subtitle_langs: [...state.preferredSubLangs] });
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
    autoSaveSettingsPatch({ default_subtitle_langs: [...state.preferredSubLangs] });
    return true;
  }

  // ------------------------------------------------------------------
  // Queue Rendering & Actions
  // ------------------------------------------------------------------
  function formatQueueModeBadge(it) {
    if (it.mode === "image") {
      const fmt = (it.image_format || "original").toUpperCase();
      return `IMAGE (${fmt})`;
    }
    if (it.mode === "audio") {
      return (it.audio_format || "mp3").toUpperCase();
    }
    return it.quality || "best";
  }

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
              <div class="item-title" dir="auto">${idx + 1}. <bdi>${escapeHtml(it.title)}</bdi></div>
              <div class="item-meta" data-qmsg="${escapeHtml(it.item_id)}" data-qprefix="${escapeHtml(it.platform)} • ${escapeHtml(formatQueueModeBadge(it))}">
                ${escapeHtml(it.platform)} &bull; ${escapeHtml(formatQueueModeBadge(it))} &bull; ${escapeHtml(it.progress_message)}${pct}
              </div>
            </div>
            <div class="item-actions">
              <span class="pill ${cls}">${escapeHtml(it.status.toUpperCase())}</span>
              <button type="button" class="mini-btn" data-qmove="-1" data-id="${escapeHtml(it.item_id)}" ${disabled} title="Move Up">&uarr;</button>
              <button type="button" class="mini-btn" data-qmove="1" data-id="${escapeHtml(it.item_id)}" ${disabled} title="Move Down">&darr;</button>
              <button type="button" class="mini-btn danger-mini" data-qdel="${escapeHtml(it.item_id)}" ${disabled} title="Remove">&times;</button>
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
              <div class="item-title" dir="auto"><bdi>${escapeHtml(e.title)}</bdi></div>
              <div class="item-meta">
                ${escapeHtml(e.created_at)} &bull; ${escapeHtml(e.platform)} &bull; ${escapeHtml(e.format_summary)} &bull; ${sizeStr}${escapeHtml(errPart)}
              </div>
            </div>
            <div class="item-actions">
              <span class="pill ${cls}">${escapeHtml(e.status.toUpperCase())}</span>
              ${hasFile ? `<button type="button" class="mini-btn primary-mini" data-hopen="${escapeHtml(e.first_existing_file)}">Open</button>` : ""}
              ${hasFile ? `<button type="button" class="mini-btn" data-hfolder="${escapeHtml(e.first_existing_file)}">Folder</button>` : ""}
              <button type="button" class="mini-btn" data-hreuse="${escapeHtml(e.url)}">Reuse</button>
              <button type="button" class="mini-btn danger-mini" data-hdel="${e.id}" title="Delete record">&times;</button>
            </div>
          </div>
        `;
      })
      .join("");

    container.querySelectorAll("[data-hopen]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const res = await api().open_path(btn.dataset.hopen, false);
        if (!res || !res.ok) showToast((res && res.error) || "Could not open file", "err");
      });
    });
    container.querySelectorAll("[data-hfolder]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const p = btn.dataset.hfolder;
        const res = await api().open_path(parentDir(p) || p, true);
        if (!res || !res.ok) showToast((res && res.error) || "Could not open folder", "err");
      });
    });
    container.querySelectorAll("[data-hreuse]").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("urlInput").value = btn.dataset.hreuse;
        $("clearUrlBtn").classList.remove("hidden");
        switchTab("download");
        if (App.handleNewUrl) App.handleNewUrl(btn.dataset.hreuse);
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
    const seq = ++state.historySeq;
    const search = $("historySearchInput").value.trim();
    const res = await api().history_list(80, search || null, state.histStatus || null);
    if (seq !== state.historySeq) return;
    if (res && res.ok) renderHistory(res.items, res.total_count);
  }

  // ------------------------------------------------------------------
  // Settings & System Diagnostics
  // ------------------------------------------------------------------
  function hydrateSettings(s, preserveActiveMedia = false) {
    state.settings = s || {};
    applyTheme(s.theme || "dark");
    $("saveToInput").value = s.output_dir || "";
    $("setOutputDirText").textContent = s.output_dir || "";
    $("byPlatformChk").checked = Boolean(s.organize_by_platform);
    $("setByPlatform").checked = Boolean(s.organize_by_platform);
    $("compatChk").checked = s.compat_mp4 !== false;
    $("setCompatMp4").checked = s.compat_mp4 !== false;
    const keepCurrentMedia = Boolean(preserveActiveMedia && state.lastInfo);
    if (!keepCurrentMedia) {
      if (App.setQuality) App.setQuality(s.default_quality || "best");
      if (App.setAudioFormat) App.setAudioFormat(s.default_audio_format || "mp3");
      if (App.setAudioBitrate) App.setAudioBitrate(s.default_audio_bitrate || "192");
      if (App.setImageFormat) App.setImageFormat(s.default_image_format || "original");
      if (App.setMode) App.setMode(s.default_mode || "video");
      $("subsChk").checked = Boolean(s.default_subtitles);
      state.videoSelectedSubLangs = null;
    }
    $("setQuality").value = s.default_quality || "best";
    $("setShortBestQuality").checked = s.short_video_best_quality !== false;
    $("setAudioFmt").value = s.default_audio_format || "mp3";
    $("setAudioBitrate").value = String(s.default_audio_bitrate ?? "192");
    if ($("setImageFmt")) $("setImageFmt").value = s.default_image_format || "original";
    $("setEmbedMeta").checked = s.embed_metadata !== false;
    $("setDefaultSubs").checked = Boolean(s.default_subtitles);
    if ($("setSponsorBlock")) $("setSponsorBlock").value = s.sponsorblock || "";
    state.preferredSubLangs =
      Array.isArray(s.default_subtitle_langs) && s.default_subtitle_langs.length
        ? s.default_subtitle_langs.map((c) => String(c).trim().toLowerCase()).filter(Boolean)
        : ["en", "ar"];
    renderSettingsSubLangChips();
    $("setFragments").value = String(s.concurrent_fragments || 4);
    $("setRateLimit").value = s.default_rate_limit || "";
    $("setProxy").value = s.default_proxy || "";
    $("setAutoUpdate").checked = Boolean(s.auto_update_engine);
    $("setCheckAppUpdates").checked = s.check_app_updates !== false;
    if ($("setCookiesBrowser")) {
      $("setCookiesBrowser").value = s.cookies_from_browser || "";
    }
    if (!keepCurrentMedia) {
      if (s.cookies_from_browser) {
        $("cookiesSelect").value = s.cookies_from_browser;
      } else if (!state.cookiesFile) {
        $("cookiesSelect").value = "none";
      }
    }
    if (App.renderVideoSubtitlesBar) App.renderVideoSubtitlesBar();
  }

  function hydrateAppInfo(app) {
    if (!app) return;
    $("brandVersion").textContent = `v${app.version}`;
    $("ytdlpVersionText").textContent = `v${app.ytdlp_version}`;
    if ($("galleryDlVersionText")) {
      $("galleryDlVersionText").textContent = app.gallery_dl_version && app.gallery_dl_version !== "unknown"
        ? `v${app.gallery_dl_version}`
        : "—";
    }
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

  async function runUpdateCheck(manual = true, installEngine = false) {
    if (!api()) return;
    $("sidebarUpdateBtn").disabled = true;
    $("sidebarUpdateLabel").textContent = installEngine ? "Updating..." : "Checking...";
    $("sysCheckUpdatesBtn").disabled = true;
    if ($("updateInstallBtn")) $("updateInstallBtn").disabled = true;
    let res = null;
    try {
      res = await api().check_updates(Boolean(installEngine));
    } catch (err) {
      if (manual) showToast((err && err.message) || "Update check failed", "err");
      return;
    } finally {
      $("sidebarUpdateBtn").disabled = false;
      $("sidebarUpdateLabel").textContent = "Check Updates";
      $("sysCheckUpdatesBtn").disabled = false;
      if ($("updateInstallBtn")) $("updateInstallBtn").disabled = false;
    }

    if (!res || !res.ok) {
      if (manual) showToast((res && res.error) || "Update check failed", "err");
      return;
    }
    hydrateAppInfo(res.app_info);
    const eng = res.engine || {};
    const app = res.app || {};
    const installBtn = $("updateInstallBtn");
    const linkBtn = $("updateBannerLinkBtn");

    if (eng.message) appendLog(`[Update] ${eng.message}`);

    const bannerLines = [];
    if (!installEngine && eng.update_available) {
      const parts = [];
      if (eng.latest_version && eng.latest_version !== eng.current_version) {
        parts.push(`yt-dlp v${eng.latest_version}`);
      }
      if (
        eng.gallery_dl_latest &&
        eng.gallery_dl_latest !== "unknown" &&
        eng.gallery_dl_latest !== eng.gallery_dl_current
      ) {
        parts.push(`gallery-dl v${eng.gallery_dl_latest}`);
      }
      const label = parts.length ? parts.join(" & ") : "latest engine";
      bannerLines.push(`Engine update available (${label}).`);
      if (installBtn) {
        installBtn.classList.remove("hidden");
        installBtn.onclick = () => runUpdateCheck(true, true);
      }
    } else if (installBtn) {
      installBtn.classList.add("hidden");
    }

    if (app.update_available && app.release_url) {
      bannerLines.push(`New OmniDL v${app.latest_version} is available on GitHub!`);
      if (linkBtn) {
        linkBtn.classList.remove("hidden");
        linkBtn.onclick = () => api().open_external_url(app.release_url);
      }
    } else if (linkBtn) {
      linkBtn.classList.add("hidden");
    }

    if (bannerLines.length > 0) {
      const msg = bannerLines.join(" ");
      $("updateBanner").classList.remove("hidden");
      $("updateBannerText").textContent = msg;
      showToast(msg, "warn");
      if (installEngine && manual && eng.message) {
        showToast(eng.message, eng.success === false ? "err" : "ok");
      }
    } else {
      $("updateBanner").classList.add("hidden");
      if (manual) {
        const okMsg = installEngine
          ? (eng.message || "Engines are up to date!")
          : (eng.error ? `Engine check failed: ${eng.error}` : "Everything is up to date!");
        const okKind = installEngine ? (eng.success === false ? "err" : "ok") : (eng.error ? "err" : "ok");
        showToast(okMsg, okKind);
      }
    }
  }

  function bindSecondaryTabEvents() {
    // Queue Buttons
    $("bulkAddBtn").addEventListener("click", async () => {
      const raw = $("bulkQueueInput").value;
      const templatePayload = App.buildQueueTemplatePayload
        ? App.buildQueueTemplatePayload()
        : App.buildPayloadFromUI();
      const res = await api().queue_add_bulk(raw, templatePayload);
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

    // History Controls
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

    // Settings Controls — Instant Auto-Save (no Save button needed)
    $("setTheme").addEventListener("change", () => {
      applyTheme($("setTheme").value);
      autoSaveSettingsPatch({ theme: $("setTheme").value });
    });
    $("setBrowseOutputBtn").addEventListener("click", async () => {
      const currentDefault = $("setOutputDirText").textContent || $("saveToInput").value;
      const res = await api().browse_folder(currentDefault, true);
      if (res && res.ok && res.path) {
        $("saveToInput").value = res.path;
        $("setOutputDirText").textContent = res.path;
        state.settings.output_dir = res.path;
        setSettingsSaveBadge("Saved", "ok");
        clearTimeout(settingsSaveBadgeTimer);
        settingsSaveBadgeTimer = setTimeout(() => setSettingsSaveBadge("Auto-Saved", "ok"), 1800);
      } else if (res && res.error) {
        showToast(res.error, "err");
      }
    });
    $("setByPlatform").addEventListener("change", () => {
      autoSaveSettingsPatch({ organize_by_platform: $("setByPlatform").checked });
    });
    $("setCompatMp4").addEventListener("change", () => {
      autoSaveSettingsPatch({ compat_mp4: $("setCompatMp4").checked });
    });
    $("setQuality").addEventListener("change", () => {
      autoSaveSettingsPatch({ default_quality: $("setQuality").value });
    });
    $("setShortBestQuality").addEventListener("change", () => {
      autoSaveSettingsPatch({ short_video_best_quality: $("setShortBestQuality").checked });
    });
    $("setAudioFmt").addEventListener("change", () => {
      autoSaveSettingsPatch({ default_audio_format: $("setAudioFmt").value });
    });
    $("setAudioBitrate").addEventListener("change", () => {
      autoSaveSettingsPatch({ default_audio_bitrate: $("setAudioBitrate").value });
    });
    if ($("setImageFmt")) {
      $("setImageFmt").addEventListener("change", () => {
        autoSaveSettingsPatch({ default_image_format: $("setImageFmt").value });
      });
    }
    $("setEmbedMeta").addEventListener("change", () => {
      const v = $("setEmbedMeta").checked;
      autoSaveSettingsPatch({ embed_metadata: v, embed_thumbnail: v });
    });
    $("setDefaultSubs").addEventListener("change", () => {
      autoSaveSettingsPatch({ default_subtitles: $("setDefaultSubs").checked });
    });
    if ($("setSponsorBlock")) {
      $("setSponsorBlock").addEventListener("change", () => {
        autoSaveSettingsPatch({ sponsorblock: $("setSponsorBlock").value || null });
      });
    }
    if ($("setCookiesBrowser")) {
      $("setCookiesBrowser").addEventListener("change", () => {
        autoSaveSettingsPatch({ cookies_from_browser: $("setCookiesBrowser").value || null });
      });
    }
    $("setAutoUpdate").addEventListener("change", () => {
      autoSaveSettingsPatch({ auto_update_engine: $("setAutoUpdate").checked });
    });
    $("setCheckAppUpdates").addEventListener("change", () => {
      autoSaveSettingsPatch({ check_app_updates: $("setCheckAppUpdates").checked });
    });

    const saveFragments = () => {
      const n = Math.max(1, Math.min(16, parseInt($("setFragments").value, 10) || 4));
      $("setFragments").value = String(n);
      autoSaveSettingsPatch({ concurrent_fragments: n });
    };
    $("setFragments").addEventListener("change", saveFragments);

    const saveRateLimit = () => {
      autoSaveSettingsPatch({ default_rate_limit: $("setRateLimit").value.trim() || null });
    };
    $("setRateLimit").addEventListener("change", saveRateLimit);
    $("setRateLimit").addEventListener("input", () => {
      clearTimeout(settingsTextDebounce);
      settingsTextDebounce = setTimeout(saveRateLimit, 650);
    });

    const saveProxy = () => {
      autoSaveSettingsPatch({ default_proxy: $("setProxy").value.trim() || null });
    };
    $("setProxy").addEventListener("change", saveProxy);
    $("setProxy").addEventListener("input", () => {
      clearTimeout(settingsTextDebounce);
      settingsTextDebounce = setTimeout(saveProxy, 650);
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
    $("resetSettingsBtn").addEventListener("click", async () => {
      const ok = await showConfirm("Reset Settings", "Restore all OmniDL settings back to their default values?", "Reset");
      if (!ok) return;
      const res = await api().reset_settings();
      if (res && res.ok) {
        hydrateSettings(res.settings);
        setSettingsSaveBadge("Auto-Saved", "ok");
        showToast("Settings reset to defaults", "info");
      }
    });

    // System & Update Buttons
    $("sidebarUpdateBtn").addEventListener("click", () => runUpdateCheck(true, false));
    $("sysCheckUpdatesBtn").addEventListener("click", () => runUpdateCheck(true, true));
    $("sysRefreshDiagBtn").addEventListener("click", loadDiagnostics);
    $("sysOpenLogBtn").addEventListener("click", async () => {
      const res = await api().open_log_file();
      if (!res || !res.ok) showToast((res && res.error) || "Could not open log file", "err");
    });
  }

  Object.assign(App, {
    renderSettingsSubLangChips,
    addPreferredSubLang,
    renderQueue,
    loadQueue,
    renderHistory,
    loadHistory,
    hydrateSettings,
    hydrateAppInfo,
    loadDiagnostics,
    runUpdateCheck,
    bindSecondaryTabEvents,
  });
})();
