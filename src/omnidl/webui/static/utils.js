/* OmniDL v3.5 — Pure formatting, URL, language, and range helpers */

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

  const IG_SHORTHAND_RE = /^(?:@|(?:ig|story|stories):@?)([A-Za-z0-9](?:[A-Za-z0-9._]{0,28}[A-Za-z0-9])?)$/i;

  const DOMAIN_OR_URL_RE = /^(?:https?:\/\/\S+|[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*\.[a-zA-Z]{2,}(?:[/:?#]\S*)?)$/;

  function isValidLinkOrShorthand(raw) {
    const trimmed = String(raw || "").trim();
    if (!trimmed || /\s/.test(trimmed)) return false;
    return IG_SHORTHAND_RE.test(trimmed) || DOMAIN_OR_URL_RE.test(trimmed);
  }

  function hostMatches(host, domain) {
    return host === domain || host.endsWith(`.${domain}`);
  }

  function parentDir(pathStr) {
    const p = String(pathStr || "");
    const idx = Math.max(p.lastIndexOf("\\"), p.lastIndexOf("/"));
    if (idx < 0) return "";
    if (idx === 0) return p.slice(0, 1);
    if (idx === 2 && p[1] === ":") return p.slice(0, 3);
    return p.slice(0, idx);
  }

  function isPurePlaylistUrl(rawUrl) {
    try {
      const trimmed = String(rawUrl || "").trim();
      if (IG_SHORTHAND_RE.test(trimmed)) return true;
      const cleaned = trimmed.includes("://") ? trimmed : `https://${trimmed}`;
      const u = new URL(cleaned);
      const host = u.hostname.toLowerCase();
      const path = u.pathname.toLowerCase().replace(/\/+$/, "");
      const hasList = Boolean(u.searchParams.get("list"));
      if (hostMatches(host, "youtube.com") || hostMatches(host, "youtu.be")) {
        if (path.endsWith("/playlist") && hasList) return true;
        if (/^\/(@[^/]+|channel\/[^/]+|c\/[^/]+|user\/[^/]+)\/(videos|shorts|streams)$/.test(path)) {
          return true;
        }
      }
      if (hostMatches(host, "soundcloud.com") && path.includes("/sets/")) return true;
      if (hostMatches(host, "vimeo.com") && (path.includes("/album/") || path.includes("/showcase/"))) {
        return true;
      }
      if (hostMatches(host, "spotify.com") && (path.includes("/playlist/") || path.includes("/album/"))) {
        return true;
      }
      if (hostMatches(host, "instagram.com") && path.startsWith("/stories/")) {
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
    if (!cleaned) return null;
    if (/^\d+(?:\.\d+)?$/.test(cleaned)) {
      const v = Number(cleaned);
      return Number.isFinite(v) && v >= 0 ? Math.round(v) : null;
    }
    const rawParts = cleaned.split(":");
    if (rawParts.length === 2) {
      if (!/^\d+$/.test(rawParts[0]) || !/^\d+(?:\.\d+)?$/.test(rawParts[1])) return null;
      const m = Number(rawParts[0]);
      const s = Number(rawParts[1]);
      if (!Number.isFinite(s) || s >= 60) return null;
      return Math.round(m * 60 + s);
    }
    if (rawParts.length === 3) {
      if (
        !/^\d+$/.test(rawParts[0]) ||
        !/^\d+$/.test(rawParts[1]) ||
        !/^\d+(?:\.\d+)?$/.test(rawParts[2])
      ) {
        return null;
      }
      const h = Number(rawParts[0]);
      const m = Number(rawParts[1]);
      const s = Number(rawParts[2]);
      if (m >= 60 || !Number.isFinite(s) || s >= 60) return null;
      return Math.round(h * 3600 + m * 60 + s);
    }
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

  const IMAGE_FIRST_HOSTS = [
    "pinterest.com",
    "pin.it",
    "imgur.com",
    "i.imgur.com",
    "deviantart.com",
    "pixiv.net",
    "flickr.com",
    "artstation.com",
    "behance.net",
    "unsplash.com",
    "pexels.com",
    "wallhaven.cc",
    "500px.com",
    "i.redd.it",
    "pbs.twimg.com",
  ];

  const IMAGE_EXT_RE = /\.(jpg|jpeg|png|webp|gif|bmp|avif|tiff?)$/i;

  function isImageFirstUrl(rawUrl) {
    try {
      const cleaned = rawUrl.includes("://") ? rawUrl.trim() : `https://${rawUrl.trim()}`;
      const u = new URL(cleaned);
      const host = u.hostname.toLowerCase().replace(/^www\./, "");
      if (IMAGE_FIRST_HOSTS.some((d) => host === d || host.endsWith(`.${d}`))) return true;
      return IMAGE_EXT_RE.test(u.pathname);
    } catch {
      return false;
    }
  }

  const AUDIO_FIRST_HOSTS = [
    "music.youtube.com",
    "open.spotify.com",
    "play.spotify.com",
    "spotify.com",
    "spotify.link",
    "soundcloud.com",
    "on.soundcloud.com",
    "bandcamp.com",
    "mixcloud.com",
    "audiomack.com",
    "deezer.com",
    "anghami.com",
  ];

  const VIDEO_ONLY_HOSTS = [
    "youtube.com",
    "youtu.be",
    "fb.watch",
    "vimeo.com",
    "twitch.tv",
    "dailymotion.com",
    "dai.ly",
    "rumble.com",
    "kick.com",
    "streamable.com",
    "loom.com",
  ];

  function isAudioFirstUrl(rawUrl) {
    try {
      const cleaned = rawUrl.includes("://") ? rawUrl.trim() : `https://${rawUrl.trim()}`;
      const u = new URL(cleaned);
      const host = u.hostname.toLowerCase().replace(/^www\./, "");
      if (AUDIO_FIRST_HOSTS.some((d) => host === d || host.endsWith(`.${d}`))) return true;
      return /\.(mp3|m4a|wav|flac|ogg|opus|aac)$/i.test(u.pathname);
    } catch {
      return false;
    }
  }

  function isVideoOnlyUrl(rawUrl) {
    try {
      const cleaned = rawUrl.includes("://") ? rawUrl.trim() : `https://${rawUrl.trim()}`;
      const u = new URL(cleaned);
      const host = u.hostname.toLowerCase().replace(/^www\./, "");
      const path = u.pathname.toLowerCase();
      if (isAudioFirstUrl(rawUrl)) return true;
      if (VIDEO_ONLY_HOSTS.some((d) => host === d || host.endsWith(`.${d}`))) return true;
      if ((hostMatches(host, "instagram.com") || hostMatches(host, "facebook.com") || hostMatches(host, "fb.com")) &&
          (path.includes("/reel/") || path.includes("/reels/") || path.includes("/videos/") || path.includes("/watch"))) {
        return true;
      }
      if (hostMatches(host, "tiktok.com") && path.includes("/video/")) return true;
      return /\.(mp4|mkv|webm|mov|m4v|avi|m3u8|mpd)$/i.test(path);
    } catch {
      return false;
    }
  }

  return {
    LANG_NAMES,
    escapeHtml,
    formatLangLabel,
    hostMatches,
    parentDir,
    isPurePlaylistUrl,
    isValidLinkOrShorthand,
    isImageFirstUrl,
    isAudioFirstUrl,
    isVideoOnlyUrl,
    fmtDuration,
    parseTimestamp,
    fmtSpeed,
    fmtBytes,
    indicesToRangeSpec,
  };
})();
