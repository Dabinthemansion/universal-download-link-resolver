"""Environment sanitizing for every child process started by the app."""

from __future__ import annotations

import os
from typing import Mapping

from .providers import RESERVED_CREDENTIAL_ENV_NAMES, provider_credential_env_names

# Provider credentials belong to the resolver only. They are removed from every
# download-manager or helper process environment, regardless of letter case.
# This snapshot matches the built-in providers; clean_child_environment() reads
# the live registry so registered extensions are covered too.
PROVIDER_ENV_NAMES = tuple(
    dict.fromkeys(
        (
            *provider_credential_env_names(),
            *sorted(RESERVED_CREDENTIAL_ENV_NAMES),
        )
    )
)


def _credential_names() -> set[str]:
    return {
        name.upper()
        for name in (
            *provider_credential_env_names(),
            *RESERVED_CREDENTIAL_ENV_NAMES,
        )
    }


def clean_child_environment(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return a child-process environment without the resolver's API tokens."""
    source = os.environ if env is None else env
    blocked = _credential_names()
    return {
        key: value
        for key, value in source.items()
        if str(key).upper() not in blocked
    }
