"""Tests for v2.4.0 performance, stability, ESP32 tuning & feature expansion."""

from __future__ import annotations

import socket

from app.core.config import ConfigStore
from app.core.enums import ControllerMode
from app.models.sessions import CoolingSession
from app.protocol.transport import _tune_socket
from app.services.app_profiles import AppProfileWatcher
from app.services.fan_calibration import FanCalibrator
from app.services.sessions import compare_sessions
from app.services.update_checker import is_newer, parse_semver
from app.ui.icons import make_icon


def test_icon_cache_reuses_same_qicon_instance(qapp) -> None:
    a = make_icon("fan", "#38BDF8", 24)
    b = make_icon("fan", "#38BDF8", 24)
    assert a is b


def test_config_recovers_from_bak_when_primary_is_corrupted(tmp_path) -> None:
    store = ConfigStore(tmp_path)
    store.load()
    store.update(alerts={"cpu_warning_c": 88.0})
    store.update(alerts={"cpu_warning_c": 89.0})
    assert (tmp_path / "settings.json.bak").exists()
    (tmp_path / "settings.json").write_text("{broken json!!!", encoding="utf-8")
    recovered = ConfigStore(tmp_path).load()
    assert recovered.alerts.cpu_warning_c == 88.0


def test_tune_socket_sets_tcp_nodelay_and_keepalive() -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        _tune_socket(sock)
        assert sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY) != 0
        assert sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE) != 0
    finally:
        sock.close()


def test_update_checker_semver_comparison() -> None:
    assert parse_semver("v2.4.0") == (2, 4, 0)
    assert is_newer("2.5.0", "2.4.0") is True
    assert is_newer("2.4.0", "2.4.0") is False
    assert is_newer("2.3.9", "2.4.0") is False


def test_app_profile_watcher_switches_and_restores() -> None:
    active = ["balanced"]
    running = [set()]

    watcher = AppProfileWatcher(
        get_active_profile=lambda: active[0],
        set_active_profile=lambda k: (active.__setitem__(0, k) or True),
        process_provider=lambda: running[0],
    )
    watcher.configure(enabled=True, rules={"cyberpunk2077.exe": "turbo"})

    assert watcher.poll_once() is None
    assert active[0] == "balanced"

    running[0] = {"explorer.exe", "Cyberpunk2077.exe"}
    assert watcher.poll_once() == "cyberpunk2077.exe"
    assert active[0] == "turbo"

    running[0] = {"explorer.exe"}
    assert watcher.poll_once() is None
    assert active[0] == "balanced"


def test_fan_calibrator_finds_min_start_and_restores_auto() -> None:
    pwms: list[float] = []
    modes: list[ControllerMode] = []

    def _read_rpm() -> float | None:
        last = pwms[-1] if pwms else 0.0
        return 0.0 if last < 25.0 else last * 30.0

    cal = FanCalibrator(
        set_manual_pwm=pwms.append,
        set_mode=modes.append,
        read_rpm=_read_rpm,
    )
    result = cal.run(steps=(10.0, 20.0, 25.0, 50.0, 100.0), settle_s=0.0)
    assert result.min_start_pwm == 25.0
    assert result.max_rpm == 3000.0
    assert len(result.points) == 5
    assert modes[-1] is ControllerMode.AUTO


def test_compare_sessions_computes_signed_deltas() -> None:
    baseline = CoolingSession(
        avg_cpu_c=78.5, max_cpu_c=91.0, avg_gpu_c=72.0, avg_rpm=1200.0, time_above_threshold_s=120.0
    )
    cooled = CoolingSession(
        avg_cpu_c=71.0, max_cpu_c=84.5, avg_gpu_c=66.5, avg_rpm=2400.0, time_above_threshold_s=30.0
    )
    comp = compare_sessions(baseline, cooled)
    assert comp.delta_cpu_avg_c == -7.5
    assert comp.delta_cpu_max_c == -6.5
    assert comp.delta_gpu_avg_c == -5.5
    assert comp.delta_fan_rpm == 1200.0
    assert comp.delta_time_above_s == -90.0
