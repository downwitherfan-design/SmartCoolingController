"""Regression tests for v2.3.0 visual, painter, compact-mode and icon fixes."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from app.core.enums import ThemeMode
from app.ui.design import build_theme
from app.ui.i18n import Translator
from app.ui.widgets.base import qcolor
from app.ui.widgets.compact import CompactView


def test_qcolor_parses_css_rgba_without_falling_back_to_black() -> None:
    c = qcolor("rgba(15, 23, 42, 0.20)")
    assert c.isValid()
    assert (c.red(), c.green(), c.blue()) == (15, 23, 42)
    assert 45 <= c.alpha() <= 55


def test_theme_color_preserves_literal_hex_and_rgba() -> None:
    theme = build_theme(ThemeMode.LIGHT)
    assert theme.color("#059669") == "#059669"
    assert theme.color("rgba(15, 23, 42, 0.18)") == "rgba(15, 23, 42, 0.18)"


def test_compact_view_paints_opaque_card_background(qapp) -> None:
    theme = build_theme(ThemeMode.LIGHT)
    compact = CompactView(theme, Translator("en"))
    compact.show()
    QApplication.processEvents()
    img: QImage = compact.grab().toImage()
    # Center pixel must be opaque surface_raised, not transparent glass.
    center = QColor(img.pixelColor(img.width() // 2, img.height() // 2))
    assert center.alpha() == 255
    assert center.red() > 230 and center.green() > 230 and center.blue() > 230
    compact.hide()
    compact.deleteLater()
    QApplication.processEvents()


def test_app_icon_exists_and_is_valid_ico() -> None:
    root = Path(__file__).resolve().parents[2]
    for rel in ("installer/smartcooling.ico", "app/resources/smartcooling.ico"):
        data = (root / rel).read_bytes()
        assert data[:4] == b"\x00\x00\x01\x00", f"{rel} is not a valid Windows ICO"
        assert len(data) > 4096
