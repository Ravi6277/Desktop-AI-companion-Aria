#!/usr/bin/env python3
"""Desktop overlay for Ravi's anime avatar (v2.0).

She lives on your desktop: frameless, transparent, always-on-top window
loading http://localhost:8765/?overlay=1

Install once:  py -3.12 -m pip install PySide6 PySide6-WebEngine
Run:           py -3.12 overlay.py

Controls:
  Hold LEFT mouse button and drag her anywhere. Right-click (no drag) = menu.
  Peek mode: she sits/sleeps ON THE TASKBAR — visually a small 180x155
  perch flush bottom-right, only head+torso poking above the taskbar
  (overlay-bar 🫣 button, right-click menu, or automatically after 90s
  idle — Settings can change/disable auto-peek). She falls asleep ~3s
  after sitting (Z z z). Click her head to bring her back out; drag her
  left/right along the taskbar to reposition (she snaps back onto it).
  Transitions are animated, never teleports: she WALKS to the taskbar,
  SITS, then falls asleep ~3s later. Expanding reverses it:
  wake/stretch, stand/grow, walk back, wave.
  The window NEVER resizes for peek/expand — it stays full-size always
  (positioned bottom-right when perched) and the page renders her small
  in the bottom-right of the canvas. ANY window resize reallocates the
  WebEngine/WebGL drawing buffer and flashes black, even a single one,
  so resizing is reserved for the user-initiated Size S/M/L menu.
  While perched, the full-size transparent window must not block the
  desktop: cursor position is polled every 50ms and click-through is
  switched ON whenever the cursor is outside her 180x155 perch rect,
  OFF inside it (so her head stays clickable/draggable). A user
  click-through toggle (menu / Ctrl+Alt+A) overrides this entirely.
  Clicking or talking to her mid-transition reverses her cleanly.
  Resize from the bottom-right corner grip.
  Right-click her: peek, click-through, always-on-top, size S/M/L, full app, quit.
  Ctrl+Alt+A toggles click-through from anywhere (even when click-through
  is on and she ignores the mouse). Tray icon: show/hide/quit.
RAM: Qt WebEngine ~150-250MB (Chromium). The avatar page itself stays lean.
"""
import time
_BOOT_T0 = time.monotonic()  # boot clock starts before ANY heavy import
import json
import os
import socket
import subprocess
import sys
import threading
import traceback
from pathlib import Path

# --- Chromium flags: TRUE CUTOUT transparency on Windows -----------------
# Qt WebEngine + ANGLE/D3D11 GPU compositing is the known square-window
# failure: the layered window intermittently loses its alpha and Chromium
# presents an opaque rectangle. The stable combo for a mostly-static-alpha
# companion window is ANGLE/OpenGL + NO GPU compositing/rasterization for
# the page compositor. WebGL itself still runs on the GPU (her VRM), only
# Chromium's final page composite goes through the alpha-safe path.
# CalculateNativeWinOcclusion stays disabled so rAF is never throttled by
# Chromium deciding this always-on-top window is occluded.
# Override without editing code, e.g. PowerShell:
#   $env:ARIA_CHROMIUM_FLAGS="--use-angle=d3d11 ..."; py -3.12 overlay.py
# Perf flags: GPU compositing + rasterization ON (CPU compositing was the
# patient-lag). Zero-copy / disable-software-rasterizer / ignore-gpu-
# blocklist REMOVED 2026-12-25: on hybrid-GPU laptops they intermittently
# drop layered-window alpha (glass/black rectangle). Override via
# ARIA_CHROMIUM_FLAGS to A/B --use-angle=gl if alpha still breaks.
# RAM diet morning9 (morning8 still 1035MB on Windows, budget 400MB):
# RADICAL process collapse is now the DEFAULT. --single-process runs
# renderer+plugins in the browser (Aria.exe) process, --in-process-gpu
# folds the GPU process in too, NetworkServiceInProcess folds the
# network utility process in: 2-3 fewer QtWebEngineProcess children,
# each carrying its own Chromium heap/stacks/shared-page overhead.
# --disable-gpu-sandbox: an in-process GPU has no separate process to
# sandbox; keeping the GPU sandbox request only forces fallback paths.
# RISKS (why the fallback below exists):
#  * Stability: a renderer/GPU crash or JS OOM now takes the WHOLE app
#    (tray, server, voice) down instead of one recoverable child.
#    Single-process is a Chromium debug/embedded mode, not the
#    supported desktop configuration.
#  * Transparency: GPU work moves into the process that owns the
#    layered window. Compositing/raster/ANGLE flags are UNCHANGED
#    (d3d11 + GPU compositing/rasterization, Vulkan + native occlusion
#    still disabled), but alpha presentation must be re-verified on
#    Windows: glass/black rectangle or black flash = revert (below).
#  * Security: renderer sandbox isolation is effectively gone. Page is
#    localhost-only by design; do not load arbitrary web content.
# REVERT without editing code (PowerShell), then relaunch:
#   $env:ARIA_SAFE_FLAGS="1"; .\dist\Aria\Aria.exe
# Full custom override (replaces everything, incl. transparency flags):
#   $env:ARIA_CHROMIUM_FLAGS="--use-angle=d3d11 ..."; py -3.12 overlay.py
# Deliberately NOT added: --no-zygote and --disable-dev-shm-usage are
# Linux/POSIX-only switches (zygote fork server, /dev/shm); on Windows
# they are ignored, and --no-zygote on Linux needs --no-sandbox pairing.
# --disable-pdf-extension is a CEF-only switch, unknown to Qt WebEngine;
# PDF is disabled via QWebEngineSettings.PdfViewerEnabled instead.
# NOTE: exactly ONE --disable-features switch may appear: Chromium
# keeps only the last occurrence, so a second one would silently drop
# Vulkan/CalculateNativeWinOcclusion and break transparency/rAF.
_SAFE_FLAGS = ("--use-angle=d3d11 --enable-gpu-compositing "
               "--enable-gpu-rasterization "
               "--disable-features=Vulkan,CalculateNativeWinOcclusion,"
               "MediaRouter,OptimizationHints,Translate,"
               "AutofillServerCommunication,BackForwardCache,"
               "PreloadMediaEngagementData,InterestFeedContentSuggestions "
               "--disable-background-timer-throttling "
               "--disable-backgrounding-occluded-windows "
               "--disable-renderer-backgrounding "
               # One renderer only (hidden window is destroyed, not
               # kept), small JS heap, tiny caches, no extensions/
               # sync/component downloads. BackForwardCache off: it
               # retains whole rendered pages across navigations.
               "--renderer-process-limit=1 "
               "--js-flags=--max-old-space-size=256 "
               "--disk-cache-size=33554432 --media-cache-size=8388608 "
               "--disable-extensions --disable-component-update "
               "--disable-domain-reliability --disable-sync --no-first-run")
_RADICAL_FLAGS = (_SAFE_FLAGS +
                  " --single-process --in-process-gpu"
                  " --disable-gpu-sandbox"
                  " --enable-features=NetworkServiceInProcess"
                  " --num-raster-threads=1"
                  " --disable-background-networking"
                  " --disable-default-apps"
                  " --disable-client-side-phishing-detection"
                  " --disable-component-extensions-with-background-pages"
                  " --disable-print-preview")
_safe_env = os.environ.get("ARIA_SAFE_FLAGS", "").strip().lower()
if os.environ.get("ARIA_CHROMIUM_FLAGS"):
    _FLAGS, _FLAGS_SOURCE = os.environ["ARIA_CHROMIUM_FLAGS"], "ARIA_CHROMIUM_FLAGS"
elif _safe_env and _safe_env not in ("0", "false", "no", "off"):
    _FLAGS, _FLAGS_SOURCE = _SAFE_FLAGS, "ARIA_SAFE_FLAGS"
elif os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS"):
    _FLAGS = os.environ["QTWEBENGINE_CHROMIUM_FLAGS"]
    _FLAGS_SOURCE = "QTWEBENGINE_CHROMIUM_FLAGS"
else:
    _FLAGS, _FLAGS_SOURCE = _RADICAL_FLAGS, "morning9-radical-default"
os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = _FLAGS
os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "0")

# Packaged app paths: ROOT = bundled read-only resources (PyInstaller
# _MEIPASS), DATA_DIR = writable per-user data (%APPDATA%\Aria frozen,
# project folder in dev so existing config/cache keep working).
FROZEN = bool(getattr(sys, "frozen", False))
ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
def _data_dir():
    env = os.environ.get("ARIA_DATA_DIR")
    if env:
        return Path(env).expanduser()
    if FROZEN:
        if sys.platform == "win32":
            base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
            return Path(base) / "Aria"
        return Path.home() / ".aria"
    return ROOT
DATA_DIR = _data_dir()
PREFERRED_PORT = int(os.environ.get("AVATAR_PORT", "8765"))
PORT = PREFERRED_PORT  # may move if 8765 is held by a non-Aria process

def page_url(mode):
    return f"http://127.0.0.1:{PORT}/?{'app' if mode == 'app' else 'overlay'}=1"

# --- Logging: CRITICAL in the packaged app -------------------------------
# PyInstaller windowed (console=False) sets sys.stdout/sys.stderr to None.
# A bare print() then raises AttributeError. Before this fix that could
# kill the server/boot thread before _server_ready was set, so the page
# never loaded and Ravi got a pure-white blank Aria window. Redirect
# stdio to %APPDATA%\Aria\app.log (frozen) and route boot logs there.
LOG_PATH = DATA_DIR / "app.log"
_log_lock = threading.Lock()
_stdio_redirected = False

def app_log(message):
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}"
    try:
        with _log_lock:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            with open(LOG_PATH, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except Exception:
        pass
    if not _stdio_redirected:
        try:
            print(line, flush=True)
        except Exception:
            pass

def _install_stdio_redirect():
    global _stdio_redirected
    if not (FROZEN or sys.stdout is None or sys.stderr is None):
        return
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        fh = open(LOG_PATH, "a", encoding="utf-8", buffering=1)
        sys.stdout = fh
        sys.stderr = fh
        _stdio_redirected = True
    except Exception:
        pass

_install_stdio_redirect()
SIZES = {"S": (190, 360), "M": (320, 500), "L": (420, 640)}  # morning17 small default
APP_SIZE = (900, 700)  # framed app window: chat + settings visible
START_MODE = "overlay" if "--overlay" in sys.argv else "app"
PEEK_SIZE = (180, 155)  # taskbar perch: head-dominant, flush corner
BUILD_ID = "2026-12-25-morning42"  # bump together in overlay.py+server.py+index.html


def boot_log(stage):
    app_log(f"[boot] {stage} {int((time.monotonic()-_BOOT_T0)*1000)}ms")

def server_healthy(timeout=0.25, port=None):
    """True only for OUR Aria server (health marker), not any process
    that happens to hold the port. Raw socket: connection-refused is
    instant when the server isn't up yet."""
    try:
        with socket.create_connection(("127.0.0.1", port or PORT),
                                      timeout=timeout) as sk:
            sk.settimeout(timeout)
            sk.sendall(b"GET /api/health HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n")
            data = b""
            while len(data) < 8192:
                chunk = sk.recv(4096)
                if not chunk:
                    break
                data += chunk
                if b"\r\n\r\n" in data and len(data) > 200:
                    break
            # Build must match: reusing an orphaned older server served
            # stale page/config logic to a new exe (invisible process).
            return (b" 200" in data[:64] and b"aria-avatar" in data
                    and BUILD_ID.encode() in data)
    except Exception:
        return False

def _port_occupied(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
            return True
    except Exception:
        return False

def _free_port():
    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        return sk.getsockname()[1]

# Server boot runs in parallel with the PySide6 import below (Qt import
# alone is ~300ms on Windows; server spawn+health was ~1000ms serial).
# main()/Overlay only block the PAGE LOAD on _server_ready, never the
# window itself.
_server_ready = threading.Event()
_server_boot = {"proc": None, "ok": False, "port": PREFERRED_PORT, "reused": False}

def _boot_server():
    global PORT
    try:
        app_log(f"[build] {BUILD_ID}")
        app_log(f"[boot] chromium flags source={_FLAGS_SOURCE} "
                f"flags={_FLAGS}")
        app_log(f"[boot] start frozen={FROZEN} root={ROOT} data={DATA_DIR} "
                f"preferred_port={PREFERRED_PORT}")
        for rel in ("static/index.html", "static/vendor/three.module.min.js",
                    "static/vendor/three.core.min.js", "avatar.vrm"):
            app_log(f"[boot] resource {rel} exists={(ROOT / rel).exists()}")
        if server_healthy(port=PREFERRED_PORT):
            PORT = PREFERRED_PORT
            _server_boot.update(ok=True, port=PORT, reused=True)
            boot_log(f"server-ready (already running port={PORT})")
            return
        if _port_occupied(PREFERRED_PORT):
            PORT = _free_port()
            app_log(f"[boot] port {PREFERRED_PORT} occupied by non-Aria "
                    f"process; using free port {PORT}")
        else:
            PORT = PREFERRED_PORT
        for attempt in (1, 2):
            error = []
            proc = None
            if FROZEN:
                try:
                    import server as _server_mod
                    def _run():
                        try:
                            _server_mod.run_server(PORT)
                        except Exception:
                            error.append(traceback.format_exc())
                            app_log("[boot] in-process server error:\n"
                                    + error[-1])
                    threading.Thread(target=_run, daemon=True).start()
                except Exception:
                    app_log("[boot] import server failed:\n"
                            + traceback.format_exc())
                    return
            else:
                env = dict(os.environ, AVATAR_PORT=str(PORT))
                try:
                    DATA_DIR.mkdir(parents=True, exist_ok=True)
                    log_fh = open(LOG_PATH, "ab", buffering=0)
                except Exception:
                    log_fh = subprocess.DEVNULL
                proc = subprocess.Popen(
                    [sys.executable, str(ROOT / "server.py")], cwd=str(ROOT),
                    env=env, stdout=log_fh, stderr=log_fh)
                _server_boot["proc"] = proc
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if server_healthy(timeout=0.15, port=PORT):
                    _server_boot.update(ok=True, port=PORT, reused=False)
                    boot_log(f"server-ready port={PORT}")
                    return
                if error or (proc is not None and proc.poll() is not None):
                    break
                time.sleep(0.015)
            app_log(f"[boot] server attempt {attempt} failed on port {PORT} "
                    f"error={bool(error)} proc_rc="
                    f"{proc.poll() if proc is not None else None}")
            if proc is not None and proc.poll() is None:
                try: proc.terminate()
                except Exception: pass
            if attempt == 1:
                PORT = _free_port()
                app_log(f"[boot] retrying server on free port {PORT}")
        boot_log("server-FAILED")
    except Exception:
        app_log("[boot] _boot_server crashed:\n" + traceback.format_exc())
    finally:
        _server_ready.set()

threading.Thread(target=_boot_server, daemon=True).start()

try:
    from PySide6.QtCore import (QEasingCurve, QObject, QPropertyAnimation, QRect,
                            Qt, QTimer, QUrl, Signal, Slot)
    from PySide6.QtGui import (QAction, QColor, QCursor, QGuiApplication, QIcon,
                           QPainter, QPen, QPixmap, QSurfaceFormat)
    from PySide6.QtWidgets import (QApplication, QMenu, QSizeGrip, QSystemTrayIcon,
                                   QVBoxLayout, QWidget)
    from PySide6.QtWebChannel import QWebChannel
    from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineSettings
    from PySide6.QtWebEngineWidgets import QWebEngineView
except ImportError:
    print("PySide6 is not installed. Run:\n"
          "  py -3.12 -m pip install PySide6 PySide6-WebEngine\n"
          "then:  py -3.12 overlay.py")
    sys.exit(1)



class Bridge(QObject):
    """JS -> Qt: drag handle / Ctrl+drag in the page moves the window."""
    dragRequested = Signal()
    menuRequested = Signal()

    @Slot()
    def startDrag(self):
        self.dragRequested.emit()

    @Slot()
    def showMenu(self):
        self.menuRequested.emit()

    moveRequested = Signal(int, int)
    peekRequested = Signal()
    expandRequested = Signal()

    @Slot(int, int)
    def moveBy(self, dx, dy):
        self.moveRequested.emit(dx, dy)

    @Slot()
    def requestPeek(self):
        self.peekRequested.emit()

    @Slot()
    def requestExpand(self):
        self.expandRequested.emit()

    peek_state_provider = None  # set by Overlay; JS syncs on bridge connect

    @Slot(result=bool)
    def isPeek(self):
        return bool(self.peek_state_provider and self.peek_state_provider())


class OverlayPage(QWebEnginePage):
    def javaScriptConsoleMessage(self, level, message, line, source):
        try:
            lvl = int(getattr(level, "value", level))
        except Exception:
            lvl = 0
        tagged = any(t in message for t in
                     ("[peek]", "[fps]", "[boot]", "[latency]", "[listen]",
                      "[flash]", "[ram]"))
        if tagged or lvl >= 2:  # 2 = error: always log JS errors
            app_log(f"[overlay-js] level={lvl} {message} "
                    f"({source}:{line})")

    def createWindow(self, _type):
        return None  # no popups from the overlay


def splash_html(message="Loading Aria…", detail="", transparent=False):
    bg = "transparent" if transparent else "#0a1128"
    box = ("background:transparent;border:none" if transparent
           else "background:#111c3f;border:1px solid rgba(212,175,55,.55)")
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>
    html,body{{height:100%;margin:0;background:{bg};color:#eef1ff;
    font-family:'Segoe UI',system-ui,sans-serif}}
    body{{display:flex;align-items:center;justify-content:center}}
    .box{{text-align:center;padding:32px;{box};max-width:520px}}
    h1{{letter-spacing:.35em;font-size:26px;margin:0 0 12px}}
    h1 span{{color:#d4af37}} p{{color:#9aa7d0;line-height:1.6;margin:6px 0}}
    .spin{{width:34px;height:34px;margin:18px auto;border-radius:50%;
    border:3px solid rgba(212,175,55,.25);border-top-color:#d4af37;
    animation:s 0.9s linear infinite}}@keyframes s{{to{{transform:rotate(360deg)}}}}
    </style></head><body><div class="box"><h1>A R <span>I</span> A</h1>
    <div class="spin"></div><p>{message}</p><p>{detail}</p></div></body></html>"""

class ResizeGrip(QSizeGrip):
    """Visible gold corner grip: faint always, bright on hover.
    Draggable (QSizeGrip native resize); no panel/glass behind it."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self._hover=False
        self.setFixedSize(24,24)
        self.setCursor(Qt.SizeFDiagCursor)
        self.setToolTip("Drag to resize — right-click her for Size S/M/L")
        self.setStyleSheet("background: transparent; border: none;")
        self.setAttribute(Qt.WA_TranslucentBackground, True)
    def enterEvent(self, e):
        self._hover=True; self.update(); super().enterEvent(e)
    def leaveEvent(self, e):
        self._hover=False; self.update(); super().leaveEvent(e)
    def paintEvent(self, e):
        p=QPainter(self); p.setRenderHint(QPainter.Antialiasing)
        alpha=235 if self._hover else 130
        pen=QPen(QColor(212,175,55,alpha), 2)
        pen.setCapStyle(Qt.RoundCap); p.setPen(pen)
        for d in (6,12,18):
            p.drawLine(24-d, 22, 22, 24-d)
        p.end()

class Overlay(QWidget):
    toggle_click_through_signal = Signal()
    overlay_request_signal = Signal(int, bool)  # bg poll thread -> UI thread
    cursor_inside_signal = Signal(bool)  # cursor poll thread -> UI thread
    size_request_signal = Signal(str)  # bg poll -> UI: S/M/L/cycle
    show_overlay_signal = Signal()  # morning23 auto-overlay after action

    def __init__(self, mode=None, controller=None):
        super().__init__()
        # FIXED for life: app window is framed/opaque, overlay window is
        # frameless/translucent from birth. Never mode-toggled — toggling
        # flags/translucency on one window left a glass/black rectangle
        # around her on Windows (Ravi, twice). Two windows instead.
        self.mode = mode or START_MODE
        self.controller = controller
        self._quitting = False
        self.tray = None
        # ALL plain attributes + locks + signal connections FIRST, before
        # any thread, timer, page load or bridge callback can fire.
        # _maybe_load_page() below calls _set_peek_synced(), which spawns
        # a request thread touching _seq_lock — when the lock was created
        # at the END of __init__, that thread raced it and died with
        # AttributeError '_seq_lock' during overlay creation (app.log).
        self._seq_lock = threading.Lock()
        self._poll_stop = threading.Event()
        self._bg_started = False
        self._poll_thread = None
        self._hotkey_thread = None
        self._cursor_thread = None
        self._cursor_timer = None
        self._load_timer = None
        self._trans_timer = None
        self.grip = None
        self.view = None
        self.page = None
        self.bridge = None
        self.channel = None
        self._drag_pos = None
        self._drag_win = None
        self._drag_target = None      # coalesced drag destination
        self._drag_last_move = 0.0
        self._visible_mirror = False  # UI-thread-written, bg threads read
        self._dwm_applied_hwnd = None
        self._tray_menu = None
        import queue as _queue
        self._post_queue = _queue.Queue()  # serial /api/overlay* posts
        self._post_worker_started = False
        self.overlay_request_signal.connect(self._apply_overlay_request)
        self.toggle_click_through_signal.connect(self.toggle_click_through)
        self.cursor_inside_signal.connect(self._on_cursor_inside)
        self.size_request_signal.connect(self._apply_size_request)
        self.show_overlay_signal.connect(lambda: self.show_overlay())
        self._applied_show_seq = None  # baseline on first poll
        self._applied_size_seq = 0
        # click_through = USER override (menu / Ctrl+Alt+A). The applied
        # state also includes perch auto click-through (cursor outside
        # her perch rect); see _refresh_click_through.
        self.click_through = False
        self._ct_applied = False        # what the window actually has now
        self._cursor_inside = True      # cursor over her clickable rect
        # Screen-coords hotspot (x, y, w, h) where clicks must reach her,
        # or None when auto click-through is inactive (full-body/walking).
        # Written by the UI thread, read by the cursor poll thread —
        # tuple assignment is atomic, no lock needed.
        self._ct_hotspot = None
        self.always_on_top = True
        self.peek = False               # confirmed final state
        self.transition = None          # active walk/sit/wake animation
        self._restore_geometry = None   # full-size geometry to return to
        self._geom_anim = None
        self._applied_seq = 0    # last /api/overlay seq applied
        self._press_at = 0.0            # tap detection (peek head click)
        self._press_pos = None
        self.setWindowTitle("Aria")
        for _icon_name in ("aria.ico", "aria.png"):
            _icon_path = ROOT / _icon_name
            if _icon_path.exists():
                self.setWindowIcon(QIcon(str(_icon_path)))
                break
        self._page_state = "splash"  # splash | loading | loaded | error
        self._page_paused = None  # None=unknown; JS hook sent only on change
        self._load_attempts = 0
        self._apply_window_surface()
        if self.mode == "app":
            self.setWindowFlags(Qt.Window)
            self.setMinimumSize(720, 520)
            self.resize(*APP_SIZE)
        else:
            flags = (Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint |
                     Qt.WindowStaysOnTopHint | Qt.Tool)
            self.setWindowFlags(flags)
            self.setWindowTitle("Aria — overlay")
            self.resize(*SIZES["S"])

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.view = QWebEngineView(self)
        self.view.setContextMenuPolicy(Qt.NoContextMenu)  # no browser Back/Reload menu
        self.page = OverlayPage(self.view)
        self.view.setPage(self.page)
        self._apply_page_surface()
        try:
            # morning9 RAM: NO HTTP cache at all (was 32MB memory cache
            # holding vendor JS + the 17MB VRM). Everything is served
            # from localhost disk, so the cost is only re-reading those
            # files on each app<->overlay window recreate (~1s reload
            # already); the saving is up to the full 32MB cache cap.
            # Profile stays Qt's default OFF-THE-RECORD profile: no
            # disk persistence for cookies/cache/visited-links, which
            # also means the old setPersistentStoragePath(".webcache")
            # call was a no-op for persistence and is removed (that
            # folder is legacy now, safe to delete).
            # localStorage TRADEOFF, checked: LocalStorageEnabled stays
            # ON below, and the default profile is a process-wide
            # singleton, so chat history (ariaHistoryV1) + dance store
            # survive app<->overlay window recreates exactly as in
            # morning8 -- but, also as in morning8, they do NOT survive
            # quitting Aria. Surviving restart would need a named
            # disk-based QWebEngineProfile (extra profile services +
            # LevelDB on disk); not taken, to keep the RAM cut and
            # avoid a behaviour change bundled into this test build.
            from PySide6.QtWebEngineCore import QWebEngineProfile
            _prof = self.page.profile()
            _prof.setHttpCacheType(
                QWebEngineProfile.HttpCacheType.NoCache)
            try:
                _prof.setPersistentCookiesPolicy(
                    QWebEngineProfile.PersistentCookiesPolicy
                    .NoPersistentCookies)
            except Exception:
                pass
            try:
                _prof.setSpellCheckEnabled(False)
            except Exception:
                pass
            try:  # Qt >= 6.5; no push service in a localhost companion
                _prof.setPushServiceEnabled(False)
            except Exception:
                pass
        except Exception:
            app_log("[boot] webcache setup failed:\n" + traceback.format_exc())
        settings = self.page.settings()
        settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptEnabled, True)
        for _attr in ("WebGLEnabled", "Accelerated2dCanvasEnabled",
                      "LocalContentCanAccessRemoteUrls"):
            try:
                settings.setAttribute(
                    getattr(QWebEngineSettings.WebAttribute, _attr), True)
            except Exception:
                pass
        # morning9 RAM: PDF viewer + Pepper plugins OFF (PDF viewer
        # pulls in the Chromium PDF extension/plugin machinery; Aria
        # never shows PDFs). localStorage explicitly ON (chat history,
        # see profile note above). DNS prefetch/hyperlink auditing off:
        # localhost page, nothing to prefetch or ping.
        for _attr, _on in (("PdfViewerEnabled", False),
                           ("PluginsEnabled", False),
                           ("LocalStorageEnabled", True),
                           ("DnsPrefetchEnabled", False),
                           ("HyperlinkAuditingEnabled", False)):
            try:
                settings.setAttribute(
                    getattr(QWebEngineSettings.WebAttribute, _attr), _on)
            except Exception:
                pass
        try:  # never let Chromium "helpfully" repaint with an opaque bg
            settings.setAttribute(
                QWebEngineSettings.WebAttribute.ForceDarkMode, False)
        except Exception:
            pass
        # Allow mic without a click prompt inside the overlay (localhost app).
        try:
            self.page.featurePermissionRequested.connect(
                self._on_feature_permission)
        except Exception:
            pass
        # JS bridge for dragging.
        self.bridge = Bridge()
        self.bridge.dragRequested.connect(self._start_system_move)
        self.bridge.menuRequested.connect(self._show_menu_at_cursor)
        self.bridge.moveRequested.connect(lambda dx, dy: self.move(self.x() + dx, self.y() + dy))
        self.bridge.peekRequested.connect(lambda: self._set_peek_synced(True))
        self.bridge.expandRequested.connect(lambda: self._set_peek_synced(False))
        self.bridge.peek_state_provider = lambda: self.peek
        self.channel = QWebChannel(self.page)
        self.channel.registerObject("overlayBridge", self.bridge)
        self.page.setWebChannel(self.channel)
        layout.addWidget(self.view)
        # Dark splash immediately: never a white blank window while the
        # in-process server boots / page loads.
        self.view.setHtml(splash_html(transparent=(self.mode == "overlay")),
                          QUrl("about:aria-splash"))
        app_log(f"[boot] splash shown mode={self.mode}")
        # Page load waits for the server (booting in parallel since
        # before the Qt import), but the WINDOW does not: main() shows
        # her frame immediately and this 15ms timer loads the page the
        # instant health lands. Usually already ready by now.
        self._load_timer = QTimer(self)
        self._load_timer.setInterval(15)
        self._load_timer.timeout.connect(self._maybe_load_page)
        self._load_timer.start()
        self._maybe_load_page()
        # Qt-level drag (JS bridge alone proved unreliable): left-hold + move
        # drags the window; events are observed, never consumed, so page
        # clicks/buttons still work. Filter view + render child widgets.
        # (_drag_pos/_drag_win initialized at top of __init__.)
        self.view.installEventFilter(self)
        for child in self.view.findChildren(QWidget):
            child.installEventFilter(self)
        self.view.loadStarted.connect(
            lambda: app_log(f"[boot] load-started state={self._page_state} "
                            f"url={self.view.url().toString()}"))
        self.view.loadFinished.connect(self._on_load_finished)
        # NOTE: no repaint nudges at all — forced update() repaints the
        # whole transparent window and keeps the GPU busy for nothing.

        # Corner resize grip (bottom-right, visible gold, hover-bright).
        self.grip = ResizeGrip(self)
        self.grip.raise_()

        screen = QGuiApplication.primaryScreen().availableGeometry()
        if self.mode == "app":
            self.move(screen.center().x() - self.width() // 2,
                      screen.center().y() - self.height() // 2)
            self.grip.hide()
        else:
            # Bottom-right FLUSH with screen corner/taskbar (no gap).
            # Qt right()/bottom() are inclusive, hence +1.
            self.move(screen.right() - self.width() + 1,
                      screen.bottom() - self.height() + 1)

        self._trans_timer = QTimer(self)
        self._trans_timer.setInterval(33)  # 30fps geometry: enough, less repaint
        self._trans_timer.timeout.connect(self._transition_tick)
        # Peek sync lock/event + signal connections live at the TOP of
        # __init__ (see _seq_lock race note there).
        # Tray + poll/hotkey/cursor threads start AFTER the window is
        # shown (singleShot fires once the event loop runs): none of
        # them are needed for her first frame.
        if self.mode == "overlay":
            QTimer.singleShot(0, self._start_background)

    def _apply_window_surface(self):
        # Set ONCE before first show, NEVER toggled, and different per
        # window: overlay window is born layered/translucent (true
        # cutout); app window is born opaque framed (navy page fills it).
        if self.mode == "overlay":
            self.setAttribute(Qt.WA_TranslucentBackground, True)
            self.setAttribute(Qt.WA_NoSystemBackground, True)
            self.setAttribute(Qt.WA_OpaquePaintEvent, False)
            self.setAutoFillBackground(False)
            self.setStyleSheet("background: transparent;")
        else:
            self.setAttribute(Qt.WA_TranslucentBackground, False)
            self.setAutoFillBackground(True)
            self.setStyleSheet("background: #0a1128;")

    def _apply_page_surface(self):
        if self.mode == "overlay":
            self.page.setBackgroundColor(QColor(0, 0, 0, 0))
            self.view.setAttribute(Qt.WA_TranslucentBackground, True)
            self.view.setAttribute(Qt.WA_OpaquePaintEvent, False)
            self.view.setAttribute(Qt.WA_NoSystemBackground, True)
            self.view.setAutoFillBackground(False)
            self.view.setStyleSheet("background: transparent;")
        else:
            self.page.setBackgroundColor(QColor(10, 17, 40))
            self.view.setAutoFillBackground(True)
            self.view.setStyleSheet("background: #0a1128;")

    def _on_feature_permission(self, origin, feature):
        # Mic only, localhost only. Granting every feature to any origin
        # (camera/geolocation/notifications) was audit finding #23.
        try:
            host = origin.host() if hasattr(origin, "host") else ""
            mic = feature in (
                QWebEnginePage.Feature.MediaAudioCapture,
                getattr(QWebEnginePage.Feature, "MediaAudioVideoCapture", None))
            policy = (QWebEnginePage.PermissionPolicy.PermissionGrantedByUser
                      if mic and host in ("127.0.0.1", "localhost")
                      else QWebEnginePage.PermissionPolicy.PermissionDeniedByUser)
            self.page.setFeaturePermission(origin, feature, policy)
        except Exception:
            pass

    def set_page_paused(self, paused, force=False):
        """Hidden window: stop its mic/listening via JS; visible: resume.
        NOTE: QWebEnginePage LifecycleState.Frozen is deliberately NOT
        used — a frozen page could fail to render/listen when its
        window was shown again (minimize -> she vanished, Ravi).
        Hidden windows don't paint; JS hook stops duplicate mic."""
        if self._page_paused is bool(paused) and not force:
            return  # idempotent: repeated show/hide must not poke the page
        # force=True on a real SHOW: page treats __setPageActive(true)
        # while already active as a show and resets its auto-peek /
        # fresh-frame clocks. Without it, a window created+loaded
        # hidden kept a stale shown-clock and auto-peeked seconds
        # after appearing (app.log peek 6s after overlay show).
        self._page_paused = bool(paused)
        try:
            from PySide6.QtWebEngineCore import QWebEnginePage as _P
            if self.page.lifecycleState() != _P.LifecycleState.Active:
                self.page.setLifecycleState(_P.LifecycleState.Active)
        except Exception:
            pass
        try:
            self.page.runJavaScript(
                "window.__setPageActive && window.__setPageActive(%s)"
                % ("false" if paused else "true"))
        except Exception:
            pass

    def _ensure_visible_geometry(self):
        """Overlay must land on-screen at full size. Guards against
        stale peek/offscreen geometry making her 'disappear'."""
        try:
            screen = (QGuiApplication.screenAt(self.geometry().center())
                      or QGuiApplication.primaryScreen()).availableGeometry()
            if self.width() < 200 or self.height() < 300:
                self.resize(*SIZES["S"])
            # Only intervene when FULLY offscreen: clamping a deliberate
            # half-offscreen perch on every show made her jump (audit #18).
            if not screen.intersects(self.geometry()):
                self.move(screen.right() - self.width() + 1,
                          screen.bottom() - self.height() + 1)
            app_log(f"[app] {self.mode} geometry {self.x()},{self.y()} "
                    f"{self.width()}x{self.height()} visible={self.isVisible()}")
        except Exception as e:
            app_log(f"[app] geometry check failed: {e}")

    def _dwm_no_transitions(self):
        """Disable Windows minimize/restore animation for app window:
        the DWM zoom animation over a WebEngine window flashes black."""
        if sys.platform != "win32":
            return
        try:
            import ctypes
            hwnd = int(self.winId())
            # DWMWA_TRANSITIONS_FORCEDISABLED=3, TRUE=1
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 3, ctypes.byref(ctypes.c_int(1)), 4)
        except Exception as e:
            app_log(f"[app] dwm transitions-off failed: {e}")

    def _dwm_no_glass(self):
        """Windows 11 DWM adds shadow + rounded corners + border to
        frameless windows: she looked like she was inside a glass
        panel (Ravi). Disable all three in overlay mode."""
        if sys.platform != "win32" or self.mode != "overlay":
            return
        try:
            import ctypes
            hwnd = int(self.winId())
            dwm = ctypes.windll.dwmapi
            # DWMWA_WINDOW_CORNER_PREFERENCE=33, DONOTROUND=1
            dwm.DwmSetWindowAttribute(hwnd, 33,
                ctypes.byref(ctypes.c_int(1)), 4)
            # DWMWA_BORDER_COLOR=34, COLOR_NONE=0xFFFFFFFE
            dwm.DwmSetWindowAttribute(hwnd, 34,
                ctypes.byref(ctypes.c_uint(0xFFFFFFFE)), 4)
            # DWMWA_NCRENDERING_POLICY=2, DISABLED=1 (kills shadow)
            dwm.DwmSetWindowAttribute(hwnd, 2,
                ctypes.byref(ctypes.c_int(1)), 4)
        except Exception as e:
            app_log(f"[app] dwm no-glass failed: {e}")

    def _show_error_splash(self, message):
        self._page_state = "error"
        self._apply_page_surface()
        self.view.setHtml(splash_html(
            message, f"Log: {LOG_PATH}",
            transparent=(self.mode == "overlay")),
            QUrl("about:aria-error"))
        app_log(f"[boot] error splash: {message} log={LOG_PATH}")

    def _load_real_page(self):
        self._load_attempts += 1
        self._page_state = "loading"
        url = page_url(self.mode)
        boot_log(f"page-load-start attempt={self._load_attempts} url={url}")
        self.view.load(QUrl(url))

    def _on_load_finished(self, ok):
        for c in self.view.findChildren(QWidget):
            c.installEventFilter(self)
        self._transparent_children()
        app_log(f"[boot] load-finished ok={ok} state={self._page_state} "
                f"url={self.view.url().toString()}")
        if self._page_state in ("splash", "error"):
            return
        if ok:
            self._page_state = "loaded"
            self._load_attempts = 0
            boot_log("page-loaded")
            self._js_mode()
            # Page defaults pageActive=true; a pause recorded before the
            # JS hook existed never landed. Force re-apply now (audit #1:
            # hidden window stayed active / frame counter stale).
            desired = self._page_paused
            self._page_paused = None
            self.set_page_paused(bool(desired))
            return
        if self._load_attempts < 3:
            app_log(f"[boot] page load failed; retry "
                    f"{self._load_attempts + 1}/3 in 700ms")
            QTimer.singleShot(700, self._load_real_page)
        else:
            self._show_error_splash(
                "Aria could not load her page after 3 tries. "
                "Please send the log file below.")

    def _maybe_load_page(self):
        if not _server_ready.is_set():
            if time.monotonic() - _BOOT_T0 > 15:
                if self._load_timer is not None:
                    self._load_timer.stop()
                self._show_error_splash(
                    "Aria's local server did not start in time.")
            return
        if self._load_timer is not None:
            self._load_timer.stop()
        if not _server_boot["ok"]:
            self._show_error_splash(
                "Aria's local server could not start. "
                "Please send the log file below.")
            return
        self._load_real_page()
        if self.mode != "overlay":
            return
        # Reset server peek state to this window's expanded truth
        # (clears stale requests from a previous session).
        self._set_peek_synced(False)

    def _start_background(self):
        if self._bg_started:
            return  # idempotent: never spawn duplicate poll threads
        self._bg_started = True
        # Poll in a BACKGROUND thread: urlopen on the Qt UI thread blocked
        # the render pipeline every 300ms (the lag Ravi saw).
        self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._poll_thread.start()
        if self.controller is None:
            self._make_tray()  # standalone overlay only; controller owns tray
        self._hotkey_thread = threading.Thread(target=self._hotkey_loop, daemon=True)
        self._hotkey_thread.start()
        self._cursor_thread = threading.Thread(target=self._cursor_loop, daemon=True)
        self._cursor_thread.start()
        if sys.platform != "win32":
            self._cursor_timer = QTimer(self)
            self._cursor_timer.setInterval(100)
            self._cursor_timer.timeout.connect(self._evaluate_cursor_now)
            self._cursor_timer.start()

    # ---------- window behaviour ----------
    def eventFilter(self, obj, event):
        if self.mode != "overlay":
            return super().eventFilter(obj, event)  # app window: native drag
        try:
            from PySide6.QtCore import QEvent
            if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                self._drag_pos = event.globalPosition().toPoint()
                self._drag_win = self.pos()
                self._press_at = time.monotonic()
                self._press_pos = self._drag_pos
            elif event.type() == QEvent.MouseMove and self._drag_pos is not None \
                    and (event.buttons() & Qt.LeftButton):
                delta = event.globalPosition().toPoint() - self._drag_pos
                if self.transition is not None:
                    pass  # geometry animation owns the window right now
                elif abs(delta.x()) + abs(delta.y()) > 6:
                    # Coalesce: hundreds of MouseMoves/sec each moving the
                    # layered window recomposited it (mouse glitch, #11).
                    from PySide6.QtCore import QPoint
                    self._drag_target = (QPoint(self._drag_win.x() + delta.x(),
                                                self._drag_win.y())
                                         if self.peek
                                         else self._drag_win + delta)
                    now = time.monotonic()
                    if now - self._drag_last_move >= 0.016:
                        self._drag_last_move = now
                        if self._drag_target != self.pos():
                            self.move(self._drag_target)
            elif event.type() == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
                was_drag = (self._press_pos is not None and
                            (event.globalPosition().toPoint() - self._press_pos).manhattanLength() > 12)
                if self.transition is not None and not was_drag and \
                        time.monotonic() - self._press_at < 0.8:
                    # Tap mid-walk reverses her cleanly.
                    self._set_peek_synced(not self.transition["target"])
                elif self.peek and not was_drag and time.monotonic() - self._press_at < 0.8:
                    app_log("[peek] click wake (Qt tap on perched Aria)")
                    self._set_peek_synced(False, reason='click-wake')
                elif self.peek and was_drag and self.transition is None:
                    self._snap_to_taskbar()                # dragged along taskbar: re-dock
                if self._drag_target is not None and self.transition is None:
                    if self._drag_target != self.pos():
                        self.move(self._drag_target)  # final resting spot
                self._drag_target = None
                self._drag_pos = None
                self._press_pos = None
        except Exception:
            pass
        return super().eventFilter(obj, event)

    # ---------- peek mode ----------
    def _screen_geometry(self):
        screen = QGuiApplication.screenAt(self.geometry().center()) \
            or QGuiApplication.primaryScreen()
        return screen.availableGeometry()

    def _transparent_children(self):
        if self.mode != "overlay":
            return
        # The render widget Chromium creates under the view must not paint
        # an opaque background either.
        for child in self.view.findChildren(QWidget):
            child.setAttribute(Qt.WA_TranslucentBackground, True)
            child.setAttribute(Qt.WA_NoSystemBackground, True)
            child.setAttribute(Qt.WA_OpaquePaintEvent, False)
            child.setAutoFillBackground(False)

    def _apply_geometry(self, target, reason):
        """INSTANT setGeometry for USER-INITIATED size changes only
        (Size S/M/L). Peek/expand transitions NEVER call this: every
        window resize reallocates the WebEngine/WebGL drawing buffer
        and presents black/transparent frames (the flashing Ravi saw,
        even from a single boundary resize). Transitions only MOVE the
        full-size window; the page does the visual shrink/grow.
        Identical geometry is a no-op."""
        if getattr(self, "_geom_anim", None) is not None:
            self._geom_anim.stop()
            self._geom_anim = None
        if self.geometry() != target:
            self.setGeometry(target)
        if self.view.size() != target.size():
            self.view.setGeometry(0, 0, target.width(), target.height())
        actual = self.geometry()
        app_log(f"[overlay] {reason} geometry actual -> {actual.x()},{actual.y()} "
              f"{actual.width()}x{actual.height()} peek={self.peek}")
        self._update_ct_hotspot()
        return actual

    # ----- server-mediated peek sync (QWebChannel never connects) -----
    def _overlay_api(self, path, payload=None):
        """GET/POST /api/overlay*; returns dict or None. Silent on failure
        (polling must never spam the terminal)."""
        try:
            import urllib.request
            data = json.dumps(payload).encode() if payload is not None else None
            req = urllib.request.Request(
                f"http://127.0.0.1:{PORT}{path}", data=data,
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=0.6) as r:
                return json.loads(r.read() or b"{}")
        except Exception:
            return None

    def _post_serial(self, path, payload):
        # One worker, FIFO: unordered fire-and-forget threads let phase/
        # confirm posts arrive out of order (audit #8).
        if not self._post_worker_started:
            self._post_worker_started = True
            def _worker():
                while True:
                    item = self._post_queue.get()
                    if item is None:
                        return
                    self._overlay_api(item[0], item[1])
            threading.Thread(target=_worker, daemon=True).start()
        self._post_queue.put((path, payload))

    def _confirm_peek_async(self, seq):
        """POST final confirm from a thread — never block UI/render."""
        g = self.geometry()
        payload = {"seq": seq, "peek": self.peek,
                   "geometry": {"x": g.x(), "y": g.y(),
                                "w": g.width(), "h": g.height()}}
        self._post_serial("/api/overlay/confirm", payload)

    def _post_phase_async(self):
        """POST transition phase/progress (throttled by caller). The page
        poses her walk/sit/wake from this; geometry stays Qt-owned."""
        tr = self.transition
        if tr is None:
            return
        g = self.geometry()
        payload = {"seq": tr["seq"], "peek": tr["target"],
                   "phase": tr["phases"][tr["idx"]][0],
                   "progress": round(tr["progress"], 3),
                   "direction": tr["direction"],
                   "geometry": {"x": g.x(), "y": g.y(),
                                "w": g.width(), "h": g.height()}}
        self._post_serial("/api/overlay/phase", payload)

    def _peek_target(self):
        return self.transition["target"] if self.transition else self.peek

    def _set_peek_synced(self, on, reason='native'):
        """Qt-initiated change: record request on server (bg thread), then
        start the animated transition on the UI thread via signal."""
        app_log(f"[peek] native request peek={bool(on)} reason={reason}")
        def request():
            try:
                with self._seq_lock:
                    want = self._applied_seq + 1
                st = self._overlay_api("/api/overlay",
                                       {"peek": bool(on), "seq": want})
                seq = st["seq"] if st and isinstance(st.get("seq"), int) else want
                self.overlay_request_signal.emit(seq, bool(on))
            except Exception:
                app_log("[overlay] peek request thread failed:\n"
                        + traceback.format_exc())
        threading.Thread(target=request, daemon=True).start()

    def _poll_loop(self):
        """Background: GET /api/overlay every 400ms; signal UI only on
        change. Kept at 400ms: this is the peek-start latency after a
        page click. The page side polls adaptively (120ms pending /
        1000ms settled, morning13) so total sync traffic still fell."""
        while not self._poll_stop.wait(0.4):
            # Hidden overlay (app window in front): do not poll, do not
            # start transitions behind the app — that fought the app UI.
            if not self._visible_mirror:
                continue
            st = self._overlay_api("/api/overlay")
            if not st or not isinstance(st.get("seq"), int):
                continue
            show_seq = st.get("show_seq")
            if isinstance(show_seq, int):
                if self._applied_show_seq is None:
                    self._applied_show_seq = show_seq
                elif show_seq > self._applied_show_seq:
                    self._applied_show_seq = show_seq
                    if self.controller is None or self.controller.active != "overlay":
                        self.show_overlay_signal.emit()
                        continue
            if self.controller is not None and self.controller.active != "overlay":
                continue
            with self._seq_lock:
                applied = self._applied_seq
            if st["seq"] > applied:
                self.overlay_request_signal.emit(
                    st["seq"], bool(st.get("requested_peek")))
            sseq = st.get("size_seq")
            if isinstance(sseq, int) and sseq > self._applied_size_seq:
                self._applied_size_seq = sseq
                self.size_request_signal.emit(str(st.get("size_name") or "cycle"))

    def _apply_overlay_request(self, seq, on):
        """UI thread slot: start/reverse the animated transition."""
        with self._seq_lock:
            if seq <= self._applied_seq:
                return
            self._applied_seq = seq
        self._start_transition(on, seq)

    # ----- animated transition: walk -> sit -> sleep / wake -> stand -> walk
    def _start_transition(self, on, seq):
        """Animated walk/sit/sleep or wake/stand/walk-back. The window
        stays FULL-SIZE throughout and only moves — peek/expand never
        resize (any resize flashes black). Perched = full-size window
        flush bottom-right + page renders her in the 180x155 corner."""
        if self.mode != "overlay":
            self._confirm_peek_async(seq)  # app window never perches
            return
        if self.transition is not None and self.transition["target"] == on:
            self.transition["seq"] = seq   # adopt newest seq, keep walking
            return
        screen = self._screen_geometry()
        start = self.geometry()
        reversing = self.transition is not None
        if not reversing and on == self.peek:
            # Startup sync / re-request while already there: confirm
            # instantly, no fake walk, no move, no resize.
            self._confirm_peek_async(seq)
            self._update_ct_hotspot()
            return
        if on:
            if not self.peek and not reversing:
                self._restore_geometry = QRect(start)
            # Walk (full-size) to the bottom-right corner; the page
            # shrinks her visually into that corner as she sits. Final
            # geometry is that same full-size corner rect — no crop.
            end = QRect(screen.right() - start.width() + 1,
                        screen.bottom() - start.height() + 1,
                        start.width(), start.height())
            walk_ms = 1600 if reversing else 2000
            phases = [("walking", walk_ms, QRect(start), QRect(end)),
                      ("sitting", 800, QRect(end), QRect(end))]
            # NOTE: user click-through override is respected — if Ravi
            # forced it on, she stays click-through (tray/Ctrl+Alt+A
            # brings control back); we never silently toggle it off.
        else:
            end = self._restore_geometry
            if end is None or not screen.intersects(end):
                end = QRect(screen.right() - start.width() + 1,
                            screen.bottom() - start.height() + 1,
                            start.width(), start.height())
            end = QRect(end)
            if reversing:
                # Mid-walk: just turn around and walk back; the page
                # grows her visually en route.
                phases = [("expanding", 1600, QRect(start), QRect(end))]
            else:
                # Wake perch-sized in the corner, stand/grow in place
                # (page-side), walk back. Window size never changes.
                phases = [("waking", 600, QRect(start), QRect(start)),
                          ("standing", 700, QRect(start), QRect(start)),
                          ("expanding", 2000, QRect(start), QRect(end))]
        direction = 1 if end.center().x() >= start.center().x() else -1
        self.transition = {"target": on, "seq": seq, "phases": phases,
                           "idx": 0, "phase_start": time.monotonic(),
                           "progress": 0.0, "direction": direction,
                           "final_rect": QRect(end), "last_post": 0.0}
        if self.grip is not None:
            self.grip.hide()
        print(f"[overlay] transition -> {'peek' if on else 'expand'} "
              f"({phases[0][0]} first)", flush=True)
        self._update_ct_hotspot()
        self._post_phase_async()
        if self._trans_timer is not None:
            self._trans_timer.start()

    @staticmethod
    def _ease_inout(p):
        return p * p * (3 - 2 * p)

    def _transition_tick(self):
        """POSITION ONLY, start to finish. The window never resizes in
        a peek/expand transition — ANY setGeometry reallocates the
        WebGL canvas and flashes black. Visual shrink/grow is done by
        the page (camera + viewport anchored bottom-right)."""
        tr = self.transition
        if tr is None:
            if self._trans_timer is not None:
                self._trans_timer.stop()
            return
        now = time.monotonic()
        name, dur_ms, frm, to = tr["phases"][tr["idx"]]
        p = (now - tr["phase_start"]) * 1000.0 / dur_ms
        if p >= 1.0:
            self.move(to.x(), to.y())
            tr["idx"] += 1
            tr["phase_start"] = now
            tr["progress"] = 0.0
            if tr["idx"] >= len(tr["phases"]):
                self._finish_transition()
            else:
                self._update_ct_hotspot()
                self._post_phase_async()
            return
        tr["progress"] = p
        e = self._ease_inout(p)
        x = round(frm.x() + (to.x() - frm.x()) * e)
        y = round(frm.y() + (to.y() - frm.y()) * e)
        if name in ("walking", "expanding"):
            y -= round(28 * 4 * p * (1 - p))       # slight arc hop
        self.move(x, y)                             # move, NEVER resize
        self._update_ct_hotspot()                   # hotspot follows her
        if now - tr["last_post"] > 0.12:           # ~8 phase posts/sec
            tr["last_post"] = now
            self._post_phase_async()

    def _finish_transition(self):
        tr = self.transition
        self.transition = None
        if self._trans_timer is not None:
            self._trans_timer.stop()
        self.peek = tr["target"]
        end = tr["final_rect"]
        # NO resize at the boundary either — that single crop/grow was
        # still flashing. Window is already full-size at the final
        # spot; just settle position exactly and confirm (geometry in
        # the confirm is the full window geometry; peek state is what
        # the page keys on).
        if self.pos() != end.topLeft():
            self.move(end.x(), end.y())
        g = self.geometry()
        print(f"[overlay] {'peek' if self.peek else 'expand'} geometry "
              f"actual -> {g.x()},{g.y()} {g.width()}x{g.height()} "
              f"peek={self.peek}", flush=True)
        if not self.peek and self.grip is not None:
            self.grip.show()
        self._update_ct_hotspot()
        self._evaluate_cursor_now()   # don't block desktop for 50ms
        self._confirm_peek_async(tr["seq"])

    def set_peek(self, on):
        """Compat shim: animated transition with a local seq."""
        with self._seq_lock:
            self._applied_seq += 1
            seq = self._applied_seq
        self._start_transition(on, seq)

    def _snap_to_taskbar(self):
        # Perched window is full-size; snap POSITION only (y flush with
        # the taskbar, x clamped so her perch rect stays on screen).
        if self.transition is not None:
            return
        screen = self._screen_geometry()
        x = max(screen.left() - (self.width() - PEEK_SIZE[0]),
                min(self.x(), screen.right() - self.width() + 1))
        self.move(x, screen.bottom() - self.height() + 1)
        self._update_ct_hotspot()

    def _set_size(self, name):
        # User-initiated resize (the only resize left): anchored
        # bottom-right so her corner/perch stays put. Works perched
        # too — the perch rect is always the window's bottom-right
        # 180x155, whatever the window size. Ignored mid-transition
        # (geometry animation owns the window; retry when settled).
        if self.transition is not None or self.mode != "overlay":
            return
        w, h = SIZES[name]
        g = self.geometry()
        target = QRect(g.right() - w + 1, g.bottom() - h + 1, w, h)
        self._apply_geometry(target, f"size-{name}")
        if self.peek:
            if self._restore_geometry is not None:
                r = self._restore_geometry
                self._restore_geometry = QRect(r.x(), r.y(), w, h)
        else:
            self._restore_geometry = QRect(target)

    def _apply_size_request(self, name):
        if name not in ("S", "M", "L"):
            order = ["S", "M", "L"]
            cur = min(order, key=lambda n: abs(SIZES[n][0] - self.width()))
            name = order[(order.index(cur) + 1) % 3]
        app_log(f"[overlay] size request -> {name}")
        self._set_size(name)

    def resizeEvent(self, event):
        if self.grip is not None:
            self.grip.move(self.width() - 24, self.height() - 24); self.grip.raise_()
        self._update_ct_hotspot()
        super().resizeEvent(event)

    def moveEvent(self, event):
        self._update_ct_hotspot()
        super().moveEvent(event)

    def _start_system_move(self):
        handle = self.windowHandle()
        if handle is not None:
            handle.startSystemMove()

    def contextMenuEvent(self, event):
        if self.mode == "overlay":
            event.accept()  # JS decides: right-drag moves her, right-click = menu
        else:
            super().contextMenuEvent(event)

    def _show_menu_at_cursor(self):
        if self.mode != "overlay":
            return
        from PySide6.QtGui import QCursor
        menu = QMenu(self)
        act_peek = QAction("Sit on taskbar (peek)" if not self._peek_target() else "Come out (expand)",
                           self, checkable=True, checked=self._peek_target())
        act_peek.triggered.connect(lambda: self._set_peek_synced(not self._peek_target()))
        menu.addAction(act_peek)
        act_ct = QAction("Click-through (Ctrl+Alt+A)", self, checkable=True,
                         checked=self.click_through)
        act_ct.triggered.connect(self.toggle_click_through)
        menu.addAction(act_ct)
        act_top = QAction("Always on top", self, checkable=True,
                          checked=self.always_on_top)
        act_top.triggered.connect(self.toggle_always_on_top)
        menu.addAction(act_top)
        size_menu = menu.addMenu("Size")
        for name in ("S", "M", "L"):
            a = QAction(f"{name}  {SIZES[name][0]}×{SIZES[name][1]}", self)
            a.triggered.connect(lambda _=False, n=name: self._set_size(n))
            size_menu.addAction(a)
        menu.addSeparator()
        act_app = QAction("Open app", self)
        act_app.triggered.connect(self.open_app)
        menu.addAction(act_app)
        act_tray = QAction("Hide to system tray", self)
        act_tray.triggered.connect(self.hide_to_tray)
        menu.addAction(act_tray)
        act_quit = QAction("Quit Aria", self)
        act_quit.triggered.connect(self.quit_app)
        menu.addAction(act_quit)
        menu.exec(QCursor.pos())

    def toggle_always_on_top(self):
        if self.mode != "overlay":
            return
        self.always_on_top = not self.always_on_top
        if sys.platform == "win32":
            # SetWindowPos topmost toggle WITHOUT recreating the HWND.
            # setWindowFlag+show() rebuilt the native window: black/glass
            # flash, DWM attrs + click-through style silently lost (#5).
            import ctypes
            HWND_TOPMOST, HWND_NOTOPMOST = -1, -2
            SWP_NOMOVE, SWP_NOSIZE, SWP_NOACTIVATE = 0x2, 0x1, 0x10
            ctypes.windll.user32.SetWindowPos(
                int(self.winId()),
                HWND_TOPMOST if self.always_on_top else HWND_NOTOPMOST,
                0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
        else:
            self.setWindowFlag(Qt.WindowStaysOnTopHint, self.always_on_top)
            self.show()

    def toggle_click_through(self):
        if self.mode != "overlay":
            return
        # User override only; applied state may also be on due to perch
        # auto click-through (see _refresh_click_through).
        self.click_through = not self.click_through
        app_log(f"[overlay] click-through user override -> {self.click_through}")
        self._refresh_click_through(reason="user")

    def _refresh_click_through(self, reason="auto"):
        effective = self.mode == "overlay" and (self.click_through or \
            (self._ct_hotspot is not None and not self._cursor_inside))
        if effective == self._ct_applied:
            return
        # Diagnostic: click-through must NEVER toggle while settled
        # full-body (no hotspot, no transition) except by user action.
        # Toggling WS_EX_TRANSPARENT re-composites the layered window
        # and can flash. If this prints while she stands speaking,
        # it is the culprit.
        if (reason != "user" and self._ct_hotspot is None
                and self.transition is None and not self.peek):
            app_log(f"[flash] click-through toggled to {effective} "
                    f"while settled full (reason={reason})")
        self._ct_applied = effective
        self.setAttribute(Qt.WA_TransparentForMouseEvents, effective)
        if sys.platform == "win32":
            # WS_EX_TRANSPARENT | WS_EX_LAYERED: clicks pass to apps below.
            import ctypes
            GWL_EXSTYLE, WS_EX_TRANSPARENT, WS_EX_LAYERED = -20, 0x20, 0x80000
            hwnd = int(self.winId())
            style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            if effective:
                style |= WS_EX_TRANSPARENT | WS_EX_LAYERED
            else:
                style &= ~WS_EX_TRANSPARENT
            ctypes.windll.user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
            # Ex-style changes need SWP_FRAMECHANGED to reliably apply.
            ctypes.windll.user32.SetWindowPos(
                hwnd, 0, 0, 0, 0, 0,
                0x1 | 0x2 | 0x4 | 0x10 | 0x20)  # NOSIZE|NOMOVE|NOZORDER|NOACTIVATE|FRAMECHANGED

    def _update_ct_hotspot(self):
        """Recompute where clicks must reach her (UI thread). Auto
        click-through is active only while she is visually small in
        the corner: perched, waking, and standing (hotspot grows with
        her). Full-body, walking, sitting and expanding she occupies
        the window, so no auto click-through."""
        hotspot = None
        if self.mode != "overlay":
            if self._ct_hotspot is not None:
                self._ct_hotspot = None
                self._refresh_click_through(reason="user")
            return
        phase = self.transition["phases"][self.transition["idx"]][0] \
            if self.transition is not None else None
        if (self.peek and self.transition is None) or phase == "waking":
            hotspot = self._perch_hotspot(1.0)
        elif phase == "standing":
            hotspot = self._perch_hotspot(1.0 - self.transition["progress"])
        if hotspot != self._ct_hotspot:
            self._ct_hotspot = hotspot
            # Cursor may already be over her perch: evaluate NOW, else
            # stale _cursor_inside=False leaves click-through ON and the
            # click-to-wake tap passes straight through her.
            self._evaluate_cursor_now()
            self._refresh_click_through()

    def _perch_hotspot(self, shrink):
        """Screen rect of her visual perch: bottom-right of the window,
        180x155 at shrink=1, growing to the full window at shrink=0."""
        g = self.geometry()
        w = round(g.width() + (min(PEEK_SIZE[0], g.width()) - g.width()) * shrink)
        h = round(g.height() + (min(PEEK_SIZE[1], g.height()) - g.height()) * shrink)
        return (g.right() - w + 1, g.bottom() - h + 1, w, h)

    def _on_cursor_inside(self, inside):
        if inside != self._cursor_inside:
            self._cursor_inside = inside
            self._refresh_click_through()

    def _evaluate_cursor_now(self):
        """Immediate cursor check on the UI thread at state boundaries
        so the desktop isn't blocked until the next 50ms poll."""
        if self._ct_hotspot is None:
            self._on_cursor_inside(True)
            return
        pos = QCursor.pos()
        x, y, w, h = self._ct_hotspot
        self._on_cursor_inside(x - 24 <= pos.x() < x + w + 24
                               and y - 24 <= pos.y() < y + h + 24)

    def _cursor_loop(self):
        """Poll cursor every 50ms (same pattern as the hotkey loop);
        signal the UI thread only when inside/outside flips. While the
        left button is held (dragging her along the taskbar) always
        report inside so click-through can never cut a drag."""
        if sys.platform != "win32":
            return
        import ctypes
        from ctypes import wintypes
        VK_LBUTTON = 0x01
        was_inside = True
        while not self._poll_stop.is_set():
            if not self._visible_mirror:
                time.sleep(0.2)
                continue
            hotspot = self._ct_hotspot
            if hotspot is None:
                inside = True
            elif ctypes.windll.user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000:
                inside = True
            else:
                pt = wintypes.POINT()
                ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
                # GetCursorPos = physical px; hotspot = Qt logical px.
                # At 125/150% scaling they disagreed -> spurious toggles.
                try:
                    dpi = ctypes.windll.user32.GetDpiForWindow(int(self.winId()))
                    scale = (dpi / 96.0) if dpi else 1.0
                except Exception:
                    scale = 1.0
                cx, cy = pt.x / scale, pt.y / scale
                x, y, w, h = hotspot
                inside = (x - 24 <= cx < x + w + 24
                          and y - 24 <= cy < y + h + 24)
            if inside != was_inside:
                was_inside = inside
                self.cursor_inside_signal.emit(inside)
            # 50ms only while perched (hotspot set, click-through must
            # track her head); full-body there is nothing to toggle,
            # so back off to 200ms — two fewer wakeups/sec forever.
            time.sleep(0.05 if hotspot is not None else 0.2)

    def _hotkey_loop(self):
        """Global Ctrl+Alt+A via GetAsyncKeyState polling (no extra deps).
        Works even in click-through mode. 10 polls/sec (morning13:
        was 20 — halved wakeups, toggle latency still imperceptible)."""
        if sys.platform != "win32":
            return
        import ctypes
        VK_CONTROL, VK_MENU, VK_A = 0x11, 0x12, 0x41
        was_down = False
        while not self._poll_stop.is_set():
            down = all(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000
                       for vk in (VK_CONTROL, VK_MENU, VK_A))
            if down and not was_down:
                self.toggle_click_through_signal.emit()
            was_down = down
            time.sleep(0.1)

    def _make_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = None
            app_log("[tray] visible=False (system tray unavailable)")
            return False
        icon = self.windowIcon()
        if icon.isNull():
            pix = QPixmap(32, 32)
            pix.fill(QColor(212, 175, 55))  # gold fallback
            icon = QIcon(pix)
        self.tray = QSystemTrayIcon(icon, self)
        self.tray.setToolTip("Aria — click to open, right-click to quit")
        menu = QMenu()
        act_app = QAction("Open App", self)
        act_app.triggered.connect(self.open_app)
        menu.addAction(act_app)
        act_overlay = QAction("Show Overlay", self)
        act_overlay.triggered.connect(lambda: self.show_overlay())
        menu.addAction(act_overlay)
        act_peek = QAction("Peek / come out", self)
        act_peek.triggered.connect(lambda: (self.show_overlay(),
                                            self._set_peek_synced(not self._peek_target())))
        menu.addAction(act_peek)
        act_ct = QAction("Toggle click-through (Ctrl+Alt+A)", self)
        act_ct.triggered.connect(self.toggle_click_through)
        menu.addAction(act_ct)
        menu.addSeparator()
        act_quit = QAction("Quit", self)
        act_quit.triggered.connect(self.quit_app)
        menu.addAction(act_quit)
        self._tray_menu = menu  # keep ref alive (GC'd menu = dead tray)
        self.tray.setContextMenu(menu)
        # Single click tray icon -> app window (the way back from overlay/tray)
        self.tray.activated.connect(
            lambda reason: self.open_app()
            if reason in (QSystemTrayIcon.ActivationReason.Trigger,
                          QSystemTrayIcon.ActivationReason.DoubleClick) else None)
        self.tray.show()
        visible = bool(self.tray.isVisible())
        app_log(f"[tray] visible={visible}")
        return visible

    def tray_visible(self):
        if self.controller is not None:
            return self.controller.tray_visible()
        tray = getattr(self, "tray", None)
        return bool(tray is not None and tray.isVisible())

    # ---------- app <-> overlay <-> tray (TWO windows) ----------
    def _js_mode(self):
        # Page mode is fixed by its URL (?app=1 / ?overlay=1); this is
        # only a belt-and-braces sync after load.
        try:
            self.page.runJavaScript(
                f"window.__setWindowMode && window.__setWindowMode('{self.mode}')")
        except Exception:
            pass

    def set_mode(self, mode):
        """Compat: delegate to controller (shows the OTHER window)."""
        if self.controller is not None:
            self.controller.show(mode)
        elif mode == self.mode:
            self.showNormal(); self.raise_(); self.activateWindow()

    def open_app(self):
        self.set_mode("app")

    def show_overlay(self, peek=False):
        if self.controller is not None:
            self.controller.show("overlay", peek=peek)
        elif self.mode == "overlay":
            self.showNormal(); self.raise_()
            if peek:
                self._set_peek_synced(True)

    def hide_to_tray(self):
        if not self.tray_visible():
            app_log("[app] hide-to-tray refused: tray not visible; "
                    "showing app instead (never hide invisibly)")
            self.open_app()
            return
        if self.controller is not None:
            self.controller.hide_all()
        else:
            self.hide()
            app_log("[app] hidden to system tray")

    def destroy_window(self):
        """RAM diet: fully destroy this window + webview so its renderer
        process exits. Only ONE renderer alive at a time (was two:
        1,043-1,870MB in Task Manager, Ravi). Recreated on next show;
        chat history survives via localStorage, settings via server."""
        self._visible_mirror = False
        self._poll_stop.set()
        for t in (getattr(self, "_load_timer", None),
                  getattr(self, "_trans_timer", None),
                  getattr(self, "_cursor_timer", None)):
            try:
                if t is not None:
                    t.stop()
            except Exception:
                pass
        try:
            self.hide()
        except Exception:
            pass
        try:
            if self.view is not None:
                self.view.stop()
                self.view.setPage(None)
        except Exception:
            pass
        try:
            if self.page is not None:
                self.page.deleteLater()
        except Exception:
            pass
        try:
            if self.view is not None:
                self.view.deleteLater()
        except Exception:
            pass
        self.view = None
        self.page = None
        self.deleteLater()
        app_log(f"[ram] destroyed {self.mode} window/webview")

    def quit_app(self):
        if self.controller is not None:
            self.controller.quit()
            return
        app_log("[app] quit requested (standalone)")
        self._quitting = True
        if getattr(self, "tray", None) is not None:
            self.tray.hide()
        self.close()
        QApplication.quit()
        # Hard fallback: a stuck WebEngine/server thread must never leave
        # an invisible Aria.exe behind (Ravi had to hunt Task Manager).
        QTimer.singleShot(1500, lambda: os._exit(0))

    # --- minimize / close (MUST live on Overlay QWidget; these were
    # accidentally indented into AriaController, so minimize did
    # nothing and she vanished — Ravi) ---
    def changeEvent(self, event):
        try:
            from PySide6.QtCore import QEvent
            if (event.type() == QEvent.WindowStateChange
                    and self.mode == "app" and self.isMinimized()
                    and not self._quitting):
                app_log("[app] app minimized -> showing overlay")
                QTimer.singleShot(0, self.show_overlay)
        except Exception as e:
            app_log(f"[app] changeEvent failed: {e}")
        super().changeEvent(event)

    def closeEvent(self, event):
        if not self._quitting:
            if self.mode == "app" and not self.tray_visible():
                # No tray = no way back from hidden. Closing the app
                # must quit, never leave an invisible background process.
                app_log("[app] app close -> quit (tray not visible)")
                event.ignore()
                QTimer.singleShot(0, self.quit_app)
                return
            event.ignore()
            if self.mode == "app":
                app_log("[app] app close -> overlay (tray visible)")
                self.show_overlay()
            elif self.tray_visible():
                app_log("[app] overlay close -> tray (tray visible)")
                self.hide_to_tray()
            else:
                app_log("[app] overlay close -> app (tray not visible)")
                self.open_app()
            return
        if getattr(self, "_trans_timer", None) is not None:
            self._trans_timer.stop()
        if getattr(self, "_poll_stop", None) is not None:
            self._poll_stop.set()
        if _server_boot["proc"] is not None:
            _server_boot["proc"].terminate()
        super().closeEvent(event)


class AriaController:
    """Owns app/overlay windows, ONE alive at a time (RAM diet
    morning8): switching destroys the outgoing window/webview after
    the target's first model frame, tray-hide destroys both. Each
    window is still born in final form (true cutout); recreating on
    switch costs a ~1s reload, chat survives via localStorage."""

    def __init__(self):
        self.windows = {}
        self.active = None
        self._quitting = False
        self.tray = None
        self._tray_menu = None
        self._tray_balloon_shown = False
        self._tray_retry_timer = None

    # Tray is owned by the CONTROLLER and created at startup — not by
    # the overlay window, which is lazy. Before this, an app-only
    # session could hide/close with no tray icon anywhere and Aria.exe
    # kept running invisibly until Ravi hunted it in Task Manager.
    def make_tray(self):
        if self.tray is not None:
            if not self.tray.isVisible():
                self.tray.show()
            app_log(f"[tray] visible={bool(self.tray.isVisible())}")
            return self.tray_visible()
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = None
            app_log("[tray] visible=False (system tray unavailable)")
            if self._tray_retry_timer is None:
                self._tray_retry_timer = QTimer()
                self._tray_retry_timer.setInterval(5000)
                self._tray_retry_timer.timeout.connect(
                    lambda: self.make_tray() if not self._quitting else None)
                self._tray_retry_timer.start()
            return False
        icon = QIcon()
        for _icon_name in ("aria.ico", "aria.png"):
            _icon_path = ROOT / _icon_name
            if _icon_path.exists():
                icon = QIcon(str(_icon_path))
                break
        if icon.isNull():
            pix = QPixmap(32, 32)
            pix.fill(QColor(212, 175, 55))  # gold fallback, never blank
            icon = QIcon(pix)
        # No parent window: tray must outlive either window being hidden.
        self.tray = QSystemTrayIcon(icon)
        self.tray.setToolTip("Aria — click to open, right-click to quit")
        menu = QMenu()
        act_app = QAction("Open App", menu)
        act_app.triggered.connect(self.open_app)
        menu.addAction(act_app)
        act_overlay = QAction("Show Overlay", menu)
        act_overlay.triggered.connect(lambda: self.show_overlay())
        menu.addAction(act_overlay)
        act_peek = QAction("Peek / come out", menu)
        act_peek.triggered.connect(self._tray_peek)
        menu.addAction(act_peek)
        act_ct = QAction("Toggle click-through (Ctrl+Alt+A)", menu)
        act_ct.triggered.connect(self._tray_click_through)
        menu.addAction(act_ct)
        menu.addSeparator()
        act_quit = QAction("Quit Aria", menu)
        act_quit.triggered.connect(self.quit)
        menu.addAction(act_quit)
        self._tray_menu = menu  # keep ref alive
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda reason: self.open_app()
            if reason in (QSystemTrayIcon.ActivationReason.Trigger,
                          QSystemTrayIcon.ActivationReason.DoubleClick)
            else None)
        self.tray.show()
        visible = bool(self.tray.isVisible())
        app_log(f"[tray] visible={visible}")
        return visible

    def tray_visible(self):
        return bool(self.tray is not None and self.tray.isVisible())

    def _tray_peek(self):
        # Show first (destroys app window), then peek on the live window.
        self.show_overlay()
        win = self.windows.get("overlay")
        if win is not None:
            win._set_peek_synced(not win._peek_target())

    def _tray_click_through(self):
        win = self.windows.get("overlay")
        if win is None:
            self.show_overlay()
            win = self.windows.get("overlay")
        if win is not None:
            win.toggle_click_through()

    def ensure(self, mode):
        win = self.windows.get(mode)
        if win is None:
            win = Overlay(mode, controller=self)
            self.windows[mode] = win
            app_log(f"[app] created {mode} window")
        return win

    def show(self, mode, peek=False):
        if not self.tray_visible() and not self._quitting:
            self.make_tray()  # retry: Explorer may not have been ready
        app_log(f"[app] show({mode}) requested active={self.active}")
        target = self.ensure(mode)
        if self.active == mode and target.isVisible() and not target.isMinimized():
            # Already front: raise only. Re-applying surface/geometry/
            # page-active on every call re-composited the window (flicker).
            target.raise_(); target.activateWindow()
            if peek and mode == "overlay":
                target._set_peek_synced(True)
            return
        # Pause the outgoing page NOW (render/mic/poll inert) while it
        # is still briefly visible during the 120ms overlap.
        for m, w in self.windows.items():
            if m != mode:
                w.set_page_paused(True)
        self.active = mode
        target.set_page_paused(False, force=True)  # real show: reset page clocks
        if mode == "overlay":
            target._ensure_visible_geometry()
        if target.isMinimized():
            target.showNormal()
        else:
            target.show()
        target.raise_(); target.activateWindow()
        target._visible_mirror = True
        if mode == "overlay":
            # Page surface was set at window birth and never changes;
            # re-applying it (and re-running geometry) after show
            # re-composited the layered window = flash on appear.
            # Geometry was validated ONCE above, before show.
            # DWM attrs once per HWND: re-applying on every appear
            # recomposited the layered window right as she showed.
            if target._dwm_applied_hwnd != int(target.winId()):
                target._dwm_applied_hwnd = int(target.winId())
                target._dwm_no_glass(); target._dwm_no_transitions()
                QTimer.singleShot(50, target._transparent_children)
            if peek:
                target._set_peek_synced(True)
        else:
            target._dwm_no_transitions()
        app_log(f"[app] showing {mode} window visible={target.isVisible()}")
        # Hide the other window only AFTER the target page has rendered
        # a fresh frame since activation (JS __ariaFramesSinceActive).
        # Hiding on a fixed 120ms timer flashed black/navy when the
        # overlay page/VRM was still loading (first minimize) or its
        # first frame had not composited yet. Poll 50ms, cap ~4s, then
        # hide anyway (never trap both windows visible forever).
        others = [w for m, w in self.windows.items()
                  if m != mode and w.isVisible()]
        if others:
            def _hide_others(others=others, mode=mode):
                if self.active != mode:
                    return
                for w in others:
                    # RAM diet: destroy, don't hide. A hidden webview
                    # keeps its renderer + VRM textures resident
                    # (+80-150MB measured, far more with big models).
                    self.windows.pop(w.mode, None)
                    w.destroy_window()
                app_log(f"[app] destroyed other window(s), {mode} stays "
                        f"(one renderer alive)")
            state = {"tries": 0}
            def _wait_frame():
                if self.active != mode:
                    return
                state["tries"] += 1
                def _cb(frames):
                    try:
                        ready = bool(frames) and int(frames) > 0
                    except Exception:
                        ready = False
                    if ready:
                        app_log(f"[app] {mode} first frame rendered "
                                f"after {state['tries'] * 50}ms; "
                                "hiding other window")
                        QTimer.singleShot(120, _hide_others)
                    elif state["tries"] >= 240:  # ~12s: cold VRM load
                        app_log(f"[app] {mode} frame wait timed out; "
                                "hiding other window anyway")
                        _hide_others()
                    else:
                        QTimer.singleShot(50, _wait_frame)
                try:
                    target.page.runJavaScript(
                        "window.__ariaFramesSinceActive || 0", _cb)
                except Exception:
                    _hide_others()
            QTimer.singleShot(50, _wait_frame)

    def open_app(self):
        self.show("app")

    def show_overlay(self, peek=False):
        self.show("overlay", peek=peek)

    def hide_all(self):
        if not self.tray_visible():
            app_log("[app] hide_all refused: tray not visible; "
                    "showing app instead (never hide invisibly)")
            self.show("app")
            return
        for win in list(self.windows.values()):
            win.destroy_window()
        self.windows.clear()
        self.active = None
        app_log("[app] hidden to system tray (tray icon is the way back)")
        if not self._tray_balloon_shown:
            self._tray_balloon_shown = True
            try:
                self.tray.showMessage(
                    "Aria is still running",
                    "Click the Aria tray icon to open her, "
                    "right-click it to quit.",
                    QSystemTrayIcon.MessageIcon.Information, 5000)
            except Exception:
                pass

    def quit(self):
        if self._quitting:
            return
        self._quitting = True
        app_log("[app] quit requested (tray/menu)")
        if self.tray is not None:
            self.tray.hide()
        for win in list(self.windows.values()):
            win._quitting = True
            try:
                win.close()
            except Exception:
                app_log("[app] window close on quit failed:\n"
                        + traceback.format_exc())
        if _server_boot["proc"] is not None:
            try:
                _server_boot["proc"].terminate()
            except Exception:
                pass
        QApplication.quit()
        # Hard fallback after cleanup: in-process server thread is a
        # daemon, but a stuck WebEngine thread must never leave an
        # invisible Aria.exe running (blocked Ravi's rebuild).
        QTimer.singleShot(1500, lambda: os._exit(0))



def main():
    if "--server" in sys.argv:  # packaged fallback: server-only process
        import server as _server_mod
        _server_mod.run_server()
        return
    # Alpha channel in the default surface format: without it Qt may give
    # the WebEngine view an opaque backing store and the transparent
    # window flickers black/white on repaint (e.g. opening Settings).
    fmt = QSurfaceFormat()
    fmt.setAlphaBufferSize(8)
    fmt.setDepthBufferSize(24)
    fmt.setStencilBufferSize(0)
    QSurfaceFormat.setDefaultFormat(fmt)
    app = QApplication(sys.argv)
    app.setApplicationName("Aria")
    app.setQuitOnLastWindowClosed(False)  # tray app: hiding window != quit
    for _icon_name in ("aria.ico", "aria.png"):
        _icon_path = ROOT / _icon_name
        if _icon_path.exists():
            app.setWindowIcon(QIcon(str(_icon_path)))
            break
    # Ctrl+C in the terminal must quit (Qt event loop otherwise swallows it
    # as KeyboardInterrupt inside event handlers, forever).
    import signal
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    try:
        from PySide6.QtCore import QTimer
        _sig_timer = QTimer()
        _sig_timer.start(500)
        _sig_timer.timeout.connect(lambda: None)  # wake Python to run signal
    except Exception:
        pass
    # Single instance via a local socket name (QtNetwork ships with PySide6).
    try:
        from PySide6.QtNetwork import QLocalServer, QLocalSocket
        probe = QLocalSocket()
        probe.connectToServer("aria-overlay-singleton")
        if probe.waitForConnected(400):
            probe.write(START_MODE.encode())
            probe.flush(); probe.waitForBytesWritten(200)
            app_log("Aria already running — brought her window forward.")
            return
        singleton = QLocalServer()
        if not singleton.listen("aria-overlay-singleton"):
            # Stale socket file from a crashed instance: remove + retry.
            QLocalServer.removeServer("aria-overlay-singleton")
            if not singleton.listen("aria-overlay-singleton"):
                app_log("[boot] singleton listen failed; continuing "
                        "without single-instance guard")
                singleton = None
    except Exception:
        singleton = None
    boot_log("qt-ready")
    controller = AriaController()
    # [ram] RSS log every 120s (own process; WebEngine children separate
    # in Task Manager group total — Ravi's check is the group number).
    try:
        _ram_timer = QTimer()
        _ram_timer.setInterval(120000)
        def _log_ram():
            try:
                import ctypes
                class _PMC(ctypes.Structure):
                    _fields_ = [("cb", ctypes.c_ulong),
                                ("PageFaultCount", ctypes.c_ulong),
                                ("PeakWorkingSetSize", ctypes.c_size_t),
                                ("WorkingSetSize", ctypes.c_size_t),
                                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                                ("PagefileUsage", ctypes.c_size_t),
                                ("PeakPagefileUsage", ctypes.c_size_t)]
                pmc = _PMC(); pmc.cb = ctypes.sizeof(_PMC)
                ctypes.windll.psapi.GetProcessMemoryInfo(
                    ctypes.windll.kernel32.GetCurrentProcess(),
                    ctypes.byref(pmc), pmc.cb)
                app_log(f"[ram] main RSS {pmc.WorkingSetSize//1048576}MB "
                        f"windows={list(controller.windows)}")
            except Exception:
                pass
        _ram_timer.timeout.connect(_log_ram)
        _ram_timer.start()
        controller._ram_timer = _ram_timer
    except Exception:
        pass
    tray_ok = controller.make_tray()  # visible from startup, always
    app_log(f"[boot] tray visible={tray_ok}")
    if singleton is not None:
        def _second_launch():
            mode = "app"
            try:
                sock = singleton.nextPendingConnection()
                if sock is not None:
                    sock.waitForReadyRead(200)
                    data = bytes(sock.readAll()).decode(errors="ignore")
                    if data.strip() == "overlay":
                        mode = "overlay"
                    sock.disconnectFromServer(); sock.close()
            except Exception:
                pass
            app_log(f"[app] second launch -> showing {mode}")
            controller.show(mode)
        singleton.newConnection.connect(_second_launch)
    controller.show(START_MODE)  # second window lazy on first switch
    boot_log("window-shown")
    code = app.exec()
    if _server_boot["proc"] is not None:
        _server_boot["proc"].terminate()
    sys.exit(code)


if __name__ == "__main__":
    main()
