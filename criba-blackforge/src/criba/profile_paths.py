"""One writable profile root for the desktop and its shared services.

Explicit paths supplied by callers (for example a database or model config)
remain authoritative. Without CRIBASHADOW_HOME, preserve the historic
per-user location. Resolution never creates a directory or migrates data.
"""
from __future__ import annotations

import os
from pathlib import Path


def profile_root() -> Path:
    override = os.environ.get("CRIBASHADOW_HOME")
    if override:
        return Path(override).expanduser().absolute()
    return (Path(os.environ.get("LOCALAPPDATA") or Path.home())
            / "CRIBA-Blackforge").expanduser().absolute()
