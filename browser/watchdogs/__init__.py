"""Reexporta los watchdogs del navegador."""

from .aboutblank_watchdog import AboutBlankWatchdog
from .crash_watchdog import CrashWatchdog
from .downloads_watchdog import DownloadsWatchdog
from .dom_watchdog import DOMWatchdog
from .default_action_watchdog import DefaultActionWatchdog
from .permissions_watchdog import PermissionsWatchdog
from .popups_watchdog import PopupsWatchdog
from .local_browser_watchdog import LocalBrowserWatchdog
from .screenshot_watchdog import ScreenshotWatchdog
from .security_watchdog import SecurityWatchdog
from .storage_state_watchdog import StorageStateWatchdog

__all__ = [
    "AboutBlankWatchdog", 
    "CrashWatchdog", 
    "DownloadsWatchdog", 
    "DOMWatchdog", 
    "DefaultActionWatchdog",
    "PermissionsWatchdog",
    "PopupsWatchdog",
    "LocalBrowserWatchdog",
    "ScreenshotWatchdog",
    "SecurityWatchdog",
    "StorageStateWatchdog"
]
