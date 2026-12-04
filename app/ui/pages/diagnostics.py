"""Diagnostics page (spec §47, §88, §91).

Two jobs:

* **Health** — each subsystem reported independently (never collapsed into a
  single score, spec §88) with the probe's own detail string.
* **Support bundle** — a redacted JSON snapshot written to the exports folder so
  a user can attach it to a bug report without leaking secrets (spec §91).

The page never blocks: the bundle is assembled synchronously (it is small) and
the result path is shown with a copy-to-clipboard affordance.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.models.telemetry import TelemetrySnapshot
from app.services.connection_doctor import DOCTOR_STAGES, DoctorReport, DoctorStatus, DoctorStep
from app.services.health import HealthStatus
from app.ui.design import SPACE
from app.ui.pages.base import ScrollPage
from app.ui.widgets.atoms import Card, KeyValueRow, SectionHeader, StatusBadge

TOPIC_HEALTH = "health.updated"

_HEALTH_KEYS = ("cpu", "gpu", "fan", "esp32", "sensors", "database", "application")


class DiagnosticsPage(ScrollPage):
    key = "diagnostics"
    title_key = "diagnostics.title"
    subtitle_key = "diagnostics.subtitle"
    icon_name = "diagnostics"

    _bundle_ready = Signal(bool, str, str)
    _doctor_ready = Signal(object)

    def build_body(self) -> None:
        layout = self.body

        layout.addWidget(SectionHeader(self.tr_.t("diagnostics.title"), self.tr_.t("diagnostics.subtitle")))

        health_card = Card()
        health_layout = QVBoxLayout(health_card)
        health_layout.setContentsMargins(SPACE["lg"], SPACE["lg"], SPACE["lg"], SPACE["lg"])
        health_layout.setSpacing(SPACE["md"])
        health_layout.addWidget(SectionHeader(self.tr_.t("dash.health")))
        grid = QGridLayout()
        grid.setSpacing(SPACE["md"])
        self.health_cards: dict[str, _HealthTile] = {}
        for index, key in enumerate(_HEALTH_KEYS):
            tile = _HealthTile(self.theme, self.tr_, key)
            self.health_cards[key] = tile
            grid.addWidget(tile, index // 4, index % 4)
        health_layout.addLayout(grid)
        layout.addWidget(health_card)

        doctor_card = Card()
        doctor_layout = QVBoxLayout(doctor_card)
        doctor_layout.setContentsMargins(SPACE["lg"], SPACE["lg"], SPACE["lg"], SPACE["lg"])
        doctor_layout.setSpacing(SPACE["md"])
        doctor_header = QHBoxLayout()
        doctor_header.setSpacing(SPACE["md"])
        self.doctor_header_widget = SectionHeader(
            self.tr_.t("doctor.title"), self.tr_.t("doctor.subtitle")
        )
        doctor_header.addWidget(self.doctor_header_widget, 1)
        self.doctor_overall = StatusBadge(
            self.theme, self.tr_, self.tr_.t("doctor.not_run"), tone="text_faint"
        )
        doctor_header.addWidget(self.doctor_overall)
        self.doctor_button = QPushButton(self.tr_.t("doctor.run"))
        self.doctor_button.setProperty("variant", "primary")
        self.doctor_button.clicked.connect(self._run_doctor)
        doctor_header.addWidget(self.doctor_button)
        doctor_layout.addLayout(doctor_header)

        self.doctor_rows: dict[str, _DoctorStepRow] = {}
        for stage_key in DOCTOR_STAGES:
            step_row = _DoctorStepRow(self.theme, self.tr_, stage_key)
            self.doctor_rows[stage_key] = step_row
            doctor_layout.addWidget(step_row)
        layout.addWidget(doctor_card)

        row = QHBoxLayout()
        row.setSpacing(SPACE["lg"])

        env_card = Card()
        env_layout = QVBoxLayout(env_card)
        env_layout.setContentsMargins(SPACE["lg"], SPACE["lg"], SPACE["lg"], SPACE["lg"])
        env_layout.setSpacing(SPACE["sm"])
        env_layout.addWidget(SectionHeader(self.tr_.t("about.title")))
        self.env_rows: dict[str, KeyValueRow] = {}
        for key in ("app_version", "build_id", "python", "platform", "mode", "database_path"):
            row_widget = KeyValueRow(self.tr_.t(f"env.{key}"), "—", mono=True)
            self.env_rows[key] = row_widget
            env_layout.addWidget(row_widget)
        env_layout.addStretch(1)
        row.addWidget(env_card, 1)

        bundle_card = Card()
        bundle_layout = QVBoxLayout(bundle_card)
        bundle_layout.setContentsMargins(SPACE["lg"], SPACE["lg"], SPACE["lg"], SPACE["lg"])
        bundle_layout.setSpacing(SPACE["md"])
        bundle_layout.addWidget(SectionHeader(self.tr_.t("diagnostics.bundle"), self.tr_.t("about.privacy_note")))
        self.bundle_button = QPushButton(self.tr_.t("diagnostics.create_bundle"))
        self.bundle_button.setProperty("variant", "primary")
        self.bundle_button.clicked.connect(self._create_bundle)
        bundle_layout.addWidget(self.bundle_button)
        self.bundle_status = StatusBadge(self.theme, self.tr_, self.tr_.t("common.none"), tone="text_faint")
        bundle_layout.addWidget(self.bundle_status, 0, Qt.AlignmentFlag.AlignLeft)
        self.bundle_path = QLabel("—")
        self.bundle_path.setProperty("role", "mono")
        self.bundle_path.setWordWrap(True)
        self.bundle_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        bundle_layout.addWidget(self.bundle_path)
        self.copy_button = QPushButton(self.tr_.t("diagnostics.copy_path"))
        self.copy_button.clicked.connect(self._copy_path)
        bundle_layout.addWidget(self.copy_button)
        bundle_layout.addStretch(1)
        row.addWidget(bundle_card, 1)
        layout.addLayout(row)

        self.log_card = Card()
        log_layout = QVBoxLayout(self.log_card)
        log_layout.setContentsMargins(SPACE["lg"], SPACE["lg"], SPACE["lg"], SPACE["lg"])
        log_layout.setSpacing(SPACE["sm"])
        log_layout.addWidget(SectionHeader(self.tr_.t("diagnostics.events")))
        self.log_rows: list[KeyValueRow] = []
        for _ in range(8):
            row_widget = KeyValueRow("", "—", mono=True)
            self.log_rows.append(row_widget)
            log_layout.addWidget(row_widget)
        layout.addWidget(self.log_card)
        layout.addStretch(1)

        self._last_bundle: str | None = None
        self._disposed = False
        self._bundle_busy = False
        self._doctor_busy = False
        self._last_doctor_report: DoctorReport | None = None
        self._bundle_ready.connect(self._on_bundle_ready)
        self._doctor_ready.connect(self._on_doctor_ready)
        self.subscribe(TOPIC_HEALTH, lambda event: self._apply_report(event.payload))

    def on_shown(self) -> None:
        report = self.services.health.last_report
        if report is not None:
            self._apply_report(report)
        self._update_env()
        self._update_events()
        last_doc = self.services.doctor.last_report
        if last_doc is not None:
            self._apply_doctor_report(last_doc)
        # Refresh health probes off the GUI thread; HealthService.check()
        # publishes TOPIC_HEALTH which marshals back via QtEventBridge.
        threading.Thread(
            target=self._run_health_check, name="DiagnosticsHealth", daemon=True
        ).start()

    def _run_health_check(self) -> None:
        if self._disposed:
            return
        try:
            self.services.health.check()
        except Exception:  # noqa: BLE001 - isolated probe failure must not crash worker
            return

    def teardown(self) -> None:
        self._disposed = True
        super().teardown()

    def refresh(self, snapshot: TelemetrySnapshot) -> None:
        report = self.services.health.last_report
        if report is not None:
            self._apply_report(report)

    # -- rendering ---------------------------------------------------------

    def _apply_report(self, report) -> None:
        for key, tile in self.health_cards.items():
            status = getattr(report, key, HealthStatus.UNKNOWN)
            tile.set_status(status, report.detail.get(key, ""))

    def _update_env(self) -> None:
        environment = self.services.diagnostics.environment()
        mapping = {
            "app_version": environment.get("app_version"),
            "build_id": environment.get("build_id"),
            "python": environment.get("python"),
            "platform": environment.get("platform"),
            "mode": environment.get("data_mode"),
            "database_path": environment.get("database"),
        }
        for key, row in self.env_rows.items():
            value = mapping.get(key)
            row.set_value(str(value) if value not in (None, "") else "—")

    def _update_events(self) -> None:
        events = self.services.diagnostics.recent_diagnostics(8)
        for index, row in enumerate(self.log_rows):
            if index < len(events):
                event = events[index]
                row.set_key(str(event.get("level", "")).upper())
                row.set_value(str(event.get("message", ""))[:120])
                row.setVisible(True)
            else:
                row.setVisible(False)

    def _create_bundle(self) -> None:
        if self._bundle_busy:
            return
        self._bundle_busy = True
        self.bundle_button.setEnabled(False)
        self.bundle_status.set_status(self.tr_.t("common.loading"), self.theme.color("warning"))

        def _worker() -> None:
            try:
                bundle = self.services.diagnostics.support_bundle()
                directory = self.services.paths.exports
                directory.mkdir(parents=True, exist_ok=True)
                stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                path = directory / f"support-bundle-{stamp}.json"
                path.write_text(json.dumps(bundle, indent=2, default=str), encoding="utf-8")
            except Exception as exc:  # noqa: BLE001
                if not self._disposed:
                    self._bundle_ready.emit(False, str(exc), "")
                return
            if not self._disposed:
                self._bundle_ready.emit(True, str(path), path.name)

        threading.Thread(target=_worker, name="SupportBundle", daemon=True).start()

    def _on_bundle_ready(self, ok: bool, detail: str, name: str) -> None:
        self._bundle_busy = False
        if self._disposed:
            return
        self.bundle_button.setEnabled(True)
        if not ok:
            self.bundle_status.set_status(self.tr_.t("common.error"), self.theme.color("danger"))
            self.bundle_path.setText(detail)
            return
        self._last_bundle = detail
        self.bundle_path.setText(detail)
        self.bundle_status.set_status(self.tr_.t("common.done"), self.theme.color("success"))
        self.message.emit(f"{self.tr_.t('diagnostics.create_bundle')}: {name}", "success")


    def _run_doctor(self) -> None:
        if self._doctor_busy:
            return
        self._doctor_busy = True
        self.doctor_button.setEnabled(False)
        self.doctor_overall.set_status(
            self.tr_.t("doctor.running"), self.theme.color("warning")
        )

        def _worker() -> None:
            try:
                report = self.services.doctor.diagnose(run_discovery=True, discovery_timeout_s=0.4)
            except Exception:  # noqa: BLE001
                report = None
            if not self._disposed:
                self._doctor_ready.emit(report)

        threading.Thread(target=_worker, name="ConnectionDoctor", daemon=True).start()

    def _on_doctor_ready(self, report: object) -> None:
        self._doctor_busy = False
        if self._disposed:
            return
        self.doctor_button.setEnabled(True)
        if isinstance(report, DoctorReport):
            self._apply_doctor_report(report)

    def _apply_doctor_report(self, report: DoctorReport) -> None:
        self._last_doctor_report = report
        tone = _DOCTOR_TONES[report.overall]
        self.doctor_overall.set_status(
            self.tr_.t(f"doctor.status.{report.overall.value}"),
            self.theme.color(tone),
        )
        for step in report.steps:
            row = self.doctor_rows.get(step.key)
            if row is not None:
                row.set_step(step)

    def _copy_path(self) -> None:
        if self._last_bundle:
            QApplication.clipboard().setText(self._last_bundle)
            self.message.emit(self.tr_.t("diagnostics.copy_path"), "info")

    def retranslate(self) -> None:
        if not self._built:
            return
        self.bundle_button.setText(self.tr_.t("diagnostics.create_bundle"))
        self.copy_button.setText(self.tr_.t("diagnostics.copy_path"))
        for key, row in self.env_rows.items():
            row.set_key(self.tr_.t(f"env.{key}"))
        for tile in self.health_cards.values():
            tile.set_translator(self.tr_)
        self.doctor_button.setText(self.tr_.t("doctor.run"))
        for row_w in self.doctor_rows.values():
            row_w.set_translator(self.tr_)
        if self._last_doctor_report is not None:
            self._apply_doctor_report(self._last_doctor_report)
        else:
            self.doctor_overall.set_status(
                self.tr_.t("doctor.not_run"), self.theme.color("text_faint")
            )


class _HealthTile(QWidget):
    """One subsystem's health: name, status badge and the probe's detail."""

    def __init__(self, theme, translator, key: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self.tr_ = translator
        self._key = key
        layout = QVBoxLayout(self)
        layout.setContentsMargins(SPACE["md"], SPACE["md"], SPACE["md"], SPACE["md"])
        layout.setSpacing(SPACE["xs"])
        self.name_label = QLabel(translator.t(f"health.{key}") if key in _HEALTH_KEYS else key)
        self.name_label.setProperty("role", "caption")
        layout.addWidget(self.name_label)
        self.badge = StatusBadge(theme, translator, "—", tone="text_faint")
        layout.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignLeft)
        self.detail_label = QLabel("")
        self.detail_label.setProperty("role", "caption")
        self.detail_label.setWordWrap(True)
        layout.addWidget(self.detail_label)
        self._status: HealthStatus | None = None
        self._detail = ""

    def set_translator(self, translator) -> None:
        self.tr_ = translator
        self.name_label.setText(
            translator.t(f"health.{self._key}") if self._key in _HEALTH_KEYS else self._key
        )
        if self._status is not None:
            self._apply()

    def set_status(self, status: HealthStatus, detail: str = "") -> None:
        self._status = status
        self._detail = detail
        self._apply()

    def _apply(self) -> None:
        status = self._status
        if status is None:
            return
        token = {
            HealthStatus.HEALTHY: "success",
            HealthStatus.WARNING: "warning",
            HealthStatus.ERROR: "danger",
            HealthStatus.UNKNOWN: "text_faint",
        }[status]
        self.badge.set_status(self.tr_.t(f"health.{status.value}"), self.theme.color(token))
        # Probe details are either a translation key or a value like "45°C".
        detail = self.tr_.t(self._detail) if self._detail.startswith("health.") else self._detail
        self.detail_label.setText(detail)



_DOCTOR_TONES = {
    DoctorStatus.PASS: "success",
    DoctorStatus.WARN: "warning",
    DoctorStatus.FAIL: "danger",
    DoctorStatus.SKIP: "text_faint",
}


class _DoctorStepRow(QWidget):
    """One stage of the Connection Doctor report: name, badge, summary, hint."""

    def __init__(self, theme, translator, stage_key: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self.tr_ = translator
        self._stage_key = stage_key
        self._step: DoctorStep | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, SPACE["xs"], 0, SPACE["xs"])
        outer.setSpacing(2)

        top = QHBoxLayout()
        top.setSpacing(SPACE["sm"])
        self.name_label = QLabel(translator.t(f"doctor.stage.{stage_key}"))
        self.name_label.setProperty("role", "body")
        top.addWidget(self.name_label, 1)

        self.summary_label = QLabel("—")
        self.summary_label.setProperty("role", "mono")
        top.addWidget(self.summary_label)

        self.badge = StatusBadge(theme, translator, "—", tone="text_faint")
        top.addWidget(self.badge)
        outer.addLayout(top)

        self.hint_label = QLabel("")
        self.hint_label.setProperty("role", "caption")
        self.hint_label.setWordWrap(True)
        self.hint_label.setVisible(False)
        outer.addWidget(self.hint_label)

    def set_step(self, step: DoctorStep) -> None:
        self._step = step
        self._apply()

    def set_translator(self, translator) -> None:
        self.tr_ = translator
        self.name_label.setText(translator.t(f"doctor.stage.{self._stage_key}"))
        self._apply()

    def _apply(self) -> None:
        step = self._step
        if step is None:
            return
        tone = _DOCTOR_TONES[step.status]
        self.badge.set_status(
            self.tr_.t(f"doctor.status.{step.status.value}"),
            self.theme.color(tone),
        )
        self.summary_label.setText(step.summary or "—")
        hint = self.tr_.t(step.hint_key)
        self.hint_label.setText(hint)
        self.hint_label.setVisible(step.status != DoctorStatus.PASS)


__all__ = ["DiagnosticsPage"]
