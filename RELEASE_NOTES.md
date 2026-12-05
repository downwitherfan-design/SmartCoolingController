## SmartCooling Controller 2.4.0

A Windows desktop app for a DIY ESP32 laptop-cooling pad: live temperature and
fan-RPM telemetry, automatic fan curves, a wiring schematic, Connection Doctor
and diagnostics. Built with PySide6/Qt, pyqtgraph, psutil and websockets.

**What is new in 2.4.0** — ESP32 link hardening, faster startup, stability & new features:

- **Harder ESP32 Wi-Fi link.** Enabled `TCP_NODELAY` and `SO_KEEPALIVE` (short idle/interval timers) + WebSocket ping/timeout keepalive to eliminate Nagle latency and catch half-open sockets fast; added automatic UDP re-discovery on DHCP IP change after repeated failures; added Sleep/Wake wall-clock jump detection for clean reconnects.
- **Faster startup & lower idle CPU.** Lazy-loaded all 13 UI pages on demand, added SVG `QIcon` caching, diff-based Telemetry table updates, and automatic pausing of decorative animations when hidden/minimized.
- **Greater stability.** Fixed the duplicate Inno Setup `UninstallDisplayIcon` directive (guarded in unit tests), added a 3-strike 30s Circuit Breaker for flaky WMI/LHM backends, added `.json.bak` automatic backup & recovery for `settings.json`, and added an in-app GitHub Releases Update Checker on the About page.
- **New cooling features.** Added Per-App/Game automatic profile switching (`AppProfileWatcher`), 4-wire PWM Fan Calibration (`Min Start PWM` & `Peak RPM` discovery on the Fan page), quick Profile cycling + 10-minute Turbo Boost + Expand button in Compact Mode and System Tray (with live CPU/GPU/RPM tray tooltip), and signed delta (`Δ`) Session Comparison.

**Also included from 2.3.0** — visual, palette, icon & startup polish:

- **Fixed overlapping & broken UI painters.** Fixed CSS `rgba(...)` colour parsing so gauge tracks, fan rings and chart grids render softly instead of solid black; fixed the `Theme.color()` hex pass-through so thermal gauge arcs show their real thermal colour; fixed the System Diagram brush leak that filled nodes solid green; eliminated overlaps in `TemperatureGauge`, `FanVisualizer` hub, `MetricCard` titles, `NavigationRail` footer badges, and `TopBar` titles.
- **Refined Light & Dark palettes + full theme switch.** Upgraded both themes with cohesive slate/sky-blue contrast and fixed theme switching so all cached pages rebuild cleanly.
- **Opaque Compact Mode.** Compact view now paints a crisp, rounded, opaque card with translated connection status instead of showing transparent wallpaper.
- **Windows Application Icon.** Added a multi-resolution `smartcooling.ico` embedded in `SmartCoolingController.exe`, the Inno Setup installer, Start menu / desktop shortcuts, and window/tray icons.
- **Faster navigation & startup.** Removed synchronous `config.json` writes on every page switch and deferred initial health probing so the first paint completes immediately.

**Also included from 2.1–2.2** (combined V2.1 production-readiness + V2.2 performance,
responsiveness, GUI correctness & Connection Doctor):

- **Connection Doctor (EN/FA).** Deterministic 5-stage ESP32 self-diagnosis
  (`discovery` → `link` → `handshake` → `heartbeat` → `telemetry`) in the
  Diagnostics page with actionable English and Persian recovery guidance, also
  recorded in redacted support bundles.
- **Responsive, non-blocking UI.** Periodic health checks, Diagnostics page
  refresh/support-bundle export, History SQLite range queries, and Data page
  backup/optimize/export now run off the GUI thread; display snapshots coalesce
  on congestion without dropping control or alert events.
- **Faster charts & zero text clipping.** `LiveChart` uses bounded `O(1)`
  deques, skips hidden repaints until shown, and uses `O(log n)` binary-search
  hover lookup. Custom-painted widgets (`TemperatureGauge`, `FanVisualizer`,
  `Schematic`, `StatusBadge`) fit text cleanly in English and Persian.
- **Accurate cooling control & history integrity.** Automatic cooling and
  safety overrides reliably command the firmware, desktop alert notifications
  are wired end-to-end, wide history ranges aggregate in SQLite without
  truncating newest data or inflating time-above across sampling gaps, and
  persisted `sample_interval_ms` is applied on startup and live updates.
- **Release & privacy integrity.** `checksums.sha256` now includes
  `setup.exe`, version consistency is enforced across all package/installer
  metadata, and structured/PEM secrets are redacted from logs and bundles.

### Download and run (Windows 10/11, 64-bit)

**One-click installer — recommended**

1. Download **`SmartCoolingController-2.4.0-setup.exe`** below.
2. Double-click it. It installs for the current user only, so no administrator
   password is needed.
3. Launch **Smart Cooling Controller** from the Start menu.

**Portable build — nothing installed**

1. Download **`SmartCoolingController-2.4.0-windows-x86_64.zip`** below.
2. Unzip anywhere and run `SmartCoolingController.exe`.

No Python installation is required for either option.

### راهنمای نصب (فارسی)

**نصب یک‌کلیکی (پیشنهادی)**

1. فایل **`SmartCoolingController-2.4.0-setup.exe`** را از بخش Assets همین صفحه دانلود کنید.
2. روی آن دوبار کلیک کنید؛ برنامه فقط برای کاربر جاری نصب می‌شود و به رمز
   مدیر (Administrator) نیازی نیست.
3. از منوی Start برنامه **Smart Cooling Controller** را اجرا کنید.

**نسخهٔ همراه (بدون نصب)**

1. فایل **`SmartCoolingController-2.4.0-windows-x86_64.zip`** را دانلود کنید.
2. هر جایی که خواستید باز کنید و فایل `SmartCoolingController.exe` را اجرا کنید.

در هیچ‌کدام از این دو روش نیازی به نصب پایتون نیست.

### Verify your download (optional)

```powershell
Get-FileHash .\SmartCoolingController-2.4.0-setup.exe -Algorithm SHA256
```

Compare the result with `checksums.sha256` on this release.

### Assets

| Asset | Description |
| --- | --- |
| `SmartCoolingController-2.4.0-setup.exe` | Per-user installer (Inno Setup). |
| `SmartCoolingController-2.4.0-windows-x86_64.zip` | Portable frozen build. |
| `SmartCoolingController-2.4.0-source.zip` | Full source tree. |
| `checksums.sha256` | SHA-256 of every asset (including `setup.exe`). |
| `installer-manifest.json` | Build provenance. |

### What is verified before release

Every tag is built on Windows CI, which runs the full test suite, lints and
type-checks the tree, freezes the bundle, launches the frozen executable
head-less to prove the Qt/widget/service stack was collected, compiles the
installer, verifies `setup.exe` is in `checksums.sha256`, and only then
publishes these files.
