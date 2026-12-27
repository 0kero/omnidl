"""OmniDL — Universal Python Video, Audio & Image Downloader."""

__version__ = "3.5.0"

from .updater import (
    AppUpdateCheckResult,
    UpdateCheckResult,
    UpdateInstallResult,
    activate_engine_overlay,
    check_for_app_update,
    check_for_updates,
    get_active_gallery_dl_version,
    get_active_ytdlp_version,
    install_update,
    reset_engine_overlay,
)

# Activate any downloaded yt-dlp overlay before yt_dlp is imported anywhere
activate_engine_overlay()

from .config import UserConfig, load_config, reset_config, save_config  # noqa: E402
from .doctor import DoctorReport, run_doctor  # noqa: E402
from .engine import DownloadEngine, preflight_storage_check  # noqa: E402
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
    StorageError,
    UnavailableMediaError,
    UnsupportedSiteError,
)
from .history import HistoryEntry, HistoryStore  # noqa: E402
from .logging_setup import configure_logging, get_log_file_path  # noqa: E402
from .models import (  # noqa: E402
    AudioFormat,
    BatchSummary,
    ClipRange,
    DownloadMode,
    DownloadRequest,
    DownloadResult,
    FormatOption,
    ImageFormat,
    MediaInfo,
    ProgressEvent,
    VideoQuality,
)
from .queue_manager import QueueItem, QueueManager  # noqa: E402
from .queue_store import QueueStore  # noqa: E402
from .service import OmniDLService  # noqa: E402
from .size_estimator import SizeEstimate, estimate_download_size, format_size_bytes  # noqa: E402

__all__ = [
    "__version__",
    "AppUpdateCheckResult",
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
    "ImageFormat",
    "InvalidURLError",
    "MediaInfo",
    "MissingDependencyError",
    "NetworkError",
    "OmniDLError",
    "OmniDLService",
    "ProgressEvent",
    "QueueItem",
    "QueueManager",
    "QueueStore",
    "RateLimitedError",
    "SizeEstimate",
    "StorageError",
    "UnavailableMediaError",
    "UnsupportedSiteError",
    "UpdateCheckResult",
    "UpdateInstallResult",
    "UserConfig",
    "VideoQuality",
    "activate_engine_overlay",
    "check_for_app_update",
    "check_for_updates",
    "configure_logging",
    "estimate_download_size",
    "format_size_bytes",
    "get_active_gallery_dl_version",
    "get_active_ytdlp_version",
    "get_log_file_path",
    "install_update",
    "load_config",
    "preflight_storage_check",
    "reset_config",
    "reset_engine_overlay",
    "run_doctor",
    "save_config",
]
