"""4-wire PWM fan calibration (minimum start PWM & peak RPM discovery).

Steps the cooling fan through a bounded sequence of PWM duty cycles, measures
the tachometer RPM at each step, and identifies:

* ``min_start_pwm`` — the lowest PWM percentage where the fan spins reliably
  (RPM > 0), protecting against silent low-duty stalls.
* ``max_rpm`` — the highest observed tachometer speed (typically at 100% PWM).
* ``points`` — the full ``(pwm_percent, rpm)`` curve measured from the pad.

Always restores the controller to AUTO mode in ``finally``, even if cancelled.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable
from dataclasses import dataclass, field

from app.core.enums import ControllerMode

DEFAULT_STEPS: tuple[float, ...] = (10.0, 15.0, 20.0, 25.0, 30.0, 40.0, 60.0, 80.0, 100.0)


@dataclass(slots=True)
class CalibrationPoint:
    """One measured PWM → RPM sample."""

    pwm_percent: float
    rpm: float | None


@dataclass(slots=True)
class CalibrationResult:
    """Outcome of a fan calibration sweep."""

    min_start_pwm: float | None
    max_rpm: float | None
    points: list[CalibrationPoint] = field(default_factory=list)
    cancelled: bool = False
    error: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "min_start_pwm": self.min_start_pwm,
            "max_rpm": self.max_rpm,
            "cancelled": self.cancelled,
            "error": self.error,
            "points": [{"pwm": p.pwm_percent, "rpm": p.rpm} for p in self.points],
        }


class FanCalibrator:
    """Runs a safe, cancellable PWM sweep to characterise a 4-wire fan."""

    def __init__(
        self,
        *,
        set_manual_pwm: Callable[[float], None],
        set_mode: Callable[[ControllerMode], None],
        read_rpm: Callable[[], float | None],
    ) -> None:
        self._set_manual_pwm = set_manual_pwm
        self._set_mode = set_mode
        self._read_rpm = read_rpm
        self._cancel = threading.Event()
        self._running = False
        self._last: CalibrationResult | None = None

    @property
    def running(self) -> bool:
        return self._running

    @property
    def last_result(self) -> CalibrationResult | None:
        return self._last

    def cancel(self) -> None:
        self._cancel.set()

    def run(
        self,
        *,
        steps: tuple[float, ...] = DEFAULT_STEPS,
        settle_s: float = 0.6,
        on_progress: Callable[[int, int, float, float | None], None] | None = None,
    ) -> CalibrationResult:
        """Execute the calibration sweep synchronously (call off the GUI thread)."""
        self._cancel.clear()
        self._running = True
        points: list[CalibrationPoint] = []
        min_start: float | None = None
        max_rpm: float | None = None
        cancelled = False
        error = ""

        try:
            total = len(steps)
            for idx, pwm in enumerate(steps, start=1):
                if self._cancel.is_set():
                    cancelled = True
                    break
                self._set_manual_pwm(float(pwm))
                if settle_s > 0 and self._cancel.wait(settle_s):
                    cancelled = True
                    break
                rpm = self._read_rpm()
                points.append(CalibrationPoint(pwm_percent=float(pwm), rpm=rpm))
                if rpm is not None and rpm > 0:
                    if min_start is None:
                        min_start = float(pwm)
                    if max_rpm is None or rpm > max_rpm:
                        max_rpm = float(rpm)
                if on_progress is not None:
                    on_progress(idx, total, float(pwm), rpm)
        except Exception as exc:  # noqa: BLE001
            error = str(exc)
        finally:
            self._running = False
            with contextlib.suppress(Exception):
                self._set_mode(ControllerMode.AUTO)

        result = CalibrationResult(
            min_start_pwm=min_start,
            max_rpm=max_rpm,
            points=points,
            cancelled=cancelled,
            error=error,
        )
        self._last = result
        return result


__all__ = ["CalibrationPoint", "CalibrationResult", "DEFAULT_STEPS", "FanCalibrator"]
