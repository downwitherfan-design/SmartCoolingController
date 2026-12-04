"""Tests for Connection Doctor (service + live MockEsp32 + UI)."""

from __future__ import annotations

import contextlib
import threading
import time
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from app.core.enums import ConnectionState, DataMode, Language
from app.services import ApplicationServices
from app.services.connection_doctor import DOCTOR_STAGES, ConnectionDoctor, DoctorStatus


def _wait_for(predicate, timeout_s: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def _pump(predicate, timeout_s: float = 4.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


@contextlib.contextmanager
def _window(qapp, services):
    from app.ui.shell import MainWindow

    win = MainWindow(services)
    try:
        yield win
    finally:
        win.shutdown()
        win.deleteLater()
        QApplication.processEvents()


def test_doctor_reports_no_device_truthfully_without_fabricating(tmp_path) -> None:
    services = ApplicationServices(mode=DataMode.PORTABLE, base_dir=tmp_path)
    try:
        report = services.doctor.diagnose(run_discovery=False)
        assert [s.key for s in report.steps] == list(DOCTOR_STAGES)
        assert report.overall == DoctorStatus.WARN
        assert report.step("discovery") is not None
        assert report.step("discovery").status == DoctorStatus.WARN
        assert report.step("link").status == DoctorStatus.SKIP
        assert report.step("handshake").status == DoctorStatus.SKIP
        assert report.step("heartbeat").status == DoctorStatus.SKIP
        assert report.step("telemetry").status == DoctorStatus.SKIP
    finally:
        services.shutdown()


def test_doctor_all_five_stages_pass_on_live_mock_esp32(tmp_path) -> None:
    services = ApplicationServices(mode=DataMode.PORTABLE, base_dir=tmp_path)
    try:
        services.start(simulate=True)
        device = services.enable_mock_device(host="127.0.0.1", port=0)
        services.connect_device(device)
        assert _wait_for(
            lambda: services.connection.state == ConnectionState.CONNECTED
            and services.connection.diagnostics.telemetry_age_s() is not None
        )
        report = services.doctor.diagnose(run_discovery=False)
        assert report.overall == DoctorStatus.PASS, report.to_dict()
        for stage in DOCTOR_STAGES:
            step = report.step(stage)
            assert step is not None and step.status == DoctorStatus.PASS, step
        assert report.target == f"127.0.0.1:{device.port}"

        bundle = services.diagnostics.support_bundle()
        assert bundle["connection_doctor"]["overall"] == "pass"
    finally:
        services.shutdown()


def test_doctor_flags_protocol_version_mismatch_with_recovery_hint(tmp_path) -> None:
    services = ApplicationServices(mode=DataMode.PORTABLE, base_dir=tmp_path)
    try:
        services.start(simulate=True)
        device = services.enable_mock_device(host="127.0.0.1", port=0)
        assert services.connection._mock is not None
        services.connection._mock.bad_version = True
        services.connect_device(device)

        assert _wait_for(
            lambda: services.connection.diagnostics.last_error_category == "protocol_mismatch"
        )
        report = services.doctor.diagnose(run_discovery=False)
        assert report.overall == DoctorStatus.FAIL
        handshake = report.step("handshake")
        assert handshake is not None
        assert handshake.status == DoctorStatus.FAIL
        assert handshake.hint_key == "doctor.hint.protocol_mismatch"
    finally:
        services.shutdown()


def test_doctor_ui_runs_off_gui_thread_in_en_and_fa(qapp, services) -> None:
    gui_tid = threading.get_ident()
    run_tids: list[int] = []
    orig_diagnose = ConnectionDoctor.diagnose

    def spy_diagnose(self, *args, **kwargs):
        run_tids.append(threading.get_ident())
        return orig_diagnose(self, *args, **kwargs)

    with (
        _window(qapp, services) as window,
        patch.object(ConnectionDoctor, "diagnose", spy_diagnose),
    ):
        window.show_page("diagnostics")
        page = window._pages["diagnostics"]
        page._run_doctor()
        assert _pump(lambda: page._last_doctor_report is not None and page.doctor_button.isEnabled())
        assert all(tid != gui_tid for tid in run_tids)
        assert len(page.doctor_rows) == 5

        window._on_language_changed(Language.PERSIAN)
        QApplication.processEvents()
        fa_page = window._pages["diagnostics"]
        assert "doctor." not in fa_page.doctor_button.text()
