"""Command-line interface and interactive wizard for OmniDL."""

from __future__ import annotations

import argparse
import contextlib
import signal
import sys
import threading
from collections.abc import Sequence
from pathlib import Path

from rich.console import Console
from rich.markup import escape as _esc
from rich.panel import Panel
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)
from rich.prompt import Confirm, Prompt
from rich.table import Table

from . import __version__
from .config import (
    UserConfig,
    get_config_path,
    load_config,
    proxy_has_credentials,
    reset_config,
    save_config,
)
from .doctor import run_doctor
from .engine import DownloadEngine
from .errors import OmniDLError
from .format_selector import normalize_subtitle_langs, parse_rate_limit
from .history import HistoryStore
from .logging_setup import configure_logging, redact_sensitive_text
from .models import (
    AudioFormat,
    ClipRange,
    DownloadMode,
    DownloadRequest,
    DownloadResult,
    ImageFormat,
    MediaInfo,
    ProgressEvent,
    VideoQuality,
)
from .size_estimator import estimate_download_size, format_size_bytes
from .updater import (
    check_for_app_update,
    check_for_updates,
    install_update,
    reset_engine_overlay,
)
from .url_utils import detect_platform, has_playlist_context, load_urls_from_file, normalize_url

KNOWN_SUBCOMMANDS = frozenset(
    {"download", "inspect", "batch", "gui", "doctor", "config", "update", "history"}
)
BROWSERS = ("chrome", "edge", "firefox", "brave", "opera", "safari", "vivaldi", "chromium")


def _parse_browser_arg(value: str) -> str:
    raw = str(value or "").strip()
    if ":" in raw:
        browser, prof = raw.split(":", 1)
        b_low = browser.strip().lower()
        p_clean = prof.strip()
        if b_low not in BROWSERS:
            raise argparse.ArgumentTypeError(
                f"Invalid browser '{browser}'. Choose from: {', '.join(BROWSERS)} (optional :Profile)."
            )
        return f"{b_low}:{p_clean}" if p_clean else b_low
    b_low = raw.lower()
    if b_low not in BROWSERS:
        raise argparse.ArgumentTypeError(
            f"Invalid browser '{value}'. Choose from: {', '.join(BROWSERS)} (optional :Profile)."
        )
    return b_low

_CONSOLE: Console | None = None


def _get_console() -> Console:
    global _CONSOLE
    if _CONSOLE is None:
        if not getattr(sys.stdout, "isatty", lambda: False)():
            _CONSOLE = Console(legacy_windows=False, force_terminal=False)
        else:
            try:
                _CONSOLE = Console()
            except OSError:
                _CONSOLE = Console(legacy_windows=False, force_terminal=False)
    return _CONSOLE


def _format_duration(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return "Unknown"
    total = int(seconds)
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hrs:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins}:{secs:02d}"


def _format_bytes(num: int | None) -> str:
    if not num or num <= 0:
        return "-"
    value = float(num)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024.0:
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} TB"


def _add_common_download_flags(parser: argparse.ArgumentParser, cfg: UserConfig) -> None:
    mode_group = parser.add_argument_group("Mode & Quality")
    mode_group.add_argument(
        "-a",
        "--audio",
        action="store_true",
        help="Download audio only (extracts and tags audio).",
    )
    mode_group.add_argument(
        "-i",
        "--image",
        action="store_true",
        help="Download images, photo albums, galleries, or thumbnails (powered by gallery-dl).",
    )
    mode_group.add_argument(
        "--image-format",
        default=cfg.default_image_format,
        help=f"Image output format: original, jpg, png, webp (default: {cfg.default_image_format}).",
    )
    mode_group.add_argument(
        "-q",
        "--quality",
        default=cfg.default_quality,
        help=f"Max video resolution: best, 2160p, 1440p, 1080p, 720p, 480p, 360p (default: {cfg.default_quality}).",
    )
    mode_group.add_argument(
        "--audio-format",
        default=cfg.default_audio_format,
        help=f"Audio output format: mp3, m4a, opus, flac, wav, best (default: {cfg.default_audio_format}).",
    )
    mode_group.add_argument(
        "--audio-bitrate",
        default=cfg.default_audio_bitrate,
        help=f"Audio bitrate in kbps (e.g. 320, 256, 192, 128, or 0 for VBR best; default: {cfg.default_audio_bitrate}).",
    )
    mode_group.add_argument(
        "--raw",
        action="store_true",
        help="Prefer native best codecs (AV1/VP9/WebM) instead of MP4 (H.264/AAC) compatibility mode.",
    )

    out_group = parser.add_argument_group("Output & Playlist")
    out_group.add_argument(
        "-o",
        "--output",
        type=Path,
        default=cfg.output_path,
        help=f"Output directory (default: {cfg.output_path}).",
    )
    out_group.add_argument(
        "--template",
        default=None,
        help="Custom yt-dlp filename template (e.g. '%%(uploader)s - %%(title)s.%%(ext)s').",
    )
    out_group.add_argument(
        "--playlist",
        action="store_true",
        help="Download entire playlist if the link contains a playlist parameter.",
    )
    out_group.add_argument(
        "--playlist-items",
        default=None,
        help="Select specific playlist items (e.g. '1-5,8').",
    )
    out_group.add_argument(
        "--archive",
        type=Path,
        default=None,
        help="Path to a download archive file to skip previously downloaded IDs.",
    )
    out_group.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite existing files instead of skipping.",
    )
    out_group.add_argument(
        "--by-platform",
        action="store_true",
        help="Organize downloads into platform subfolders (e.g. YouTube/, Spotify/, Instagram/).",
    )
    out_group.add_argument(
        "--no-by-platform",
        action="store_true",
        help="Do not create platform subfolders even when enabled in persistent settings.",
    )

    enh_group = parser.add_argument_group("Subtitles, Clipping & Metadata")
    enh_group.add_argument(
        "--subs",
        action="store_true",
        help="Download and embed subtitles (video mode).",
    )
    enh_group.add_argument(
        "--no-subs",
        action="store_true",
        help="Disable subtitles even when enabled in persistent settings.",
    )
    enh_group.add_argument(
        "--sub-langs",
        default=",".join(cfg.default_subtitle_langs),
        help=f"Comma-separated subtitle language codes (default: {','.join(cfg.default_subtitle_langs)}).",
    )
    enh_group.add_argument(
        "--clip",
        default=None,
        help="Download only a time section, e.g. '00:30-01:45' or '10-60'.",
    )
    enh_group.add_argument(
        "--sponsorblock",
        choices=("mark", "remove"),
        default=None,
        help="Mark or remove SponsorBlock segments (YouTube).",
    )
    enh_group.add_argument(
        "--no-thumbnail",
        action="store_true",
        help="Do not embed cover art / thumbnail.",
    )
    enh_group.add_argument(
        "--no-metadata",
        action="store_true",
        help="Do not embed media metadata tags.",
    )

    net_group = parser.add_argument_group("Auth, Network & Engine")
    net_group.add_argument(
        "--cookies-from-browser",
        type=_parse_browser_arg,
        default=cfg.cookies_from_browser,
        metavar="BROWSER[:PROFILE]",
        help="Import cookies from a local browser (e.g. firefox, chrome, edge:Profile 1).",
    )
    net_group.add_argument(
        "--cookies",
        type=Path,
        default=None,
        help="Path to a Netscape-format cookies.txt file.",
    )
    net_group.add_argument(
        "--delete-cookies",
        action="store_true",
        help="Automatically delete the --cookies file from disk after download finishes (security).",
    )
    net_group.add_argument(
        "--proxy",
        default=cfg.default_proxy,
        help="HTTP/HTTPS/SOCKS5 proxy URL (e.g. socks5://127.0.0.1:1080).",
    )
    net_group.add_argument(
        "--rate-limit",
        default=cfg.default_rate_limit,
        help="Max download speed (e.g. 5M, 500K).",
    )
    net_group.add_argument(
        "--fragments",
        type=int,
        default=cfg.concurrent_fragments,
        help=f"Concurrent fragment downloads for HLS/DASH (default: {cfg.concurrent_fragments}).",
    )
    net_group.add_argument(
        "--no-fallback",
        action="store_true",
        help="Disable Tier-2 generic webpage fallback extractor.",
    )
    net_group.add_argument(
        "--ffmpeg-location",
        default=cfg.ffmpeg_location,
        help="Explicit path to ffmpeg binary or directory.",
    )


def build_parser(cfg: UserConfig | None = None) -> argparse.ArgumentParser:
    cfg = cfg or load_config()
    parser = argparse.ArgumentParser(
        prog="omnidl",
        description="OmniDL — Universal Video, Audio & Image Downloader (1,800+ video & 300+ image sites).",
        epilog=(
            "Examples:\n"
            "  omnidl                                  Launch interactive wizard\n"
            "  omnidl https://youtu.be/SampleVid01     Download video (best compatible MP4)\n"
            "  omnidl https://youtu.be/... -a          Download audio only (MP3 + cover art)\n"
            "  omnidl https://example.com/gallery -i   Download photos/album in original quality\n"
            "  omnidl https://tiktok.com/... -q 1080p  Cap video resolution at 1080p\n"
            "  omnidl inspect https://...              Preview formats & metadata\n"
            "  omnidl batch urls.txt -a                Batch download links from file\n"
            "  omnidl gui                              Launch desktop GUI\n"
            "  omnidl doctor                           Check yt-dlp, gallery-dl, FFmpeg & dependencies\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("-V", "--version", action="version", version=f"omnidl {__version__}")

    subparsers = parser.add_subparsers(dest="command")

    # download
    dl_parser = subparsers.add_parser("download", help="Download a video or audio from a URL.")
    dl_parser.add_argument("url", help="Video or webpage URL.")
    _add_common_download_flags(dl_parser, cfg)

    # inspect
    insp_parser = subparsers.add_parser("inspect", help="Inspect a URL without downloading.")
    insp_parser.add_argument("url", help="Video or webpage URL.")
    insp_parser.add_argument("--playlist", action="store_true", help="Inspect full playlist entries.")
    insp_parser.add_argument(
        "--cookies-from-browser",
        type=_parse_browser_arg,
        default=cfg.cookies_from_browser,
        metavar="BROWSER[:PROFILE]",
    )
    insp_parser.add_argument("--cookies", type=Path, default=None)
    insp_parser.add_argument("--proxy", default=cfg.default_proxy)

    # batch
    batch_parser = subparsers.add_parser(
        "batch", help="Download multiple URLs from a text file or command-line list."
    )
    batch_parser.add_argument(
        "sources",
        nargs="+",
        help="Path to a .txt file of URLs (one per line) and/or multiple URLs.",
    )
    _add_common_download_flags(batch_parser, cfg)

    # gui
    subparsers.add_parser("gui", help="Launch the modern Edge WebView2 Desktop GUI.")

    # doctor
    doc_parser = subparsers.add_parser("doctor", help="Check system dependencies and FFmpeg status.")
    doc_parser.add_argument(
        "--bootstrap-ffmpeg",
        action="store_true",
        help="Download bundled static FFmpeg & FFprobe immediately if not already cached.",
    )

    # config
    cfg_parser = subparsers.add_parser("config", help="View or update persistent default settings.")
    cfg_parser.add_argument("--show", action="store_true", help="Show current configuration.")
    cfg_parser.add_argument("--reset", action="store_true", help="Reset configuration to defaults.")
    cfg_parser.add_argument(
        "--set",
        dest="set_pairs",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="Update a config field (e.g. output_dir=D:\\Videos default_quality=1080p).",
    )

    # update
    upd_parser = subparsers.add_parser(
        "update", help="Check for or install the latest yt-dlp engine update."
    )
    upd_parser.add_argument("--check", action="store_true", help="Only check without installing.")
    upd_parser.add_argument("--force", action="store_true", help="Reinstall even if already up to date.")
    upd_parser.add_argument("--reset", action="store_true", help="Reset to the bundled yt-dlp version.")

    # history
    hist_parser = subparsers.add_parser("history", help="View or search past downloads.")
    hist_parser.add_argument("--limit", type=int, default=20, help="Max entries to show (default: 20).")
    hist_parser.add_argument("--search", default=None, help="Filter history by title, URL, or platform.")
    hist_parser.add_argument("--delete", type=int, default=None, metavar="ID", help="Delete a single history record by ID.")
    hist_parser.add_argument("--clear", action="store_true", help="Clear all download history.")

    return parser


def _preprocess_argv(argv: Sequence[str]) -> list[str]:
    """Allow `omnidl <url> [flags]` and `omnidl [flags] <url>` shorthand without typing `download`."""
    args = list(argv)
    if not args:
        return args
    first = args[0]
    if first in KNOWN_SUBCOMMANDS or first in ("-h", "--help", "-V", "--version"):
        return args
    return ["download", *args]


def _request_from_args(args: argparse.Namespace, cfg: UserConfig, url: str = "") -> DownloadRequest:
    want_image = bool(getattr(args, "image", False))
    want_audio = bool(args.audio)
    if want_image and want_audio:
        raise ValueError("Cannot combine --audio (-a) and --image (-i). Choose one mode.")
    if want_image:
        mode = DownloadMode.IMAGE
    elif want_audio:
        mode = DownloadMode.AUDIO
    else:
        mode = DownloadMode.VIDEO
    quality = VideoQuality.parse(args.quality)
    audio_format = AudioFormat.parse(args.audio_format)
    image_format = ImageFormat.parse(getattr(args, "image_format", cfg.default_image_format))
    clip = ClipRange.parse(args.clip) if args.clip else None
    sub_langs = [lang.strip() for lang in (args.sub_langs or "en").split(",") if lang.strip()]
    if args.rate_limit:
        parse_rate_limit(str(args.rate_limit))
    fragments = int(args.fragments)
    if not (1 <= fragments <= 16):
        raise ValueError("Concurrent fragments (--fragments) must be between 1 and 16.")

    organize_by_platform = (
        True
        if getattr(args, "by_platform", False)
        else (False if getattr(args, "no_by_platform", False) else cfg.organize_by_platform)
    )

    return DownloadRequest(
        url=url,
        mode=mode,
        quality=quality,
        audio_format=audio_format,
        audio_bitrate=str(args.audio_bitrate),
        image_format=image_format,
        compat_mp4=not args.raw if args.raw else cfg.compat_mp4,
        output_dir=args.output,
        organize_by_platform=organize_by_platform,
        filename_template=args.template,
        allow_playlist=bool(args.playlist),
        playlist_items=args.playlist_items,
        subtitles=(
            True
            if args.subs
            else (False if getattr(args, "no_subs", False) else cfg.default_subtitles)
        ),
        subtitle_langs=sub_langs,
        embed_thumbnail=(not args.no_thumbnail) and cfg.embed_thumbnail,
        embed_metadata=(not args.no_metadata) and cfg.embed_metadata,
        clip=clip,
        sponsorblock=args.sponsorblock if args.sponsorblock is not None else cfg.sponsorblock,
        cookies_from_browser=args.cookies_from_browser,
        cookies_file=args.cookies,
        auto_delete_cookies_file=bool(getattr(args, "delete_cookies", False)),
        proxy=args.proxy,
        rate_limit=args.rate_limit,
        archive_file=args.archive,
        concurrent_fragments=fragments,
        allow_fallback_extractor=not args.no_fallback,
        ffmpeg_location=args.ffmpeg_location,
        overwrite=bool(args.overwrite),
    )


def _render_media_info(info: MediaInfo) -> None:
    lines = [
        f"[bold cyan]Title:[/bold cyan] {_esc(info.title)}",
        f"[bold cyan]Platform:[/bold cyan] {_esc(info.platform)}  ([dim]{_esc(info.extractor)}[/dim])",
        f"[bold cyan]Uploader:[/bold cyan] {_esc(info.uploader or 'Unknown')}",
        f"[bold cyan]Duration:[/bold cyan] {'LIVE' if info.is_live else _format_duration(info.duration_seconds)}",
    ]
    if info.is_playlist:
        lines.append(f"[bold cyan]Playlist Items:[/bold cyan] {info.playlist_count or 'Unknown'}")
    if info.video_heights:
        heights_str = ", ".join(f"{h}p" for h in info.video_heights[:8])
        lines.append(f"[bold cyan]Available Resolutions:[/bold cyan] {heights_str}")

    if info.media_kind == "image":
        est_img = estimate_download_size(info, mode=DownloadMode.IMAGE)
        detail = f" ({est_img.detail})" if est_img.detail else ""
        lines.append(f"[bold cyan]Image Gallery:[/bold cyan] {est_img.label}{detail}")
    elif not info.is_playlist and not info.is_live:
        est_best = estimate_download_size(info, mode=DownloadMode.VIDEO, quality=VideoQuality.BEST)
        est_720 = estimate_download_size(info, mode=DownloadMode.VIDEO, quality=VideoQuality.HD_720)
        est_mp3 = estimate_download_size(
            info, mode=DownloadMode.AUDIO, audio_format=AudioFormat.MP3, audio_bitrate="192"
        )
        lines.append(
            f"[bold cyan]Estimated Sizes:[/bold cyan] "
            f"Best Video {est_best.label}  |  720p {est_720.label}  |  MP3 (192k) {est_mp3.label}"
        )

    _get_console().print(Panel("\n".join(lines), title="Media Inspection", border_style="cyan"))

    if info.formats:
        table = Table(title="Top Streams", show_lines=False)
        table.add_column("ID", style="dim")
        table.add_column("Type")
        table.add_column("Ext")
        table.add_column("Resolution")
        table.add_column("FPS", justify="right")
        table.add_column("Codecs")
        table.add_column("Size", justify="right")

        # Show up to 15 most relevant formats (highest video + top audio)
        video_fmts = sorted(
            [f for f in info.formats if f.is_video],
            key=lambda f: (f.height or 0, f.fps or 0, f.filesize_bytes or 0),
            reverse=True,
        )[:10]
        audio_fmts = sorted(
            [f for f in info.formats if f.is_audio_only],
            key=lambda f: (f.abr or 0, f.filesize_bytes or 0),
            reverse=True,
        )[:5]

        for fmt in [*video_fmts, *audio_fmts]:
            kind = "[green]Audio[/green]" if fmt.is_audio_only else "[blue]Video[/blue]"
            codecs = (
                f"{fmt.acodec}"
                if fmt.is_audio_only
                else f"{fmt.vcodec or '-'}/{fmt.acodec or 'none'}"
            )
            table.add_row(
                fmt.format_id,
                kind,
                fmt.ext,
                fmt.resolution,
                f"{fmt.fps:.0f}" if fmt.fps else "-",
                codecs[:28],
                _format_bytes(fmt.filesize_bytes),
            )
        _get_console().print(table)


def _render_result(result: DownloadResult) -> None:
    if result.success:
        if result.skipped:
            _get_console().print(f"[yellow]Skipped (already in archive):[/yellow] {_esc(result.url)}")
            return
        files_text = "\n".join(f"  • {_esc(str(p))}" for p in result.output_files) or "  (Saved to output folder)"
        if result.warning_message:
            missing_lines = ""
            if result.failed_items:
                missing_lines = "\n[bold yellow]Missing Items:[/bold yellow]\n" + "\n".join(
                    f"  - {_esc(item)}" for item in result.failed_items[:15]
                )
                if len(result.failed_items) > 15:
                    missing_lines += f"\n  ... and {len(result.failed_items) - 15} more"
            _get_console().print(
                Panel(
                    f"[bold yellow]Partial Download Complete[/bold yellow] ({result.elapsed_seconds:.1f}s via {_esc(result.extractor_used)})\n"
                    f"[bold]Title:[/bold] {_esc(result.title or 'Media')}\n"
                    f"[bold]Platform:[/bold] {_esc(result.platform)}  |  [bold]Mode:[/bold] {result.mode.value}\n"
                    f"[bold yellow]Notice:[/bold yellow] {_esc(result.warning_message)}"
                    f"{missing_lines}\n"
                    f"[bold]Saved Files:[/bold]\n{files_text}",
                    border_style="yellow",
                )
            )
            return
        _get_console().print(
            Panel(
                f"[bold green]Download Complete[/bold green] ({result.elapsed_seconds:.1f}s via {_esc(result.extractor_used)})\n"
                f"[bold]Title:[/bold] {_esc(result.title or 'Media')}\n"
                f"[bold]Platform:[/bold] {_esc(result.platform)}  |  [bold]Mode:[/bold] {result.mode.value}\n"
                f"[bold]Saved Files:[/bold]\n{files_text}",
                border_style="green",
            )
        )
    else:
        body = f"[bold red]{_esc(result.error_message or 'Download failed')}[/bold red]"
        if result.suggestion:
            body += f"\n\n[bold yellow]Tip:[/bold yellow] {_esc(result.suggestion)}"
        _get_console().print(Panel(body, title=f"Failed ({_esc(result.error_category or 'error')})", border_style="red"))


def _execute_download_with_progress(
    engine: DownloadEngine,
    request: DownloadRequest,
) -> DownloadResult:
    cancel_event = threading.Event()
    prev_handler = signal.getsignal(signal.SIGINT)

    def _on_sigint(_signum: int, _frame: object) -> None:
        # Signal-safe: only set the Event flag (never write to Rich console inside signal handler)
        cancel_event.set()

    with contextlib.suppress(ValueError):
        signal.signal(signal.SIGINT, _on_sigint)

    try:
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(bar_width=32),
            TextColumn("{task.percentage:>5.1f}%"),
            DownloadColumn(),
            TransferSpeedColumn(),
            TimeRemainingColumn(),
            console=_get_console(),
            transient=True,
        ) as progress:
            task_id = progress.add_task(f"Connecting ({_esc(detect_platform(request.url))})...", total=100)

            def _on_progress(ev: ProgressEvent) -> None:
                desc = ev.filename or ev.message or ev.status
                if len(desc) > 45:
                    desc = desc[:42] + "..."
                safe_desc = _esc(desc)
                if ev.total_bytes and ev.downloaded_bytes is not None:
                    progress.update(
                        task_id,
                        total=ev.total_bytes,
                        completed=ev.downloaded_bytes,
                        description=f"[cyan]{safe_desc}[/cyan]",
                    )
                elif ev.percent is not None:
                    progress.update(
                        task_id,
                        total=100,
                        completed=ev.percent,
                        description=f"[cyan]{safe_desc}[/cyan]",
                    )
                else:
                    progress.update(task_id, description=f"[yellow]{_esc(ev.message)}[/yellow]")

            return engine.download(request, on_progress=_on_progress, cancel_event=cancel_event)
    finally:
        with contextlib.suppress(ValueError):
            signal.signal(signal.SIGINT, prev_handler)


def _run_interactive_wizard(cfg: UserConfig) -> int:
    console = _get_console()
    console.print(
        Panel(
            "[bold cyan]OmniDL[/bold cyan] — Universal Video, Audio & Image Downloader\n"
            "[dim]Supports 1,800+ video/audio sites (yt-dlp), 300+ image/gallery sites (gallery-dl), and Spotify matching[/dim]",
            border_style="cyan",
        )
    )

    engine = DownloadEngine(ffmpeg_location=cfg.ffmpeg_location, auto_fetch_ffmpeg=True)

    while True:
        raw_url = Prompt.ask("\n[bold]Paste video/audio URL[/bold] (or 'q' to quit)").strip()
        if raw_url.lower() in ("q", "quit", "exit"):
            return 0
        try:
            url = normalize_url(raw_url)
        except OmniDLError as exc:
            console.print(f"[red]{exc}[/red]")
            continue

        is_pure_pl, is_vid_in_pl = has_playlist_context(url)
        allow_playlist = is_pure_pl
        if is_vid_in_pl:
            allow_playlist = Confirm.ask(
                "This link contains a playlist. Download the ENTIRE playlist?",
                default=False,
            )

        with console.status(f"[cyan]Inspecting {detect_platform(url)} link...[/cyan]"):
            try:
                info = engine.probe(
                    url,
                    cookies_from_browser=cfg.cookies_from_browser,
                    allow_playlist=allow_playlist,
                )
                _render_media_info(info)
            except OmniDLError as exc:
                console.print(f"[yellow]Preview unavailable ({exc}); will still attempt download.[/yellow]")

        mode_choice = Prompt.ask(
            "Download mode",
            choices=["video", "audio", "image"],
            default=cfg.default_mode,
        )
        mode = DownloadMode(mode_choice)

        quality = VideoQuality.parse(cfg.default_quality)
        audio_fmt = AudioFormat.parse(cfg.default_audio_format)
        audio_bitrate = cfg.default_audio_bitrate
        image_fmt = ImageFormat.parse(cfg.default_image_format)
        compat_mp4 = cfg.compat_mp4
        subtitles = False

        if mode == DownloadMode.VIDEO:
            q_choice = Prompt.ask(
                "Max resolution",
                choices=["best", "2160p", "1440p", "1080p", "720p", "480p", "360p"],
                default=cfg.default_quality,
            )
            quality = VideoQuality.parse(q_choice)
            compat_mp4 = Confirm.ask("Prefer universal MP4 (H.264/AAC) compatibility?", default=cfg.compat_mp4)
            subtitles = Confirm.ask(
                "Download & embed subtitles (if available)?",
                default=cfg.default_subtitles,
            )
        elif mode == DownloadMode.AUDIO:
            af_choice = Prompt.ask(
                "Audio format",
                choices=["mp3", "m4a", "opus", "flac", "wav", "best"],
                default=cfg.default_audio_format,
            )
            audio_fmt = AudioFormat.parse(af_choice)
            if audio_fmt in (AudioFormat.MP3, AudioFormat.M4A, AudioFormat.OPUS):
                audio_bitrate = Prompt.ask(
                    "Bitrate (kbps)",
                    choices=["320", "256", "192", "128"],
                    default=cfg.default_audio_bitrate if cfg.default_audio_bitrate in ("320", "256", "192", "128") else "192",
                )
        else:
            img_choice = Prompt.ask(
                "Image format",
                choices=["original", "jpg", "png", "webp"],
                default=cfg.default_image_format,
            )
            image_fmt = ImageFormat.parse(img_choice)

        out_dir_str = Prompt.ask("Output folder", default=str(cfg.output_path))
        req = DownloadRequest(
            url=url,
            mode=mode,
            quality=quality,
            audio_format=audio_fmt,
            audio_bitrate=audio_bitrate,
            image_format=image_fmt,
            compat_mp4=compat_mp4,
            output_dir=Path(out_dir_str).expanduser(),
            organize_by_platform=cfg.organize_by_platform,
            allow_playlist=allow_playlist,
            subtitles=subtitles,
            subtitle_langs=list(cfg.default_subtitle_langs),
            embed_thumbnail=cfg.embed_thumbnail,
            embed_metadata=cfg.embed_metadata,
            sponsorblock=cfg.sponsorblock,
            cookies_from_browser=cfg.cookies_from_browser,
            proxy=cfg.default_proxy,
            rate_limit=cfg.default_rate_limit,
            concurrent_fragments=cfg.concurrent_fragments,
            ffmpeg_location=cfg.ffmpeg_location,
        )

        result = _execute_download_with_progress(engine, req)
        _render_result(result)

        if not Confirm.ask("\nDownload another link?", default=True):
            return 0


def _cmd_doctor(bootstrap_ffmpeg: bool) -> int:
    console = _get_console()
    if bootstrap_ffmpeg:
        with console.status("[cyan]Fetching static FFmpeg & FFprobe binaries...[/cyan]"):
            report = run_doctor(auto_fetch_ffmpeg=True)
    else:
        report = run_doctor(auto_fetch_ffmpeg=False)

    table = Table(title="OmniDL System Diagnostics")
    table.add_column("Component", style="bold")
    table.add_column("Status")
    table.add_column("Details")
    table.add_column("Action / Tip")

    style_map = {
        "ok": "[bold green]OK[/bold green]",
        "warn": "[bold yellow]WARN[/bold yellow]",
        "missing": "[bold red]MISSING[/bold red]",
    }
    for check in report.checks:
        table.add_row(
            check.name,
            style_map.get(check.status, check.status),
            check.detail,
            check.fix_hint or "-",
        )
    console.print(table)
    return 0 if report.healthy else 1


def _cmd_config(args: argparse.Namespace) -> int:
    console = _get_console()
    if args.reset:
        cfg = reset_config()
        console.print(f"[green]Configuration reset to defaults[/green] ({get_config_path()})")
    else:
        cfg = load_config()

    if args.set_pairs:
        bool_fields = {
            "compat_mp4",
            "embed_thumbnail",
            "embed_metadata",
            "auto_update_engine",
            "organize_by_platform",
            "check_app_updates",
            "default_subtitles",
            "short_video_best_quality",
        }
        int_fields = {"concurrent_fragments"}
        float_fields = {"last_update_check_ts", "last_app_update_check_ts"}
        list_fields = {"default_subtitle_langs"}
        valid_proxy_schemes = (
            "http://",
            "https://",
            "socks4://",
            "socks4a://",
            "socks5://",
            "socks5h://",
        )
        for pair in args.set_pairs:
            if "=" not in pair:
                console.print(f"[red]Invalid --set format '{pair}'. Use KEY=VALUE.[/red]")
                return 2
            key, val = pair.split("=", 1)
            key = key.strip()
            val = val.strip()
            if key not in UserConfig.__dataclass_fields__:
                valid = ", ".join(UserConfig.__dataclass_fields__.keys())
                console.print(f"[red]Unknown config key '{key}'. Valid keys: {valid}[/red]")
                return 2
            try:
                if key in bool_fields:
                    low = val.lower()
                    if low in ("1", "true", "yes", "on"):
                        setattr(cfg, key, True)
                    elif low in ("0", "false", "no", "off"):
                        setattr(cfg, key, False)
                    else:
                        raise ValueError(f"Invalid boolean '{val}' for '{key}'. Use true/false.")
                elif key in int_fields:
                    try:
                        n_val = int(val)
                    except ValueError as exc:
                        raise ValueError(f"'{key}' must be an integer.") from exc
                    if key == "concurrent_fragments" and not (1 <= n_val <= 16):
                        raise ValueError("concurrent_fragments must be between 1 and 16.")
                    setattr(cfg, key, n_val)
                elif key in float_fields:
                    try:
                        setattr(cfg, key, float(val))
                    except ValueError as exc:
                        raise ValueError(f"'{key}' must be a number.") from exc
                elif key in list_fields:
                    setattr(cfg, key, normalize_subtitle_langs(val))
                elif key == "output_dir":
                    if not val or val.lower() in ("none", "null"):
                        raise ValueError("output_dir cannot be empty.")
                    setattr(cfg, key, val)
                elif key == "default_mode":
                    low = val.lower()
                    if low not in ("video", "audio", "image"):
                        raise ValueError("default_mode must be 'video', 'audio', or 'image'.")
                    setattr(cfg, key, low)
                elif key == "default_quality":
                    setattr(cfg, key, VideoQuality.parse(val).value)
                elif key == "default_audio_format":
                    setattr(cfg, key, AudioFormat.parse(val).value)
                elif key == "default_audio_bitrate":
                    raw_br = val.lower().rstrip("k")
                    if raw_br in ("0", "vbr"):
                        setattr(cfg, key, "0")
                    elif raw_br.isdigit() and 32 <= int(raw_br) <= 512:
                        setattr(cfg, key, raw_br)
                    else:
                        raise ValueError(
                            f"Invalid audio bitrate '{val}'. Choose '0' (VBR) or 32–512 kbps."
                        )
                elif key == "default_image_format":
                    setattr(cfg, key, ImageFormat.parse(val).value)
                elif key == "default_rate_limit":
                    if val.lower() in ("none", "null", ""):
                        setattr(cfg, key, None)
                    else:
                        parse_rate_limit(val)
                        setattr(cfg, key, val)
                elif key == "default_proxy":
                    if val.lower() in ("none", "null", ""):
                        setattr(cfg, key, None)
                    elif not val.lower().startswith(valid_proxy_schemes):
                        raise ValueError(
                            "default_proxy must start with http://, https://, socks4://, or socks5://."
                        )
                    elif proxy_has_credentials(val):
                        raise ValueError(
                            "Proxy credentials (user:pass@) cannot be saved in config.json for security. "
                            "Pass --proxy per command instead."
                        )
                    else:
                        setattr(cfg, key, val)
                elif key == "theme":
                    low = val.lower()
                    if low not in ("dark", "light"):
                        raise ValueError("theme must be 'dark' or 'light'.")
                    setattr(cfg, key, low)
                elif key == "palette":
                    low = val.lower()
                    if low != "indigo":
                        raise ValueError("palette must be 'indigo' (Graphite Indigo).")
                    setattr(cfg, key, low)
                elif key == "cookies_from_browser":
                    low = val.lower()
                    if low in ("none", "null", ""):
                        setattr(cfg, key, None)
                    else:
                        base_browser, *rest = val.split(":", 1)
                        b_low = base_browser.strip().lower()
                        if b_low not in BROWSERS:
                            raise ValueError(
                                f"cookies_from_browser must be one of: {', '.join(BROWSERS)} (optional :Profile)."
                            )
                        prof = rest[0].strip() if rest else ""
                        setattr(cfg, key, f"{b_low}:{prof}" if prof else b_low)
                elif key == "sponsorblock":
                    sb = val.lower()
                    if sb in ("none", "null", "off", ""):
                        setattr(cfg, key, None)
                    elif sb in ("mark", "remove"):
                        setattr(cfg, key, sb)
                    else:
                        raise ValueError("sponsorblock must be 'off', 'mark', or 'remove'.")
                elif val.lower() in ("none", "null", ""):
                    setattr(cfg, key, None)
                else:
                    setattr(cfg, key, val)
            except ValueError as exc:
                console.print(f"[red]{exc}[/red]")
                return 2
        path = save_config(cfg)
        console.print(f"[green]Saved configuration to {path}[/green]")

    table = Table(title=f"OmniDL Configuration ({get_config_path()})")
    table.add_column("Key", style="cyan")
    table.add_column("Value")
    for field_name in UserConfig.__dataclass_fields__:
        raw_val = getattr(cfg, field_name)
        display_val = redact_sensitive_text(str(raw_val)) if field_name == "default_proxy" and raw_val else str(raw_val)
        table.add_row(field_name, _esc(display_val))
    console.print(table)
    return 0


def _cmd_update(args: argparse.Namespace) -> int:
    console = _get_console()
    if args.reset:
        ver = reset_engine_overlay()
        console.print(f"[green]Reset engine to bundled yt-dlp v{ver}.[/green]")
        return 0

    if args.check:
        with console.status("[cyan]Checking PyPI & GitHub for latest updates...[/cyan]"):
            chk = check_for_updates()
            app_chk = check_for_app_update(__version__)
        if chk.error:
            console.print(f"[red]Engine update check failed:[/red] {chk.error}")
            return 1
        if chk.update_available:
            parts: list[str] = []
            if chk.latest_version != chk.current_version:
                parts.append(f"yt-dlp v{chk.current_version} -> v{chk.latest_version}")
            if (
                chk.gallery_dl_latest
                and chk.gallery_dl_current
                and chk.gallery_dl_latest != chk.gallery_dl_current
            ):
                parts.append(f"gallery-dl v{chk.gallery_dl_current} -> v{chk.gallery_dl_latest}")
            if not parts:
                parts.append(f"yt-dlp v{chk.latest_version}")
            console.print(
                f"[bold yellow]Engine update available:[/bold yellow] {', '.join(parts)}\n"
                "Run [cyan]omnidl update[/cyan] to install."
            )
        else:
            console.print(
                f"[bold green]Engines are up to date (yt-dlp v{chk.current_version}).[/bold green]"
            )

        if not app_chk.error:
            if app_chk.update_available:
                console.print(
                    f"[bold yellow]New OmniDL app release available:[/bold yellow] v{app_chk.current_version} -> v{app_chk.latest_version}\n"
                    f"Download: {app_chk.release_url}"
                )
            else:
                console.print(f"[green]OmniDL app is up to date (v{app_chk.current_version}).[/green]")
        return 0

    with console.status("[cyan]Checking and updating yt-dlp engine...[/cyan]"):
        res = install_update(force=bool(args.force))
        app_chk = check_for_app_update(__version__)
    if res.success:
        style = "bold green" if res.updated else "green"
        console.print(f"[{style}]{res.message}[/{style}]")
        if not app_chk.error and app_chk.update_available:
            console.print(
                f"[bold yellow]New OmniDL app release available:[/bold yellow] v{app_chk.current_version} -> v{app_chk.latest_version} ({app_chk.release_url})"
            )
        return 0
    console.print(f"[bold red]{res.message}[/bold red]")
    return 1


def _cmd_history(args: argparse.Namespace) -> int:
    console = _get_console()
    store = HistoryStore()
    if args.delete is not None:
        if store.delete_entry(int(args.delete)):
            console.print(f"[green]Deleted history record #{args.delete}.[/green]")
            return 0
        console.print(f"[yellow]No history record found with ID #{args.delete}.[/yellow]")
        return 1
    if args.clear:
        deleted = store.clear()
        console.print(f"[green]Cleared {deleted} history record(s).[/green]")
        return 0

    entries = store.list_entries(limit=max(1, args.limit), search=args.search)
    if not entries:
        console.print("[dim]No download history entries found.[/dim]")
        return 0

    table = Table(title=f"OmniDL Download History ({len(entries)} shown)")
    table.add_column("ID", style="dim", justify="right")
    table.add_column("Date", style="dim")
    table.add_column("Status")
    table.add_column("Platform")
    table.add_column("Format")
    table.add_column("Size", justify="right")
    table.add_column("Title")

    status_styles = {
        "completed": "[green]OK[/green]",
        "skipped": "[yellow]SKIP[/yellow]",
        "cancelled": "[yellow]CANCEL[/yellow]",
        "failed": "[red]FAIL[/red]",
    }
    for item in entries:
        title_short = item.title[:55] + "..." if len(item.title) > 58 else item.title
        table.add_row(
            str(item.id),
            item.created_at,
            status_styles.get(item.status, item.status),
            _esc(item.platform),
            _esc(item.format_summary),
            format_size_bytes(item.total_size_bytes, exact=True) if item.total_size_bytes else "-",
            _esc(title_short),
        )
    console.print(table)
    return 0


def _cmd_batch(args: argparse.Namespace, cfg: UserConfig) -> int:
    console = _get_console()
    urls: list[str] = []
    skipped_warnings: list[str] = []
    for src in args.sources:
        p = Path(src)
        if p.is_file():
            urls.extend(load_urls_from_file(p, warnings_out=skipped_warnings))
        else:
            try:
                urls.append(normalize_url(src))
            except OmniDLError as exc:
                skipped_warnings.append(f"{src}: {exc}")

    for warn in skipped_warnings:
        console.print(f"[yellow]Skipping invalid batch entry:[/yellow] {_esc(warn)}")

    if not urls:
        console.print("[yellow]No valid URLs found to download.[/yellow]")
        return 1

    template_req = _request_from_args(args, cfg, url=urls[0])
    engine = DownloadEngine(ffmpeg_location=template_req.ffmpeg_location, auto_fetch_ffmpeg=True)

    console.print(f"[bold cyan]Starting batch download of {len(urls)} link(s)...[/bold cyan]")

    cancel_event = threading.Event()
    prev_handler = signal.getsignal(signal.SIGINT)

    def _on_sigint(_signum: int, _frame: object) -> None:
        cancel_event.set()

    with contextlib.suppress(ValueError):
        signal.signal(signal.SIGINT, _on_sigint)

    def _on_item_done(idx: int, total: int, res: DownloadResult) -> None:
        if res.success:
            tag = "[yellow]SKIP[/yellow]" if res.skipped else "[green]OK[/green]"
            console.print(f"[{idx}/{total}] {tag} {_esc(res.title or res.url)}")
        else:
            console.print(
                f"[{idx}/{total}] [red]FAIL[/red] {_esc(res.url)} — {_esc(res.error_message or 'error')}"
            )

    try:
        summary = engine.download_batch(
            urls,
            template_req,
            on_item_complete=_on_item_done,
            cancel_event=cancel_event,
        )
    finally:
        with contextlib.suppress(ValueError):
            signal.signal(signal.SIGINT, prev_handler)

    if cancel_event.is_set():
        console.print("[yellow]Batch download cancelled by user.[/yellow]")

    console.print(
        Panel(
            f"[bold]Total:[/bold] {summary.total}  |  "
            f"[green]Succeeded:[/green] {summary.succeeded}  |  "
            f"[yellow]Skipped:[/yellow] {summary.skipped}  |  "
            f"[red]Failed:[/red] {summary.failed}",
            title="Batch Summary",
            border_style="green" if (summary.failed == 0 and not cancel_event.is_set()) else "yellow",
        )
    )
    return 0 if (summary.failed == 0 and not cancel_event.is_set()) else 1


def main(argv: Sequence[str] | None = None) -> int:
    with contextlib.suppress(Exception):
        configure_logging()
    cfg = load_config()
    raw_argv = list(sys.argv[1:] if argv is None else argv)

    if not raw_argv:
        return _run_interactive_wizard(cfg)

    processed = _preprocess_argv(raw_argv)
    parser = build_parser(cfg)
    args = parser.parse_args(processed)

    if args.command == "doctor":
        return _cmd_doctor(bootstrap_ffmpeg=bool(args.bootstrap_ffmpeg))

    if args.command == "config":
        return _cmd_config(args)

    if args.command == "update":
        return _cmd_update(args)

    if args.command == "history":
        return _cmd_history(args)

    if args.command == "gui":
        from .webui import launch_modern_gui

        launch_modern_gui()
        return 0

    if args.command == "inspect":
        console = _get_console()
        engine = DownloadEngine(ffmpeg_location=cfg.ffmpeg_location, auto_fetch_ffmpeg=False)
        try:
            with console.status("[cyan]Probing URL...[/cyan]"):
                info = engine.probe(
                    args.url,
                    cookies_from_browser=args.cookies_from_browser,
                    cookies_file=args.cookies,
                    proxy=args.proxy,
                    allow_playlist=bool(args.playlist),
                )
            _render_media_info(info)
            return 0
        except OmniDLError as exc:
            console.print(f"[bold red]{exc}[/bold red]")
            if exc.suggestion:
                console.print(f"[yellow]Tip: {exc.suggestion}[/yellow]")
            return 1

    if args.command == "batch":
        try:
            return _cmd_batch(args, cfg)
        except (ValueError, FileNotFoundError, OmniDLError) as exc:
            _get_console().print(f"[bold red]{exc}[/bold red]")
            return 1

    if args.command == "download":
        try:
            req = _request_from_args(args, cfg, url=args.url)
        except ValueError as exc:
            _get_console().print(f"[bold red]{exc}[/bold red]")
            return 2

        engine = DownloadEngine(ffmpeg_location=req.ffmpeg_location, auto_fetch_ffmpeg=True)
        result = _execute_download_with_progress(engine, req)
        _render_result(result)
        return 0 if result.success else 1

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
