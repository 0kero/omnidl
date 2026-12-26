"""OmniDL Desktop GUI package."""

from .app import launch_gui
from .helpers import handle_non_latin_ctrl_shortcut as _handle_non_latin_ctrl_shortcut

__all__ = ["launch_gui", "_handle_non_latin_ctrl_shortcut"]
