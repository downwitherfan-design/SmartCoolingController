"""Per-application / game automatic thermal profile switcher.

Periodically checks running process names off the GUI thread (using ``psutil``)
against user-defined ``process_name -> profile_id`` rules.  When a matched
application launches, the switcher saves the user's previous active profile and
activates the target profile; when all matched applications exit, it restores
the previous profile cleanly.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable

import psutil

from app.core.logging_setup import get_logger

_log = get_logger(__name__)


def default_process_names() -> set[str]:
    """Return lower-cased running process names safely."""
    names: set[str] = set()
    for proc in psutil.process_iter(["name"]):
        try:
            name = proc.info.get("name")
            if name:
                names.add(str(name).lower())
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return names


class AppProfileWatcher:
    """Watches running processes and switches cooling profiles automatically."""

    def __init__(
        self,
        *,
        get_active_profile: Callable[[], str],
        set_active_profile: Callable[[str], bool],
        process_provider: Callable[[], Iterable[str]] = default_process_names,
        interval_s: float = 3.0,
    ) -> None:
        self._get_active = get_active_profile
        self._set_active = set_active_profile
        self._provider = process_provider
        self._interval_s = max(0.2, float(interval_s))

        self._lock = threading.RLock()
        self._enabled = False
        self._rules: dict[str, str] = {}
        self._matched_rule: str | None = None
        self._previous_profile: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def matched_app(self) -> str | None:
        return self._matched_rule

    def configure(self, *, enabled: bool, rules: dict[str, str]) -> None:
        with self._lock:
            self._enabled = bool(enabled)
            self._rules = {k.strip().lower(): v.strip() for k, v in rules.items() if k.strip() and v.strip()}
            if not self._enabled and self._matched_rule is not None:
                self._restore_locked()

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="AppProfileWatcher", daemon=True)
            self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        self._thread = None

    def poll_once(self) -> str | None:
        """Evaluate rules once and return the matched process name, or ``None``."""
        with self._lock:
            if not self._enabled or not self._rules:
                return None
            rules = dict(self._rules)

        try:
            running = {name.lower() for name in self._provider()}
        except Exception:  # noqa: BLE001 - process enumeration errors must not crash watcher
            return None

        match_proc: str | None = None
        target_profile: str | None = None
        for proc_name, profile_id in rules.items():
            if proc_name in running:
                match_proc = proc_name
                target_profile = profile_id
                break

        with self._lock:
            if match_proc is not None and target_profile is not None:
                if self._matched_rule != match_proc:
                    if self._matched_rule is None:
                        self._previous_profile = self._get_active()
                    self._matched_rule = match_proc
                    if self._get_active() != target_profile:
                        _log.info("auto-switching profile to %s for %s", target_profile, match_proc)
                        self._set_active(target_profile)
                return match_proc

            if self._matched_rule is not None:
                self._restore_locked()
            return None

    def _restore_locked(self) -> None:
        prev = self._previous_profile
        self._matched_rule = None
        self._previous_profile = None
        if prev and self._get_active() != prev:
            _log.info("restoring previous profile %s after app exit", prev)
            self._set_active(prev)

    def _run(self) -> None:
        while not self._stop.wait(self._interval_s):
            if self._enabled and self._rules:
                self.poll_once()


__all__ = ["AppProfileWatcher", "default_process_names"]
