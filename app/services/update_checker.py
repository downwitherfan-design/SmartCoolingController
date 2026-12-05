"""Non-blocking GitHub Releases update checker.

Queries the repository's latest GitHub Release on demand (always off the GUI
thread when called from the UI), compares semantic versions against
:data:`app.APP_VERSION`, and degrades silently when offline.
"""

from __future__ import annotations

import json
import re
import threading
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

from app import APP_VERSION

DEFAULT_RELEASES_API = (
    "https://api.github.com/repos/downwitherfan-design/SmartCoolingController/releases/latest"
)
DEFAULT_RELEASES_URL = (
    "https://github.com/downwitherfan-design/SmartCoolingController/releases/latest"
)
_USER_AGENT = f"SmartCoolingController/{APP_VERSION}"
_SEMVER_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")


@dataclass(frozen=True, slots=True)
class UpdateInfo:
    """Result of one update check."""

    available: bool
    current_version: str
    latest_version: str
    release_url: str
    error: str = ""


def parse_semver(version: str) -> tuple[int, int, int] | None:
    """Extract ``(major, minor, patch)`` from a version or tag like ``v2.4.0``."""
    match = _SEMVER_RE.search(version or "")
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def is_newer(latest: str, current: str = APP_VERSION) -> bool:
    """Return True iff ``latest`` is strictly newer than ``current``."""
    lat = parse_semver(latest)
    cur = parse_semver(current)
    if lat is None or cur is None:
        return False
    return lat > cur


class UpdateChecker:
    """Checks GitHub Releases for a newer SmartCooling Controller version."""

    def __init__(
        self,
        *,
        api_url: str = DEFAULT_RELEASES_API,
        current_version: str = APP_VERSION,
        timeout_s: float = 4.0,
    ) -> None:
        self._api_url = api_url
        self._current = current_version
        self._timeout_s = timeout_s
        self._last: UpdateInfo | None = None

    @property
    def last_result(self) -> UpdateInfo | None:
        return self._last

    def check(self) -> UpdateInfo:
        """Synchronously query the latest release (call from a worker thread)."""
        req = urllib.request.Request(
            self._api_url,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": _USER_AGENT,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self._timeout_s) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
        except Exception as exc:  # noqa: BLE001 - network errors must never crash UI
            info = UpdateInfo(
                available=False,
                current_version=self._current,
                latest_version=self._current,
                release_url=DEFAULT_RELEASES_URL,
                error=str(exc),
            )
            self._last = info
            return info

        tag = str(data.get("tag_name") or "").lstrip("vV").strip()
        url = str(data.get("html_url") or DEFAULT_RELEASES_URL)
        info = UpdateInfo(
            available=is_newer(tag, self._current),
            current_version=self._current,
            latest_version=tag or self._current,
            release_url=url,
        )
        self._last = info
        return info

    def check_async(self, callback: Callable[[UpdateInfo], None]) -> threading.Thread:
        """Run :meth:`check` on a daemon thread and pass the result to ``callback``."""
        def _worker() -> None:
            info = self.check()
            try:
                callback(info)
            except Exception:  # noqa: BLE001
                return

        thread = threading.Thread(target=_worker, name="UpdateChecker", daemon=True)
        thread.start()
        return thread


__all__ = ["UpdateChecker", "UpdateInfo", "is_newer", "parse_semver"]
