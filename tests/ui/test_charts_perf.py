"""V2.2 chart performance and non-blocking GUI I/O regression tests."""

from __future__ import annotations

import contextlib
import json
import threading
import time
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from app.core.enums import ThemeMode
from app.ui.design import build_theme
from app.ui.i18n import Translator
from app.ui.widgets.charts import LiveChart, _nearest_index


def _pump(predicate, *, timeout_s: float = 3.0) -> bool:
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


def test_nearest_index_handles_edges_and_midpoints() -> None:
    xs = [10.0, 20.0, 30.0, 40.0]
    assert _nearest_index(xs, -5.0) == 0
    assert _nearest_index(xs, 10.0) == 0
    assert _nearest_index(xs, 14.9) == 0
    assert _nearest_index(xs, 15.1) == 1
    assert _nearest_index(xs, 25.0) == 1
    assert _nearest_index(xs, 40.0) == 3
    assert _nearest_index(xs, 999.0) == 3


def test_live_chart_bounds_capacity_with_deque(qapp) -> None:
    chart = LiveChart(build_theme(ThemeMode.DARK), Translator("en"), capacity=50)
    chart.add_series("cpu", "CPU", unit="°C")
    for i in range(200):
        chart.append_point("cpu", float(i), 40.0 + (i % 10))
    xs, ys = chart._data["cpu"]
    assert len(xs) == 50
    assert len(ys) == 50
    assert xs[0] == 150.0
    assert xs[-1] == 199.0
    chart.deleteLater()
    QApplication.processEvents()


def test_live_chart_skips_repaint_while_hidden_and_flushes_on_show(qapp) -> None:
    chart = LiveChart(build_theme(ThemeMode.DARK), Translator("en"), capacity=100)
    chart.add_series("cpu", "CPU", unit="°C")
    curve = chart._curves["cpu"]
    calls: list[int] = []
    orig_set_data = curve.setData

    def spy_set_data(*args, **kwargs):
        calls.append(len(args[0]) if args else 0)
        return orig_set_data(*args, **kwargs)

    with patch.object(curve, "setData", side_effect=spy_set_data):
        assert not chart.isVisible()
        for i in range(20):
            chart.append_point("cpu", float(i), 50.0 + i)
        assert calls == [], "hidden chart must not call setData on every append"
        assert "cpu" in chart._dirty_series

        chart.show()
        QApplication.processEvents()
        assert calls == [20], "showing the chart must flush accumulated points once"
        assert "cpu" not in chart._dirty_series

    chart.hide()
    chart.deleteLater()
    QApplication.processEvents()


def test_history_reload_async_runs_off_gui_thread_and_drops_stale(qapp, services) -> None:
    gui_tid = threading.get_ident()
    query_tids: list[int] = []
    release_first = threading.Event()
    first_started = threading.Event()

    with _window(qapp, services) as window:
        window.show_page("history")
        page = window._pages["history"]
        orig_query = page._query_range
        call_num = 0

        def slow_first(since: float, until: float, bucket_s: int):
            nonlocal call_num
            call_num += 1
            query_tids.append(threading.get_ident())
            if call_num == 1:
                first_started.set()
                release_first.wait(timeout=2.0)
                return ([{"ts": 1.0, "cpu_temp": 99.0, "gpu_temp": None, "fan_pwm": None}], {"samples": 1.0, "cpu_max": 99.0})
            return orig_query(since, until, bucket_s)

        with patch.object(page, "_query_range", side_effect=slow_first):
            page.reload_async("h1")
            assert first_started.wait(timeout=2.0)
            # Supersede the slow h1 query with a newer h24 query.
            page.reload_async("h24")
            release_first.set()
            assert _pump(lambda: len(query_tids) >= 2 and page._range == "h24")
            # Process any trailing queued signal from the stale generation.
            QApplication.processEvents()
            assert all(tid != gui_tid for tid in query_tids)
            assert page._last_stats.get("cpu_max") != 99.0


def test_diagnostics_on_shown_and_bundle_do_not_block_gui(qapp, services) -> None:
    gui_tid = threading.get_ident()
    health_tids: list[int] = []
    bundle_tids: list[int] = []

    orig_check = services.health.check
    orig_bundle = services.diagnostics.support_bundle

    def spy_check():
        health_tids.append(threading.get_ident())
        return orig_check()

    def spy_bundle():
        bundle_tids.append(threading.get_ident())
        return orig_bundle()

    with (
        _window(qapp, services) as window,
        patch.object(services.health, "check", side_effect=spy_check),
        patch.object(services.diagnostics, "support_bundle", side_effect=spy_bundle),
    ):
            window.show_page("diagnostics")
            page = window._pages["diagnostics"]
            assert _pump(lambda: len(health_tids) >= 1)
            assert all(tid != gui_tid for tid in health_tids)

            page._create_bundle()
            assert _pump(lambda: page._last_bundle is not None and page.bundle_button.isEnabled())
            assert all(tid != gui_tid for tid in bundle_tids)
            data = json.loads(Path(page._last_bundle).read_text(encoding="utf-8"))
            assert "environment" in data


def test_data_page_reload_async_runs_off_gui_thread(qapp, services) -> None:
    gui_tid = threading.get_ident()
    stat_tids: list[int] = []

    with _window(qapp, services) as window:
        window.show_page("data")
        page = window._pages["data"]
        orig_collect = page._collect_stats

        def spy_collect():
            stat_tids.append(threading.get_ident())
            return orig_collect()

        with patch.object(page, "_collect_stats", side_effect=spy_collect):
            page.reload_async()
            assert _pump(lambda: len(stat_tids) >= 1)
            assert all(tid != gui_tid for tid in stat_tids)
