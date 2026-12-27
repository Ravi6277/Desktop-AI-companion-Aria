// Aria — Tauri v2 / WebView2 shell (Windows-first).
//
// Same page, same brain, lighter engine:
//   * page  = ../../static/index.html, served by the Python sidecar so
//             same-origin fetches (/api/*, avatar.model, /vendor/*)
//             and ?app=1 / ?overlay=1 modes work unchanged.
//   * brain = ../../server.py packaged PyInstaller --onedir as
//             resources/aria-server/aria-server.exe (scripts/
//             build-sidecar.ps1), data in %APPDATA%\Aria (shared with
//             the Qt app: config/keys/imported avatar carry over).
//
// RAM contract (<=400MB budget): ONE WebView2 alive at a time. App and
// overlay windows have separate lives (never mode-toggled — that leaks
// glass/black rectangles); switching creates the target hidden, waits
// for its first rendered model frame, shows it, then DESTROYS the
// outgoing window/webview. Tray-hide destroys both (zero webviews;
// tray + sidecar stay, so she never runs invisibly).
//
// Peek: ported from overlay.py — server-mediated /api/overlay sync,
// walk/sit/perch + wake/stand/expand geometry animation (window moves
// only, NEVER resizes mid-transition), 180x155 perch hotspot with
// cursor-poll click-through, click head to wake (page JS tap).

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::io::{Read, Write};
use std::net::TcpStream;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{mpsc, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use tauri::menu::{CheckMenuItem, MenuBuilder, MenuItem, SubmenuBuilder};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::webview::{PermissionKind, PermissionResponse};
use tauri::window::Color;
use tauri::{
    AppHandle, LogicalPosition, LogicalSize, Manager, PhysicalPosition, Position,
    RunEvent, Size, WebviewUrl, WebviewWindow, WebviewWindowBuilder,
    WindowEvent, Wry,
};
use tauri_plugin_global_shortcut::{Code, GlobalShortcutExt, Modifiers, Shortcut, ShortcutState};

const BUILD_ID: &str = "2026-12-25-tauri34";
const EXPECTED_SERVER_BUILD: &str = "2026-12-25-morning42";
const PORT: u16 = 8765;
const APP_LABEL: &str = "app";
const OVERLAY_LABEL: &str = "overlay";
// tauri9: Ravi's preferred desktop size is the small screenshot
// size (~190x360 logical px), not the old 420x640 default. S is
// that size; M/L keep the previous larger choices. The full-overlay
// rect (size + position) is persisted in overlay-state.json and
// restored on every minimize/launch; peek/perch geometry is kept
// separate and never overwrites it.
const SIZES: [(&str, f64, f64); 3] = [("S", 190.0, 360.0), ("M", 320.0, 500.0), ("L", 420.0, 640.0)];
const DEFAULT_OVERLAY_W: f64 = 190.0;
const DEFAULT_OVERLAY_H: f64 = 360.0;
const MIN_OVERLAY_W: f64 = 180.0;
const MIN_OVERLAY_H: f64 = 300.0;
// morning31: standing overlay can never exceed the L preset.
// A grip/programmatic resize previously persisted a huge rect and
// every close/minimize reopened her large.
const MAX_OVERLAY_W: f64 = 420.0;
const MAX_OVERLAY_H: f64 = 640.0;
const PEEK_W: f64 = 180.0; // taskbar perch visual rect (logical px)
const PEEK_H: f64 = 155.0;
// Identical for both windows: WebView2 requires matching browser args
// for webviews sharing one user-data folder, so the profile is chosen
// ONCE (OnceLock, resolved in main() before any WebView2 exists) and
// reused verbatim. Setting args replaces wry's defaults, so its
// disable-features list is repeated in every profile.
//
// Quality tiers (tauri5): the page/server own the tier
// (config.json "quality_mode": saver | balanced | ultra; legacy
// morning12 "smooth" reads as balanced). The shell only picks the
// WebView2 GPU path to match, because browser args are fixed at
// WebView2 creation — changing tier in Settings therefore needs an
// app restart (bridge window.__ariaRestart -> restart_app) to take
// full effect; page-side caps (render scale/textures/fps) apply live.
//
//   saver             --disable-gpu --use-angle=swiftshader
//                     Software GL (tauri4 default). No D3D device or
//                     driver surfaces = the RAM tier; measured laggy
//                     on Ravi's PC (morning12/tauri4), which is why
//                     it is no longer the default for everyone.
//   balanced / ultra  --use-angle=d3d11, hardware GPU in its OWN
//                     process. Deliberately NOT --in-process-gpu:
//                     this shell creates a second webview on every
//                     app<->overlay switch before destroying the
//                     first, and an in-process GPU hang/crash during
//                     that creation would take the browser process
//                     (both windows + tray) with it; a separate GPU
//                     process just restarts. Balanced vs ultra differ
//                     page-side (caps/fps), not in shell args.
//   All tiers keep the memory caps: JS heap 256MB, disk cache 32MB,
//   media cache 8MB, BackForwardCache off, NO --renderer-process-
//   limit=1 (tauri3 hang fix: it forced the hidden switch target to
//   share the outgoing renderer). Saver also disables GPU program/
//   shader disk caches; hardware tiers keep them (bounded by the
//   32MB disk cap) so shader recompile does not hitch switches.
//   NOT --disable-gpu-sandbox anywhere (saves no process, weakens
//   isolation of a page holding keys) and NOT
//   --disable-software-rasterizer in saver (would kill the
//   SwiftShader fallback WebGL needs).
//
// Config lookup (first file that yields a known quality_mode wins;
// only that one key is read, keys in the file are never logged):
//   1. $ARIA_DATA_DIR\config.json   (explicit; also passed to sidecar)
//   2. %APPDATA%\Aria\config.json   (packaged; shell passes this dir
//                                    to the sidecar, so it is the
//                                    config the server actually reads)
//   3. dev config.json beside server.py (exe/cwd ancestors) — only
//      reachable when 1-2 are absent, EXCEPT under
//      ARIA_TAURI_NO_SIDECAR (manual `py server.py` reads the dev
//      folder), where dev is checked before %APPDATA%.
// Missing/unreadable/unknown value -> balanced (hardware): SwiftShader
// lag was the morning12 complaint, so unknown must not silently mean
// software rendering. The chosen tier + source + args profile are
// logged at boot (tauri.log) — check that line first when a tier
// change "does nothing".
//
// Escape hatches (set before launch, win over the config tier):
//   $env:ARIA_BROWSER_ARGS="..." -> verbatim override (wins over all)
//   $env:ARIA_SAFE_FLAGS=1       -> tauri1 minimal args, hardware GPU
//                                   (A/B if the overlay cutout breaks)
const BROWSER_ARGS_COMMON: &str = "--disable-features=msWebOOUI,msPdfOOUI,msSmartScreenProtection,BackForwardCache \
    --autoplay-policy=no-user-gesture-required \
    --disable-background-timer-throttling --disable-renderer-backgrounding \
    --disable-backgrounding-occluded-windows --js-flags=--max-old-space-size=256 \
    --disk-cache-size=33554432 --media-cache-size=8388608";
const BROWSER_ARGS_SAVER: &str = "--disable-gpu --use-angle=swiftshader \
    --disable-gpu-program-cache --disable-gpu-shader-disk-cache";
const BROWSER_ARGS_HARDWARE: &str = "--use-angle=d3d11";
const BROWSER_ARGS_SAFE: &str = "--disable-features=msWebOOUI,msPdfOOUI,msSmartScreenProtection \
    --autoplay-policy=no-user-gesture-required \
    --disable-background-timer-throttling --disable-renderer-backgrounding \
    --disable-backgrounding-occluded-windows --js-flags=--max-old-space-size=256";

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum QualityTier {
    Saver,
    Balanced,
    Ultra,
}
impl QualityTier {
    fn name(self) -> &'static str {
        match self {
            QualityTier::Saver => "saver",
            QualityTier::Balanced => "balanced",
            QualityTier::Ultra => "ultra",
        }
    }
    fn parse(raw: &str) -> Option<QualityTier> {
        match raw.trim().to_ascii_lowercase().as_str() {
            "saver" => Some(QualityTier::Saver),
            // morning12 name; pre-morning13 configs still carry it.
            "balanced" | "smooth" => Some(QualityTier::Balanced),
            "ultra" => Some(QualityTier::Ultra),
            _ => None,
        }
    }
}

/// Dev config candidates: config.json beside a server.py, searching
/// ancestors of the exe (target\release -> ... -> project root) and
/// of the cwd (`npm run tauri dev` runs from tauri-prototype\).
/// Requiring server.py next to it stops a stray config.json elsewhere
/// on the path from being mistaken for Aria's.
fn dev_config_candidates() -> Vec<PathBuf> {
    let mut out: Vec<PathBuf> = Vec::new();
    let mut push = |dir: &std::path::Path| {
        let cfg = dir.join("config.json");
        if dir.join("server.py").exists() && !out.contains(&cfg) {
            out.push(cfg);
        }
    };
    if let Ok(exe) = std::env::current_exe() {
        for anc in exe.ancestors().take(7) {
            push(anc);
        }
    }
    if let Ok(cwd) = std::env::current_dir() {
        for anc in cwd.ancestors().take(5) {
            push(anc);
        }
    }
    out
}

fn config_candidates() -> Vec<PathBuf> {
    let mut out: Vec<PathBuf> = Vec::new();
    if let Ok(dir) = std::env::var("ARIA_DATA_DIR") {
        if !dir.trim().is_empty() {
            out.push(PathBuf::from(dir).join("config.json"));
        }
    }
    let packaged = data_dir().join("config.json");
    let dev = dev_config_candidates();
    // Manual-server dev loop reads the project folder, not %APPDATA%.
    if std::env::var_os("ARIA_TAURI_NO_SIDECAR").is_some() {
        out.extend(dev);
        if !out.contains(&packaged) {
            out.push(packaged);
        }
    } else {
        if !out.contains(&packaged) {
            out.push(packaged);
        }
        out.extend(dev);
    }
    out
}

/// (tier, human-readable source for the log). Reads config.json
/// before WebView2 creation; only quality_mode is extracted.
fn read_quality_tier() -> (QualityTier, String) {
    for path in config_candidates() {
        let Ok(text) = std::fs::read_to_string(&path) else { continue };
        let Ok(json) = serde_json::from_str::<serde_json::Value>(&text) else {
            log(&format!("quality: {} unreadable JSON, trying next", path.display()));
            continue;
        };
        match json.get("quality_mode").and_then(|v| v.as_str()) {
            Some(raw) => match QualityTier::parse(raw) {
                Some(tier) => {
                    return (tier, format!("{} quality_mode={raw:?}", path.display()));
                }
                None => log(&format!(
                    "quality: {} quality_mode={raw:?} unknown, trying next",
                    path.display()
                )),
            },
            None => log(&format!(
                "quality: {} has no quality_mode, trying next",
                path.display()
            )),
        }
    }
    (QualityTier::Balanced, "no config quality_mode found, default".to_string())
}

fn browser_args() -> &'static str {
    use std::sync::OnceLock;
    static ARGS: OnceLock<String> = OnceLock::new();
    ARGS.get_or_init(|| {
        // Tier is always read + logged, even under an env override,
        // so "I changed Settings and restarted but nothing changed"
        // is diagnosable from one log line.
        let (tier, source) = read_quality_tier();
        if let Ok(custom) = std::env::var("ARIA_BROWSER_ARGS") {
            if !custom.trim().is_empty() {
                log(&format!(
                    "quality tier={} ({source}); browser args profile=env-override (ARIA_BROWSER_ARGS wins over tier)",
                    tier.name()
                ));
                return custom;
            }
        }
        let safe = std::env::var("ARIA_SAFE_FLAGS")
            .map(|v| matches!(v.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes"))
            .unwrap_or(false);
        if safe {
            log(&format!(
                "quality tier={} ({source}); browser args profile=safe (ARIA_SAFE_FLAGS, tauri1 minimal hardware, wins over tier)",
                tier.name()
            ));
            return BROWSER_ARGS_SAFE.to_string();
        }
        let (profile, gpu) = match tier {
            QualityTier::Saver => ("saver-swiftshader", BROWSER_ARGS_SAVER),
            QualityTier::Balanced | QualityTier::Ultra => {
                ("hardware-d3d11 (separate GPU process)", BROWSER_ARGS_HARDWARE)
            }
        };
        log(&format!(
            "quality tier={} ({source}); browser args profile={profile}",
            tier.name()
        ));
        format!("{BROWSER_ARGS_COMMON} {gpu}")
    })
}
const BRIDGE_JS: &str = include_str!("bridge.js");

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Mode {
    App,
    Overlay,
}
impl Mode {
    fn label(self) -> &'static str {
        match self {
            Mode::App => APP_LABEL,
            Mode::Overlay => OVERLAY_LABEL,
        }
    }
    fn other(self) -> Mode {
        match self {
            Mode::App => Mode::Overlay,
            Mode::Overlay => Mode::App,
        }
    }
    fn query(self) -> &'static str {
        match self {
            Mode::App => "app",
            Mode::Overlay => "overlay",
        }
    }
}

#[derive(Clone, Copy, Debug)]
struct Rect {
    x: f64,
    y: f64,
    w: f64,
    h: f64,
}
impl Rect {
    fn right(&self) -> f64 {
        self.x + self.w
    }
    fn bottom(&self) -> f64 {
        self.y + self.h
    }
}

struct Transition {
    target_peek: bool,
    seq: i64,
    phases: Vec<(&'static str, f64, Rect, Rect)>, // name, dur_ms, from, to
    idx: usize,
    phase_start: Instant,
    progress: f64,
    direction: i32,
    final_rect: Rect,
    last_post: Instant,
}

struct Inner {
    active: Option<Mode>,
    sidecar: Option<Child>,
    // tauri30: pid of a pre-existing EXPECTED-build server we reused
    // instead of spawning. Owned for quit/restart purposes: without
    // this, Quit left it orphaned on :8765 (invisible process).
    // Never set under ARIA_TAURI_NO_SIDECAR (manual dev server).
    reused_server_pid: Option<u64>,
    click_through_item: Option<CheckMenuItem<Wry>>,
    always_on_top_item: Option<CheckMenuItem<Wry>>,
    // Peek sync (mirrors overlay.py state)
    // tauri30: ALL seqs baseline on first successful poll (None =
    // not yet). Previously only show_seq did, so a reused/long-lived
    // server's old peek/size seq replayed on the first overlay show.
    applied_seq: Option<i64>,
    applied_size_seq: Option<i64>,
    applied_show_seq: Option<i64>, // morning23 baseline on first poll
    peek: bool,
    transition: Option<Transition>,
    restore_rect: Option<Rect>,
    // Last full-overlay rect the user chose (preset, grip resize or
    // drag). Persisted to overlay-state.json; None only before the
    // first overlay creation on a fresh install (default S, flush
    // bottom-right). Peek moves the window but never updates this.
    overlay_rect: Option<Rect>,
    size_name: String,
    // tauri30: size chosen mid-transition. apply_size used to drop
    // it (supervisor had already consumed size_seq); now queued and
    // applied when the transition settles / is torn down by a switch.
    pending_size: Option<String>,
    // Click-through: user override vs perch hotspot auto state
    user_click_through: bool,
    hotspot: Option<Rect>, // physical px
    cursor_inside: bool,
    applied_ignore: bool,
}

// Window actions are queued latest-wins and run on ONE worker thread
// (see request_action). Callers on the main thread (window events,
// tray, menu, sync commands) must never lock `inner` or wait: tauri2
// deadlocked there (refresh_click_through re-locked `inner`, the
// switch thread held it forever, minimize then blocked the main
// thread on the same lock = "Not Responding", no overlay, no log).
const ACT_NONE: usize = 0;
const ACT_APP: usize = 1;
const ACT_OVERLAY: usize = 2;
const ACT_HIDE: usize = 3;

fn mode_code(mode: Option<Mode>) -> usize {
    match mode {
        None => ACT_NONE,
        Some(Mode::App) => ACT_APP,
        Some(Mode::Overlay) => ACT_OVERLAY,
    }
}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

struct AppState {
    inner: Mutex<Inner>,
    switching: AtomicBool,
    quitting: AtomicBool,
    restarting: AtomicBool,
    pending_action: AtomicUsize,
    active_mirror: AtomicUsize, // mode_code(inner.active), lock-free
    app_minimized: AtomicBool,
    last_minimize_ms: AtomicU64,
    last_hotspot_ms: AtomicU64,
    geometry_dirty: AtomicBool,
    geometry_changed_ms: AtomicU64,
    geometry_guard_until_ms: AtomicU64,
    // tauri30: atomics, not Inner fields -- menu/tray/window-event
    // callers run on the main thread and must never lock `inner`.
    pending_peek_after_show: AtomicBool,
    always_on_top: AtomicBool,
}

impl Default for AppState {
    fn default() -> Self {
        let (overlay_rect, size_name) = load_overlay_state();
        AppState {
            inner: Mutex::new(Inner {
                active: None,
                sidecar: None,
                reused_server_pid: None,
                click_through_item: None,
                always_on_top_item: None,
                applied_seq: None,
                applied_size_seq: None,
                applied_show_seq: None,
                peek: false,
                transition: None,
                restore_rect: overlay_rect,
                overlay_rect,
                size_name,
                pending_size: None,
                user_click_through: false,
                hotspot: None,
                cursor_inside: false,
                applied_ignore: false,
            }),
            switching: AtomicBool::new(false),
            quitting: AtomicBool::new(false),
            restarting: AtomicBool::new(false),
            pending_action: AtomicUsize::new(ACT_NONE),
            active_mirror: AtomicUsize::new(ACT_NONE),
            app_minimized: AtomicBool::new(false),
            last_minimize_ms: AtomicU64::new(0),
            last_hotspot_ms: AtomicU64::new(0),
            geometry_dirty: AtomicBool::new(false),
            geometry_changed_ms: AtomicU64::new(0),
            geometry_guard_until_ms: AtomicU64::new(0),
            pending_peek_after_show: AtomicBool::new(false),
            always_on_top: AtomicBool::new(true),
        }
    }
}

// ---------- logging: %APPDATA%\Aria\tauri.log ----------
// Async: callers (incl. main thread and sidecar pipe readers) only
// try_send into a bounded queue; one writer thread owns the file.
// tauri2 opened/appended the file (and println!'d, in a GUI-subsystem
// binary) on every call, on whatever thread logged -- main-thread
// disk/AV stalls read as shell hangs, and a full stdout pipe could
// block the UI. Under a log flood lines are dropped, never queued
// unboundedly and never blocking the caller.
fn data_dir() -> PathBuf {
    if let Ok(env) = std::env::var("ARIA_DATA_DIR") {
        return PathBuf::from(env);
    }
    if let Ok(appdata) = std::env::var("APPDATA") {
        return PathBuf::from(appdata).join("Aria");
    }
    PathBuf::from(".aria")
}

fn log(msg: &str) {
    use std::sync::OnceLock;
    static TX: OnceLock<mpsc::SyncSender<String>> = OnceLock::new();
    let tx = TX.get_or_init(|| {
        let (tx, rx) = mpsc::sync_channel::<String>(1024);
        std::thread::spawn(move || {
            let dir = data_dir();
            let _ = std::fs::create_dir_all(&dir);
            let mut file = std::fs::OpenOptions::new()
                .create(true)
                .append(true)
                .open(dir.join("tauri.log"))
                .ok();
            while let Ok(line) = rx.recv() {
                if let Some(f) = file.as_mut() {
                    let _ = writeln!(f, "{line}");
                    let _ = f.flush();
                }
            }
        });
        tx
    });
    let line = format!("[{}] [aria-tauri {BUILD_ID}] {msg}", now_ms() / 1000);
    let _ = tx.try_send(line);
}


// ---------- persisted full-overlay geometry (tauri9) ----------
// Shell-owned state file, separate from config.json (which holds
// keys/settings): %APPDATA%\Aria\overlay-state.json. Written
// atomically (tmp + rename) on preset/grip/drag changes (debounced
// in the supervisor, flushed before the overlay webview is
// destroyed), read once at boot into AppState. Peek/perch moves
// never write it: only the full standing overlay rect is stored,
// so wake/minimize/launch always return to the user's size+spot.
fn overlay_state_path() -> PathBuf {
    data_dir().join("overlay-state.json")
}

fn sanitize_overlay_rect(r: Rect) -> Option<Rect> {
    if ![r.x, r.y, r.w, r.h].iter().all(|v| v.is_finite()) {
        return None;
    }
    Some(Rect {
        x: r.x,
        y: r.y,
        w: r.w.clamp(MIN_OVERLAY_W, MAX_OVERLAY_W),
        h: r.h.clamp(MIN_OVERLAY_H, MAX_OVERLAY_H),
    })
}

fn size_name_for(w: f64, h: f64) -> String {
    SIZES
        .iter()
        .find(|(_, sw, sh)| (sw - w).abs() < 0.5 && (sh - h).abs() < 0.5)
        .map(|(name, _, _)| name.to_string())
        .unwrap_or_else(|| "custom".to_string())
}

fn load_overlay_state() -> (Option<Rect>, String) {
    let path = overlay_state_path();
    let Ok(text) = std::fs::read_to_string(&path) else {
        return (None, "S".to_string()); // fresh install: small default
    };
    let Ok(json) = serde_json::from_str::<serde_json::Value>(&text) else {
        log(&format!("overlay-state {} unreadable JSON; using default S {}x{}",
                     path.display(), DEFAULT_OVERLAY_W, DEFAULT_OVERLAY_H));
        return (None, "S".to_string());
    };
    let get = |k: &str| json.get(k).and_then(|v| v.as_f64());
    let rect = match (get("x"), get("y"), get("w"), get("h")) {
        (Some(x), Some(y), Some(w), Some(h)) => {
            sanitize_overlay_rect(Rect { x, y, w, h })
        }
        _ => None,
    };
    match rect {
        Some(r) => {
            let name = json
                .get("size_name")
                .and_then(|v| v.as_str())
                .filter(|n| matches!(*n, "S" | "M" | "L" | "custom"))
                .map(|n| n.to_string())
                .unwrap_or_else(|| size_name_for(r.w, r.h));
            // Preset sizes are exact: a persisted S/M/L with a
            // drifted/huge rect (morning31 screenshot) snaps back
            // to that preset, anchored bottom-right.
            let r = match SIZES.iter().find(|(n, _, _)| *n == name) {
                Some((_, w, h)) if (r.w - w).abs() > 0.5 || (r.h - h).abs() > 0.5 => {
                    log(&format!(
                        "overlay-state size={name} rect {}x{} drifted; snapping to preset {}x{}",
                        r.w.round(), r.h.round(), w, h));
                    Rect { x: r.right() - w, y: r.bottom() - h, w: *w, h: *h }
                }
                _ => r,
            };
            // Morning32: Ravi's standing size is the small S.
            // A persisted M/L/custom rect (screenshot: L 420x640
            // covering Spotify's play button) snaps to S on load,
            // anchored bottom-right; M/L remain available in-session
            // via the size button/menu until the next action/launch.
            let (r, name) = if r.w > DEFAULT_OVERLAY_W + 0.5
                || r.h > DEFAULT_OVERLAY_H + 0.5
            {
                log(&format!(
                    "overlay-state {}x{} size={name} larger than small; snapping to S {}x{}",
                    r.w.round(), r.h.round(), DEFAULT_OVERLAY_W, DEFAULT_OVERLAY_H));
                (Rect { x: r.right() - DEFAULT_OVERLAY_W,
                        y: r.bottom() - DEFAULT_OVERLAY_H,
                        w: DEFAULT_OVERLAY_W, h: DEFAULT_OVERLAY_H },
                 "S".to_string())
            } else {
                (r, name)
            };
            log(&format!(
                "overlay-state restored {}x{} at {},{} size={name} from {}",
                r.w.round(), r.h.round(), r.x.round(), r.y.round(), path.display()
            ));
            (Some(r), name)
        }
        None => {
            log(&format!("overlay-state {} has no valid rect; using default S {}x{}",
                         path.display(), DEFAULT_OVERLAY_W, DEFAULT_OVERLAY_H));
            (None, "S".to_string())
        }
    }
}

fn save_overlay_state(rect: Rect, size_name: &str) {
    let Some(rect) = sanitize_overlay_rect(rect) else { return };
    let dir = data_dir();
    if std::fs::create_dir_all(&dir).is_err() {
        return;
    }
    let body = serde_json::json!({
        "x": rect.x.round(), "y": rect.y.round(),
        "w": rect.w.round(), "h": rect.h.round(),
        "size_name": size_name,
    })
    .to_string();
    let tmp = dir.join("overlay-state.json.tmp");
    let dest = overlay_state_path();
    if std::fs::write(&tmp, body).is_ok() {
        // rename replaces atomically on Windows for same-volume files.
        if std::fs::rename(&tmp, &dest).is_err() {
            let _ = std::fs::remove_file(&dest);
            let _ = std::fs::rename(&tmp, &dest);
        }
    }
}

fn clamp_rect_to_work_area(mut r: Rect, wa: Rect) -> Rect {
    r.w = r.w.clamp(MIN_OVERLAY_W, MAX_OVERLAY_W).min(wa.w.max(MIN_OVERLAY_W));
    r.h = r.h.clamp(MIN_OVERLAY_H, MAX_OVERLAY_H).min(wa.h.max(MIN_OVERLAY_H));
    r.x = r.x.clamp(wa.x, (wa.right() - r.w).max(wa.x));
    r.y = r.y.clamp(wa.y, (wa.bottom() - r.h).max(wa.y));
    r
}

/// The rect the overlay must open at: persisted user rect clamped
/// onto the current work area (monitor changes cannot strand her
/// off-screen), else the small default flush bottom-right.
fn desired_overlay_rect(app: &AppHandle) -> Rect {
    let wa = work_area(app);
    let (saved, size_name) = {
        let state = app.state::<AppState>();
        let inner = state.inner.lock().unwrap();
        (inner.overlay_rect, inner.size_name.clone())
    };
    match saved {
        Some(r) => {
            let r = match SIZES.iter().find(|(n, _, _)| *n == size_name) {
                Some((_, w, h)) => Rect {
                    x: r.right() - w, y: r.bottom() - h, w: *w, h: *h,
                },
                None => r,
            };
            clamp_rect_to_work_area(r, wa)
        }
        None => Rect {
            x: wa.right() - DEFAULT_OVERLAY_W,
            y: wa.bottom() - DEFAULT_OVERLAY_H,
            w: DEFAULT_OVERLAY_W,
            h: DEFAULT_OVERLAY_H,
        },
    }
}

/// morning31: enforce the persisted rect on EVERY overlay show.
/// Creation size can be overridden by WebView2/DPI/restore, and an
/// already-active overlay was previously just shown at whatever
/// size it had drifted to ("after closing she becomes larger").
/// Programmatic Moved/Resized events from this enforcement must
/// not be captured back as a user resize: guard capture briefly.
fn enforce_overlay_rect(app: &AppHandle, reason: &str) {
    let Some(win) = app.get_webview_window(OVERLAY_LABEL) else { return };
    let r = desired_overlay_rect(app);
    app.state::<AppState>()
        .geometry_guard_until_ms
        .store(now_ms() + 1200, Ordering::SeqCst);
    app.state::<AppState>()
        .geometry_dirty
        .store(false, Ordering::SeqCst);
    let _ = win.set_size(Size::Logical(LogicalSize::new(r.w, r.h)));
    let _ = win.set_position(Position::Logical(LogicalPosition::new(r.x, r.y)));
    log(&format!(
        "overlay enforced persisted {}x{} at {},{} ({reason})",
        r.w.round(), r.h.round(), r.x.round(), r.y.round()
    ));
}

/// Record a full-overlay rect in memory (+ restore target for peek
/// wake) and optionally persist it now. Never call with peek/perch
/// geometry. File IO runs after the lock is dropped.
fn remember_overlay_rect(app: &AppHandle, rect: Rect, size_name: Option<String>, persist: bool) {
    let Some(rect) = sanitize_overlay_rect(rect) else { return };
    let name = {
        let state = app.state::<AppState>();
        let mut inner = state.inner.lock().unwrap();
        inner.overlay_rect = Some(rect);
        inner.restore_rect = Some(rect);
        if let Some(n) = size_name {
            inner.size_name = n;
        }
        inner.size_name.clone()
    };
    if persist {
        save_overlay_state(rect, &name);
        log(&format!(
            "overlay geometry persisted {}x{} at {},{} size={name}",
            rect.w.round(), rect.h.round(), rect.x.round(), rect.y.round()
        ));
    }
}

fn mark_overlay_geometry_dirty(app: &AppHandle) {
    let state = app.state::<AppState>();
    state.geometry_changed_ms.store(now_ms(), Ordering::SeqCst);
    state.geometry_dirty.store(true, Ordering::SeqCst);
}

/// Capture the live overlay window as the persisted full rect.
/// No-op while perched/transitioning (that geometry is peek's, not
/// the user's standing size/spot) or when overlay is not active.
/// `bypass_guard` is for teardown paths (switch-destroy/hide/quit/
/// restart/restore): a drag/resize inside the 1200ms enforce-guard
/// window, or inside the 400ms debounce, must still be captured
/// before the window is destroyed -- previously the guard/debounce
/// silently ate it and the next overlay snapped back (tauri30).
/// The no-change check below makes bypassing safe: an untouched
/// enforced rect is not re-persisted (no preset->custom drift).
fn capture_overlay_geometry(app: &AppHandle, reason: &str, bypass_guard: bool) -> bool {
    if !bypass_guard
        && now_ms() < app.state::<AppState>()
            .geometry_guard_until_ms.load(Ordering::SeqCst)
    {
        return false; // programmatic enforce/show resize, not user
    }
    {
        let state = app.state::<AppState>();
        let inner = state.inner.lock().unwrap();
        if inner.active != Some(Mode::Overlay) || inner.peek || inner.transition.is_some() {
            return false;
        }
    }
    let Some((rect, _scale)) = overlay_rect(app) else { return false };
    {
        let state = app.state::<AppState>();
        let inner = state.inner.lock().unwrap();
        if let Some(saved) = inner.overlay_rect {
            if (rect.x - saved.x).abs() <= 2.0
                && (rect.y - saved.y).abs() <= 2.0
                && (rect.w - saved.w).abs() <= 2.0
                && (rect.h - saved.h).abs() <= 2.0
            {
                return true; // unchanged: keep preset name, no rewrite
            }
        }
    }
    let name = size_name_for(rect.w, rect.h);
    remember_overlay_rect(app, rect, Some(name), true);
    app.state::<AppState>()
        .geometry_dirty.store(false, Ordering::SeqCst);
    log(&format!("overlay geometry captured ({reason})"));
    true
}

// ---------- tiny std-only HTTP client for the sidecar ----------
fn http_json(method: &str, path: &str, body: Option<&str>) -> Option<serde_json::Value> {
    // Hard total deadline: a per-read timeout alone lets a trickling
    // or half-dead sidecar hold the caller (supervisor/boot) forever.
    let deadline = Instant::now() + Duration::from_millis(1500);
    let mut stream = TcpStream::connect_timeout(
        &format!("127.0.0.1:{PORT}").parse().ok()?,
        Duration::from_millis(400),
    )
    .ok()?;
    let _ = stream.set_write_timeout(Some(Duration::from_millis(400)));
    let payload = body.unwrap_or("");
    let req = format!(
        "{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{PORT}\r\n\
         Content-Type: application/json\r\nContent-Length: {}\r\n\
         Connection: close\r\n\r\n{payload}",
        payload.len()
    );
    stream.write_all(req.as_bytes()).ok()?;
    let mut raw: Vec<u8> = Vec::new();
    let mut buf = [0u8; 8192];
    loop {
        if Instant::now() >= deadline || raw.len() > 1_048_576 {
            return None;
        }
        let _ = stream.set_read_timeout(Some(Duration::from_millis(400)));
        match stream.read(&mut buf) {
            Ok(0) => break,
            Ok(n) => raw.extend_from_slice(&buf[..n]),
            Err(e)
                if e.kind() == std::io::ErrorKind::WouldBlock
                    || e.kind() == std::io::ErrorKind::TimedOut =>
            {
                continue; // deadline check above bounds this
            }
            Err(_) => return None,
        }
    }
    let text = String::from_utf8_lossy(&raw);
    let body = text.split("\r\n\r\n").nth(1)?;
    serde_json::from_str(body).ok()
}

fn server_health() -> Option<serde_json::Value> {
    let h = http_json("GET", "/api/health", None)?;
    if h.get("app").and_then(|v| v.as_str()) == Some("aria-avatar") {
        Some(h)
    } else {
        None
    }
}

fn post_overlay(path: &str, body: serde_json::Value) {
    // Fire-and-forget on a short thread: phase posts must never block
    // the supervisor tick (that read as stutter in the Qt app). Phase
    // posts fire every 120ms during a transition while one HTTP call
    // may take up to the 1.5s deadline, so cap in-flight posts and
    // drop stale phase updates instead of piling up threads.
    static IN_FLIGHT: AtomicUsize = AtomicUsize::new(0);
    if path.contains("/phase") && IN_FLIGHT.load(Ordering::SeqCst) >= 4 {
        return;
    }
    IN_FLIGHT.fetch_add(1, Ordering::SeqCst);
    let path = path.to_owned();
    std::thread::spawn(move || {
        let _ = http_json("POST", &path, Some(&body.to_string()));
        IN_FLIGHT.fetch_sub(1, Ordering::SeqCst);
    });
}


/// Kill whatever listens on :8765 (stale Aria sidecar/dev server).
/// Prefer the pid from /api/health; fall back to netstat parsing for
/// old servers that do not report a pid. Windows-only in practice;
/// taskkill/netstat simply fail harmlessly elsewhere.
fn kill_port_listener(health_pid: Option<u64>) {
    let mut pids: Vec<u64> = Vec::new();
    if let Some(pid) = health_pid {
        if pid > 0 && pid != std::process::id() as u64 {
            pids.push(pid);
        }
    }
    if pids.is_empty() {
        if let Ok(out) = Command::new("netstat").args(["-ano", "-p", "TCP"]).output() {
            let text = String::from_utf8_lossy(&out.stdout);
            for line in text.lines() {
                let cols: Vec<&str> = line.split_whitespace().collect();
                // TCP  127.0.0.1:8765  0.0.0.0:0  LISTENING  1234
                if cols.len() >= 5
                    && cols[1].ends_with(&format!(":{PORT}"))
                    && cols[3].eq_ignore_ascii_case("LISTENING")
                {
                    if let Ok(pid) = cols[4].parse::<u64>() {
                        if pid > 0 && pid != std::process::id() as u64 && !pids.contains(&pid) {
                            pids.push(pid);
                        }
                    }
                }
            }
        }
    }
    for pid in pids {
        log(&format!("killing stale :{PORT} listener pid={pid}"));
        let mut cmd = Command::new("taskkill");
        cmd.args(["/PID", &pid.to_string(), "/T", "/F"]);
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
        }
        match cmd.output() {
            Ok(o) => log(&format!(
                "taskkill pid={pid} status={} {}",
                o.status,
                String::from_utf8_lossy(&o.stdout).trim()
            )),
            Err(e) => log(&format!("taskkill pid={pid} failed: {e}")),
        }
    }
}

// ---------- sidecar ----------
fn spawn_sidecar(app: &AppHandle) {
    if std::env::var_os("ARIA_TAURI_NO_SIDECAR").is_some() {
        log("ARIA_TAURI_NO_SIDECAR set — expecting server.py already running");
        return;
    }
    if let Some(h) = server_health() {
        let build = h.get("build").and_then(|v| v.as_str()).unwrap_or("?");
        let health_pid = h.get("pid").and_then(|v| v.as_u64())
            .filter(|pid| *pid > 0 && *pid != std::process::id() as u64);
        if build == EXPECTED_SERVER_BUILD {
            if let Some(pid) = health_pid {
                // tauri30: record ownership so Quit/restart kills
                // the reused server instead of orphaning it.
                app.state::<AppState>().inner.lock().unwrap()
                    .reused_server_pid = Some(pid);
                log(&format!(
                    "server already running on :{PORT} build={build} pid={pid} — reusing (killed on quit/restart)"
                ));
                return;
            }
            // Right build but no pid: we could never kill it on
            // quit, so do not adopt an unownable orphan -- kill the
            // listener (netstat fallback) and spawn our own below.
            log(&format!(
                "server on :{PORT} build={build} reports no pid — killing it and spawning owned sidecar"
            ));
            kill_port_listener(None);
            let deadline = Instant::now() + Duration::from_secs(5);
            while Instant::now() < deadline && server_health().is_some() {
                std::thread::sleep(Duration::from_millis(150));
            }
        } else {
        // tauri8: NEVER reuse a stale sidecar. Ravi's PC ran tauri7 shell
        // against a morning9 server: close_app unknown + Errno 22 brain/mic
        // errors persisted through every rebuild because the old process
        // held :8765. Kill the listener, wait for the port to free, then
        // spawn the bundled sidecar below.
        let pid = h.get("pid").and_then(|v| v.as_u64());
        log(&format!(
            "STALE server on :{PORT} build={build} expected={EXPECTED_SERVER_BUILD} pid={pid:?} — killing it"
        ));
        kill_port_listener(pid);
        let deadline = Instant::now() + Duration::from_secs(5);
        while Instant::now() < deadline && server_health().is_some() {
            std::thread::sleep(Duration::from_millis(150));
        }
        if server_health().is_some() {
            log("ERROR: stale server still answering after kill; spawning anyway will fail to bind");
        } else {
            log("stale server gone, port free");
        }
        }
    }
    let resource_exe = app
        .path()
        .resource_dir()
        .map(|d| d.join("aria-server").join("aria-server.exe"))
        .unwrap_or_default();
    let mut cmd = if resource_exe.exists() {
        log(&format!("spawning sidecar {}", resource_exe.display()));
        Command::new(&resource_exe)
    } else {
        // Dev fallback: run ../server.py with Ravi's Python 3.12.
        let candidates = [
            PathBuf::from("../server.py"),
            PathBuf::from("../../server.py"),
            PathBuf::from("server.py"),
        ];
        match candidates.iter().find(|p| p.exists()) {
            Some(server_py) => {
                log(&format!(
                    "no bundled sidecar; dev fallback py -3.12 {}",
                    server_py.display()
                ));
                let mut c = Command::new("py");
                c.arg("-3.12").arg(server_py);
                c
            }
            None => {
                log("ERROR: aria-server.exe missing and no server.py found — run scripts/build-sidecar.ps1");
                return;
            }
        }
    };
    // tauri7: ARIA_DATA_DIR is explicit (%APPDATA%\Aria unless the user
    // overrode it) so the sidecar never guesses; ARIA_LEGACY_CONFIG
    // points at the dev-folder config (beside server.py) when one exists
    // and differs, so the server can one-time fill empty packaged fields
    // (keys) from it -- the "mock mode, no Groq key" root cause was the
    // packaged config starting fresh while keys sat in the dev folder.
    // Only paths are logged, never values.
    let dd = data_dir();
    log(&format!("sidecar ARIA_DATA_DIR={}", dd.display()));
    cmd.env("AVATAR_PORT", PORT.to_string())
        .env("ARIA_DATA_DIR", &dd)
        .env("PYTHONUNBUFFERED", "1");
    if std::env::var_os("ARIA_LEGACY_CONFIG").is_none() {
        if let Some(legacy) = dev_config_candidates()
            .into_iter()
            .find(|c| c.exists() && *c != dd.join("config.json"))
        {
            log(&format!("sidecar ARIA_LEGACY_CONFIG={}", legacy.display()));
            cmd.env("ARIA_LEGACY_CONFIG", legacy);
        }
    }
    cmd.stdout(Stdio::piped()).stderr(Stdio::piped());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    match cmd.spawn() {
        Ok(mut child) => {
            for stream in [child.stdout.take().map(|s| Box::new(s) as Box<dyn Read + Send>),
                           child.stderr.take().map(|s| Box::new(s) as Box<dyn Read + Send>)]
            .into_iter()
            .flatten()
            {
                std::thread::spawn(move || {
                    use std::io::BufRead;
                    for line in std::io::BufReader::new(stream).lines().map_while(Result::ok) {
                        log(&format!("[sidecar] {line}"));
                    }
                });
            }
            app.state::<AppState>().inner.lock().unwrap().sidecar = Some(child);
        }
        Err(e) => log(&format!("ERROR: sidecar spawn failed: {e}")),
    }
}

fn wait_for_server() -> bool {
    // tauri30: healthy is not enough -- the answering server must be
    // the EXPECTED build, or a stale listener that survived the kill
    // (or won the bind race) is silently used all session. Manual
    // dev server (ARIA_TAURI_NO_SIDECAR) is exempt: Ravi owns it.
    let manual = std::env::var_os("ARIA_TAURI_NO_SIDECAR").is_some();
    let deadline = Instant::now() + Duration::from_secs(15);
    let mut warned = false;
    while Instant::now() < deadline {
        if let Some(h) = server_health() {
            let build = h.get("build").and_then(|v| v.as_str()).unwrap_or("?");
            if manual || build == EXPECTED_SERVER_BUILD {
                return true;
            }
            if !warned {
                warned = true;
                log(&format!(
                    "server answering build={build} expected={EXPECTED_SERVER_BUILD}; waiting for expected build"
                ));
            }
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    false
}

/// Kill the server we own: spawned child, or reused pid (tauri30).
/// `wait` (restart) bounded-waits for exit / port-free so the
/// successor cannot health-check a corpse; quit does not wait on a
/// child (taskkill for a reused pid is synchronous anyway).
fn kill_owned_server(app: &AppHandle, wait: bool, context: &str) {
    let (child, reused_pid) = {
        let state = app.state::<AppState>();
        let mut inner = state.inner.lock().unwrap();
        (inner.sidecar.take(), inner.reused_server_pid.take())
    };
    if let Some(mut child) = child {
        let _ = child.kill();
        if wait {
            let deadline = Instant::now() + Duration::from_secs(3);
            loop {
                match child.try_wait() {
                    Ok(Some(_)) => break,
                    Ok(None) if Instant::now() < deadline => {
                        std::thread::sleep(Duration::from_millis(50));
                    }
                    _ => {
                        log(&format!("{context}: sidecar did not exit in 3s; exiting anyway"));
                        break;
                    }
                }
            }
        }
        log(&format!("{context}: sidecar killed"));
    } else if let Some(pid) = reused_pid {
        log(&format!("{context}: killing reused server pid={pid} (not orphaning it)"));
        kill_port_listener(Some(pid));
        if wait {
            let deadline = Instant::now() + Duration::from_secs(3);
            while Instant::now() < deadline && server_health().is_some() {
                std::thread::sleep(Duration::from_millis(50));
            }
            if server_health().is_some() {
                log(&format!("{context}: reused server still answering after 3s; exiting anyway"));
            }
        }
    }
}

// ---------- windows: separate lives, one alive ----------
fn page_url(mode: Mode) -> WebviewUrl {
    WebviewUrl::External(
        format!("http://127.0.0.1:{PORT}/?{}=1", mode.query())
            .parse()
            .expect("static localhost URL"),
    )
}

fn work_area(app: &AppHandle) -> Rect {
    // Logical-px work area (screen minus taskbar) of the primary monitor.
    if let Ok(Some(monitor)) = app.primary_monitor() {
        let scale = monitor.scale_factor();
        let wa = monitor.work_area();
        let pos = wa.position.to_logical::<f64>(scale);
        let size = wa.size.to_logical::<f64>(scale);
        return Rect { x: pos.x, y: pos.y, w: size.width, h: size.height };
    }
    Rect { x: 0.0, y: 0.0, w: 1920.0, h: 1040.0 }
}

fn create_window(app: &AppHandle, mode: Mode) -> tauri::Result<WebviewWindow> {
    // MUST run on the main thread (WebView2 creation requirement).
    let init = format!(
        "window.__ARIA_TAURI__ = true; window.__ARIA_MODE__ = '{}'; \
         window.__ARIA_BUILD__ = '{BUILD_ID}';\n{BRIDGE_JS}",
        mode.query()
    );
    let mut builder = WebviewWindowBuilder::new(app, mode.label(), page_url(mode))
        .title("Aria")
        .initialization_script(&init)
        .additional_browser_args(browser_args())
        .data_directory(data_dir().join("webview2"))
        .visible(false) // shown only after first rendered frame
        .focused(false);
    builder = match mode {
        Mode::App => builder
            .inner_size(900.0, 700.0)
            .min_inner_size(720.0, 560.0)
            .center()
            .background_color(Color(10, 17, 40, 255)), // navy, never white/black flash
        Mode::Overlay => {
            // tauri9: open at the persisted user rect (default small
            // 190x360 flush bottom-right on fresh install), every
            // minimize/launch — no resizing her back each time.
            let r = desired_overlay_rect(app);
            log(&format!(
                "overlay opening at persisted {}x{} {},{}",
                r.w.round(), r.h.round(), r.x.round(), r.y.round()
            ));
            // tauri30: apply the user's Always-on-top choice at
            // creation. Hardcoded true meant toggling it off lasted
            // only until the next switch/hide recreated the overlay.
            let aot = app.state::<AppState>().always_on_top.load(Ordering::SeqCst);
            builder
                .inner_size(r.w, r.h)
                .min_inner_size(MIN_OVERLAY_W, MIN_OVERLAY_H)
                .position(r.x, r.y)
                .transparent(true)
                .decorations(false)
                .shadow(false) // shadow around transparent window = glass rectangle
                .always_on_top(aot)
                .skip_taskbar(true)
                .resizable(true)
                .background_color(Color(0, 0, 0, 0))
        }
    };
    let win = builder.build()?;
    log(&format!("created {} window (hidden, waiting first frame)", mode.query()));
    Ok(win)
}

fn eval_frames(win: &WebviewWindow) -> i64 {
    let (tx, rx) = mpsc::channel();
    let _ = win.eval_with_callback("window.__ariaFramesSinceActive || 0", move |result| {
        let _ = tx.send(
            result
                .parse::<i64>()
                .unwrap_or_else(|_| result.parse::<f64>().map(|v| v as i64).unwrap_or(-1)),
        );
    });
    rx.recv_timeout(Duration::from_millis(150)).unwrap_or(-1)
}

/// Queue a window action (app / overlay / hide-to-tray), latest
/// wins, and return immediately. Safe on the main thread: no lock,
/// no wait, no window call. One worker thread runs actions in
/// order; a request made mid-switch (e.g. minimize, then tray-open)
/// is not dropped -- it overwrites the pending slot and runs next.
fn request_action(app: &AppHandle, action: usize) {
    let state = app.state::<AppState>();
    if state.quitting.load(Ordering::SeqCst) {
        return;
    }
    state.pending_action.store(action, Ordering::SeqCst);
    if state
        .switching
        .compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst)
        .is_ok()
    {
        let app = app.clone();
        std::thread::spawn(move || action_worker(app));
    } else {
        log(&format!(
            "window action {action} queued (switch in flight, latest wins)"
        ));
    }
}

fn action_worker(app: AppHandle) {
    let state = app.state::<AppState>();
    loop {
        let action = state.pending_action.swap(ACT_NONE, Ordering::SeqCst);
        if action == ACT_NONE {
            state.switching.store(false, Ordering::SeqCst);
            // Close the race: a request that stored pending while we
            // were finishing either spawns its own worker (its CAS
            // wins) or is picked up here (our CAS wins). Never both,
            // never neither.
            if state.pending_action.load(Ordering::SeqCst) == ACT_NONE {
                return;
            }
            if state
                .switching
                .compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst)
                .is_err()
            {
                return;
            }
            continue;
        }
        match action {
            ACT_APP => do_switch(&app, Mode::App),
            ACT_OVERLAY => do_switch(&app, Mode::Overlay),
            ACT_HIDE => do_hide(&app),
            _ => {}
        }
    }
}

fn switch_to(app: &AppHandle, target: Mode) {
    if target == Mode::App {
        // tauri30: explicit app intent supersedes a queued peek;
        // otherwise it leaked into the next overlay show.
        if app.state::<AppState>().pending_peek_after_show
            .swap(false, Ordering::SeqCst)
        {
            log("pending peek cleared (switch to app)");
        }
    }
    request_action(app, mode_code(Some(target)));
}

fn hide_to_tray(app: &AppHandle) {
    // tauri30: hide supersedes a queued peek (do_hide clears again
    // for anything set between queue and execution).
    if app.state::<AppState>().pending_peek_after_show
        .swap(false, Ordering::SeqCst)
    {
        log("pending peek cleared (hide to tray)");
    }
    request_action(app, ACT_HIDE);
}

/// Failure fallback: never leave Ravi with nothing (minimized app,
/// no overlay). Restore the outgoing window if it still exists.
fn restore_outgoing(app: &AppHandle, target: Mode) {
    // tauri30: a failed switch must not leave a queued peek to fire
    // on some later unrelated overlay show.
    if app.state::<AppState>().pending_peek_after_show
        .swap(false, Ordering::SeqCst)
    {
        log("pending peek cleared (switch failed, restored outgoing)");
    }
    let outgoing = target.other();
    if outgoing == Mode::Overlay {
        // Flush user size/position before the webview is destroyed,
        // so the next minimize restores exactly this rect.
        capture_overlay_geometry(app, "before overlay destroy", true);
    }
    if let Some(old) = app.get_webview_window(outgoing.label()) {
        let state = app.state::<AppState>();
        {
            let mut inner = state.inner.lock().unwrap();
            inner.active = Some(outgoing);
        }
        state
            .active_mirror
            .store(mode_code(Some(outgoing)), Ordering::SeqCst);
        state.app_minimized.store(false, Ordering::SeqCst);
        state.last_minimize_ms.store(0, Ordering::SeqCst);
        let _ = old.unminimize();
        if outgoing == Mode::Overlay {
            enforce_overlay_rect(app, "restore fallback");
            apply_always_on_top(app);
        }
        let _ = old.show();
        if outgoing == Mode::Overlay {
            enforce_overlay_rect(app, "restore fallback shown");
            apply_always_on_top(app);
        }
        let _ = old.set_focus();
        let _ = old.eval("window.__setPageActive && window.__setPageActive(true)");
        log(&format!(
            "switch to {} failed; restored {} window as fallback",
            target.query(),
            outgoing.query()
        ));
    } else {
        log(&format!(
            "switch to {} failed and no {} window to restore; tray remains",
            target.query(),
            outgoing.query()
        ));
    }
}

/// Switch the one live webview to `target` (worker thread only).
/// Creates target hidden, waits briefly for a fresh rendered model
/// frame, shows it, destroys outgoing. Every stage is logged and
/// every wait is bounded: create <=5s, frame wait <=3s, then show
/// anyway (a hidden WebView2 page may not paint / the model may
/// still be loading -- a visible splash beats a minimized void).
fn do_switch(app: &AppHandle, target: Mode) {
    let started = Instant::now();
    let state = app.state::<AppState>();
    if state.quitting.load(Ordering::SeqCst) {
        return;
    }
    let active = state.inner.lock().unwrap().active;
    log(&format!(
        "switch start -> {} (active={:?})",
        target.query(),
        active.map(|m| m.query())
    ));
    if active == Some(target) {
        if let Some(win) = app.get_webview_window(target.label()) {
            if target == Mode::Overlay {
                // tauri30: capture a just-dragged/resized rect BEFORE
                // enforce, or Show Overlay snapped her back to the
                // stale persisted rect and the drag was lost.
                capture_overlay_geometry(app, "before already-active enforce", true);
            }
            state.app_minimized.store(false, Ordering::SeqCst);
            state.last_minimize_ms.store(0, Ordering::SeqCst);
            let _ = win.unminimize();
            if target == Mode::Overlay {
                enforce_overlay_rect(app, "already-active show");
                apply_always_on_top(app);
            }
            let _ = win.show();
            if target == Mode::Overlay {
                enforce_overlay_rect(app, "already-active shown");
                apply_always_on_top(app);
            }
            if target == Mode::App {
                let _ = win.set_focus();
            } // overlay: never steal focus from the app she opened
            let _ = win.eval("window.__setPageActive && window.__setPageActive(true)");
            log(&format!(
                "switch -> {} already active; unminimized/shown in {}ms",
                target.query(),
                started.elapsed().as_millis()
            ));
            // tauri30: this early return used to leak a queued peek
            // (and a queued size) into some later, unrelated show.
            let pending_peek = state.pending_peek_after_show
                .swap(false, Ordering::SeqCst);
            let pending_size = {
                let mut inner = state.inner.lock().unwrap();
                if inner.transition.is_none() {
                    inner.pending_size.take()
                } else {
                    None // transition finish applies it
                }
            };
            if let Some(name) = pending_size {
                apply_size(app, &name);
            }
            if pending_peek && target == Mode::Overlay {
                request_peek(app, true);
            } else if pending_peek {
                log("pending peek dropped (already-active app)");
            }
            return;
        }
        log(&format!(
            "switch -> {} marked active but window missing; recreating",
            target.query()
        ));
    }
    // Reuse an existing target window (e.g. created by a switch that
    // timed out on the worker but completed on the main thread)
    // instead of failing on a duplicate label.
    let win = if let Some(existing) = app.get_webview_window(target.label()) {
        log(&format!("switch -> {} reusing existing window", target.query()));
        if target == Mode::Overlay {
            enforce_overlay_rect(app, "reused window");
            apply_always_on_top(app);
        }
        existing
    } else {
        log(&format!(
            "switch -> {} creating window on main thread",
            target.query()
        ));
        let (tx, rx) = mpsc::channel();
        let app2 = app.clone();
        let _ = app.run_on_main_thread(move || {
            let result = create_window(&app2, target).map_err(|e| e.to_string());
            if let Err(unsent) = tx.send(result) {
                // Worker already timed out and fell back: do not
                // leave an orphan hidden webview behind.
                if let Ok(orphan) = unsent.0 {
                    log("destroying orphan window from timed-out create");
                    let _ = orphan.destroy();
                }
            }
        });
        match rx.recv_timeout(Duration::from_secs(5)) {
            Ok(Ok(win)) => {
                log(&format!(
                    "switch -> {} window created in {}ms",
                    target.query(),
                    started.elapsed().as_millis()
                ));
                win
            }
            Ok(Err(e)) => {
                log(&format!("ERROR: create {} window failed: {e}", target.query()));
                restore_outgoing(app, target);
                return;
            }
            Err(_) => {
                log(&format!(
                    "ERROR: create {} window timed out after 5s (main thread busy?)",
                    target.query()
                ));
                restore_outgoing(app, target);
                return;
            }
        }
    };
    // Tell the page it is being shown (resets frame counter +
    // auto-peek clock), then wait briefly for a real rendered frame.
    let _ = win.eval("window.__setPageActive && window.__setPageActive(true)");
    let deadline = Instant::now() + Duration::from_secs(3);
    let mut frames = 0;
    let mut last_stage_log = Instant::now();
    while Instant::now() < deadline {
        frames = eval_frames(&win);
        if frames >= 2 {
            break;
        }
        if last_stage_log.elapsed() > Duration::from_secs(1) {
            last_stage_log = Instant::now();
            log(&format!(
                "switch -> {} waiting first frame (frames={frames}, {}ms)",
                target.query(),
                started.elapsed().as_millis()
            ));
        }
        std::thread::sleep(Duration::from_millis(30));
    }
    if frames >= 2 {
        log(&format!(
            "switch -> {} first frames ready (frames={frames}, {}ms); showing",
            target.query(),
            started.elapsed().as_millis()
        ));
    } else {
        log(&format!(
            "switch -> {} WARN no fresh frame in 3s (frames={frames}); showing anyway",
            target.query()
        ));
    }
    // Publish the new active mode BEFORE showing, so the unminimize
    // edge from showing the app window is not mistaken for a user
    // restore-while-overlay (which would queue a redundant switch).
    state
        .active_mirror
        .store(mode_code(Some(target)), Ordering::SeqCst);
    if target == Mode::App {
        state.app_minimized.store(false, Ordering::SeqCst);
        state.last_minimize_ms.store(0, Ordering::SeqCst);
    }
    let _ = win.unminimize();
    if target == Mode::Overlay {
        enforce_overlay_rect(app, "switch show");
        apply_always_on_top(app);
    }
    let _ = win.show();
    if target == Mode::Overlay {
        // WebView2/DPI can resize on first show; correct it now.
        enforce_overlay_rect(app, "switch shown");
        apply_always_on_top(app);
    }
    if target == Mode::App {
        let _ = win.set_focus();
    } // overlay shown without focus: YouTube/target app stays front
    let _ = win.eval("window.__setPageActive && window.__setPageActive(true)");
    log(&format!(
        "switch -> {} shown ({}ms); destroying outgoing",
        target.query(),
        started.elapsed().as_millis()
    ));
    // Destroy outgoing webview: one renderer alive = RAM budget.
    let outgoing = target.other();
    if outgoing == Mode::Overlay {
        // tauri30: capture drag/resize geometry BEFORE destroying
        // the overlay (bypassing guard/debounce). This was missing:
        // drag-then-open-app inside 400ms lost the new spot, and a
        // grip resize was never persisted.
        capture_overlay_geometry(app, "before switch destroy", true);
    }
    if let Some(old) = app.get_webview_window(outgoing.label()) {
        let _ = old.eval("window.__setPageActive && window.__setPageActive(false)");
        let _ = old.destroy();
        log(&format!(
            "destroyed {} window/webview (one renderer alive)",
            outgoing.query()
        ));
    }
    if outgoing == Mode::App {
        state.app_minimized.store(false, Ordering::SeqCst);
        state.last_minimize_ms.store(0, Ordering::SeqCst);
    }
    let pending_peek = state.pending_peek_after_show.swap(false, Ordering::SeqCst);
    let pending_size = {
        let mut inner = state.inner.lock().unwrap();
        inner.active = Some(target);
        // tauri30: tear down peek/transition for BOTH targets. A
        // transition left running after overlay->app kept moving a
        // destroyed window and confirmed a stale seq; peek left set
        // made the next overlay's geometry capture a no-op.
        inner.peek = false;
        inner.transition = None;
        inner.hotspot = None;
        inner.pending_size.take()
    };
    refresh_click_through(app);
    log(&format!(
        "switch -> {} done in {}ms",
        target.query(),
        started.elapsed().as_millis()
    ));
    if let Some(name) = pending_size {
        // Size chosen mid-transition, transition now torn down:
        // apply it (overlay: live resize; app: persisted preset).
        log(&format!("applying queued size {name} after switch"));
        apply_size(app, &name);
    }
    if pending_peek && target == Mode::Overlay {
        request_peek(app, true);
    } else if pending_peek {
        log("pending peek dropped (switch to app)");
    }
}

fn do_hide(app: &AppHandle) {
    capture_overlay_geometry(app, "before hide to tray", true);
    // Destroy both webviews (zero renderers); tray + sidecar stay.
    for mode in [Mode::App, Mode::Overlay] {
        if let Some(win) = app.get_webview_window(mode.label()) {
            let _ = win.destroy();
        }
    }
    let state = app.state::<AppState>();
    let pending_size = {
        let mut inner = state.inner.lock().unwrap();
        inner.active = None;
        inner.peek = false;
        inner.applied_ignore = false; // morning42: reapply CT on show
        inner.transition = None;
        inner.hotspot = None;
        inner.pending_size.take()
    };
    // tauri30: queued peek dies with the hide; queued size is
    // persisted below so the next overlay opens at that preset.
    if state.pending_peek_after_show.swap(false, Ordering::SeqCst) {
        log("pending peek cleared (hide to tray)");
    }
    state.active_mirror.store(ACT_NONE, Ordering::SeqCst);
    state.app_minimized.store(false, Ordering::SeqCst);
    state.last_minimize_ms.store(0, Ordering::SeqCst);
    log("hidden to tray (webviews destroyed, tray + sidecar alive)");
    if let Some(name) = pending_size {
        log(&format!("persisting queued size {name} after hide"));
        apply_size(app, &name);
    }
}

fn quit(app: &AppHandle) {
    capture_overlay_geometry(app, "before quit", true);
    let state = app.state::<AppState>();
    state.quitting.store(true, Ordering::SeqCst);
    // Spawned child: kill, no wait (quit must not hang the main
    // thread; Windows reaps it). Reused server: kill by pid so Quit
    // never leaves an invisible orphan on :8765 (tauri30).
    kill_owned_server(app, false, "quit");
    app.exit(0);
}

/// Settings restart (quality-tier change needs fresh WebView2 args).
/// Relaunch-then-quit has two races a naive spawn+exit loses:
///   1. single-instance: a child started while we live forwards to
///      us and exits — then we quit and no Aria remains. So the
///      child gets ARIA_RESTART_FROM_PID and waits in main() for
///      this process to exit BEFORE building Tauri (the plugin's
///      check happens there), and only then boots normally.
///   2. sidecar port: if the child health-checks :8765 while our
///      sidecar is dying it "reuses" a corpse. So here (worker
///      thread, never the main thread) we kill the sidecar and
///      bounded-wait for it before exiting; the child boots after
///      our exit, by which time the port is free.
/// Tray: ours is removed on exit, the child's appears at its setup —
/// a brief gap, never two trays and never an invisible process: if
/// the spawn fails we stay alive and log it instead of quitting.
fn restart(app: &AppHandle) {
    let state = app.state::<AppState>();
    if state.quitting.load(Ordering::SeqCst)
        || state
            .restarting
            .compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst)
            .is_err()
    {
        log("restart ignored (already quitting/restarting)");
        return;
    }
    capture_overlay_geometry(app, "before restart", true);
    let app = app.clone();
    std::thread::spawn(move || {
        let exe = match std::env::current_exe() {
            Ok(exe) => exe,
            Err(e) => {
                log(&format!("ERROR: restart aborted, current_exe failed: {e}"));
                app.state::<AppState>().restarting.store(false, Ordering::SeqCst);
                return;
            }
        };
        let mut cmd = Command::new(&exe);
        // Env is inherited (ARIA_* overrides carry over — under
        // ARIA_BROWSER_ARGS/ARIA_SAFE_FLAGS a tier change still will
        // not apply; the boot log line says so). cwd is preserved
        // for the dev server.py fallback's relative candidates.
        cmd.env("ARIA_RESTART_FROM_PID", std::process::id().to_string());
        if let Ok(cwd) = std::env::current_dir() {
            cmd.current_dir(cwd);
        }
        match cmd.spawn() {
            Ok(child) => log(&format!(
                "restart: relaunched {} pid={} (waits for pid={} to exit); quitting cleanly",
                exe.display(),
                child.id(),
                std::process::id()
            )),
            Err(e) => {
                log(&format!(
                    "ERROR: restart aborted, relaunch of {} failed: {e} — staying alive",
                    exe.display()
                ));
                app.state::<AppState>().restarting.store(false, Ordering::SeqCst);
                return;
            }
        }
        let state = app.state::<AppState>();
        state.quitting.store(true, Ordering::SeqCst);
        // Bounded wait (worker thread): port must be free before the
        // successor health-checks it. Covers a reused server too --
        // previously restart orphaned it and the successor reused a
        // server the old shell had adopted (tauri30).
        kill_owned_server(&app, true, "restart");
        log("restart: exiting (tray removed; successor tray appears at its boot)");
        app.exit(0);
    });
}

fn process_alive(pid: u32) -> bool {
    #[cfg(windows)]
    {
        // No windows-sys dependency for one check; tasklist is
        // always present. CREATE_NO_WINDOW: no console flash.
        use std::os::windows::process::CommandExt;
        let out = Command::new("tasklist")
            .args(["/FI", &format!("PID eq {pid}"), "/NH"])
            .creation_flags(0x0800_0000)
            .output();
        match out {
            Ok(o) => String::from_utf8_lossy(&o.stdout).contains(&pid.to_string()),
            Err(_) => false, // cannot check: do not block boot forever
        }
    }
    #[cfg(not(windows))]
    {
        std::path::Path::new(&format!("/proc/{pid}")).exists()
    }
}

/// Restart successor gate, called first in main(): wait (bounded)
/// for the predecessor to exit so single-instance sees a clean
/// slate. Normal launches have no env var and pay nothing.
fn wait_for_predecessor() {
    let Ok(raw) = std::env::var("ARIA_RESTART_FROM_PID") else { return };
    std::env::remove_var("ARIA_RESTART_FROM_PID"); // never leak to sidecar
    let Ok(pid) = raw.trim().parse::<u32>() else { return };
    if pid == std::process::id() {
        return;
    }
    log(&format!("restart: successor waiting for predecessor pid={pid} to exit"));
    let deadline = Instant::now() + Duration::from_secs(10);
    while process_alive(pid) && Instant::now() < deadline {
        std::thread::sleep(Duration::from_millis(100));
    }
    log(&format!(
        "restart: predecessor pid={pid} {} — booting",
        if process_alive(pid) { "still alive after 10s, proceeding anyway" } else { "exited" }
    ));
}

// ---------- click-through (user override + perch hotspot) ----------
fn refresh_click_through(app: &AppHandle) {
    // Compute everything under ONE lock, drop it, then touch the
    // window/menu. tauri2 re-locked `inner` while already holding it
    // (whenever applied == effective, i.e. almost always): the first
    // switch thread deadlocked holding the lock, `switching` never
    // cleared, and the minimize handler then blocked the MAIN thread
    // on the same lock -- "Not Responding", no overlay, log silent
    // after "app first frame shown". Never hold `inner` across a
    // window/menu/HTTP call anywhere.
    let state = app.state::<AppState>();
    let (effective, user, item, changed) = {
        let mut inner = state.inner.lock().unwrap();
        let effective = inner.active == Some(Mode::Overlay)
            && (inner.user_click_through
                || (inner.hotspot.is_some() && !inner.cursor_inside));
        let changed = inner.applied_ignore != effective;
        if changed {
            inner.applied_ignore = effective;
        }
        (
            effective,
            inner.user_click_through,
            inner.click_through_item.clone(),
            changed,
        )
    };
    if changed {
        if let Some(win) = app.get_webview_window(OVERLAY_LABEL) {
            let _ = win.set_ignore_cursor_events(effective);
        }
    }
    if let Some(item) = item {
        let _ = item.set_checked(user);
    }
}

fn set_user_click_through(app: &AppHandle, on: bool) {
    app.state::<AppState>().inner.lock().unwrap().user_click_through = on;
    log(&format!("click-through user override -> {on} (Ctrl+Alt+A toggles)"));
    refresh_click_through(app);
}

fn toggle_click_through(app: &AppHandle) {
    let on = !app.state::<AppState>().inner.lock().unwrap().user_click_through;
    set_user_click_through(app, on);
}

/// Re-apply the stored Always-on-top choice to the live overlay
/// (create applies it too; this covers reused/already-active shows).
fn apply_always_on_top(app: &AppHandle) {
    let on = app.state::<AppState>().always_on_top.load(Ordering::SeqCst);
    if let Some(win) = app.get_webview_window(OVERLAY_LABEL) {
        let _ = win.set_always_on_top(on);
    }
}

fn overlay_rect(app: &AppHandle) -> Option<(Rect, f64)> {
    let win = app.get_webview_window(OVERLAY_LABEL)?;
    let scale = win.scale_factor().ok()?;
    let pos = win.outer_position().ok()?.to_logical::<f64>(scale);
    let size = win.inner_size().ok()?.to_logical::<f64>(scale);
    Some((Rect { x: pos.x, y: pos.y, w: size.width, h: size.height }, scale))
}

fn update_hotspot(app: &AppHandle) {
    // Hotspot = bottom-right perch rect (physical px), growing as she
    // stands/expands. Full-body/walking/sitting: no hotspot.
    let state = app.state::<AppState>();
    let shrink = {
        let inner = state.inner.lock().unwrap();
        match &inner.transition {
            Some(tr) => match tr.phases[tr.idx].0 {
                "waking" => 1.0,
                "standing" => 1.0 - tr.progress,
                _ => 0.0,
            },
            None if inner.peek => 1.0,
            None => 0.0,
        }
    };
    let hotspot = if shrink <= 0.0 {
        None
    } else if let Some((g, scale)) = overlay_rect(app) {
        let w = g.w + (PEEK_W.min(g.w) - g.w) * shrink;
        let h = g.h + (PEEK_H.min(g.h) - g.h) * shrink;
        let margin = 24.0;
        Some(Rect {
            x: (g.right() - w - margin) * scale,
            y: (g.bottom() - h - margin) * scale,
            w: (w + margin * 2.0) * scale,
            h: (h + margin * 2.0) * scale,
        })
    } else {
        None
    };
    let changed = {
        let mut inner = state.inner.lock().unwrap();
        let changed = format!("{:?}", inner.hotspot) != format!("{:?}", hotspot);
        inner.hotspot = hotspot;
        changed
    };
    if changed {
        evaluate_cursor(app); // cursor may already be over her perch
        refresh_click_through(app);
    }
}

fn evaluate_cursor(app: &AppHandle) {
    let state = app.state::<AppState>();
    let hotspot = state.inner.lock().unwrap().hotspot;
    let inside = match (hotspot, app.get_webview_window(OVERLAY_LABEL)) {
        (Some(h), Some(win)) => match win.cursor_position() {
            Ok(PhysicalPosition { x, y }) => {
                x >= h.x && x <= h.right() && y >= h.y && y <= h.bottom()
            }
            Err(_) => false,
        },
        _ => false,
    };
    let mut inner = state.inner.lock().unwrap();
    if inner.cursor_inside != inside {
        inner.cursor_inside = inside;
        drop(inner);
        refresh_click_through(app);
    }
}

// ---------- peek transition (port of overlay.py) ----------
fn geometry_json(g: Rect) -> serde_json::Value {
    serde_json::json!({"x": g.x.round() as i64, "y": g.y.round() as i64,
                       "w": g.w.round() as i64, "h": g.h.round() as i64})
}

fn post_phase(app: &AppHandle) {
    let (seq, phase, progress, direction) = {
        let state = app.state::<AppState>();
        let inner = state.inner.lock().unwrap();
        match &inner.transition {
            Some(tr) => (tr.seq, tr.phases[tr.idx].0, tr.progress, tr.direction),
            None => return,
        }
    };
    let geom = overlay_rect(app).map(|(g, _)| geometry_json(g));
    post_overlay(
        "/api/overlay/phase",
        serde_json::json!({"peek": phase == "perched", "seq": seq,
                           "phase": phase, "progress": progress,
                           "direction": direction, "geometry": geom}),
    );
}

fn confirm_peek(app: &AppHandle, seq: i64, peek: bool) {
    let geom = overlay_rect(app).map(|(g, _)| geometry_json(g));
    post_overlay(
        "/api/overlay/confirm",
        serde_json::json!({"peek": peek, "seq": seq, "geometry": geom}),
    );
}

fn request_peek(app: &AppHandle, on: bool) {
    // Native-initiated (tray/menu): record via server, supervisor applies.
    // Before the first-poll baseline applied_seq is None: post 1 and
    // let the server bump it past its current seq (overlay_request
    // does seq = current+1 when seq <= current).
    let seq = app.state::<AppState>().inner.lock().unwrap()
        .applied_seq.unwrap_or(0) + 1;
    post_overlay("/api/overlay", serde_json::json!({"peek": on, "seq": seq}));
}

fn start_transition(app: &AppHandle, seq: i64, on: bool) {
    let state = app.state::<AppState>();
    let Some((start, _scale)) = overlay_rect(app) else {
        confirm_peek(app, seq, on);
        return;
    };
    let wa = work_area(app);
    let (phases, restore) = {
        let inner = state.inner.lock().unwrap();
        if let Some(tr) = &inner.transition {
            if tr.target_peek == on {
                drop(inner);
                // Adopt newest seq, keep walking (handled below via lock).
                let mut inner = state.inner.lock().unwrap();
                if let Some(tr) = &mut inner.transition {
                    tr.seq = seq;
                }
                return;
            }
        }
        let reversing = inner.transition.is_some();
        if !reversing && on == inner.peek {
            drop(inner);
            confirm_peek(app, seq, on); // already there: no fake walk
            update_hotspot(app);
            return;
        }
        if on {
            let restore = if !inner.peek && !reversing { Some(start) } else { inner.restore_rect };
            let end = Rect { x: wa.right() - start.w, y: wa.bottom() - start.h, ..start };
            let walk = if reversing { 1600.0 } else { 2000.0 };
            (vec![("walking", walk, start, end), ("sitting", 800.0, end, end)], restore)
        } else {
            let end = inner
                .restore_rect
                .filter(|r| r.right() > wa.x && r.x < wa.right() && r.bottom() > wa.y && r.y < wa.bottom())
                .unwrap_or(Rect { x: wa.right() - start.w, y: wa.bottom() - start.h, ..start });
            let phases = if reversing {
                vec![("expanding", 1600.0, start, end)]
            } else {
                vec![
                    ("waking", 600.0, start, start),
                    ("standing", 700.0, start, start),
                    ("expanding", 2000.0, start, end),
                ]
            };
            (phases, inner.restore_rect)
        }
    };
    let end = phases.last().unwrap().3;
    let direction = if end.x + end.w / 2.0 >= start.x + start.w / 2.0 { 1 } else { -1 };
    {
        let mut inner = state.inner.lock().unwrap();
        inner.restore_rect = restore;
        inner.transition = Some(Transition {
            target_peek: on,
            seq,
            phases,
            idx: 0,
            phase_start: Instant::now(),
            progress: 0.0,
            direction,
            final_rect: end,
            last_post: Instant::now() - Duration::from_secs(1),
        });
    }
    if on {
        // Full standing rect is the wake/minimize target; perch
        // position must never overwrite it.
        if let Some(r) = restore {
            remember_overlay_rect(app, r, None, true);
        }
    }
    log(&format!("transition -> {} (window moves only, never resizes)", if on { "peek" } else { "expand" }));
    update_hotspot(app);
    post_phase(app);
}

fn transition_tick(app: &AppHandle) {
    let state = app.state::<AppState>();
    enum Act {
        None,
        Move(f64, f64),
        Phase,
        Finish(i64, bool, Rect),
    }
    let act = {
        let mut inner = state.inner.lock().unwrap();
        let Some(tr) = &mut inner.transition else { return };
        let (name, dur, from, to) = tr.phases[tr.idx];
        let p = tr.phase_start.elapsed().as_secs_f64() * 1000.0 / dur;
        if p >= 1.0 {
            tr.idx += 1;
            tr.phase_start = Instant::now();
            tr.progress = 0.0;
            if tr.idx >= tr.phases.len() {
                let done = inner.transition.take().unwrap();
                inner.peek = done.target_peek;
                Act::Finish(done.seq, done.target_peek, done.final_rect)
            } else {
                Act::Phase
            }
        } else {
            tr.progress = p;
            let e = p * p * (3.0 - 2.0 * p); // ease in-out
            let x = from.x + (to.x - from.x) * e;
            let mut y = from.y + (to.y - from.y) * e;
            if name == "walking" || name == "expanding" {
                y -= 28.0 * 4.0 * p * (1.0 - p); // slight arc hop
            }
            Act::Move(x, y)
        }
    };
    match act {
        Act::None => {}
        Act::Move(x, y) => {
            if let Some(win) = app.get_webview_window(OVERLAY_LABEL) {
                let _ = win.set_position(Position::Logical(LogicalPosition::new(x, y)));
            }
            update_hotspot(app);
            let due = {
                let mut inner = state.inner.lock().unwrap();
                match &mut inner.transition {
                    Some(tr) if tr.last_post.elapsed() > Duration::from_millis(120) => {
                        tr.last_post = Instant::now();
                        true
                    }
                    _ => false,
                }
            };
            if due {
                post_phase(app);
            }
        }
        Act::Phase => {
            update_hotspot(app);
            post_phase(app);
        }
        Act::Finish(seq, peek, end) => {
            if let Some(win) = app.get_webview_window(OVERLAY_LABEL) {
                let _ = win.set_position(Position::Logical(LogicalPosition::new(end.x, end.y)));
            }
            log(&format!("{} settled at {},{} {}x{}", if peek { "peek" } else { "expand" },
                         end.x.round(), end.y.round(), end.w.round(), end.h.round()));
            if !peek {
                remember_overlay_rect(app, end, None, true);
            }
            update_hotspot(app);
            evaluate_cursor(app);
            confirm_peek(app, seq, peek);
            // tauri30: size chosen mid-transition was queued, not
            // dropped; apply it now that geometry is settled.
            let pending_size = state.inner.lock().unwrap().pending_size.take();
            if let Some(name) = pending_size {
                log(&format!("applying queued size {name} after transition"));
                apply_size(app, &name);
            }
        }
    }
}

fn apply_size(app: &AppHandle, name: &str) {
    let state = app.state::<AppState>();
    let resolved = if SIZES.iter().any(|s| s.0 == name) {
        name.to_string()
    } else {
        // cycle S -> M -> L -> S; custom (grip-resized) -> S first,
        // so the overlay bar button always lands on a known size.
        let cur = state.inner.lock().unwrap().size_name.clone();
        match SIZES.iter().position(|s| s.0 == cur) {
            Some(idx) => SIZES[(idx + 1) % 3].0.to_string(),
            None => "S".to_string(),
        }
    };
    {
        // tauri30: queue instead of dropping. The supervisor had
        // already consumed size_seq, so returning here lost the
        // request forever; transition finish (or switch/hide
        // teardown) now applies the queued preset.
        let mut inner = state.inner.lock().unwrap();
        if inner.transition.is_some() {
            inner.pending_size = Some(resolved.clone());
            log(&format!("size -> {resolved} queued (transition owns geometry)"));
            return;
        }
    }
    let (_, w, h) = SIZES.iter().find(|s| s.0 == resolved).unwrap();
    // Anchor bottom-right of the current/persisted rect so her
    // corner stays put; works even while app/hidden (next minimize
    // opens at this preset). Persist immediately.
    let perched = state.inner.lock().unwrap().peek;
    // While perched, preset changes update the persisted full rect
    // only; the perch window/geometry stays separate until wake.
    let anchor = if perched {
        desired_overlay_rect(app)
    } else {
        overlay_rect(app).map(|(g, _)| g).unwrap_or_else(|| desired_overlay_rect(app))
    };
    let wa = work_area(app);
    let rect = clamp_rect_to_work_area(
        Rect { x: anchor.right() - w, y: anchor.bottom() - h, w: *w, h: *h },
        wa,
    );
    remember_overlay_rect(app, rect, Some(resolved.clone()), true);
    if !perched {
        if let Some(win) = app.get_webview_window(OVERLAY_LABEL) {
            let _ = win.set_size(Size::Logical(LogicalSize::new(rect.w, rect.h)));
            let _ = win.set_position(Position::Logical(LogicalPosition::new(rect.x, rect.y)));
            update_hotspot(app);
        }
    }
    log(&format!("size -> {resolved} {}x{} persisted", rect.w.round(), rect.h.round()));
}

/// Supervisor threads, both off the UI thread:
///   tick: transition (16ms), cursor hotspot (50ms), RAM log (60s)
///   poll: peek/size HTTP poll (250ms) -- separate thread, because
///         one HTTP call may take up to its 1.5s deadline and must
///         never starve the transition tick (animation stutter) or
///         anything on the main thread.
fn supervisor(app: AppHandle) {
    let tick_app = app.clone();
    std::thread::spawn(move || {
        let app = tick_app;
        let mut last_cursor = Instant::now();
        let mut last_ram = Instant::now();
        loop {
            std::thread::sleep(Duration::from_millis(16));
            if app.state::<AppState>().quitting.load(Ordering::SeqCst) {
                return;
            }
            transition_tick(&app);
            // Debounced geometry persist: drag/grip storms mark
            // dirty; one capture 400ms after movement settles.
            {
                let state = app.state::<AppState>();
                if state.geometry_dirty.load(Ordering::SeqCst)
                    && now_ms().saturating_sub(state.geometry_changed_ms.load(Ordering::SeqCst)) >= 400
                {
                    if now_ms() < state.geometry_guard_until_ms.load(Ordering::SeqCst) {
                        // tauri30: user moved her inside the enforce
                        // guard window. Keep dirty and retry after
                        // the guard expires instead of clearing the
                        // flag and losing the drag/resize.
                    } else {
                        state.geometry_dirty.store(false, Ordering::SeqCst);
                        capture_overlay_geometry(&app, "drag/resize settled", false);
                    }
                }
            }
            if last_cursor.elapsed() > Duration::from_millis(50) {
                last_cursor = Instant::now();
                if app.state::<AppState>().inner.lock().unwrap().hotspot.is_some() {
                    evaluate_cursor(&app);
                }
            }
            if last_ram.elapsed() > Duration::from_secs(60) {
                last_ram = Instant::now();
                let alive: Vec<&str> = [Mode::App, Mode::Overlay]
                    .iter()
                    .filter(|m| app.get_webview_window(m.label()).is_some())
                    .map(|m| m.query())
                    .collect();
                log(&format!("[ram] webviews alive={alive:?} (budget: one)"));
            }
        }
    });
    std::thread::spawn(move || loop {
        std::thread::sleep(Duration::from_millis(250));
        if app.state::<AppState>().quitting.load(Ordering::SeqCst) {
            return;
        }
        let active = app.state::<AppState>().inner.lock().unwrap().active;
        let Some(st) = http_json("GET", "/api/overlay", None) else { continue };
        // tauri30: baseline ALL seqs on the first successful poll.
        // Only show_seq did before, so a long-lived/reused server's
        // stale peek seq (walk to taskbar unasked) and size seq
        // replayed on the first overlay show of a new shell.
        let seq0 = st.get("seq").and_then(|v| v.as_i64()).unwrap_or(0);
        let size_seq0 = st.get("size_seq").and_then(|v| v.as_i64()).unwrap_or(0);
        let show_seq = st.get("show_seq").and_then(|v| v.as_i64()).unwrap_or(0);
        {
            let state = app.state::<AppState>();
            let mut inner = state.inner.lock().unwrap();
            if inner.applied_seq.is_none()
                || inner.applied_size_seq.is_none()
                || inner.applied_show_seq.is_none()
            {
                inner.applied_seq = Some(seq0);
                inner.applied_size_seq = Some(size_seq0);
                inner.applied_show_seq = Some(show_seq);
                log(&format!(
                    "overlay seq baseline seq={seq0} size_seq={size_seq0} show_seq={show_seq} (stale requests not replayed)"
                ));
                continue;
            }
        }
        // morning23: page asks app -> overlay after a browser/app
        // action (once her confirmation finished speaking).
        let want_show = {
            let state = app.state::<AppState>();
            let mut inner = state.inner.lock().unwrap();
            match inner.applied_show_seq {
                Some(applied) if show_seq > applied => {
                    inner.applied_show_seq = Some(show_seq); true
                }
                _ => false,
            }
        };
        if want_show && active != Some(Mode::Overlay) {
            // morning42: shrink to S BEFORE creating overlay, so she
            // never flashes large over the target app.
            apply_size(&app, "S");
            log("auto-overlay after action (show_seq)");
            switch_to(&app, Mode::Overlay);
            continue;
        }
        if want_show && active == Some(Mode::Overlay) {
            // Morning32: already overlay but possibly large (L):
            // an action shrinks her to small S so she never covers
            // the target app's controls. Previously this did
            // nothing and the click under her was refused.
            log("auto-overlay after action: already overlay, shrink to S");
            apply_size(&app, "S");
        }
        if active != Some(Mode::Overlay) {
            continue; // peek/size only fight the overlay UI
        }
        let seq = st.get("seq").and_then(|v| v.as_i64()).unwrap_or(0);
        let size_seq = st.get("size_seq").and_then(|v| v.as_i64()).unwrap_or(0);
        let (want_peek, size_name) = {
            let state = app.state::<AppState>();
            let mut inner = state.inner.lock().unwrap();
            let want = if seq > inner.applied_seq.unwrap_or(i64::MAX) {
                inner.applied_seq = Some(seq);
                Some(st.get("requested_peek").and_then(|v| v.as_bool()).unwrap_or(false))
            } else {
                None
            };
            let size = if size_seq > inner.applied_size_seq.unwrap_or(i64::MAX) {
                inner.applied_size_seq = Some(size_seq);
                Some(st.get("size_name").and_then(|v| v.as_str()).unwrap_or("cycle").to_string())
            } else {
                None
            };
            (want, size)
        };
        if let Some(on) = want_peek {
            start_transition(&app, seq, on);
        }
        if let Some(name) = size_name {
            apply_size(&app, &name);
        }
    });
}

// ---------- tray + menus (visible from launch, always) ----------
fn build_menu(app: &AppHandle) -> tauri::Result<tauri::menu::Menu<Wry>> {
    let state = app.state::<AppState>();
    let (user_ct, aot) = {
        let inner = state.inner.lock().unwrap();
        (inner.user_click_through, state.always_on_top.load(Ordering::SeqCst))
    };
    let open_app = MenuItem::with_id(app, "open_app", "Open App", true, None::<&str>)?;
    let show_overlay = MenuItem::with_id(app, "show_overlay", "Show Overlay", true, None::<&str>)?;
    let peek = MenuItem::with_id(app, "peek", "Sit on taskbar (peek)", true, None::<&str>)?;
    let wake = MenuItem::with_id(app, "wake", "Wake / come out", true, None::<&str>)?;
    let size_menu = SubmenuBuilder::new(app, "Size")
        .item(&MenuItem::with_id(app, "size_S", "S  190×360", true, None::<&str>)?)
        .item(&MenuItem::with_id(app, "size_M", "M  320×500", true, None::<&str>)?)
        .item(&MenuItem::with_id(app, "size_L", "L  420×640", true, None::<&str>)?)
        .build()?;
    let click_through = CheckMenuItem::with_id(
        app, "click_through", "Click-through (Ctrl+Alt+A)", true, user_ct, None::<&str>)?;
    let always_on_top = CheckMenuItem::with_id(
        app, "always_on_top", "Always on top", true, aot, None::<&str>)?;
    let hide = MenuItem::with_id(app, "hide_tray", "Hide to tray", true, None::<&str>)?;
    let quit_item = MenuItem::with_id(app, "quit", "Quit Aria", true, None::<&str>)?;
    {
        let mut inner = state.inner.lock().unwrap();
        inner.click_through_item = Some(click_through.clone());
        inner.always_on_top_item = Some(always_on_top.clone());
    }
    MenuBuilder::new(app)
        .item(&open_app)
        .item(&show_overlay)
        .item(&peek)
        .item(&wake)
        .item(&size_menu)
        .item(&click_through)
        .item(&always_on_top)
        .separator()
        .item(&hide)
        .item(&quit_item)
        .build()
}

fn on_menu(app: &AppHandle, id: &str) {
    match id {
        "open_app" => switch_to(app, Mode::App),
        "show_overlay" => {
            // Explicit show supersedes a queued peek.
            app.state::<AppState>().pending_peek_after_show
                .store(false, Ordering::SeqCst);
            switch_to(app, Mode::Overlay)
        }
        "peek" => {
            if app.state::<AppState>().inner.lock().unwrap().active == Some(Mode::Overlay) {
                request_peek(app, true);
            } else {
                app.state::<AppState>().pending_peek_after_show.store(true, Ordering::SeqCst);
                switch_to(app, Mode::Overlay);
            }
        }
        "wake" => {
            app.state::<AppState>().pending_peek_after_show
                .store(false, Ordering::SeqCst);
            if app.state::<AppState>().inner.lock().unwrap().active == Some(Mode::Overlay) {
                request_peek(app, false);
            } else {
                switch_to(app, Mode::Overlay);
            }
        }
        "size_S" => apply_size(app, "S"),
        "size_M" => apply_size(app, "M"),
        "size_L" => apply_size(app, "L"),
        "click_through" => toggle_click_through(app),
        "always_on_top" => {
            let on = !app.state::<AppState>().always_on_top
                .fetch_xor(true, Ordering::SeqCst);
            apply_always_on_top(app);
            if let Some(item) = app.state::<AppState>().inner.lock().unwrap().always_on_top_item.clone() {
                let _ = item.set_checked(on);
            }
        }
        "hide_tray" => hide_to_tray(app),
        "quit" => quit(app),
        _ => {}
    }
}

fn build_tray(app: &AppHandle) -> tauri::Result<()> {
    let menu = build_menu(app)?;
    let mut tray = TrayIconBuilder::with_id("aria-tray")
        .tooltip("Aria — click to open, right-click to quit")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                switch_to(tray.app_handle(), Mode::App);
            }
        });
    if let Some(icon) = app.default_window_icon().cloned() {
        tray = tray.icon(icon);
    }
    tray.build(app)?;
    log("tray visible (click=open app, right-click=menu/quit)");
    Ok(())
}

// ---------- commands callable from the page (bridge.js) ----------
// Page origin is http://127.0.0.1:8765; capabilities/default.json
// grants that exact remote origin only these commands. No shell/fs.
#[tauri::command]
fn show_app_cmd(app: AppHandle) {
    switch_to(&app, Mode::App);
}
#[tauri::command]
fn show_overlay_cmd(app: AppHandle) {
    app.state::<AppState>().pending_peek_after_show
        .store(false, Ordering::SeqCst);
    switch_to(&app, Mode::Overlay);
}
#[tauri::command]
fn hide_to_tray_cmd(app: AppHandle) {
    hide_to_tray(&app);
}
#[tauri::command]
fn set_click_through(app: AppHandle, on: bool) {
    set_user_click_through(&app, on);
}
#[tauri::command]
fn toggle_click_through_cmd(app: AppHandle) {
    toggle_click_through(&app);
}
#[tauri::command]
fn start_drag(app: AppHandle, window: WebviewWindow) {
    // tauri30: a user drag inside the enforce-guard window is user
    // geometry, not programmatic drift -- clear the guard (like
    // start_resize already did) so the debounced capture keeps it.
    app.state::<AppState>()
        .geometry_guard_until_ms.store(0, Ordering::SeqCst);
    mark_overlay_geometry_dirty(&app);
    let _ = window.start_dragging();
}
#[tauri::command]
fn start_resize(app: AppHandle, window: WebviewWindow, width: f64, height: f64) {
    // Manual grip resize (bridge sends target size from drag deltas):
    // tauri 2.13 removed ResizeDirection/start_resize_dragging from
    // WebviewWindow's public surface, so set_size is the stable path.
    // tauri9: record the chosen size immediately (custom unless it
    // lands exactly on a preset) and debounce-persist via the
    // supervisor; capture-before-destroy flushes it on minimize.
    app.state::<AppState>()
        .geometry_guard_until_ms.store(0, Ordering::SeqCst);
    let w = width.clamp(MIN_OVERLAY_W, MAX_OVERLAY_W);
    let h = height.clamp(MIN_OVERLAY_H, MAX_OVERLAY_H);
    let _ = window.set_size(Size::Logical(LogicalSize::new(w, h)));
    if let Ok(scale) = window.scale_factor() {
        if let Ok(pos) = window.outer_position() {
            let pos = pos.to_logical::<f64>(scale);
            remember_overlay_rect(
                &app,
                Rect { x: pos.x, y: pos.y, w, h },
                Some(size_name_for(w, h)),
                false,
            );
        }
    }
    mark_overlay_geometry_dirty(&app);
}
#[tauri::command]
fn set_size_cmd(app: AppHandle, size: String) {
    apply_size(&app, &size);
}
#[tauri::command]
fn show_context_menu(app: AppHandle, window: WebviewWindow) {
    if let Ok(menu) = build_menu(&app) {
        let _ = window.popup_menu(&menu);
    }
}
#[tauri::command]
fn request_peek_cmd(app: AppHandle) {
    on_menu(&app, "peek");
}
#[tauri::command]
fn build_id() -> &'static str {
    BUILD_ID
}
#[tauri::command]
fn quit_app(app: AppHandle) {
    quit(&app);
}
#[tauri::command]
fn restart_app(app: AppHandle) {
    restart(&app);
}

fn main() {
    wait_for_predecessor();
    // Resolve quality tier + browser args NOW, before the Builder
    // (hence before any WebView2): the profile is then locked for
    // both windows and the boot log line exists even if window
    // creation later fails.
    let _ = browser_args();
    let click_through_shortcut = Shortcut::new(Some(Modifiers::CONTROL | Modifiers::ALT), Code::KeyA);
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            log("second launch -> bringing existing Aria forward");
            switch_to(app, Mode::App);
        }))
        .plugin(
            tauri_plugin_global_shortcut::Builder::new()
                .with_handler(move |app, shortcut, event| {
                    if shortcut == &click_through_shortcut && event.state == ShortcutState::Pressed {
                        toggle_click_through(app);
                    }
                })
                .build(),
        )
        // Mic: grant ONLY microphone (+autoplay) and ONLY to our own
        // localhost page. Camera/everything else: default (prompt/deny).
        // Windows still applies its own mic privacy setting on top.
        .on_permission_request(|webview, kind| {
            let local = webview
                .url()
                .map(|u| u.host_str() == Some("127.0.0.1") && u.port() == Some(PORT))
                .unwrap_or(false);
            match kind {
                PermissionKind::Microphone | PermissionKind::Autoplay if local => {
                    PermissionResponse::Allow
                }
                PermissionKind::Camera => PermissionResponse::Deny,
                _ => PermissionResponse::Default,
            }
        })
        .on_menu_event(|app, event| on_menu(app, event.id().as_ref()))
        .manage(AppState::default())
        .invoke_handler(tauri::generate_handler![
            show_app_cmd,
            show_overlay_cmd,
            hide_to_tray_cmd,
            set_click_through,
            toggle_click_through_cmd,
            start_drag,
            start_resize,
            set_size_cmd,
            show_context_menu,
            request_peek_cmd,
            build_id,
            quit_app,
            restart_app,
        ])
        .setup(move |app| {
            let handle = app.handle().clone();
            log(&format!("boot build={BUILD_ID} shell=tauri-webview2"));
            build_tray(&handle)?;
            if let Err(e) = handle.global_shortcut().register(click_through_shortcut) {
                log(&format!("Ctrl+Alt+A register failed (already taken?): {e}"));
            }
            supervisor(handle.clone());
            // Sidecar spawn + health HTTP off the main thread: setup
            // runs on it, and a slow health check there delays the
            // event loop (tray/window creation) before first frame.
            std::thread::spawn(move || {
                spawn_sidecar(&handle);
                if wait_for_server() {
                    if let Some(h) = server_health() {
                        log(&format!(
                            "server ready build={} port={PORT}",
                            h.get("build").and_then(|v| v.as_str()).unwrap_or("?")
                        ));
                    }
                } else {
                    log("ERROR: server did not become healthy in 15s — opening app anyway so failure is visible");
                }
                switch_to(&handle, Mode::App);
            });
            Ok(())
        })
        .on_window_event(|window, event| {
            // Main thread: cheap atomic checks + queue only. No
            // `inner` lock, no HTTP, no file IO, no waiting here.
            let app = window.app_handle();
            match event {
                // Close (X) never quits and never hides invisibly:
                // app -> overlay, overlay -> tray (tray always visible).
                WindowEvent::CloseRequested { api, .. } => {
                    api.prevent_close();
                    match window.label() {
                        APP_LABEL => switch_to(app, Mode::Overlay),
                        OVERLAY_LABEL => hide_to_tray(app),
                        _ => {}
                    }
                }
                // Minimize app -> she comes out as the desktop overlay.
                // tauri2 also required is_visible(), which is false
                // for a minimized window on Windows = dead handler.
                // Edge-triggered (app_minimized) + 800ms debounce so
                // the Resized storm of the minimize animation queues
                // exactly one switch; only while the app is the
                // active mode (or a switch is in flight, in which
                // case latest-wins queueing applies).
                WindowEvent::Resized(size) if window.label() == APP_LABEL => {
                    let state = app.state::<AppState>();
                    if window.is_minimized().unwrap_or(false) {
                        let was = state.app_minimized.swap(true, Ordering::SeqCst);
                        let now = now_ms();
                        let last = state.last_minimize_ms.load(Ordering::SeqCst);
                        if !was && now.saturating_sub(last) >= 800 {
                            state.last_minimize_ms.store(now, Ordering::SeqCst);
                            let active = state.active_mirror.load(Ordering::SeqCst);
                            log(&format!(
                                "app minimize detected (size={}x{} active={active} switching={})",
                                size.width,
                                size.height,
                                state.switching.load(Ordering::SeqCst)
                            ));
                            if active == ACT_APP
                                || state.switching.load(Ordering::SeqCst)
                            {
                                switch_to(app, Mode::Overlay);
                            } else {
                                log("app minimize ignored: app is not the active mode");
                            }
                        }
                    } else if state.app_minimized.swap(false, Ordering::SeqCst) {
                        // Restored edge. Reset debounce so a quick
                        // re-minimize still works.
                        state.last_minimize_ms.store(0, Ordering::SeqCst);
                        let active = state.active_mirror.load(Ordering::SeqCst);
                        log(&format!("app unminimized (active={active})"));
                        if active == ACT_OVERLAY {
                            // User explicitly restored the app window
                            // while the overlay is out: bring the app
                            // back (queued latest-wins if switching).
                            log("app restored while overlay active -> switch to app");
                            switch_to(app, Mode::App);
                        }
                    }
                }
                WindowEvent::Moved(_) | WindowEvent::Resized(_)
                    if window.label() == OVERLAY_LABEL =>
                {
                    if window.is_minimized().unwrap_or(false) {
                        // Overlay has no minimize button; Win+D etc.
                        // must not strand her minimized/invisible.
                        log("overlay minimized externally; restoring");
                        let _ = window.unminimize();
                        enforce_overlay_rect(app, "external restore");
                        apply_always_on_top(app);
                        let _ = window.show();
                        enforce_overlay_rect(app, "external restore shown");
                        apply_always_on_top(app);
                    } else {
                        // User drag/resize: debounce-persist the full
                        // rect (capture guards peek/transition).
                        mark_overlay_geometry_dirty(app);
                        // Throttle: drag-resize fires Resized storms
                        // and update_hotspot does window queries.
                        let state = app.state::<AppState>();
                        let now = now_ms();
                        let last = state.last_hotspot_ms.load(Ordering::SeqCst);
                        if now.saturating_sub(last) >= 50 {
                            state.last_hotspot_ms.store(now, Ordering::SeqCst);
                            update_hotspot(app);
                        }
                    }
                }
                _ => {}
            }
        })
        .build(tauri::generate_context!())
        .expect("error while building Aria Tauri app");

    app.run(|app_handle, event| {
        if let RunEvent::ExitRequested { api, .. } = event {
            if !app_handle.state::<AppState>().quitting.load(Ordering::SeqCst) {
                api.prevent_exit(); // stay alive in tray; only Quit exits
            }
        }
    });
}
