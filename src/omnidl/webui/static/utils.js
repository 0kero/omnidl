/* OmniDL v3.1 — Pure formatting, URL, language, and range helpers */

window.OmniUtils = (() => {
  "use strict";

  const LANG_NAMES = {
    en: "English",
    ar: "Arabic",
    fr: "French",
    es: "Spanish",
    de: "German",
    tr: "Turkish",
    it: "Italian",
    pt: "Portuguese",
    ru: "Russian",
    ja: "Japanese",
    ko: "Korean",
    zh: "Chinese",
    hi: "Hindi",
    nl: "Dutch",
    pl: "Polish",
    uk: "Ukrainian",
    id: "Indonesian",
    sv: "Swedish",
  };

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatLangLabel(code) {
    const clean = String(code || "").trim();
    const base = clean.toLowerCase().split("-")[0];
    const name = LANG_NAMES[base];
    return name ? `${name} (${clean})` : clean.toUpperCase();
  }

  function isPurePlaylistUrl(rawUrl) {
    try {
      const cleaned = rawUrl.includes("://") ? rawUrl.trim() : `https://${rawUrl.trim()}`;
      const u = new URL(cleaned);
      const host = u.hostname.toLowerCase();
      const path = u.pathname.toLowerCase().replace(/\/+$/, "");
      const hasList = Boolean(u.searchParams.get("list"));
      if (host.includes("youtube.com") || host.includes("youtu.be")) {
        if (path.endsWith("/playlist") && hasList) return true;
        if (/^\/(@[^/]+|channel\/[^/]+|c\/[^/]+|user\/[^/]+)\/(videos|shorts|streams)$/.test(path)) {
          return true;
        }
      }
      if (host.includes("soundcloud.com") && path.includes("/sets/")) return true;
      if (host.includes("vimeo.com") && (path.includes("/album/") || path.includes("/showcase/"))) {
        return true;
      }
      if (host.includes("spotify.com") && (path.includes("/playlist/") || path.includes("/album/"))) {
        return true;
      }
      if (host.includes("instagram.com") && path.startsWith("/stories/")) {
        const parts = path.split("/").filter(Boolean);
        if (parts.length === 2 || (parts.length >= 3 && parts[1] === "highlights")) return true;
      }
    } catch {
      return false;
    }
    return false;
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

  return {
    LANG_NAMES,
    escapeHtml,
    formatLangLabel,
    isPurePlaylistUrl,
    fmtDuration,
    parseTimestamp,
    fmtSpeed,
    fmtBytes,
    indicesToRangeSpec,
  };
})();
