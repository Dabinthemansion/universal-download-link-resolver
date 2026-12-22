"""Environment sanitizing for every child process started by the app."""

from __future__ import annotations

import os
from typing import Mapping

# Provider credentials belong to the resolver only. They are removed from every
# download-manager or helper process environment, regardless of letter case.
PROVIDER_ENV_NAMES = (
    "PIXELDRAIN_API_KEY",
    "GOFILE_TOKEN",
    "MEDIAFIRE_SESSION_TOKEN",
    "GOOGLE_DRIVE_API_KEY",
    "GOOGLE_DRIVE_ACCESS_TOKEN",
    "DROPBOX_ACCESS_TOKEN",
    "ONEDRIVE_ACCESS_TOKEN",
)
_PROVIDER_ENV_SET = {name.upper() for name in PROVIDER_ENV_NAMES}


def clean_child_environment(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return a child-process environment without the resolver's API tokens."""
    source = os.environ if env is None else env
    return {
        key: value
        for key, value in source.items()
        if str(key).upper() not in _PROVIDER_ENV_SET
    }
