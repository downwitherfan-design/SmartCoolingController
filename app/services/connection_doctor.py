"""Connection Doctor — deterministic staged ESP32 self-diagnosis.

Evaluates the live ESP32 connection across five ordered stages using real
measurements from :class:`ConnectionManager` and :class:`UdpDiscovery` (never
fabricating online/healthy values when measurements are absent):

1. ``discovery`` — target device configured or reachable via UDP discovery.
2. ``link`` — transport state, connect latency and consecutive failures.
3. ``handshake`` — protocol version compatibility and handshake timing.
4. ``heartbeat`` — measured RTT, packet loss and heartbeat timeout count.
5. ``telemetry`` — telemetry freshness and tachometer/PWM sanity.

Each stage produces a status (``pass``, ``warn``, ``fail``, ``skip``), a concise
measured summary string, and a translation key pointing to a concrete recovery
step in both English and Persian.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from app.core.clock import to_iso, utc_now
from app.core.enums import ConnectionState
from app.network.connection import ConnectionDiagnostics, ConnectionManager
from app.protocol.discovery import DiscoveredDevice, UdpDiscovery


class DoctorStatus(str, Enum):
    """Outcome of one diagnostic stage or the overall doctor run."""

    PASS = "pass"
    WARN = "warn"
    FAIL = "fail"
    SKIP = "skip"


@dataclass(slots=True)
class DoctorStep:
    """Result of one Connection Doctor stage."""

    key: str
    status: DoctorStatus
    summary: str
    hint_key: str
    duration_ms: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "status": self.status.value,
            "summary": self.summary,
            "hint_key": self.hint_key,
            "duration_ms": self.duration_ms,
        }


@dataclass(slots=True)
class DoctorReport:
    """Complete staged diagnosis report."""

    checked_at: str
    overall: DoctorStatus
    steps: list[DoctorStep] = field(default_factory=list)
    target: str | None = None
    discovered_count: int | None = None

    def step(self, key: str) -> DoctorStep | None:
        return next((s for s in self.steps if s.key == key), None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "checked_at": self.checked_at,
            "overall": self.overall.value,
            "target": self.target,
            "discovered_count": self.discovered_count,
            "steps": [s.to_dict() for s in self.steps],
        }


#: Ordered stage keys exposed to the UI and i18n integrity tests.
DOCTOR_STAGES: tuple[str, ...] = (
    "discovery",
    "link",
    "handshake",
    "heartbeat",
    "telemetry",
)


class ConnectionDoctor:
    """Runs deterministic staged checks against the real connection stack."""

    def __init__(
        self,
        *,
        connection: ConnectionManager,
        discovery: UdpDiscovery | None = None,
        config: Any | None = None,
    ) -> None:
        self._connection = connection
        self._discovery = discovery
        self._config = config
        self._last_report: DoctorReport | None = None

    @property
    def last_report(self) -> DoctorReport | None:
        return self._last_report

    def diagnose(
        self,
        *,
        run_discovery: bool = False,
        discovery_timeout_s: float = 0.6,
    ) -> DoctorReport:
        """Execute all five diagnostic stages and return a :class:`DoctorReport`."""
        device = self._connection.device
        state = self._connection.state
        diag = self._connection.diagnostics
        status = self._connection.status

        target = f"{device.host}:{device.port}" if device is not None else None
        discovered: list[DiscoveredDevice] | None = None
        discovery_ms: float | None = None
        if run_discovery and self._discovery is not None and device is None:
            t0 = time.monotonic()
            try:
                discovered = self._discovery.discover(timeout_s=discovery_timeout_s)
            except Exception:  # noqa: BLE001 - network probe failure must not crash doctor
                discovered = []
            discovery_ms = round((time.monotonic() - t0) * 1000.0, 1)

        steps = [
            self._check_discovery(device, discovered, discovery_ms),
            self._check_link(device, state, diag),
            self._check_handshake(device, state, diag),
            self._check_heartbeat(state, diag, status.latency_ms),
            self._check_telemetry(state, diag, status.fan_rpm, status.fan_pwm_percent),
        ]

        overall = _aggregate_overall(steps)
        report = DoctorReport(
            checked_at=to_iso(utc_now()),
            overall=overall,
            steps=steps,
            target=target,
            discovered_count=len(discovered) if discovered is not None else None,
        )
        self._last_report = report
        return report

    # -- stage checks ------------------------------------------------------

    def _check_discovery(
        self,
        device: Any | None,
        discovered: list[DiscoveredDevice] | None,
        duration_ms: float | None,
    ) -> DoctorStep:
        if device is not None:
            suffix = " (mock)" if getattr(device, "is_mock", False) else ""
            return DoctorStep(
                key="discovery",
                status=DoctorStatus.PASS,
                summary=f"{device.host}:{device.port}{suffix}",
                hint_key="doctor.hint.ok",
                duration_ms=duration_ms,
            )
        if discovered is not None and len(discovered) > 0:
            first = discovered[0]
            return DoctorStep(
                key="discovery",
                status=DoctorStatus.WARN,
                summary=f"{len(discovered)} found ({first.host}:{first.port})",
                hint_key="doctor.hint.select_device",
                duration_ms=duration_ms,
            )
        last_host = getattr(getattr(self._config, "esp32", None), "last_host", "") or ""
        if last_host:
            return DoctorStep(
                key="discovery",
                status=DoctorStatus.WARN,
                summary=f"{last_host} (not connected)",
                hint_key="doctor.hint.connect_last",
                duration_ms=duration_ms,
            )
        return DoctorStep(
            key="discovery",
            status=DoctorStatus.WARN,
            summary="—",
            hint_key="doctor.hint.no_device",
            duration_ms=duration_ms,
        )

    def _check_link(
        self,
        device: Any | None,
        state: ConnectionState,
        diag: ConnectionDiagnostics,
    ) -> DoctorStep:
        if device is None and state == ConnectionState.DISCONNECTED:
            return DoctorStep(
                key="link",
                status=DoctorStatus.SKIP,
                summary="—",
                hint_key="doctor.hint.no_device",
            )
        if state == ConnectionState.CONNECTED:
            ms = diag.connect_ms
            summary = f"{ms:.0f} ms" if ms is not None else state.value
            return DoctorStep(
                key="link",
                status=DoctorStatus.PASS,
                summary=summary,
                hint_key="doctor.hint.ok",
                duration_ms=ms,
            )
        if state in (ConnectionState.CONNECTING, ConnectionState.RECONNECTING):
            detail = diag.last_error or state.value
            if diag.consecutive_failures >= 3:
                return DoctorStep(
                    key="link",
                    status=DoctorStatus.FAIL,
                    summary=f"{diag.consecutive_failures}x · {detail}"[:80],
                    hint_key=_hint_for_category(diag.last_error_category),
                )
            return DoctorStep(
                key="link",
                status=DoctorStatus.WARN,
                summary=detail[:80],
                hint_key=_hint_for_category(diag.last_error_category),
            )
        if state == ConnectionState.DEGRADED:
            return DoctorStep(
                key="link",
                status=DoctorStatus.WARN,
                summary=diag.last_error or state.value,
                hint_key=_hint_for_category(diag.last_error_category or "heartbeat"),
            )
        # STALE, ERROR, or DISCONNECTED with a target configured
        detail = diag.last_error or state.value
        return DoctorStep(
            key="link",
            status=DoctorStatus.FAIL,
            summary=detail[:80],
            hint_key=_hint_for_category(diag.last_error_category),
        )

    def _check_handshake(
        self,
        device: Any | None,
        state: ConnectionState,
        diag: ConnectionDiagnostics,
    ) -> DoctorStep:
        if diag.last_error_category in ("protocol_mismatch", "version", "protocol", "authentication"):
            return DoctorStep(
                key="handshake",
                status=DoctorStatus.FAIL,
                summary=(diag.last_error or diag.last_error_category)[:80],
                hint_key="doctor.hint.protocol_mismatch",
            )
        if state in (ConnectionState.DISCONNECTED, ConnectionState.CONNECTING) and diag.handshake_ms is None:
            return DoctorStep(
                key="handshake",
                status=DoctorStatus.SKIP,
                summary="—",
                hint_key="doctor.hint.link_required",
            )
        if diag.handshake_ms is not None or state == ConnectionState.CONNECTED:
            fw = getattr(device, "firmware_version", "") if device is not None else ""
            parts: list[str] = []
            if fw:
                parts.append(f"fw {fw}")
            if diag.handshake_ms is not None:
                parts.append(f"{diag.handshake_ms:.0f} ms")
            return DoctorStep(
                key="handshake",
                status=DoctorStatus.PASS,
                summary=" · ".join(parts) if parts else "OK",
                hint_key="doctor.hint.ok",
                duration_ms=diag.handshake_ms,
            )
        return DoctorStep(
            key="handshake",
            status=DoctorStatus.FAIL,
            summary=(diag.last_error or "no handshake")[:80],
            hint_key=_hint_for_category(diag.last_error_category),
        )

    def _check_heartbeat(
        self,
        state: ConnectionState,
        diag: ConnectionDiagnostics,
        latency_ms: float | None,
    ) -> DoctorStep:
        if state in (ConnectionState.DISCONNECTED, ConnectionState.CONNECTING):
            return DoctorStep(
                key="heartbeat",
                status=DoctorStatus.SKIP,
                summary="—",
                hint_key="doctor.hint.link_required",
            )
        loss = self._connection.packet_loss_percent
        if diag.last_error_category == "heartbeat" or state == ConnectionState.STALE:
            return DoctorStep(
                key="heartbeat",
                status=DoctorStatus.FAIL,
                summary=f"timeouts: {diag.heartbeat_timeouts}",
                hint_key="doctor.hint.heartbeat_timeout",
            )
        parts: list[str] = []
        if latency_ms is not None:
            parts.append(f"RTT {latency_ms:.1f} ms")
        if loss is not None:
            parts.append(f"loss {loss:.1f}%")
        summary = " · ".join(parts) if parts else "—"

        if loss is not None and loss >= 5.0:
            return DoctorStep(
                key="heartbeat",
                status=DoctorStatus.FAIL,
                summary=summary,
                hint_key="doctor.hint.high_loss",
                duration_ms=latency_ms,
            )
        if state == ConnectionState.DEGRADED or (latency_ms is not None and latency_ms > 250.0) or (loss is not None and loss >= 1.0):
            return DoctorStep(
                key="heartbeat",
                status=DoctorStatus.WARN,
                summary=summary,
                hint_key="doctor.hint.high_latency",
                duration_ms=latency_ms,
            )
        if state == ConnectionState.CONNECTED:
            return DoctorStep(
                key="heartbeat",
                status=DoctorStatus.PASS,
                summary=summary,
                hint_key="doctor.hint.ok",
                duration_ms=latency_ms,
            )
        return DoctorStep(
            key="heartbeat",
            status=DoctorStatus.FAIL,
            summary=summary,
            hint_key=_hint_for_category(diag.last_error_category or "heartbeat"),
        )

    def _check_telemetry(
        self,
        state: ConnectionState,
        diag: ConnectionDiagnostics,
        fan_rpm: float | None,
        pwm_percent: float | None,
    ) -> DoctorStep:
        if state in (ConnectionState.DISCONNECTED, ConnectionState.CONNECTING):
            return DoctorStep(
                key="telemetry",
                status=DoctorStatus.SKIP,
                summary="—",
                hint_key="doctor.hint.link_required",
            )
        age = diag.telemetry_age_s()
        stale_after = self._connection.stale_after_s
        if age is None:
            return DoctorStep(
                key="telemetry",
                status=DoctorStatus.FAIL if state != ConnectionState.CONNECTED else DoctorStatus.WARN,
                summary="—",
                hint_key="doctor.hint.no_telemetry",
            )
        if age > stale_after or state == ConnectionState.STALE:
            return DoctorStep(
                key="telemetry",
                status=DoctorStatus.FAIL,
                summary=f"age {age:.1f} s (> {stale_after:.1f} s)",
                hint_key="doctor.hint.stale_telemetry",
            )
        if pwm_percent is not None and pwm_percent > 15.0 and fan_rpm is None:
            return DoctorStep(
                key="telemetry",
                status=DoctorStatus.WARN,
                summary=f"age {age:.1f} s · PWM {pwm_percent:.0f}% · RPM —",
                hint_key="doctor.hint.rpm_unavailable",
            )
        rpm_part = f" · {fan_rpm:.0f} RPM" if fan_rpm is not None else ""
        return DoctorStep(
            key="telemetry",
            status=DoctorStatus.PASS,
            summary=f"age {age:.1f} s{rpm_part}",
            hint_key="doctor.hint.ok",
        )


def _hint_for_category(category: str | None) -> str:
    mapping = {
        "protocol_mismatch": "doctor.hint.protocol_mismatch",
        "authentication": "doctor.hint.protocol_mismatch",
        "version": "doctor.hint.protocol_mismatch",
        "protocol": "doctor.hint.protocol_mismatch",
        "heartbeat": "doctor.hint.heartbeat_timeout",
        "timeout": "doctor.hint.check_wifi",
        "refused": "doctor.hint.check_port",
        "transport": "doctor.hint.check_wifi",
    }
    return mapping.get((category or "").lower(), "doctor.hint.check_wifi")


def _aggregate_overall(steps: list[DoctorStep]) -> DoctorStatus:
    statuses = [s.status for s in steps]
    if DoctorStatus.FAIL in statuses:
        return DoctorStatus.FAIL
    if DoctorStatus.WARN in statuses:
        return DoctorStatus.WARN
    if all(s == DoctorStatus.PASS for s in statuses):
        return DoctorStatus.PASS
    return DoctorStatus.WARN


__all__ = [
    "ConnectionDoctor",
    "DOCTOR_STAGES",
    "DoctorReport",
    "DoctorStatus",
    "DoctorStep",
]
