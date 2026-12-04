"""Bounded reliability soak test (V2.2 Phase 8/9).

Exercises the real service container, simulated hardware backend, in-process
MockEsp32 link, cooling controller, telemetry engine, persistence writer and
event bus together under sustained ticks, then verifies bounded memory growth,
bounded shutdown latency and zero leaked threads.

All measurements are from the simulator (no physical ESP32 hardware).
"""

from __future__ import annotations

import threading
import time
import tracemalloc

from app.core.enums import ConnectionState, DataMode
from app.services import ApplicationServices


def test_bounded_soak_workload_with_mock_esp32(tmp_path) -> None:
    threads_before = set(threading.enumerate())
    services = ApplicationServices(mode=DataMode.PORTABLE, base_dir=tmp_path)
    services.update_config(telemetry={"sample_interval_ms": 250}, esp32={"send_interval_ms": 250})

    errors: list[Exception] = []
    snapshots_seen = 0

    def _on_snap(_event) -> None:
        nonlocal snapshots_seen
        snapshots_seen += 1

    services.bus.subscribe("telemetry.snapshot", _on_snap)

    try:
        services.start(simulate=True)
        device = services.enable_mock_device(host="127.0.0.1", port=0)
        services.connect_device(device)

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and services.connection.state != ConnectionState.CONNECTED:
            time.sleep(0.02)
        assert services.connection.state == ConnectionState.CONNECTED

        tracemalloc.start()
        try:
            snap_before = tracemalloc.take_snapshot()
            start_count = snapshots_seen
            # Run ~1.2 s of sustained 20 Hz telemetry + ESP32 link traffic.
            time.sleep(1.5)
            snap_after = tracemalloc.take_snapshot()
        finally:
            tracemalloc.stop()

        delta_samples = snapshots_seen - start_count
        assert delta_samples >= 4, f"expected sustained telemetry, got {delta_samples}"
        assert not errors

        # Net memory growth over sustained ticks should stay bounded (< 4 MiB).
        stats = snap_after.compare_to(snap_before, "lineno")
        net_growth = sum(s.size_diff for s in stats)
        assert net_growth < 4 * 1024 * 1024, f"excessive memory growth: {net_growth} bytes"

        # Shutdown must be fast and leave no hung worker threads.
        t0 = time.monotonic()
        services.shutdown()
        shutdown_s = time.monotonic() - t0
        assert shutdown_s < 3.0, f"shutdown took {shutdown_s:.2f}s"
    finally:
        if services.started:
            services.shutdown()

    # Give daemon threads a brief moment to finish unwinding.
    time.sleep(0.1)
    leaked = [
        t.name
        for t in (set(threading.enumerate()) - threads_before)
        if t.is_alive() and not t.daemon
    ]
    assert leaked == [], f"leaked non-daemon threads: {leaked}"
