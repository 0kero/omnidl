"""OmniDL — Universal Python Video & Audio Downloader."""

from .updater import (
    UpdateCheckResult,
    UpdateInstallResult,
    activate_engine_overlay,
    check_for_updates,
    get_active_ytdlp_version,
    install_update,
    reset_engine_overlay,
)

# Activate any downloaded yt-dlp overlay before yt_dlp is imported anywhere
activate_engine_overlay()

from .config import UserConfig, load_config, reset_config, save_config  # noqa: E402
from .doctor import DoctorReport, run_doctor  # noqa: E402
from .engine import DownloadEngine  # noqa: E402
from .errors import (  # noqa: E402
    AuthenticationRequiredError,
    DownloadCancelledError,
    DRMProtectedError,
    GeoRestrictedError,
    InvalidURLError,
    MissingDependencyError,
    NetworkError,
    OmniDLError,
    RateLimitedError,
    UnavailableMediaError,
    UnsupportedSiteError,
)
from .history import HistoryEntry, HistoryStore  # noqa: E402
from .models import (  # noqa: E402
    AudioFormat,
    BatchSummary,
    ClipRange,
    DownloadMode,
    DownloadRequest,
    DownloadResult,
    FormatOption,
    MediaInfo,
    ProgressEvent,
    VideoQuality,
)
from .queue_manager import QueueItem, QueueManager  # noqa: E402
from .size_estimator import SizeEstimate, estimate_download_size, format_size_bytes  # noqa: E402

__version__ = "2.4.1"

__all__ = [
    "__version__",
    "AudioFormat",
    "AuthenticationRequiredError",
    "BatchSummary",
    "ClipRange",
    "DoctorReport",
    "DownloadCancelledError",
    "DownloadEngine",
    "DownloadMode",
    "DownloadRequest",
    "DownloadResult",
    "DRMProtectedError",
    "FormatOption",
    "GeoRestrictedError",
    "HistoryEntry",
    "HistoryStore",
    "InvalidURLError",
    "MediaInfo",
    "MissingDependencyError",
    "NetworkError",
    "OmniDLError",
    "ProgressEvent",
    "QueueItem",
    "QueueManager",
    "RateLimitedError",
    "SizeEstimate",
    "UnavailableMediaError",
    "UnsupportedSiteError",
    "UpdateCheckResult",
    "UpdateInstallResult",
    "UserConfig",
    "VideoQuality",
    "activate_engine_overlay",
    "check_for_updates",
    "estimate_download_size",
    "format_size_bytes",
    "get_active_ytdlp_version",
    "install_update",
    "load_config",
    "reset_config",
    "reset_engine_overlay",
    "run_doctor",
    "save_config",
]
