"""Modern Edge WebView2 Desktop UI for OmniDL v3.0 (powered by pywebview)."""

from .app import launch_modern_gui
from .bridge import WebUIBridge

__all__ = ["WebUIBridge", "launch_modern_gui"]
