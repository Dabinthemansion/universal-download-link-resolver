"""Open a resolved http(s) link in the computer's default web browser.

No cookies or other app data are passed along. The browser uses its own profile.
"""

from __future__ import annotations

import os
import webbrowser
from typing import Callable

from .url_safety import UrlSafetyError, validate_http_url


class BrowserOpenError(Exception):
    """The link could not be opened in the default browser."""

    def __init__(self, message: str, *, hint: str | None = None):
        super().__init__(message)
        self.message = message
        self.hint = hint


_PROBLEMS: dict[str, tuple[str, str]] = {
    "empty": (
        "There is no resolved URL to open in the browser.",
        "Resolve a link first, then try again.",
    ),
    "invalid": (
        "The resolved URL is not valid, so it was not opened in the browser.",
        "Use Copy URL to check the link, or resolve it again.",
    ),
    "scheme": (
        "Only http:// and https:// links can be opened in the browser.",
        "Resolve the original link again to get a web link.",
    ),
    "credentials": (
        "Links with a username or password are not opened in the browser.",
        "Resolve the original link again without sign-in details in the URL.",
    ),
    "control": (
        "The resolved URL contains control characters and was not opened in the browser.",
        "Use Copy URL to check the link, or resolve it again.",
    ),
}


def _validate_browser_url(url: str) -> str:
    try:
        return validate_http_url(url)
    except UrlSafetyError as exc:
        message, hint = _PROBLEMS[exc.reason]
        raise BrowserOpenError(message, hint=hint) from exc


def open_in_browser(
    url: str,
    *,
    startfile: Callable[[str], object] | None = None,
    web_open: Callable[..., object] | None = None,
) -> None:
    """Open *url* in the default browser. Raise BrowserOpenError on failure.

    On Windows this calls ``os.startfile``, which opens the default browser
    without a shell. Other systems fall back to the ``webbrowser`` module.
    """
    value = _validate_browser_url(url)

    starter = startfile
    if starter is None and os.name == "nt":
        starter = getattr(os, "startfile", None)
    if starter is not None:
        try:
            starter(value)
        except OSError as exc:
            raise BrowserOpenError(
                "Windows could not open the link in your default browser.",
                hint=(
                    "Use Copy URL and paste the link into your browser. Also check "
                    "that Windows has a default browser set."
                ),
            ) from exc
        return

    opener = web_open if web_open is not None else webbrowser.open
    try:
        opened = bool(opener(value, new=2))
    except Exception as exc:
        raise BrowserOpenError(
            "The link could not be opened in your default browser.",
            hint="Use Copy URL and paste the link into your browser.",
        ) from exc
    if not opened:
        raise BrowserOpenError(
            "No default web browser could be started.",
            hint="Use Copy URL and paste the link into your browser.",
        )
