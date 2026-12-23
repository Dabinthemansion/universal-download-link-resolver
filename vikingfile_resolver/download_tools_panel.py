"""Compatibility facade for the Download Tools page.

The panel implementation lives in the :mod:`vikingfile_resolver.download_tools`
package. This module keeps the original import path and the ``filedialog`` and
``messagebox`` module names used by existing checks and tools.
"""

from __future__ import annotations

from tkinter import filedialog, messagebox  # noqa: F401

from .download_tools import DownloadToolsPanel
from .download_tools.base import (
    MAX_DUPLICATE_ROWS,
    MAX_HEALTH_ROWS,
    MAX_HISTORY_ROWS,
    OUTCOME_GLYPHS,
    TONE_KEYS,
    _safe_export_name,
    _shorten,
)

__all__ = ["DownloadToolsPanel"]
