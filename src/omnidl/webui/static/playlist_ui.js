/* OmniDL v3.5 — Playlist / Album / Gallery Selection & Range Controls */

(() => {
  "use strict";

  const App = window.OmniApp;
  const { state, $ } = App;
  const { escapeHtml, isPurePlaylistUrl, isValidLinkOrShorthand, fmtDuration, indicesToRangeSpec } =
    window.OmniUtils;

  function playlistUnit(plural = true) {
    const isImage =
      state.mode === "image" || Boolean(state.lastInfo && state.lastInfo.media_kind === "image");
    if (isImage) return plural ? "photos" : "photo";
    const isAudio =
      state.mode === "audio" || Boolean(state.lastInfo && state.lastInfo.platform === "Spotify");
    if (isAudio) return plural ? "tracks" : "track";
    return plural ? "videos" : "video";
  }

  function clearPlaylistSearch() {
    if ($("plSearchInput")) $("plSearchInput").value = "";
    if ($("plSearchClearBtn")) $("plSearchClearBtn").classList.add("hidden");
  }

  function updatePlaylistAllSummary() {
    const el = $("plAllSummaryText");
    const durBadge = $("plAllDurBadge");
    if (!el) return;
    const isImage =
      state.mode === "image" || Boolean(state.lastInfo && state.lastInfo.media_kind === "image");
    const isAudio =
      !isImage &&
      (state.mode === "audio" || Boolean(state.lastInfo && state.lastInfo.platform === "Spotify"));
    const unitPlural = playlistUnit(true);
    const titleCap = isImage ? "Photos" : isAudio ? "Tracks" : "Videos";
    if ($("togglePlaylistLabel")) {
      $("togglePlaylistLabel").textContent = isImage ? "Gallery" : "Playlist";
    }
    if ($("plPickTabBtn")) $("plPickTabBtn").textContent = `Pick ${titleCap}`;
    if ($("plJumpPickBtn")) $("plJumpPickBtn").textContent = `Pick ${titleCap}`;
    if ($("plReloadBtn")) $("plReloadBtn").textContent = `Load ${titleCap}`;
    const subEl = document.querySelector("#plAllBox .pl-all-sub");
    if (subEl) {
      subEl.textContent = isImage
        ? `Ready to download the full gallery — or narrow it down with Range or Pick ${titleCap}.`
        : `Ready to download the full playlist — or narrow it down with Range or Pick ${titleCap}.`;
    }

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
      el.textContent = isImage
        ? `All gallery ${unitPlural} selected`
        : `All playlist ${unitPlural} selected`;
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
    if (App.refreshSizeEstimate) App.refreshSizeEstimate();
  }

  function updateClipAvailability() {
    const clipBtn = $("toggleClipBtn");
    if (!clipBtn) return;
    const url = ($("urlInput") && $("urlInput").value.trim()) || "";
    const isImage = state.mode === "image";
    const isPlaylist =
      state.playlistEnabled ||
      Boolean(state.lastInfo && state.lastInfo.is_playlist) ||
      isPurePlaylistUrl(url);
    const isLive = Boolean(state.lastInfo && state.lastInfo.is_live);
    const shouldDisable = isImage || isPlaylist || isLive;

    clipBtn.disabled = shouldDisable;
    if (isImage) {
      clipBtn.title = "Clipping is only available for video or audio";
    } else if (isPlaylist) {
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
    if (App.refreshSizeEstimate) App.refreshSizeEstimate();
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
    if (autoProbe && isValidLinkOrShorthand(url) && !state.downloading && App.runInspect) {
      App.runInspect(url);
    } else if (App.refreshSizeEstimate) {
      App.refreshSizeEstimate();
    }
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
      list.innerHTML = `<div class="muted small">Click "Load ${state.mode === "image" ? "Photos" : "Videos"}" or Inspect a playlist/gallery link.</div>`;
      return;
    }
    const filtered = state.playlistEntries.filter(
      (e) => !q || e.title.toLowerCase().includes(q) || String(e.index) === q
    );
    if (!filtered.length) {
      list.innerHTML = `
        <div class="pl-empty-match">
          <span dir="auto">No items match "${escapeHtml(rawQ.trim())}"</span>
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
            <span dir="auto">${String(e.index).padStart(2, "0")}. <bdi>${escapeHtml(e.title)}</bdi>${dur}</span>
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
        if (App.refreshSizeEstimate) App.refreshSizeEstimate();
      });
    });
  }

  Object.assign(App, {
    playlistUnit,
    clearPlaylistSearch,
    updatePlaylistAllSummary,
    syncPlaylistRange,
    updateClipAvailability,
    setPlaylistMode,
    setPlaylistEnabled,
    getPlaylistItemsSpec,
    renderPlaylistEntries,
  });
})();
