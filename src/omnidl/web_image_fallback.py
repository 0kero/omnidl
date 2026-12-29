"""Direct image, OpenGraph webpage extraction, Pillow conversion & cancel-safe file helpers."""

from __future__ import annotations

import logging
import mimetypes
import os
import threading
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from .errors import DownloadCancelledError
from .http_client import _SafeRedirectHandler as _HttpOnlyRedirectHandler  # noqa: F401
from .http_client import build_safe_opener
from .models import ImageFormat
from .staging import unique_destination_path
from .url_utils import IMAGE_EXTENSIONS, detect_platform, is_direct_image_url, sanitize_filename

_LOGGER = logging.getLogger("omnidl.web_image")

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

MAX_DIRECT_IMAGE_BYTES = 100 * 1024 * 1024  # 100 MiB safety cap per direct image

_IMAGE_MIME_TO_EXT: dict[str, str] = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
    "image/avif": ".avif",
    "image/tiff": ".tiff",
}


def build_ssl_opener(
    proxy: str | None = None,
    *,
    https_only: bool = False,
    allow_private: bool = False,
    allowed_hosts: tuple[str, ...] | None = None,
) -> urllib.request.OpenerDirector:
    """Build a certifi-verified HTTP(S)-only opener blocking file://, ftp://, data://, and SSRF."""
    return build_safe_opener(
        proxy=proxy,
        https_only=https_only,
        allow_private=allow_private,
        allowed_hosts=allowed_hosts,
    )


def _unique_non_clobbering_path(path: Path) -> Path:
    return unique_destination_path(path, overwrite=False)


def convert_image_file(
    path: Path,
    target_format: ImageFormat,
    *,
    overwrite: bool = True,
    delete_source: bool = True,
) -> Path:
    """Atomically convert an image to JPG/PNG/WEBP via Pillow (preserves EXIF orientation & animation)."""
    if target_format == ImageFormat.ORIGINAL or not path.is_file():
        return path

    ext = path.suffix.lower()
    if ext not in IMAGE_EXTENSIONS:
        return path

    target_ext = f".{target_format.value}"
    if ext == target_ext or (target_format == ImageFormat.JPG and ext in (".jpg", ".jpeg")):
        return path

    tmp_path: Path | None = None
    try:
        from PIL import Image, ImageOps

        dest_path = path.with_suffix(target_ext)
        if dest_path == path:
            return path
        if dest_path.exists() and not overwrite:
            dest_path = _unique_non_clobbering_path(dest_path)

        tmp_path = dest_path.with_name(f".{dest_path.name}.conv.tmp")
        with Image.open(path) as img:
            is_multi_frame = bool(
                getattr(img, "is_animated", False) and getattr(img, "n_frames", 1) > 1
            )
            # Never destroy animated GIF/WebP frames when converting to a static format
            if is_multi_frame and target_format != ImageFormat.WEBP:
                return path

            # Skip exif_transpose for multi-frame animations because Pillow flattens it to 1 frame!
            work_img: Image.Image = img if is_multi_frame else ImageOps.exif_transpose(img)
            save_kwargs: dict[str, Any] = {}
            out_img: Image.Image = work_img
            if target_format == ImageFormat.JPG:
                if work_img.mode in ("RGBA", "LA", "P"):
                    bg = Image.new("RGB", work_img.size, (255, 255, 255))
                    rgba = work_img.convert("RGBA")
                    bg.paste(rgba, mask=rgba.split()[-1])
                    out_img = bg
                elif work_img.mode != "RGB":
                    out_img = work_img.convert("RGB")
                save_kwargs = {"quality": 95, "subsampling": 0, "optimize": True}
                pil_fmt = "JPEG"
            elif target_format == ImageFormat.PNG:
                pil_fmt = "PNG"
                save_kwargs = {"optimize": True}
            else:
                pil_fmt = "WEBP"
                save_kwargs = {"quality": 92, "method": 4}
                if is_multi_frame:
                    save_kwargs["save_all"] = True

            out_img.save(tmp_path, format=pil_fmt, **save_kwargs)

        if tmp_path.is_file() and tmp_path.stat().st_size > 0:
            os.replace(tmp_path, dest_path)
            if delete_source:
                path.unlink(missing_ok=True)
            return dest_path
        tmp_path.unlink(missing_ok=True)
    except Exception as exc:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        _LOGGER.debug(
            "Image conversion to %s skipped for %s: %s", target_format.value, path.name, exc
        )
    return path


def snapshot_existing_files(root: Path) -> set[str]:
    """Capture normalized paths of files already present in root (resilient to per-dir OSError)."""
    if not root.is_dir():
        return set()
    found: set[str] = set()
    for dirpath, _dirnames, filenames in os.walk(root, onerror=lambda _err: None):
        for fname in filenames:
            try:
                p = Path(dirpath) / fname
                found.add(os.path.normcase(str(p.resolve())))
            except OSError:
                continue
    return found


def cleanup_new_files(paths: list[Path], existing_snapshot: set[str]) -> None:
    """Remove only files created during the current download (never pre-existing files)."""
    for p in paths:
        try:
            if os.path.normcase(str(p.resolve())) in existing_snapshot:
                continue
            if p.is_file():
                p.unlink(missing_ok=True)
        except OSError:
            pass


def guess_image_ext(url: str, content_type: str = "") -> str:
    """Infer a safe image file extension from Content-Type or URL path."""
    ct = content_type.split(";", 1)[0].strip().lower()
    if ct in _IMAGE_MIME_TO_EXT:
        return _IMAGE_MIME_TO_EXT[ct]
    path_ext = Path(urlparse(url).path).suffix.lower()
    if path_ext in IMAGE_EXTENSIONS:
        return ".jpg" if path_ext == ".jpeg" else path_ext
    guessed = mimetypes.guess_extension(ct) if ct else None
    if guessed and guessed.lower() in IMAGE_EXTENSIONS:
        return ".jpg" if guessed.lower() == ".jpeg" else guessed.lower()
    return ".jpg"


def _is_login_wall_url(url: str) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower()
    return (host == "instagram.com" or host.endswith(".instagram.com")) and path.startswith(
        "/accounts/login"
    )


def extract_web_page_images(
    url: str,
    *,
    proxy: str | None = None,
    timeout: float = 15.0,
    opener_factory: Callable[[str | None], Any] | None = None,
) -> tuple[str, list[str]]:
    """Extract high-priority image URLs from a direct image URL or a generic webpage."""
    if is_direct_image_url(url):
        stem = sanitize_filename(Path(urlparse(url).path).stem or "image", max_length=90)
        return stem, [url]

    make_opener = opener_factory or build_ssl_opener
    opener = make_opener(proxy)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": BROWSER_UA,
            "Accept": "text/html,application/xhtml+xml,image/*;q=0.9,*/*;q=0.8",
        },
    )
    with opener.open(req, timeout=timeout) as resp:
        content_type = str(resp.headers.get("Content-Type") or "").lower()
        final_url = resp.geturl() or url
        if _is_login_wall_url(final_url):
            return "", []
        if content_type.startswith("image/"):
            stem = sanitize_filename(Path(urlparse(final_url).path).stem or "image", max_length=90)
            return stem, [final_url]
        html = resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace")

    soup = BeautifulSoup(html, "html.parser")
    page_title = ""
    if soup.title and soup.title.string:
        page_title = soup.title.string.strip()
    og_title = soup.find("meta", attrs={"property": "og:title"})
    if og_title and og_title.get("content"):
        page_title = str(og_title["content"]).strip()
    title = sanitize_filename(page_title or detect_platform(url), max_length=100)

    found: list[str] = []
    seen: set[str] = set()

    def _add(raw_src: Any) -> None:
        if not isinstance(raw_src, str):
            return
        src = raw_src.strip()
        if not src or src.startswith(("data:", "javascript:", "blob:")):
            return
        abs_url = urljoin(final_url, src)
        parsed = urlparse(abs_url)
        if parsed.scheme not in ("http", "https"):
            return
        if parsed.path.lower().endswith((".svg", ".ico")):
            return
        if abs_url not in seen:
            seen.add(abs_url)
            found.append(abs_url)

    for attr_name, attr_vals in (
        ("property", ("og:image:secure_url", "og:image", "og:image:url")),
        ("name", ("twitter:image:src", "twitter:image")),
    ):
        for val in attr_vals:
            for meta in soup.find_all("meta", attrs={attr_name: val}):
                _add(meta.get("content"))

    if not found:
        for img in soup.find_all("img"):
            src = img.get("data-src") or img.get("src") or ""
            w = str(img.get("width") or "").strip()
            h = str(img.get("height") or "").strip()
            if (w.isdigit() and int(w) < 120) or (h.isdigit() and int(h) < 120):
                continue
            _add(src)
            if len(found) >= 25:
                break

    return title, found


def download_single_direct_image(
    img_url: str,
    dest_dir: Path,
    stem: str,
    *,
    referer: str | None = None,
    proxy: str | None = None,
    overwrite: bool = False,
    image_format: ImageFormat = ImageFormat.ORIGINAL,
    cancel_event: threading.Event | None = None,
    opener_factory: Callable[[str | None], Any] | None = None,
    max_bytes: int = MAX_DIRECT_IMAGE_BYTES,
) -> Path:
    """Download a single direct image atomically with cancel support and optional conversion."""
    if cancel_event is not None and cancel_event.is_set():
        raise DownloadCancelledError("Download cancelled by user.")

    make_opener = opener_factory or build_ssl_opener
    opener = make_opener(proxy)
    headers = {"User-Agent": BROWSER_UA, "Accept": "image/*,*/*;q=0.8"}
    if referer:
        headers["Referer"] = referer

    req = urllib.request.Request(img_url, headers=headers)
    dest_dir.mkdir(parents=True, exist_ok=True)
    with opener.open(req, timeout=25.0) as resp:
        ct = str(resp.headers.get("Content-Type") or "")
        ct_main = ct.split(";", 1)[0].strip().lower()
        if ct_main.startswith(("text/", "application/json", "application/xml")):
            raise ValueError(f"Server returned non-image content ({ct_main}) instead of an image.")
        ext = guess_image_ext(resp.geturl() or img_url, ct)
        out_path = unique_destination_path(
            dest_dir / f"{sanitize_filename(stem, max_length=120)}{ext}",
            overwrite=overwrite,
        )

        cl_hdr = resp.headers.get("Content-Length")
        expected_bytes = int(cl_hdr) if cl_hdr and cl_hdr.strip().isdigit() else None
        tmp_path = out_path.with_suffix(f"{ext}.part")
        written = 0
        try:
            with tmp_path.open("wb") as fh:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise DownloadCancelledError("Download cancelled by user.")
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    if max_bytes > 0 and written > max_bytes:
                        raise ValueError(
                            f"Direct image exceeds maximum allowed size ({max_bytes} bytes)."
                        )
                    fh.write(chunk)
            if written == 0:
                raise ValueError("Server returned an empty image file (0 bytes).")
            if expected_bytes is not None and written < expected_bytes:
                raise ValueError(
                    f"Incomplete image download ({written} of {expected_bytes} bytes received)."
                )
            tmp_path.replace(out_path)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

    return convert_image_file(out_path, image_format, overwrite=overwrite)
