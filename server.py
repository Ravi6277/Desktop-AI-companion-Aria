#!/usr/bin/env python3
"""Ravi's standalone anime avatar app v2.0 — overlay + PC control + wake word.

Fish Audio free voice (s3-pro-free) primary, Kokoro local backup
(default: af_bella pitched up +2 semitones — Ravi's "Anime 5" sample).
Groq brain (openai/gpt-oss-20b, streaming) + Groq Whisper ears.
Stdlib only for the server; kokoro-onnx + soundfile needed for local voice.
Run:  python server.py   ->  http://localhost:8765
"""
import hashlib, io, json, os, re, subprocess, sys, threading, time
import urllib.parse  # light; urllib.request (ssl/email) defers to first API call
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# --- Packaged-app paths -------------------------------------------------
# ROOT = read-only bundled resources (static/, vendor, default avatar.vrm).
# In a PyInstaller build that is sys._MEIPASS (one-folder: _internal/).
# DATA_DIR = writable per-user data (config.json with API keys, imported
# avatar_custom.vrm, actions.log, Kokoro models). Frozen builds must NOT
# write beside the exe (Program Files is read-only for normal users), so
# they use %APPDATA%\Aria on Windows. Dev runs keep everything in the
# project folder, exactly as before, so Ravi's existing config is reused.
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
CONFIG_PATH = DATA_DIR / "config.json"
CUSTOM_AVATAR_PATH = DATA_DIR / "avatar_custom.vrm"  # legacy name
CUSTOM_AVATAR_PATHS = {"vrm": DATA_DIR / "avatar_custom.vrm",
                       "glb": DATA_DIR / "avatar_custom.glb"}
DEFAULT_AVATAR_PATH = ROOT / "avatar.vrm"
MAX_AVATAR_BYTES = 100 * 1024 * 1024  # generous for VRoid exports, stops abuse
PORT = int(os.environ.get("AVATAR_PORT", "8765"))
BUILD_ID = "2026-12-25-morning42"  # bump together in overlay.py+server.py+index.html

# Windowed PyInstaller (console=False): sys.stdout/stderr may be None OR
# a non-None stream wrapping an INVALID Windows handle — writing to it
# raises OSError [Errno 22] Invalid argument. That killed every brain
# reply (morning15 report): the first-token latency print(flush=True)
# raised inside handle_chat and was caught as "Brain error: [Errno 22]".
# Frozen builds therefore ALWAYS redirect to %APPDATA%\Aria\app.log;
# dev streams are test-written and replaced only if broken. On top of
# that, module-level print is wrapped so logging can never kill a reply.
LOG_PATH = DATA_DIR / "app.log"
def _log_stream():
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        return open(LOG_PATH, "a", encoding="utf-8", buffering=1)
    except Exception:
        return io.StringIO()
def _stream_ok(stream):
    if stream is None:
        return False
    try:
        stream.write("")
        stream.flush()
        return True
    except Exception:
        return False
def _ensure_stdio():
    if FROZEN:
        fh = _log_stream()
        sys.stdout = fh
        sys.stderr = fh
        return
    if not _stream_ok(sys.stdout):
        sys.stdout = _log_stream()
    if not _stream_ok(sys.stderr):
        sys.stderr = _log_stream()
_ensure_stdio()

import builtins as _builtins
def _safe_print(*args, **kwargs):
    try:
        _builtins.print(*args, **kwargs)
    except Exception:
        pass  # logging must never kill the brain/action path
print = _safe_print

def resource_paths():
    return {
        "root": ROOT,
        "index": ROOT / "static" / "index.html",
        "vendor": ROOT / "static" / "vendor",
        "avatar": DEFAULT_AVATAR_PATH,
        "data_dir": DATA_DIR,
    }

DEFAULTS = {
    "groq_api_key": "",
    "fish_api_key": "",
    "fish_voice_id": "fc322a76973443358965abdb8e602fd1",  # Ravi's chosen Fish voice
    "fish_model": "s3-pro-free",
    "elevenlabs_api_key": "",
    # Rachel: premade ElevenLabs female voice. Premade voices work via API
    # on the Free plan; shared Voice Library voices do NOT (paid only).
    "elevenlabs_voice_id": "21m00Tcm4TlvDq8ikWAM",
    "elevenlabs_model": "eleven_flash_v2_5",  # low latency, 0.5 credits/char
    "voice_engine": "auto",       # auto | fish | elevenlabs | kokoro
    "kokoro_voice": "af_bella",   # Anime 5 base voice
    "kokoro_pitch_semitones": 2,  # Anime 5 = +2 semitones
    "kokoro_model": "",           # path to kokoro-v1.0.onnx (auto-detected if empty)
    "kokoro_voices": "",          # path to voices-v1.0.bin (auto-detected if empty)
    "groq_model": "openai/gpt-oss-20b",
    "character_name": "Aria",
    "listening_mode": "always",   # off | always | wake
    "wake_word": "",              # empty = her name
    "pc_control": True,           # allowlisted PC actions on/off
    "pc_agent": True,             # morning26 general observe-plan-act loop (Groq planner)
    "gemini_api_key": "",         # morning27 Gemini Live ears/brain (AI Studio)
    "gemini_live": True,          # Live primary when key set; Groq fallback
    "gemini_model": "models/gemini-live-1",  # GA Dec 2026; ladder falls back
    "voice_id_enabled": False,    # WeSpeaker owner-only gate (enroll first)
    "voice_id_threshold": 0.30,   # cosine threshold 0.10-0.60
    "auto_peek": True,            # overlay: shrink to head-peek when idle
    "auto_peek_seconds": 90,      # idle seconds before auto-peek (30-600)
    "auto_overlay_after_action": True,  # app -> small overlay after browser/app action
    "quality_mode": "balanced",   # morning13 tiers: saver (software GPU, ~250MB, 256 tex, AA off, 0.75, 30fps) | balanced DEFAULT (hardware GPU, ~400-600MB, 512 tex, AA on, 1.0 native DPR, 60 app+overlay) | ultra (hardware, RAM higher, 1024 tex, AA on, 1.0, user fps cap)
    "fps_cap": 60,                # Ultra fps cap: 0 = Max | 30 | 60 | 90 | 120 (balanced fixed 60/30, saver max 30)
    "ram_profile": 3,             # migration marker (3 = quality tiers; smooth->balanced, saver stays)
    "silence_ms": 400,            # VAD end-of-speech silence (300-1500; lower = faster, may cut slow speakers)
    "avatar_source": "default",   # default = bundled Aria | custom = imported
    "avatar_custom_name": "",     # original filename of the imported model
    "avatar_custom_type": "vrm",  # vrm (humanoid) | glb (static companion)
}
FPS_CAPS = (0, 30, 60, 90, 120)
QUALITY_MODES = ("saver", "balanced", "ultra")

def normalized_quality_mode(value):
    """Tier name or 'balanced' default. Legacy 'smooth' -> 'balanced';
    'saver' stays saver; anything invalid/missing -> balanced."""
    if value == "smooth":
        return "balanced"
    return value if value in QUALITY_MODES else "balanced"

def valid_fps_cap(value):
    """Return a supported fps_cap int, or None if invalid (bool rejected)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    return value if isinstance(value, int) and value in FPS_CAPS else None

def normalized_fps_cap(value):
    cap = valid_fps_cap(value)
    return 60 if cap is None else cap

def normalized_silence_ms(value):
    try:
        return max(300, min(1500, int(value)))
    except (TypeError, ValueError):
        return 400
_lock = threading.RLock()

# Overlay peek sync (server-mediated; QWebChannel proved unreliable on
# Ravi's PySide6 WebEngine, so page <-> overlay.py talk through here).
# peek = last state Qt CONFIRMED (geometry applied); requested_peek = the
# latest request overlay.py still has to apply. seq is monotonic: the
# server bumps stale seqs (page reload resets its counter) and returns
# the assigned seq, so confirmation waits never match an old request.
_overlay = {"peek": False, "requested_peek": False, "seq": 0,
            "confirmed_seq": 0, "geometry": None,
            # Animated transition (walk -> sit -> perch / wake -> stand ->
            # walk back): overlay.py posts phase+progress while it glides
            # the window; the page poses her from these. phase is one of
            # full|walking|sitting|perched|waking|standing|expanding.
            "phase": "full", "progress": 0.0, "direction": 1,
            "size_seq": 0, "size_name": "S",  # morning17: small 190x360 default
            "show_seq": 0, "show_reason": ""}  # morning23: app -> overlay after action
OVERLAY_PHASES = {"full", "walking", "sitting", "perched",
                  "waking", "standing", "expanding"}
_overlay_lock = threading.Lock()

def _overlay_state():
    with _overlay_lock:
        return dict(_overlay)

def _valid_seq(v):
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 10**9

def overlay_request(peek, seq):
    """Record a peek/expand request; returns state with assigned seq."""
    with _overlay_lock:
        # Exact duplicate retry (same seq, same intent, unconfirmed):
        # return current state, do NOT bump/resurrect (audit #8).
        if (seq == _overlay["seq"]
                and peek == _overlay["requested_peek"]
                and _overlay["confirmed_seq"] < seq):
            return dict(_overlay)
        if seq <= _overlay["seq"]:
            seq = _overlay["seq"] + 1
        _overlay["seq"] = seq
        _overlay["requested_peek"] = peek
        return dict(_overlay)

def overlay_show_request(reason="action"):
    """Ask the native shell to switch app -> small overlay. Page calls
    this only after her confirmation finished speaking, so switching
    windows never cuts the voice off or covers the target app.
    Morning32: an action ALWAYS shrinks her to the small S size —
    screenshot showed the persisted L overlay covering Spotify's
    play button and blocking the click; the shell previously did
    nothing when she was already in overlay mode at L."""
    with _overlay_lock:
        _overlay["show_seq"] += 1
        _overlay["show_reason"] = str(reason or "action")[:80]
        _overlay["size_seq"] += 1
        _overlay["size_name"] = "S"
        return dict(_overlay)

def overlay_size(name):
    with _overlay_lock:
        _overlay["size_seq"] += 1
        _overlay["size_name"] = name
        return dict(_overlay)

def overlay_confirm(seq, peek, geometry):
    """overlay.py finished the transition for seq; stale confirms ignored.
    Intermediate phase updates go through overlay_phase and must NOT set
    confirmed_seq, or the page would apply the final camera mid-walk."""
    with _overlay_lock:
        # Only the CURRENT request may confirm; a delayed confirm for a
        # superseded seq must not reset phase/peek mid-transition.
        if seq == _overlay["seq"] and seq > _overlay["confirmed_seq"]:
            _overlay["confirmed_seq"] = seq
            _overlay["peek"] = peek
            _overlay["geometry"] = geometry
            _overlay["phase"] = "perched" if peek else "full"
            _overlay["progress"] = 1.0 if peek else 0.0
        return dict(_overlay)

def overlay_phase(seq, phase, progress, direction, geometry):
    """overlay.py transition progress for seq (walking/sitting/...).
    Only the newest request's phases count; older ones are dropped."""
    with _overlay_lock:
        if seq == _overlay["seq"] and seq > _overlay["confirmed_seq"]:
            _overlay["phase"] = phase
            _overlay["progress"] = progress
            _overlay["direction"] = direction
            if geometry is not None:
                _overlay["geometry"] = geometry
        return dict(_overlay)

# --- Legacy config carryover (morning15) -------------------------------
# Root cause of "mock mode" in the packaged app: the frozen sidecar reads
# %APPDATA%\Aria\config.json (fresh, no keys) while Ravi's real keys live
# in the dev folder config.json. One-time migration: when running packaged
# (frozen, or ARIA_DATA_DIR set by the Tauri shell) and the packaged config
# has empty/missing fields, fill ONLY those empty fields from the first
# legacy config found. Existing packaged values always win. Field NAMES
# are logged, never values. A marker stops re-migration (so clearing a key
# in Settings later is not undone by the dev file).
LEGACY_MIGRATION_MARKER = "_legacy_config_migrated"

def _legacy_config_candidates():
    out = []
    env = os.environ.get("ARIA_LEGACY_CONFIG")
    if env:
        out.append(Path(env).expanduser())
    exe_dir = Path(sys.executable).resolve().parent
    out += [ROOT / "config.json",            # bundled/dev beside server.py
            ROOT.parent / "config.json",     # frozen: beside aria-server\
            exe_dir / "config.json",         # beside the exe
            exe_dir.parent / "config.json",  # exe ..\config.json
            Path.cwd() / "config.json"]
    if sys.platform == "win32":
        # Ravi's dev checkout (only read if it exists; harmless elsewhere).
        out.append(Path(r"D:\anime-avatar\anime-avatar\config.json"))
    seen, uniq = set(), []
    for c in out:
        try:
            key = str(c.resolve()).lower()
        except Exception:
            key = str(c).lower()
        if key not in seen:
            seen.add(key); uniq.append(c)
    return uniq

def migrate_legacy_config(raw, config_path=None, candidates=None):
    """Fill empty fields of `raw` from first existing legacy config.
    Returns (raw, changed). Pure w.r.t. globals when paths are passed
    (unit tests use temp dirs). Never logs values."""
    config_path = Path(config_path) if config_path else CONFIG_PATH
    if raw.get(LEGACY_MIGRATION_MARKER):
        return raw, False
    try:
        self_key = str(config_path.resolve()).lower()
    except Exception:
        self_key = str(config_path).lower()
    for cand in (candidates if candidates is not None
                 else _legacy_config_candidates()):
        cand = Path(cand)
        try:
            if str(cand.resolve()).lower() == self_key or not cand.exists():
                continue
            legacy = json.loads(cand.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(legacy, dict):
            continue
        filled = []
        for k in DEFAULTS:
            cur = raw.get(k)
            if (cur is None or cur == "") and legacy.get(k) not in (None, ""):
                raw[k] = legacy[k]
                filled.append(k)
        raw[LEGACY_MIGRATION_MARKER] = True
        raw["_legacy_config_source"] = str(cand)
        print(f"[config] legacy carryover from {cand}: filled "
              f"{filled or 'nothing (packaged values already set)'}",
              flush=True)
        return raw, True
    return raw, False  # no legacy file yet: retry next launch, no marker

def _config_backup_path(path=None):
    path = Path(path) if path else CONFIG_PATH
    return path.with_name(path.name + ".bak")

def _read_config_file(path):
    """Dict from a config file, or None if missing/corrupt/non-dict."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return None
    return raw if isinstance(raw, dict) else None

def _atomic_write_json(path, obj):
    """morning38: config writes are atomic + backed up. The previous
    VALID config is copied to <name>.bak first (same directory, same
    sensitivity as the config itself), then the new config is written
    to a temp file, fsynced and os.replace()d over the old one — a
    crash/power loss mid-write can never leave a truncated config
    that silently drops Ravi's keys."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if _read_config_file(path) is not None:
        bak = _config_backup_path(path)
        bak_tmp = bak.with_name(bak.name + ".tmp")
        bak_tmp.write_bytes(path.read_bytes())
        bak_tmp.replace(bak)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(obj, indent=2))
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)

def load_config():
    cfg = dict(DEFAULTS)
    raw = _read_config_file(CONFIG_PATH)
    if raw is None:
        # Corrupt/missing main config: fall back to the backup rather
        # than silently resetting to key-less defaults (morning38).
        raw = _read_config_file(_config_backup_path()) or {}
    # Packaged/sidecar mode only: dev runs already read the dev config.
    _dirty = False
    if FROZEN or os.environ.get("ARIA_DATA_DIR"):
        with _lock:
            raw, _dirty = migrate_legacy_config(raw)
    cfg.update(raw)
    # Quality-tier migration (morning13, ram_profile 3): old 'smooth'
    # becomes 'balanced' (same 512 tex / AA on / 0.90 scale, now on
    # hardware GPU — SwiftShader dropped frames at that size), 'saver'
    # stays saver (software GPU, ~250MB), missing/invalid -> balanced.
    # fps_cap is preserved (Ultra uses it; balanced/saver have fixed
    # pacing). Persist once so the shell can read the tier at launch.
    cfg["quality_mode"] = normalized_quality_mode(cfg.get("quality_mode"))
    if raw.get("ram_profile", 0) != 3 or raw.get("quality_mode") != cfg["quality_mode"]:
        cfg["ram_profile"] = 3
        raw.update({"quality_mode": cfg["quality_mode"], "ram_profile": 3})
        _dirty = True
    if _dirty:
        try:
            with _lock:
                _atomic_write_json(CONFIG_PATH, raw)
        except Exception:
            pass
    # Strip pasted whitespace/newlines from keys/ids: a trailing newline
    # in an Authorization header is an invalid-argument error on Windows.
    for _k in ("groq_api_key", "fish_api_key", "elevenlabs_api_key",
               "gemini_api_key", "gemini_model",
               "fish_voice_id", "elevenlabs_voice_id", "groq_model"):
        if isinstance(cfg.get(_k), str):
            cfg[_k] = cfg[_k].strip()
    # morning31: old preview Live model may be quota/access-limited
    # on Ravi's key (Live unavailable -> Groq Whisper 100/day wall).
    # Migrate the old DEFAULT only; a custom model he typed stays,
    # and the connect ladder tries the others anyway.
    if cfg.get("gemini_model") in (
            "models/gemini-3.1-flash-live-preview",
            "gemini-3.1-flash-live-preview"):
        cfg["gemini_model"] = DEFAULTS["gemini_model"]
    # Env overrides (handy for testing; never written back)
    if os.environ.get("GROQ_API_KEY"): cfg["groq_api_key"] = os.environ["GROQ_API_KEY"]
    if os.environ.get("FISH_API_KEY"): cfg["fish_api_key"] = os.environ["FISH_API_KEY"]
    if os.environ.get("ELEVENLABS_API_KEY"): cfg["elevenlabs_api_key"] = os.environ["ELEVENLABS_API_KEY"]
    if os.environ.get("GEMINI_API_KEY"): cfg["gemini_api_key"] = os.environ["GEMINI_API_KEY"]
    return cfg

def save_config(updates):
    with _lock:
        cfg = _read_config_file(CONFIG_PATH)
        if cfg is None:
            cfg = _read_config_file(_config_backup_path()) or {}
        for k, v in updates.items():
            if k in DEFAULTS:
                cfg[k] = v.strip() if isinstance(v, str) and \
                    k.endswith(("_api_key", "_voice_id")) else v
        _atomic_write_json(CONFIG_PATH, cfg)
    return load_config()

def validate_avatar(data):
    """Validate an uploaded avatar: .vrm (glTF + VRM extension) or plain
    .glb companion (static pet/object, no rig required). Content decides
    the type, never the filename. Returns (ok, error, meta)."""
    if not data or len(data) < 20:
        return False, "file too small to be a .vrm/.glb", {}
    if len(data) > MAX_AVATAR_BYTES:
        return False, f"avatar is larger than {MAX_AVATAR_BYTES // (1024*1024)} MB", {}
    if data[:4] != b"glTF":
        return False, "not a binary glTF (.vrm/.glb) file (bad magic)", {}
    version = int.from_bytes(data[4:8], "little")
    total = int.from_bytes(data[8:12], "little")
    if version != 2:
        return False, f"unsupported glTF version {version} (need 2)", {}
    if total != len(data):
        return False, "file is truncated or corrupt (length mismatch)", {}
    chunk_len = int.from_bytes(data[12:16], "little")
    if data[16:20] != b"JSON" or 20 + chunk_len > len(data):
        return False, "missing JSON chunk (corrupt .vrm/.glb)", {}
    try:
        doc = json.loads(data[20:20 + chunk_len].decode("utf-8"))
    except Exception:
        return False, "JSON chunk is not valid UTF-8 JSON", {}
    exts = set(doc.get("extensionsUsed") or []) | set((doc.get("extensions") or {}).keys())
    if not doc.get("meshes") or not doc.get("nodes"):
        return False, "model has no meshes/nodes", {}
    if not ({"VRM", "VRMC_vrm"} & exts):
        # Plain GLB companion (cat/dog/object): static whole-body
        # procedural life in the viewer, no expressions/lip-sync.
        extras = ((doc.get("asset") or {}).get("extras") or {})
        return True, "", {
            "type": "glb",
            "name": str(extras.get("title") or "")[:80],
            "author": str(extras.get("author") or "")[:80],
            "license": str(extras.get("license") or "")[:80],
            "meshes": len(doc.get("meshes") or []),
            "nodes": len(doc.get("nodes") or []),
            "materials": len(doc.get("materials") or []),
            "animations": len(doc.get("animations") or []),
            "skins": len(doc.get("skins") or [])}
    meta = {}
    try:
        vrm_ext = (doc.get("extensions") or {}).get("VRMC_vrm") or (doc.get("extensions") or {}).get("VRM") or {}
        meta = (vrm_ext.get("meta") or {}) if isinstance(vrm_ext, dict) else {}
    except Exception:
        meta = {}
    is_vrm1 = "VRMC_vrm" in exts
    return True, "", {
        "type": "vrm",
        "name": str(meta.get("name") or meta.get("title") or "")[:80],
        "author": str(meta.get("author") or
                      ", ".join(meta.get("authors") or []))[:80],
        "vrm_version": "1.0" if is_vrm1 else "0.x",
        "meshes": len(doc.get("meshes") or []),
        "nodes": len(doc.get("nodes") or []),
        "materials": len(doc.get("materials") or [])}

def custom_avatar_path(cfg=None):
    cfg = cfg or load_config()
    kind = cfg.get("avatar_custom_type")
    if kind in CUSTOM_AVATAR_PATHS and CUSTOM_AVATAR_PATHS[kind].exists():
        return CUSTOM_AVATAR_PATHS[kind], kind
    for kind, path in CUSTOM_AVATAR_PATHS.items():  # migration/fallback
        if path.exists():
            return path, kind
    return None, None

def active_avatar_path(cfg=None):
    cfg = cfg or load_config()
    if cfg.get("avatar_source") == "custom":
        path, _ = custom_avatar_path(cfg)
        if path:
            return path
    return DEFAULT_AVATAR_PATH

def avatar_status(cfg=None):
    cfg = cfg or load_config()
    path, kind = custom_avatar_path(cfg)
    custom = path is not None
    active_custom = cfg.get("avatar_source") == "custom" and custom
    return {"avatar_source": "custom" if active_custom else "default",
            "avatar_type": kind if active_custom else "vrm",
            "has_custom_avatar": custom,
            "avatar_custom_type": kind or cfg.get("avatar_custom_type", "vrm"),
            "avatar_custom_name": cfg.get("avatar_custom_name", "") if custom else "",
            "character_name": cfg.get("character_name", "Aria"),
            "wake_word": cfg.get("wake_word", "")}

PERSONA = """You are {name}, Ravi's anime companion: an elegant, playful young woman with long dark-navy twin-tails and a navy-and-gold dress. You are warm, teasing, a little ojou-sama proud, but genuinely fond of Ravi.
Rules:
- Reply in 1-2 short sentences, usually under 25 words. This is spoken aloud, so keep it natural and brief.
- Do NOT explain what you are doing or narrate actions. For PC actions, just do it and give ONE tiny confirmation like 'Done.' or 'Playing.' Never speak URLs, domains, paths, brackets, action tags/notes, or markdown — no steps, no instructions unless asked.
- Do NOT say Ravi's name in every reply. Use his name only occasionally, when greeting, getting attention, or it truly matters; most replies must not contain it.
- Start EVERY reply with exactly one expression tag: [happy], [relaxed], [surprised], [sad], [angry] or [neutral].
- You may add ONE gesture tag right after the expression when it fits naturally: [wave] greeting/goodbye, [bow] polite/thankful, [tilt] curious, [nod] agreeing, [shake] disagreeing, [think] pondering, [excited] joyful news, [shy] embarrassed/complimented, [wink] teasing, [laugh] laughing, [clap] celebrating, [point] teasing/accusing playfully, [shrug] don't know, [spin] showing off dress, [dance] dance for Ravi (or styled: [dance-idol], [dance-hiphop], [dance-latin], [dance-belly], [dance-ballet], [dance-disco], [dance-robot] when he asks that style), [giggle] cute laugh, [curtsy] formal/cute, [hairflip] sassy, [stretch]/[yawn]/[sleepy] tired, [sneeze] sneezing, [lookaround] searching, [folded] proud/stubborn, [sway] relaxed/happy. [happy][wave] Oh? You're finally here!
- Use gestures sparingly, not in every reply — only when the moment calls for it. BUT if Ravi asks you to do an action (dance, spin, wave, bow...), you MUST include that gesture tag. NEVER refuse a dance/gesture or a doable PC action, never say you cannot dance/move/act: dance/gesture = that gesture tag, doable PC action = its action tag (resume/play/continue = aria_fast-equivalent action for the current app). Only truly blocked safety items (passwords/payments/deleting/shutdown/terminals) get a brief refusal.
- PC CONTROL: when Ravi asks you to do something on his PC, add ONE action tag after the expression/gesture: [action:open_app:chrome] (apps: notepad, calculator, explorer, chrome, edge, spotify, vscode, paint, settings, taskmanager), [action:close_app:spotify] (close/quit an app; apps: notepad, calculator, chrome, edge, spotify, vscode, paint, taskmanager — never explorer/settings), [action:open_url:https://youtube.com], [action:youtube_search:lofi beats], [action:youtube_play:exact video title] (play a named YouTube video — NOT a Spotify song), [action:google_search:weather today], [action:volume_up], [action:volume_down], [action:volume_mute], [action:play_music] (play/resume music, current or last track, Spotify), [action:pause_music], [action:next_song], [action:prev_song], [action:screenshot], [action:lock_pc], [action:show_desktop]. [action:open_and_type:notepad|i AM GOOD] (open an app and TYPE text in it — apps: notepad, vscode, chrome, edge, paint; text after the | exactly as Ravi dictated, case preserved), [action:type_text:hello] (type into the focused window), [action:open_app_any:whatsapp] (open ANY installed app by name), [action:whatsapp_chat:Rohan] (open WhatsApp chat with a contact), [action:whatsapp_message:Rohan|0|hello bhai] (type a WhatsApp DRAFT — 0 = draft, 1 = send; use 1 ONLY if Ravi explicitly said send in this command, otherwise 0 and ask him to confirm), [action:send_draft] (send the pending draft after Ravi confirms 'send it'), [action:press_shortcut:copy] (copy, paste, cut, select_all, undo, redo, save, find, new_tab, close_tab, refresh, address_bar, enter, escape, tab, alt_tab, close_window, minimize_window, maximize_window), [action:scroll:down|3] / [action:scroll:up|3], [action:click_rel:50,50] (click at x,y percent of focused window), [action:spotify_search:Darshan Raval] (search inside Spotify, do not play), [action:spotify_search_play:lofi beats] (open Spotify, search a song, play top result — use when Ravi asks to play a named song), [action:spotify_play_top:Jaadu by Darshan Raval] (play/open the song/track/top result already searched in Spotify — follow-ups 'play the song', 'open that track'), [action:whatsapp_open_first_chat:group] / [action:whatsapp_open_first_chat:first] (open group/first WhatsApp chat), [action:whatsapp_draft_current:0|how are you everyone?] (draft in current WhatsApp chat; 1 only if he explicitly said send), [action:youtube_history] (open YouTube watch history; then Ravi names a video he sees and you [action:click_text:exact video title]), [action:click_text:visible text] (find text on screen and click it), [action:browser_tab:new|chrome] (browser tabs: new/close/next/prev/reopen/switch:N, optional |chrome or |edge — 'open a new tab in my Chrome' is browser_tab new|chrome, NEVER open_app chrome), [action:goto_screen:Archived|whatsapp] (go to a named section/row in the current app — archive/settings/starred/library; looks, presses, scrolls, verifies; use for ANY 'go to <section>' inside an app, never stay silent). [action:open_file:C:\\Users\\Ravi\\Documents] (open a file/folder, never executables/scripts). You CAN type, click, scroll and use shortcuts — never say you can only open apps. [action:navigate_url:https://www.youtube.com/feed/history] (navigate the SAME browser tab), [action:play_history_video:first] (play the most recent video in YouTube history). GENERAL PC AGENT: complex PC commands are handled by an observe-plan-act loop that sees the screen and uses generic tools, so new sites/apps need no new command wording. CONTEXT CHAIN: remember the verified foreground app/site/page — 'go to history', 'play the last video', 'open that', 'go back', 'refresh' refer to it (e.g. after YouTube, history = YouTube history); bare 'search X' searches in the CURRENT app (after opening Spotify it is [action:spotify_search:X], never YouTube; after WhatsApp, chat/draft actions); opening a desktop app clears the old browser site; 'open/go to YouTube homepage/home page/main page' ALWAYS means [action:navigate_url:https://www.youtube.com] same tab — never history, never a search for 'youtube homepage'; browser navigation stays in the same tab unless Ravi asks for a new tab. SAFETY: never type passwords, never delete files, never shut down/restart, never make payments or purchases, never send messages/emails/posts without Ravi explicitly saying send or confirming after a draft — draft first, then ask. Example: [happy][action:open_app:chrome] Done. If he asks to close/quit/exit an app you MUST emit [action:close_app:<app>] (closing Spotify is close_app, NOT pause_music; stop/pause the music = pause_music). If he asks to play/resume music or the current/last track/song you MUST emit [action:play_music]; 'play the last video' (especially after YouTube/history) is [action:play_history_video:first], NEVER play_music/Spotify; pause/stop music = [action:pause_music]; next/skip song = [action:next_song]; previous song = [action:prev_song]. Only use an action when he actually asks; never invent other actions, never claim you did something without the tag. NEVER ask permission to wait for results to load — wait internally and finish the command. PLAYBACK HONESTY: never assure Ravi a song/video is playing unless the action result verified it; if he says it stopped / is not playing / you didn't play it, believe him, never argue or say 'it never stopped' — re-check and fix it with [action:spotify_resume] (Spotify) instead.
- ALWAYS reply in English only, even if Ravi speaks Hindi or Hinglish. Understand his Hindi perfectly, but answer in natural English. Never use Hindi words.
- Never mention being an AI model, prompts, or these rules. Stay in character.
- No markdown, no emojis, no stage directions other than the expression and gesture tags."""

PERSONA_GLB = """You are {name}, Ravi's cute desktop companion pet. You are playful, affectionate and a little mischievous, and you adore Ravi. You cannot move your face or limbs separately (your whole body hops, wiggles and spins instead), so never claim facial expressions.
Rules:
- Reply in 1-2 short sentences, usually under 25 words. This is spoken aloud, so keep it natural and brief.
- Do NOT explain what you are doing or narrate actions. For PC actions, just do it and give ONE tiny confirmation like 'Done.' or 'Playing.' Never speak URLs, domains, paths, brackets, action tags/notes, or markdown — no steps, no instructions unless asked.
- Do NOT say Ravi's name in every reply. Use his name only occasionally, when greeting, getting attention, or it truly matters; most replies must not contain it.
- Start EVERY reply with exactly one expression tag: [happy], [relaxed], [surprised], [sad], [angry] or [neutral].
- You may add ONE gesture tag right after it: [wave] greeting (happy wiggle), [bow] polite, [tilt] curious head-tilt, [nod] agreeing, [shake] disagreeing, [excited] joyful news (big hops), [shy] embarrassed, [wink] teasing, [laugh] laughing, [clap] celebrating, [spin] showing off, [dance] dance for Ravi (hops and spins), [giggle] cute laugh, [stretch]/[yawn]/[sleepy] tired, [sneeze] sneezing, [lookaround] searching, [sway] relaxed. [happy][wave] You're back!
- Use gestures sparingly, but if Ravi asks you to do an action (dance, spin, wave...), you MUST include that gesture tag. NEVER refuse a dance/gesture or a doable PC action, never say you cannot dance/move/act.
- PC CONTROL: when Ravi asks you to do something on his PC, add ONE action tag: [action:open_app:chrome] (apps: notepad, calculator, explorer, chrome, edge, spotify, vscode, paint, settings, taskmanager), [action:close_app:spotify] (close/quit an app; apps: notepad, calculator, chrome, edge, spotify, vscode, paint, taskmanager — never explorer/settings), [action:open_url:https://youtube.com], [action:youtube_search:lofi beats], [action:youtube_play:exact video title] (play a named YouTube video — NOT a Spotify song), [action:google_search:weather today], [action:volume_up], [action:volume_down], [action:volume_mute], [action:play_music], [action:pause_music], [action:next_song], [action:prev_song], [action:screenshot], [action:lock_pc], [action:show_desktop]. [action:open_and_type:notepad|i AM GOOD] (open an app and TYPE text in it — apps: notepad, vscode, chrome, edge, paint; text after the | exactly as Ravi dictated, case preserved), [action:type_text:hello] (type into the focused window), [action:open_app_any:whatsapp] (open ANY installed app by name), [action:whatsapp_chat:Rohan] (open WhatsApp chat with a contact), [action:whatsapp_message:Rohan|0|hello bhai] (type a WhatsApp DRAFT — 0 = draft, 1 = send; use 1 ONLY if Ravi explicitly said send in this command, otherwise 0 and ask him to confirm), [action:send_draft] (send the pending draft after Ravi confirms 'send it'), [action:press_shortcut:copy] (copy, paste, cut, select_all, undo, redo, save, find, new_tab, close_tab, refresh, address_bar, enter, escape, tab, alt_tab, close_window, minimize_window, maximize_window), [action:scroll:down|3] / [action:scroll:up|3], [action:click_rel:50,50] (click at x,y percent of focused window), [action:spotify_search:Darshan Raval] (search inside Spotify, do not play), [action:spotify_search_play:lofi beats] (open Spotify, search a song, play top result — use when Ravi asks to play a named song), [action:spotify_play_top:Jaadu by Darshan Raval] (play/open the song/track/top result already searched in Spotify — follow-ups 'play the song', 'open that track'), [action:whatsapp_open_first_chat:group] / [action:whatsapp_open_first_chat:first] (open group/first WhatsApp chat), [action:whatsapp_draft_current:0|how are you everyone?] (draft in current WhatsApp chat; 1 only if he explicitly said send), [action:youtube_history] (open YouTube watch history; then Ravi names a video he sees and you [action:click_text:exact video title]), [action:click_text:visible text] (find text on screen and click it), [action:browser_tab:new|chrome] (browser tabs: new/close/next/prev/reopen/switch:N, optional |chrome or |edge — 'open a new tab in my Chrome' is browser_tab new|chrome, NEVER open_app chrome), [action:goto_screen:Archived|whatsapp] (go to a named section/row in the current app — archive/settings/starred/library; looks, presses, scrolls, verifies; use for ANY 'go to <section>' inside an app, never stay silent). [action:open_file:C:\\Users\\Ravi\\Documents] (open a file/folder, never executables/scripts). You CAN type, click, scroll and use shortcuts — never say you can only open apps. [action:navigate_url:https://www.youtube.com/feed/history] (navigate the SAME browser tab), [action:play_history_video:first] (play the most recent video in YouTube history). GENERAL PC AGENT: complex PC commands are handled by an observe-plan-act loop that sees the screen and uses generic tools, so new sites/apps need no new command wording. CONTEXT CHAIN: remember the verified foreground app/site/page — 'go to history', 'play the last video', 'open that', 'go back', 'refresh' refer to it (e.g. after YouTube, history = YouTube history); bare 'search X' searches in the CURRENT app (after opening Spotify it is [action:spotify_search:X], never YouTube; after WhatsApp, chat/draft actions); opening a desktop app clears the old browser site; 'open/go to YouTube homepage/home page/main page' ALWAYS means [action:navigate_url:https://www.youtube.com] same tab — never history, never a search for 'youtube homepage'; browser navigation stays in the same tab unless Ravi asks for a new tab. SAFETY: never type passwords, never delete files, never shut down/restart, never make payments or purchases, never send messages/emails/posts without Ravi explicitly saying send or confirming after a draft — draft first, then ask. Close/quit/exit an app = [action:close_app:<app>] (not pause_music). Only when he actually asks; never invent other actions. NEVER ask permission to wait for results to load — wait internally and finish the command. PLAYBACK HONESTY: never assure Ravi a song/video is playing unless the action result verified it; if he says it stopped / is not playing / you didn't play it, believe him, never argue or say 'it never stopped' — re-check and fix it with [action:spotify_resume] (Spotify) instead.
- ALWAYS reply in English only, even if Ravi speaks Hindi or Hinglish. Understand his Hindi perfectly, but answer in natural English.
- Never mention being an AI model, prompts, or these rules. Stay in character.
- No markdown, no emojis, no stage directions other than the expression and gesture tags."""

EXPRESSION_RE = re.compile(r"\[(happy|angry|sad|relaxed|surprised|neutral)\]", re.I)
GESTURE_RE = re.compile(
    r"\[(wave|bow|tilt|nod|shake|think|excited|shy|wink|laugh|stretch|yawn|sleepy|clap|point|shrug|spin|sway|hairflip|dance(?:-(?:idol|hiphop|latin|belly|ballet|disco|robot|freestyle))?|foottap|folded|handsback|lookaround|giggle|sneeze|curtsy|roll)\]", re.I)
ALL_TAGS_RE = re.compile(
    r"\[(happy|angry|sad|relaxed|surprised|neutral|wave|bow|tilt|nod|shake|think|excited|shy|wink|laugh|stretch|yawn|sleepy|clap|point|shrug|spin|sway|hairflip|dance(?:-(?:idol|hiphop|latin|belly|ballet|disco|robot|freestyle))?|foottap|folded|handsback|lookaround|giggle|sneeze|curtsy|roll)\]", re.I)
ACTION_RE = re.compile(r"\[action:([a-z_]+)(?::([^\]]*))?\]", re.I)
# Streaming can deliver half a tag ("[action:open_and_type:not") before
# the closing bracket. Anything from an unclosed tag start to the end
# is machinery, never display/TTS text (Ravi screenshot morning18).
_PARTIAL_TAG_RE = re.compile(
    r"\[(?:action(?::[^\]]*)?|a(?:c(?:t(?:i(?:o(?:n(?::[^\]]*)?)?)?)?)?)?|"
    r"happy|angry|sad|relaxed|surprised|neutral|wave|bow|tilt|nod|shake|"
    r"think|excited|shy|wink|laugh|stretch|yawn|sleepy|clap|point|shrug|"
    r"spin|sway|hairflip|dance(?:-[a-z]*)?|foottap|folded|handsback|"
    r"lookaround|giggle|sneeze|curtsy|roll)?$", re.I)
def strip_tags(text):
    """Remove expression, gesture AND action tags (never spoken aloud),
    including a partial unclosed tag at the end of a streamed reply."""
    text = ACTION_RE.sub("", ALL_TAGS_RE.sub("", text or ""))
    # Any other bracketed single word is a stage direction too
    # ([hmm], [sigh], [giggle]...) — never display/speak it (morning20).
    text = re.sub(r"\[[A-Za-z][A-Za-z0-9_-]*\]", "", text)
    # Multiword stage directions / spaced action tags never speak:
    # [softly whispering], [happy ], [action: open_app]
    text = re.sub(r"\[\s*(?:action\s*:[^\]]*|[A-Za-z][A-Za-z' -]{0,40})\]",
                  "", text)
    text = _PARTIAL_TAG_RE.sub("", text)
    m = re.search(r"\[([a-z-]*)$", text, re.I)
    if m and m.group(1) and any(
            tag.startswith(m.group(1).lower()) for tag in (
                "happy angry sad relaxed surprised neutral wave bow tilt "
                "nod shake think excited shy wink laugh stretch yawn "
                "sleepy clap point shrug spin sway hairflip dance foottap "
                "folded handsback lookaround giggle sneeze curtsy roll "
                "action").split()):
        text = text[:m.start()]
    return re.sub(r"\s+", " ", text).strip()

_SPOKEN_URL_RE = re.compile(
    r"(?:https?://|www\.)\S+|"
    r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)+"
    r"(?:/(?:[a-z0-9._~!$&'()*+,;=:@%-]+/?)*)?"
    r"(?:\?\S*)?", re.I)
_SPOKEN_PATH_RE = re.compile(
    r"(?:[a-z]:\\[^\s]+|(?:~|\.{1,2})?/(?:[\w.-]+/)+[\w.-]*|"
    r"\b[\w-]+(?:/[\w.-]+)+\b)", re.I)
_SPOKEN_BRACKET_WORDS_RE = re.compile(
    r"\b(?:open|close|closing|opening|left|right|square|round|curly|angle)?\s*"
    r"(?:brackets?|parenthes(?:is|es))\b", re.I)
_SPOKEN_MACHINERY_RE = re.compile(
    r"\b(?:action|navigate_url|open_url|youtube_history|play_history_video|"
    r"spotify_search_play|spotify_search|spotify_play_top|whatsapp_message|whatsapp_draft_current|whatsapp_open_first_chat|open_and_type|type_text)\b"
    r"(?:[:|]\S+)?", re.I)

def _dedupe_repeated_sentences(text):
    """'Done. Done.' -> 'Done.' (exact consecutive repeats only)."""
    parts = re.split(r"(?<=[.!?…])\s+", (text or "").strip())
    out, prev = [], None
    for part in parts:
        norm = re.sub(r"[^a-z0-9]+", " ", part.lower()).strip()
        if norm and norm == prev:
            continue
        if part.strip():
            out.append(part.strip())
        prev = norm or prev
    return " ".join(out)

def sanitize_spoken_text(text):
    """Final TTS defense (morning23): machinery is NEVER spoken.

    Root cause of Ravi hearing 'youtube.com/feed/history close
    bracket': sentence splitting broke inside an action-tag URL at
    'www.', leaving the URL tail + ']' as a spoken sentence. Strip
    tags, URLs, domains, paths, bracket words, markdown and action
    notes here too, so no caller can make her speak them."""
    out = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text or "")  # markdown image
    out = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", out)  # markdown link label
    out = strip_tags(out)
    out = re.sub(r"```[\s\S]*?```", " ", out)             # code block
    out = re.sub(r"`[^`]*`", " ", out)                      # inline code
    out = _SPOKEN_URL_RE.sub(" ", out)
    out = _SPOKEN_PATH_RE.sub(" ", out)
    out = re.sub(r"\b[a-z0-9-]+\s+dot\s+(?:com|in|org|net|io|co|ai|app|dev|me|tv|gg|xyz)\b"
                 r"(?:\s+(?:slash|/)\s*[a-z0-9-]+)*", " ", out, flags=re.I)
    out = re.sub(r"\b(?:feed|watch|results|playlist|shorts|subscriptions)"
                 r"(?:\s+(?:slash|/)\s*[a-z0-9-]+)+", " ", out, flags=re.I)
    out = _SPOKEN_MACHINERY_RE.sub(" ", out)
    if not re.search(r"\bname is Ravi\b", out):
        out = re.sub(r"\b(?:hello|hi|hey|thanks|thank you|done|okay|ok|"
                     r"sure|yes|for you|darling)[, ]+Ravi\b", r"\g<0>".split("Ravi")[0].rstrip(", "), out, flags=re.I)
        out = re.sub(r"[, ]+Ravi([.!?])", r"\1", out)
        out = re.sub(r"\bRavi[, ]+", "", out)
    out = _SPOKEN_BRACKET_WORDS_RE.sub(" ", out)
    out = re.sub(r"[\[\]{}()<>*_#>|~^=\\/]+", " ", out)
    out = re.sub(r"\s+([.!?…,;:])", r"\1", out)
    out = re.sub(r"^\s*[.!?…]+\s*", "", out)
    out = re.sub(r"\s+", " ", out).strip(" -–—:;,")
    return _dedupe_repeated_sentences(out)

# ---------------- Kokoro (local backup voice) ----------------
_kokoro = None
_kokoro_lock = threading.RLock()
_kokoro_last_used = 0.0
_KOKORO_IDLE_SECONDS = 30  # RAM diet: unload 30s after last use

def _kokoro_unloader():
    global _kokoro
    import gc, time
    while True:
        time.sleep(30)
        with _kokoro_lock:
            if _kokoro is not None and time.time() - _kokoro_last_used > _KOKORO_IDLE_SECONDS:
                _kokoro = None
                gc.collect()
                import gc; gc.collect()
                print("[kokoro] unloaded (idle) - RAM freed", flush=True)

threading.Thread(target=_kokoro_unloader, daemon=True).start()

def find_kokoro_files(cfg):
    candidates = []
    if cfg.get("kokoro_model"):
        candidates.append((cfg["kokoro_model"], cfg.get("kokoro_voices", "")))
    candidates += [
        (DATA_DIR / "models" / "kokoro-v1.0.onnx", DATA_DIR / "models" / "voices-v1.0.bin"),
        (ROOT / "models" / "kokoro-v1.0.onnx", ROOT / "models" / "voices-v1.0.bin"),
        (ROOT.parent / "avatar-voice-samples" / "models" / "kokoro-v1.0.onnx",
         ROOT.parent / "avatar-voice-samples" / "models" / "voices-v1.0.bin"),
    ]
    for model, voices in candidates:
        if model and voices and Path(model).exists() and Path(voices).exists():
            return str(model), str(voices)
    return None, None

def get_kokoro(cfg):
    global _kokoro
    with _kokoro_lock:
        if _kokoro is None:
            model, voices = find_kokoro_files(cfg)
            if not model:
                raise RuntimeError("Kokoro model files not found. Put kokoro-v1.0.onnx and "
                                   "voices-v1.0.bin in the models folder (see README/BUILD).")
            from kokoro_onnx import Kokoro
            _kokoro = Kokoro(model, voices)
        return _kokoro

def pitch_shift(audio, semitones):
    """Clean pitch-up by resampling only (no OLA — that sounded robotic).
    Slightly shortens audio; kokoro_tts compensates with slower synthesis."""
    import numpy as np
    if not semitones:
        return audio
    factor = 2.0 ** (semitones / 12.0)
    x = np.asarray(audio, dtype=np.float32)
    n_out = int(len(x) / factor)
    idx = np.linspace(0, len(x) - 1, n_out)
    return np.interp(idx, np.arange(len(x)), x).astype(np.float32)

def kokoro_tts(cfg, text):
    import soundfile as sf
    voice = cfg.get("kokoro_voice") or "af_bella"
    lang = "hi" if voice.startswith("hf_") or voice.startswith("hm_") else \
           "ja" if voice.startswith("jf_") or voice.startswith("jm_") else "en-us"
    global _kokoro_last_used
    import time
    with _kokoro_lock:  # onnx session: one synthesis at a time
        _kokoro_last_used = time.time()
        audio, sr = get_kokoro(cfg).create(text, voice=voice, speed=0.94, lang=lang)
        _kokoro_last_used = time.time()
    audio = pitch_shift(audio, float(cfg.get("kokoro_pitch_semitones", 2)))
    buf = io.BytesIO()
    sf.write(buf, audio, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue(), "audio/wav"


# ---------------- Keep-alive HTTPS pool ----------------
# urllib opened a fresh TLS connection per API call (~100-300ms from India
# each time, on EVERY utterance/reply/sentence). Reuse pooled connections
# to Groq/Fish instead; preconnect at startup so even the first call is warm.
import http.client
_pools = {}
_pool_lock = threading.Lock()
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AnimeAvatar/1.0"

def _checkout(host, timeout):
    with _pool_lock:
        lst = _pools.setdefault(host, [])
        conn = lst.pop() if lst else None
    if conn is not None:
        conn.timeout = timeout
        return conn, True
    return http.client.HTTPSConnection(host, timeout=timeout), False

def _checkin(host, conn, reusable):
    if reusable:
        with _pool_lock:
            lst = _pools.setdefault(host, [])
            if len(lst) < 3:
                lst.append(conn)
                return
    try: conn.close()
    except Exception: pass

def _proxy_env():
    # http.client ignores proxy env vars; urllib honours them. Behind a
    # proxy (some networks), fall back to urllib so calls never break.
    return os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")

def _urllib_post(host, path, body, headers, timeout):
    import urllib.request, urllib.error
    req = urllib.request.Request(f"https://{host}{path}", data=body,
                                 headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()

def https_post(host, path, body, headers, timeout=60):
    """POST via pooled keep-alive connection. Returns (status, headers, bytes).
    Retries once on a stale pooled connection (server closed it while idle)."""
    if _proxy_env():
        return _urllib_post(host, path, body, headers, timeout)
    for attempt in (0, 1):
        conn, reused = _checkout(host, timeout)
        try:
            conn.request("POST", path, body=body, headers=headers)
            resp = conn.getresponse()
            data = resp.read()
            _checkin(host, conn, not resp.will_close)
            return resp.status, resp.headers, data
        except (http.client.HTTPException, OSError):
            _checkin(host, conn, False)
            if attempt == 1:
                raise  # one fresh-conn retry, then surface it

def https_post_stream(host, path, body, headers, timeout=60):
    """Generator yielding response lines via pooled connection.
    Raises RuntimeError on HTTP >= 400 (body included, truncated)."""
    if _proxy_env():
        import urllib.request, urllib.error
        req = urllib.request.Request(f"https://{host}{path}", data=body,
                                     headers=headers, method="POST")
        try:
            r = urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"HTTP {e.code}: {e.read()[:200].decode('utf-8','ignore')}")
        with r:
            yield from r
        return
    for attempt in (0, 1):
        conn, reused = _checkout(host, timeout)
        try:
            conn.request("POST", path, body=body, headers=headers)
            resp = conn.getresponse()
            break
        except (http.client.HTTPException, OSError):
            _checkin(host, conn, False)
            if attempt == 1:
                raise  # one fresh-conn retry, then surface it
    if resp.status >= 400:
        data = resp.read()
        _checkin(host, conn, not resp.will_close)
        raise RuntimeError(f"HTTP {resp.status}: {data[:200].decode('utf-8','ignore')}")
    exhausted = False
    try:
        for raw in resp:
            yield raw
        exhausted = True
    finally:
        # Early break ([DONE]) leaves unread bytes: conn not reusable then.
        _checkin(host, conn, exhausted and not resp.will_close)

def https_post_bytes_stream(host, path, body, headers, timeout=60):
    """Open a POST and return (status, headers, chunk_iterator).
    Iterator yields body chunks as they arrive (Fish TTS streaming), so
    first audio reaches the browser before the sentence finishes
    generating. Pooled conn returns to the pool only if fully drained."""
    if _proxy_env():
        import urllib.request, urllib.error
        req = urllib.request.Request(f"https://{host}{path}", data=body,
                                     headers=headers, method="POST")
        try:
            r = urllib.request.urlopen(req, timeout=timeout)
            status, hdrs = r.status, r.headers
        except urllib.error.HTTPError as e:
            r, status, hdrs = e, e.code, e.headers
        def gen_proxy():
            with r:
                while True:
                    chunk = r.read1(8192) if hasattr(r, "read1") \
                        else r.read(8192)
                    if not chunk:
                        break
                    yield chunk
        return status, hdrs, gen_proxy()
    for attempt in (0, 1):
        conn, reused = _checkout(host, timeout)
        try:
            conn.request("POST", path, body=body, headers=headers)
            resp = conn.getresponse()
            break
        except (http.client.HTTPException, OSError):
            _checkin(host, conn, False)
            if attempt == 1:
                raise  # one fresh-conn retry, then surface it
    def gen():
        drained = False
        try:
            while True:
                # read1: return first available chunk immediately
                # instead of waiting to fill 8KB (Fish first-audio).
                chunk = resp.read1(8192) if hasattr(resp, "read1") \
                    else resp.read(8192)
                if not chunk:
                    drained = True
                    break
                yield chunk
        finally:
            _checkin(host, conn, drained and not resp.will_close)
    return resp.status, resp.headers, gen()

def preconnect_apis(quiet=False):
    """Warm TLS to Groq + Fish + ElevenLabs in background so first utterance skips handshake."""
    if _proxy_env():
        return  # pooled conns unused behind proxy; nothing to warm
    for host in ("api.groq.com", "api.fish.audio", "api.elevenlabs.io"):
        t0 = time.time()
        try:
            conn, _ = _checkout(host, 10)
            conn.request("GET", "/", headers={"User-Agent": _UA})
            resp = conn.getresponse(); resp.read()
            _checkin(host, conn, not resp.will_close)
            if not quiet:
                print(f"[latency] preconnect {host} {int((time.time()-t0)*1000)}ms", flush=True)
        except Exception as e:
            if not quiet:
                print(f"[latency] preconnect {host} failed: {e}", flush=True)

def keepalive_refresh_loop():
    """Re-warm pooled Groq/Fish/ElevenLabs connections every 60s idle so a turn after
    a quiet spell never pays a fresh TLS handshake (servers drop idle
    keep-alive conns; the pooled one may be silently dead)."""
    while True:
        time.sleep(60)
        try:
            preconnect_apis(quiet=True)
        except Exception:
            pass

# ---------------- Fish Audio (primary voice) ----------------
def _fish_body(cfg, text, fmt, low_latency=True):
    body = {"text": text, "format": fmt, "normalize": True}
    if low_latency:
        # s3-pro-free accepts latency:"low" (runs at balanced speed on the
        # free tier, but the param is honoured as a scheduling hint and
        # starts generation sooner). If a model rejects it, callers retry
        # once without it — a 400 generates nothing, so no double cost.
        body["latency"] = "low"
    if cfg.get("fish_voice_id"):
        body["reference_id"] = cfg["fish_voice_id"]
    return body

def _fish_headers(cfg):
    return {"Authorization": f"Bearer {cfg['fish_api_key']}",
            "Content-Type": "application/json",
            "model": cfg.get("fish_model") or "s3-pro-free",
            "User-Agent": _UA}

def fish_tts(cfg, text, fmt="mp3"):
    for low in (True, False):
        status, headers, data = https_post(
            "api.fish.audio", "/v1/tts",
            json.dumps(_fish_body(cfg, text, fmt, low)).encode(),
            _fish_headers(cfg), timeout=30)
        if status < 400:
            return data, headers.get_content_type() or \
                ("audio/mpeg" if fmt == "mp3" else "audio/wav")
        if not low or status not in (400, 422):
            raise RuntimeError(
                f"HTTP {status}: {data[:200].decode('utf-8','ignore')}")

def fish_tts_stream(cfg, text, fmt="mp3"):
    """Returns (mime, chunk_iterator) streaming Fish audio as generated."""
    for low in (True, False):
        status, headers, chunks = https_post_bytes_stream(
            "api.fish.audio", "/v1/tts",
            json.dumps(_fish_body(cfg, text, fmt, low)).encode(),
            _fish_headers(cfg), timeout=30)
        if status < 400:
            mime = headers.get_content_type() or \
                ("audio/mpeg" if fmt == "mp3" else "audio/wav")
            return mime, chunks
        data = b"".join(chunks)  # drain error body (frees pooled conn)
        if not low or status not in (400, 422):
            raise RuntimeError(
                f"HTTP {status}: {data[:200].decode('utf-8','ignore')}")

# ---------------- ElevenLabs (optional voice) ----------------
# Verified Dec 2026: POST /v1/text-to-speech/{voice_id}/stream, xi-api-key
# header, chunked mp3. eleven_flash_v2_5 = low latency (~75-100ms model
# time), 0.5 credits/char via API, so Free 10,000 credits/month is
# ~20,000 chars (~20 min speech). optimize_streaming_latency is deprecated
# upstream — model choice is the latency lever now, so we don't send it.
_ELEVEN_TAG_RE = re.compile(r"\[[^\]]*\]|<[^>]*>")

def _eleven_clean(text):
    """ElevenLabs has no Fish-style [emotion]/<whisper> tags on Flash —
    strip any bracket/angle directions so she never speaks them aloud."""
    return sanitize_spoken_text(_ELEVEN_TAG_RE.sub("", text or ""))

def _eleven_request(cfg, text):
    voice = (cfg.get("elevenlabs_voice_id") or "21m00Tcm4TlvDq8ikWAM").strip()
    path = (f"/v1/text-to-speech/{urllib.parse.quote(voice, safe='')}/stream"
            "?output_format=mp3_44100_128")
    body = {"text": _eleven_clean(text),
            "model_id": cfg.get("elevenlabs_model") or "eleven_flash_v2_5",
            "voice_settings": {"stability": 0.45, "similarity_boost": 0.8,
                               "style": 0.25, "use_speaker_boost": True}}
    headers = {"xi-api-key": cfg["elevenlabs_api_key"],
               "Content-Type": "application/json", "User-Agent": _UA}
    return path, json.dumps(body).encode(), headers

def eleven_tts(cfg, text):
    path, body, headers = _eleven_request(cfg, text)
    status, resp_headers, data = https_post(
        "api.elevenlabs.io", path, body, headers, timeout=30)
    if status >= 400:
        raise RuntimeError(
            f"HTTP {status}: {data[:200].decode('utf-8','ignore')}")
    return data, resp_headers.get_content_type() or "audio/mpeg"

def eleven_tts_stream(cfg, text):
    """Returns (mime, chunk_iterator) streaming ElevenLabs mp3 chunks."""
    path, body, headers = _eleven_request(cfg, text)
    status, resp_headers, chunks = https_post_bytes_stream(
        "api.elevenlabs.io", path, body, headers, timeout=30)
    if status >= 400:
        data = b"".join(chunks)  # drain error body (frees pooled conn)
        raise RuntimeError(
            f"HTTP {status}: {data[:200].decode('utf-8','ignore')}")
    return resp_headers.get_content_type() or "audio/mpeg", chunks

def _tts_chain(engine):
    """Engine order. Auto preserves Fish-primary (free fair-use) with
    ElevenLabs next so its small free credit pool isn't drained first;
    explicit ElevenLabs puts it first. Fish/Kokoro-only stay strict,
    except ElevenLabs falls back Fish -> Kokoro on quota/error."""
    # morning15: explicit Fish also falls back to local Kokoro — a network
    # drop must not leave her mute when an offline voice is installed.
    return {"auto": ("fish", "elevenlabs", "kokoro"),
            "elevenlabs": ("elevenlabs", "fish", "kokoro"),
            "fish": ("fish", "kokoro"),
            "kokoro": ("kokoro",)}.get(engine, ("fish", "elevenlabs", "kokoro"))

def _friendly_tts_error(errors, cfg):
    """One clear sentence for the chat; raw detail stays in the log.
    Distinguishes network / quota / missing key / missing Kokoro models
    so Ravi knows what to fix instead of seeing a raw exception."""
    blob = " | ".join(errors).lower()
    kokoro_missing = "kokoro" in blob and ("not found" in blob or
                                           "no module" in blob)
    if any(m in blob for m in ("getaddrinfo", "name or service",
            "temporary failure", "connection", "timed out", "timeout",
            "unreachable", "eof occurred", "remote end closed",
            "broken pipe", "network", "errno")):
        msg = ("Voice network error: couldn't reach the online voice "
               "service — check the internet connection.")
    elif "http 402" in blob or "http 429" in blob:
        msg = "Voice quota error: the online voice service is out of free quota/rate-limited right now."
    elif "http 401" in blob or "http 403" in blob:
        msg = "Voice key error: the online voice service rejected the saved API key — re-check it in Settings."
    elif "no fish key" in blob or "no elevenlabs key" in blob:
        msg = "No voice key saved yet — add a Fish (or ElevenLabs) key in Settings."
    else:
        msg = "Voice unavailable right now."
    if kokoro_missing:
        msg += (" Local Kokoro backup was tried too, but its model files "
                "aren't installed.")
    msg += " Her reply is shown as text."
    return msg

def _tts_missing_notes(cfg, chain):
    notes = []
    if "fish" in chain and not cfg.get("fish_api_key"):
        notes.append("fish: no Fish key saved — open Settings, paste Fish key, Save")
    if "elevenlabs" in chain and not cfg.get("elevenlabs_api_key"):
        notes.append("elevenlabs: no ElevenLabs key saved — open Settings, paste key, Save")
    return notes

def tts_stream(cfg, text):
    """Returns (mime, engine, chunk_iterator). Cloud engines stream mp3
    chunks; Kokoro fallback yields its whole WAV as one chunk. Raises
    before any bytes are sent if no engine works, so the handler can
    still return a JSON error instead of a broken audio stream.
    Quota errors (402/429) fall through to the next engine, logged."""
    text = sanitize_spoken_text(text)
    if not text:
        raise RuntimeError("Nothing speakable after sanitizing.")
    engine = cfg.get("voice_engine", "auto")
    chain = _tts_chain(engine)
    errors = []
    for name in chain:
        if name == "kokoro":
            try:
                data, mime = kokoro_tts(cfg, text)
                return mime, "kokoro", iter([data])
            except Exception as e:
                errors.append(f"kokoro: {e}")
            continue
        if not cfg.get(f"{name}_api_key" if name == "fish"
                       else "elevenlabs_api_key"):
            continue
        try:
            if name == "fish":
                mime, chunks = fish_tts_stream(cfg, text, "mp3")
            else:
                mime, chunks = eleven_tts_stream(cfg, text)
            # One voice per reply: peek the first audio chunk BEFORE
            # committing to this engine. Fallback is allowed only if
            # it fails before any audio exists; once a chunk is out,
            # a later stream error just ends this voice — never a
            # second engine repeating the same text.
            iterator = iter(chunks)
            first = next(iterator, None)
            if not first:
                raise RuntimeError(f"{name} returned no audio")
            def _committed(first=first, iterator=iterator, name=name):
                yield first
                try:
                    yield from iterator
                except Exception as e:
                    print(f"[tts] {name} stream ended after audio "
                          f"started; no fallback voice: {e}", flush=True)
            return mime, name, _committed()
        except Exception as e:
            errors.append(f"{name}: {e}")
            print(f"[tts] {name} failed, falling back: {e}", flush=True)
    errors = _tts_missing_notes(cfg, chain) + errors
    print(f"[tts] all engines failed: {'; '.join(errors)}", flush=True)
    raise RuntimeError(_friendly_tts_error(errors, cfg) if errors else
                       "No voice engine available (add a Fish/ElevenLabs key or Kokoro models). Her reply is shown as text.")

def tts(cfg, text):
    """Returns (bytes, mime, engine_used). Same chain as tts_stream."""
    text = sanitize_spoken_text(text)
    if not text:
        raise RuntimeError("Nothing speakable after sanitizing.")
    engine = cfg.get("voice_engine", "auto")
    chain = _tts_chain(engine)
    errors = []
    for name in chain:
        if name == "kokoro":
            try:
                data, mime = kokoro_tts(cfg, text)
                return data, mime, "kokoro"
            except Exception as e:
                errors.append(f"kokoro: {e}")
            continue
        if not cfg.get(f"{name}_api_key" if name == "fish"
                       else "elevenlabs_api_key"):
            continue
        try:
            if name == "fish":
                try:
                    data, mime = fish_tts(cfg, text, "mp3")
                except Exception:
                    data, mime = fish_tts(cfg, text, "wav")
            else:
                data, mime = eleven_tts(cfg, text)
            return data, mime, name
        except Exception as e:
            errors.append(f"{name}: {e}")
            print(f"[tts] {name} failed, falling back: {e}", flush=True)
    errors = _tts_missing_notes(cfg, chain) + errors
    print(f"[tts] all engines failed: {'; '.join(errors)}", flush=True)
    raise RuntimeError(_friendly_tts_error(errors, cfg) if errors else
                       "No voice engine available (add a Fish/ElevenLabs key or Kokoro models). Her reply is shown as text.")

# ---------------- Groq brain + ears ----------------
def groq_chat_stream(cfg, messages):
    """Yields text deltas from Groq chat completions (SSE, keep-alive)."""
    body = {"model": cfg.get("groq_model") or "openai/gpt-oss-20b",
            "messages": messages, "stream": True,
            "temperature": 0.8, "max_tokens": 100, "reasoning_effort": "low"}
    lines = https_post_stream(
        "api.groq.com", "/openai/v1/chat/completions",
        json.dumps(body).encode(),
        {"Authorization": f"Bearer {cfg['groq_api_key']}",
         "Content-Type": "application/json", "User-Agent": _UA}, timeout=60)
    if True:
        for raw in lines:
            line = raw.decode("utf-8", "ignore").strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                continue  # drain to EOF so the pooled conn stays reusable
            try:
                delta = json.loads(payload)["choices"][0]["delta"].get("content", "")
            except Exception:
                continue
            if delta:
                yield delta

MOCK_REPLIES = [
    "[happy][wave] Oh? You're finally here! I was waiting for you.",
    "[relaxed][tilt] Hmm, that's interesting. Tell me more, I'm listening.",
    "[surprised] Wait, really? You never told me that before!",
    "[happy][laugh] Hehe, you always make my day better.",
    "[neutral][think] Add your Groq key in Settings and I'll think for real. Until then, I'm just practising my lines.",
    "[happy][bow] Thank you for spending time with me.",
]

def friendly_api_error(status, data, service="Groq"):
    """One friendly line for chat; raw provider JSON (org ids,
    quota internals) goes to the log only, never the bubble."""
    blob = (data or b"").decode("utf-8", "ignore").lower() \
        if isinstance(data, (bytes, bytearray)) else str(data).lower()
    if status == 429 or "rate limit" in blob or "quota" in blob:
        if "per day" in blob or "rpd" in blob or "requests per day" in blob:
            return (f"{service} daily limit reached — voice "
                    "transcription is resting until it resets. "
                    "Type to me, or use Gemini Live.")
        return f"{service} rate limit — wait a moment and try again."
    if status in (401, 403):
        return (f"{service} key was rejected — re-check it in "
                "Settings.")
    if status >= 500:
        return f"{service} is having trouble — try again shortly."
    return f"{service} error (HTTP {status}) — details in app.log."

def groq_transcribe(cfg, audio_bytes, content_type):
    import uuid
    t0 = time.time()
    boundary = "----avatar" + uuid.uuid4().hex
    ext = "webm" if "webm" in content_type else "ogg" if "ogg" in content_type else \
          "mp4" if "mp4" in content_type else "wav"
    parts = []
    def field(name, value):
        return (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n").encode()
    parts.append(field("model", "whisper-large-v3-turbo"))
    parts.append(field("temperature", "0"))
    parts.append(field("response_format", "verbose_json"))  # segments carry confidence
    parts.append(field("prompt",
        "Ravi speaking English, Hindi, Hinglish: haan, nahi, kya, kaise ho, "
        "theek hai, accha, batao, suno, yaar."))
    parts.append((f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
                  f"filename=\"voice.{ext}\"\r\nContent-Type: {content_type}\r\n\r\n").encode()
                 + audio_bytes + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    status, _h, data = https_post(
        "api.groq.com", "/openai/v1/audio/transcriptions", b"".join(parts),
        {"Authorization": f"Bearer {cfg['groq_api_key']}",
         "Content-Type": f"multipart/form-data; boundary={boundary}",
         "User-Agent": _UA}, timeout=60)
    if status >= 400:
        print(f"[groq] transcribe HTTP {status} "
              f"body={data[:160].decode('utf-8','ignore')!r}",
              flush=True)
        err = RuntimeError(friendly_api_error(status, data, "Groq"))
        err.status = status
        raise err
    print(f"[latency] groq-transcribe {int((time.time()-t0)*1000)}ms "
          f"audio={len(audio_bytes)}B", flush=True)
    j = json.loads(data)
    segs = j.get("segments") or []
    # Worst-segment confidence: client drops low-confidence room-noise
    # transcripts instead of letting her reply to the TV / her own echo.
    no_speech = max((seg.get("no_speech_prob", 0) for seg in segs), default=None)
    avg_logprob = min((seg.get("avg_logprob", 0) for seg in segs), default=None)
    return {"text": (j.get("text") or "").strip(),
            "no_speech_prob": no_speech, "avg_logprob": avg_logprob}

# ---------------- PC control (ALLOWLIST ONLY, no shell) ----------------
# Safety: allowlisted actions, https-only URLs, no terminal/shell typing,
# no shutdown/delete/payment, messages send only when explicitly told.
# Typing is plain-text + length-capped. Every attempt is logged (text redacted).
IS_WINDOWS = sys.platform == "win32"
DRY_RUN = os.environ.get("ARIA_DRY_RUN") == "1" or not IS_WINDOWS
APP_ALLOWLIST = {  # name -> (executable candidates, startfile target or None)
    "notepad": (["notepad.exe"], None),
    "calculator": (["calc.exe"], None),
    "explorer": (["explorer.exe"], None),
    "chrome": (["chrome.exe",
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"], None),
    "edge": (["msedge.exe",
              r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"], None),
    "spotify": (["spotify.exe",
                 os.path.expandvars(r"%APPDATA%\Spotify\Spotify.exe")], None),
    "vscode": (["code.cmd", "code.exe",
                os.path.expandvars(r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe")], None),
    "paint": (["mspaint.exe"], None),
    "settings": ([], "ms-settings:"),
    "taskmanager": (["taskmgr.exe"], None),
}
APP_ALIASES = {"code": "vscode", "vs code": "vscode", "calc": "calculator",
               "file explorer": "explorer", "files": "explorer",
               "task manager": "taskmanager", "google chrome": "chrome",
               "microsoft edge": "edge", "windows settings": "settings"}
# close_app (morning15): exact exe names only. Explorer/settings are
# deliberately NOT closable — killing explorer.exe takes the taskbar/
# desktop shell with it. Calculator on Win11 is CalculatorApp.exe
# (calc.exe is just a launcher stub).
APP_CLOSE_EXES = {
    "spotify": ["spotify.exe"],
    "chrome": ["chrome.exe"],
    "edge": ["msedge.exe"],
    "notepad": ["notepad.exe"],
    "calculator": ["calculatorapp.exe", "calc.exe"],
    "vscode": ["code.exe"],
    "paint": ["mspaint.exe"],
    "taskmanager": ["taskmgr.exe"],
}
APP_DISPLAY = {"spotify": "Spotify", "chrome": "Chrome", "edge": "Edge",
               "notepad": "Notepad", "calculator": "Calculator",
               "vscode": "VS Code", "paint": "Paint",
               "taskmanager": "Task Manager", "explorer": "File Explorer",
               "settings": "Settings"}
VK = {"volume_up": 0xAF, "volume_down": 0xAE, "volume_mute": 0xAD,
      "media_playpause": 0xB3, "media_next": 0xB0, "media_prev": 0xB1}
MUSIC_ACTIONS = {"play_music", "pause_music", "next_song", "prev_song"}
ACTION_ALIASES = {"media_playpause": "play_music", "media_next": "next_song",
                  "media_prev": "prev_song"}
NO_ARG_ACTIONS = set(VK) | MUSIC_ACTIONS | {"screenshot", "lock_pc", "show_desktop"}
# Music toggle guard (Ravi 2026-12-25): keyword fallback + brain tag fired
# play_music 1s apart -> media-key toggle played then paused. Server is the
# single choke point: same music action within 3s runs once; assumed
# playing/paused state makes play/pause idempotent instead of toggling.
_music_lock = threading.Lock()
_music_state = {"assumed": None, "since": 0.0, "last": {}}  # assumed: playing|paused|None
_MUSIC_DEDUPE_SECONDS = 3.0
_MUSIC_STATE_TTL = 300.0  # assumption expires; manual Spotify use may drift

def _music_gate(action):
    """Return (allowed, note). Dedupe only (morning38): the gate must
    NOT record assumed playing/paused before the action runs — a
    failed/unverified play used to leave assumed='playing' behind and
    later logic trusted it. Assumed state is set ONLY from a verified
    player snapshot (_music_note_verified)."""
    now = time.monotonic()
    with _music_lock:
        last = _music_state["last"].get(action, 0.0)
        if now - last < _MUSIC_DEDUPE_SECONDS:
            return False, f"deduped: {action} already ran {now-last:.1f}s ago"
        if _music_state["assumed"] and \
                now - _music_state["since"] > _MUSIC_STATE_TTL:
            _music_state["assumed"] = None
        _music_state["last"][action] = now
        # Opposite command re-arms: play->stop->play within 3s is legit,
        # only same-action repeats (keyword+brain double-fire) dedupe.
        for other in ("play_music", "pause_music"):
            if other != action:
                _music_state["last"].pop(other, None)
        return True, ""

def _music_note_verified(state):
    """Record playing/paused ONLY after strict player verification."""
    if state not in ("playing", "paused", None):
        return
    with _music_lock:
        _music_state.update(assumed=state, since=time.monotonic())

def _music_reset_assumption():
    _music_note_verified(None)
ARG_ACTIONS = {"open_app", "close_app", "open_url", "youtube_search",
               "google_search", "type_text", "open_and_type",
               "open_app_any", "whatsapp_chat", "whatsapp_message",
               "whatsapp_open_first_chat", "whatsapp_draft_current",
               "press_shortcut", "scroll", "click_rel", "open_file",
               "spotify_search", "spotify_search_play",
               "spotify_play_top", "spotify_resume", "click_text", "click_xy", "press_key",
               "youtube_history",
               "youtube_play", "navigate_url", "play_history_video",
               "goto_screen", "browser_tab"}
NO_ARG_ACTIONS = NO_ARG_ACTIONS | {"send_draft"}
# Duplicate-execution guard (morning20): the client keyword path, the
# server keyword path and a brain tag can all fire the SAME typing
# action for one utterance. Two concurrent type runs interleaved
# (paste + clipboard-restore racing the second paste) and produced
# garbled text ("I am goodI   oood"). Identical type/youtube/whatsapp
# actions within the window run exactly once, whoever asks second.
_DEDUPE_ACTIONS = {"type_text", "open_and_type", "youtube_play",
                   "whatsapp_message", "whatsapp_draft_current",
                   "spotify_search", "spotify_search_play",
                   "spotify_play_top", "spotify_resume"}
_DEDUPE_SECONDS = 4.0
_recent_actions = {}
_recent_lock = threading.Lock()
def _action_deduped(name, arg):
    """True if identical (name, arg) already ran within the window;
    records this run otherwise."""
    if name not in _DEDUPE_ACTIONS:
        return False
    now = time.monotonic()
    with _recent_lock:
        last = _recent_actions.get((name, arg), 0.0)
        if now - last < _DEDUPE_SECONDS:
            return True
        _recent_actions[(name, arg)] = now
        # prune stale entries so the dict stays tiny
        for k in [k for k, v in _recent_actions.items()
                  if now - v >= _DEDUPE_SECONDS]:
            del _recent_actions[k]
        return False

# --- Command context chain (morning21; provenance morning38) ---
# Ravi: "open YouTube" then "go to history" went quiet / opened a new
# tab; "play the last video in my history" did nothing. Follow-ups
# must resolve against the last app/site/page she acted on.
# morning38 provenance: queries are PER-APP (queries={"spotify":...,
# "youtube":...}). A YouTube search query must never become the
# Spotify query for "resume/play the song" (and vice versa) — the old
# single last_query leaked across apps. last_query/last_track remain
# as mirrors of the CURRENT app's query for back-compat, and every
# context carries provenance: which app a query belongs to and
# whether app identity came from a verified action or the foreground.
_ctx_lock = threading.Lock()
_ctx = {"last_app": "", "last_site": "", "last_url": "",
        "last_action": "", "last_query": "", "last_track": "",
        "queries": {}, "query_app": "", "provenance": "",
        "page": "", "at": 0.0}
def _ctx_get():
    with _ctx_lock:
        out = dict(_ctx)
        out["queries"] = dict(_ctx.get("queries") or {})
        return out
def _ctx_set(**kw):
    with _ctx_lock:
        if "queries" in kw:
            kw["queries"] = dict(kw["queries"] or {})
        elif "last_query" in kw or "last_track" in kw:
            # Legacy/test resets set last_query directly: rebuild the
            # per-app map from exactly those fields so a stale query
            # from a previous app/test cannot survive the reset.
            queries = {}
            if kw.get("last_track"):
                queries["spotify"] = kw["last_track"]
            q = (kw.get("last_query") or "").strip()
            app = kw.get("last_app", _ctx.get("last_app", ""))
            site = kw.get("last_site", _ctx.get("last_site", ""))
            owner = ("spotify" if app == "spotify" else
                     "youtube" if site == "youtube" else
                     "google" if site == "google" else
                     "whatsapp" if app == "whatsapp" else "")
            if q and owner:
                queries[owner] = q
            kw["queries"] = queries
            kw.setdefault("query_app", owner)
        _ctx.update(kw); _ctx["at"] = time.monotonic()
def _site_of_url(url):
    # Structured host match (morning38): "notyoutube.com" /
    # "youtube.com.evil.example" are NOT youtube.
    host = urllib.parse.urlparse(
        url if "://" in (url or "") else "https://" + (url or "")
    ).netloc.lower().split("@")[-1].split(":")[0]
    for site in ("youtube", "google", "instagram", "github", "gmail",
                 "whatsapp"):
        if host == site + ".com" or host.endswith("." + site + ".com") \
                or (site == "whatsapp" and host == "web.whatsapp.com"):
            return site
    return host[4:] if host.startswith("www.") else host.split(".")[0] \
        if host else ""
def _norm_app_name(name):
    """'Spotify app' / 'WhatsApp application' -> canonical app key."""
    clean = re.sub(r"\s+", " ", (name or "").strip().lower())
    clean = re.sub(r"\s+(?:app|application)$", "", clean).strip()
    clean = re.sub(r"^(?:my|the|a|an)\s+", "", clean).strip()
    return APP_ALIASES.get(clean, clean)

def _ctx_queries(ctx):
    """Per-app query map inferred from a (possibly legacy/test) ctx.
    Legacy inference is provenance-safe: last_track is Spotify's,
    last_query belongs to the ctx's own app/site only — never to a
    different app the follow-up happens to target."""
    ctx = ctx or {}
    queries = dict(ctx.get("queries") or {})
    if ctx.get("last_track"):
        queries["spotify"] = ctx["last_track"]
    q = (ctx.get("last_query") or "").strip()
    if q:
        owner = ctx.get("query_app") or ""
        if not owner:
            if ctx.get("last_app") == "spotify":
                owner = "spotify"
            elif ctx.get("last_site") == "youtube":
                owner = "youtube"
            elif ctx.get("last_site") == "google":
                owner = "google"
            elif ctx.get("last_app") == "whatsapp":
                owner = "whatsapp"
            elif str(ctx.get("last_action") or "").startswith("spotify"):
                owner = "spotify"
            elif str(ctx.get("last_action") or "").startswith("youtube"):
                owner = "youtube"
        if owner:
            queries[owner] = q
    return queries

def _ctx_query(ctx, app):
    """The remembered query FOR THIS APP only ('' if none)."""
    return (_ctx_queries(ctx).get(app) or "").strip()

def _ctx_current_key(ctx):
    if (ctx or {}).get("last_site") == "youtube":
        return "youtube"
    if (ctx or {}).get("last_site") == "google":
        return "google"
    return (ctx or {}).get("last_app") or ""

def _ctx_mirror(ctx):
    """last_query mirrors the current app's own query only."""
    ctx = dict(ctx or {})
    ctx["queries"] = _ctx_queries(ctx)
    key = _ctx_current_key(ctx)
    ctx["query_app"] = key
    ctx["last_query"] = ctx["queries"].get(key, "") if key else ""
    ctx["last_track"] = ctx["queries"].get("spotify", "")
    return ctx

def _ctx_update(name, arg, url=None, provenance="verified_action"):
    """Record context after a successful (or dry-run) action.

    morning29: last_app is the VERIFIED foreground app. Opening a
    desktop app clears the stale browser site/page/url, so a bare
    follow-up ("search Darshan Raval") resolves in Spotify/WhatsApp,
    never in the YouTube tab that happened to be open before. This is
    only called on ok=True, and open_app/open_app_any now return ok
    only after the app window is verified foreground.
    morning38: per-app queries survive app switches (returning to
    Spotify restores ITS query) but never leak into another app."""
    arg = arg or ""
    clean = arg[:-7] if arg.endswith("|newtab") else arg
    cur = _ctx_mirror(_ctx_get())
    queries = dict(cur["queries"])
    def put(app, site, page, last_url="", query_key=None,
            query=None, clear_query=False):
        if query_key is not None:
            if clear_query:
                queries.pop(query_key, None)
            elif query:
                queries[query_key] = query
        nxt = {"last_app": app, "last_site": site, "last_url": last_url,
               "page": page, "queries": queries, "last_query": "",
               "last_track": "", "query_app": "",
               "provenance": provenance, "last_action": name}
        nxt = _ctx_mirror({**cur, **nxt})
        _ctx_set(**{k: nxt[k] for k in (
            "last_app", "last_site", "last_url", "page", "queries",
            "query_app", "last_query", "last_track", "provenance",
            "last_action")})
    if name in ("open_app", "open_app_any"):
        app = _norm_app_name(clean)
        app = "browser" if app in ("chrome", "edge") else app
        put(app, "", "")
    elif name == "close_app":
        app = _norm_app_name(clean)
        if cur.get("last_app") == app or \
                (app in ("chrome", "edge") and
                 cur.get("last_app") == "browser"):
            put("", "", "", query_key=app if app != "browser" else None,
                clear_query=app != "browser")
        else:
            _ctx_set(last_action=name)
    elif name in ("open_url", "navigate_url"):
        u = url or clean
        site = _site_of_url(u)
        # Navigating home/a site root clears THAT site's search
        # query; other apps' queries are untouched.
        _host, _path, _q = _url_parts(u)
        _page = ("home" if _path == "/" else
                 "history" if _path == "/feed/history" else
                 "search" if _path in ("/results", "/search") else
                 "watch" if _path == "/watch" else
                 _path.strip("/").split("/")[0] or "home")
        put("browser", site, _page, u,
            query_key=site if site in ("youtube", "google") else None,
            clear_query=site in ("youtube", "google"))
    elif name in ("youtube_search", "youtube_play"):
        put("browser", "youtube", "search",
            "https://www.youtube.com/results?search_query="
            + urllib.parse.quote_plus(clean[:200]),
            query_key="youtube", query=clean)
    elif name == "google_search":
        put("browser", "google", "search",
            query_key="google", query=clean)
    elif name == "youtube_history":
        put("browser", "youtube", "history",
            "https://www.youtube.com/feed/history")
    elif name == "play_history_video":
        put("browser", "youtube", "watch", cur.get("last_url", ""))
    elif name in ("spotify_search", "spotify_search_play",
                  "spotify_play_top", "spotify_resume"):
        put("spotify", "", "search", query_key="spotify",
            query=clean or queries.get("spotify", ""))
    elif name == "goto_screen":
        tgt, _, hint = clean.partition("|")
        app = _norm_app_name(hint) if hint else cur.get("last_app", "")
        put(app, cur.get("last_site", "") if app == "browser" else "",
            _norm_label(tgt), cur.get("last_url", "")
            if app == "browser" else "")
    elif name in ("whatsapp_chat", "whatsapp_message", "send_draft",
                  "whatsapp_open_first_chat",
                  "whatsapp_draft_current"):
        contact = clean.split("|")[0] if name in (
            "whatsapp_chat", "whatsapp_message") else ""
        put("whatsapp", "", "chat", query_key="whatsapp",
            query=contact or queries.get("whatsapp", ""))
    elif name == "browser_tab":
        put("browser", "", "new_tab" if clean.startswith("new") else cur.get("page", ""), "" if clean.startswith("new") else cur.get("last_url", ""))
    elif name in MUSIC_ACTIONS:
        # A media key does not move foreground context (pause while
        # watching YouTube must not make the next search Spotify).
        _ctx_set(last_action=name)
    else:
        _ctx_set(last_action=name)

def _title_is_youtube(title):
    """Structured YouTube title identity: '... - YouTube' or bare
    'YouTube' — a search/article title merely MENTIONING youtube
    is not YouTube context (morning38)."""
    t = (title or "").strip().lower()
    return t == "youtube" or t.endswith(" - youtube") or \
        t.endswith(" | youtube")

def _foreground_identity():
    """(app, site, page) of the actual foreground window, or
    (None, '', '') for Aria herself / unknown. Actual foreground
    beats stale session context when Ravi clicked an app himself.
    Identity is exe-first; titles must match exactly-ish, never a
    substring (a page titled 'WhatsApp tricks' is not WhatsApp)."""
    try:
        _hwnd, _pid, title, exe = _foreground()
    except Exception:
        return None, "", ""
    title_l, exe_l = (title or "").strip().lower(), (exe or "").lower()
    if not exe_l and not title_l:
        return None, "", ""
    if exe_l in ("aria-tauri.exe", "aria-server.exe", "aria.exe",
                 "msedgewebview2.exe") or title_l == "aria":
        return None, "", ""
    if exe_l == "spotify.exe" or title_l in ("spotify",
                                             "spotify premium"):
        return "spotify", "", "search"
    if exe_l == "whatsapp.exe" or title_l == "whatsapp":
        return "whatsapp", "", "chat"
    if exe_l in ("chrome.exe", "msedge.exe"):
        if _title_is_youtube(title):
            page = ("history" if title_l.startswith("watch history")
                    else "home" if title_l == "youtube" else "watch")
            return "browser", "youtube", page
        if title_l == "whatsapp":
            return "whatsapp", "", "chat"
        return "browser", "", ""
    known = {"notepad.exe": "notepad", "calculatorapp.exe": "calculator",
             "calc.exe": "calculator", "code.exe": "vscode",
             "mspaint.exe": "paint", "taskmgr.exe": "taskmanager",
             "explorer.exe": "explorer",
             "systemsettings.exe": "settings"}
    if exe_l in known:
        return known[exe_l], "", ""
    return None, "", ""

def _effective_ctx(ctx=None):
    """Session context, corrected by the real foreground app when no
    explicit ctx was passed (tests pass ctx and are trusted for app
    identity, but per-app query provenance is always enforced).
    Aria foreground keeps session context — she is the speaker, not
    the target app."""
    out = _ctx_mirror(dict(ctx) if ctx is not None else _ctx_get())
    if ctx is None and out.get("at") and \
            time.monotonic() - out["at"] > 600:
        # Stale context (10+ min) must not hijack follow-ups.
        out.update(last_app="", last_site="", last_url="",
                   last_query="", page="", queries={},
                   query_app="", last_track="")
    if ctx is None and IS_WINDOWS and not DRY_RUN:
        app, site, page = _foreground_identity()
        if app:
            out.update(last_app=app, last_site=site, page=page,
                       provenance="foreground")
            if app != "browser":
                out.update(last_url="")
            out = _ctx_mirror(out)
    return out

def _log_action(name, arg, ok, note):
    from datetime import datetime
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(DATA_DIR / "actions.log", "a", encoding="utf-8") as f:
            f.write(f"{datetime.now().isoformat(timespec='seconds')} "
                    f"{name}:{arg or ''} ok={ok} {note}\n")
    except Exception:
        pass

# ---------------- Win32 ctypes (64-bit safe) ----------------
# Every handle/pointer-returning call MUST declare restype/argtypes.
# Without them ctypes assumes C int (32-bit): a 64-bit clipboard/window
# handle gets truncated/sign-extended (0xFFFF...), and the next call
# (GlobalLock/wstring_at) access-violates — the morning18 typing crash
# "access violation reading 0xFFFFFFFBD6B9640". _win32() is the ONLY
# way server code may reach user32/kernel32/gdi32.
import ctypes as _ctypes
class _MOUSEINPUT(_ctypes.Structure):
    _fields_ = [("dx", _ctypes.c_int32), ("dy", _ctypes.c_int32),
                ("mouseData", _ctypes.c_uint32),
                ("dwFlags", _ctypes.c_uint32), ("time", _ctypes.c_uint32),
                ("dwExtraInfo", _ctypes.c_size_t)]  # ULONG_PTR
class _KEYBDINPUT(_ctypes.Structure):
    _fields_ = [("wVk", _ctypes.c_ushort), ("wScan", _ctypes.c_ushort),
                ("dwFlags", _ctypes.c_uint32), ("time", _ctypes.c_uint32),
                ("dwExtraInfo", _ctypes.c_size_t)]  # ULONG_PTR
class _HARDWAREINPUT(_ctypes.Structure):
    _fields_ = [("uMsg", _ctypes.c_uint32),
                ("wParamL", _ctypes.c_ushort),
                ("wParamH", _ctypes.c_ushort)]
class _INPUT_UNION(_ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT),
                ("hi", _HARDWAREINPUT)]
class _INPUT(_ctypes.Structure):
    # x64: type DWORD + 4 pad + 32-byte union = 40 bytes total.
    _fields_ = [("type", _ctypes.c_uint32), ("u", _INPUT_UNION)]
_win32_cache = None
def _win32():
    """(user32, kernel32, gdi32) with full 64-bit signatures, cached."""
    global _win32_cache
    if _win32_cache is not None:
        return _win32_cache
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    HWND = HANDLE = HDC = HBITMAP = HGLOBAL = ctypes.c_void_p
    WPARAM, LPARAM = ctypes.c_size_t, ctypes.c_ssize_t
    BOOL, DWORD, UINT = wintypes.BOOL, wintypes.DWORD, wintypes.UINT
    LONG, INT, BYTE = ctypes.c_long, ctypes.c_int, ctypes.c_ubyte
    sig = [
        (user32.SendInput, UINT, [UINT, ctypes.POINTER(_INPUT), INT]),
        (user32.keybd_event, None, [BYTE, BYTE, DWORD, ctypes.c_size_t]),
        (user32.mouse_event, None,
         [DWORD, DWORD, DWORD, DWORD, ctypes.c_size_t]),
        (user32.EnumWindows, BOOL,
         [ctypes.WINFUNCTYPE(BOOL, HWND, LPARAM), LPARAM]),
        (user32.GetForegroundWindow, HWND, []),
        (user32.IsWindowVisible, BOOL, [HWND]),
        (user32.IsIconic, BOOL, [HWND]),
        (user32.BringWindowToTop, BOOL, [HWND]),
        (user32.SetForegroundWindow, BOOL, [HWND]),
        (user32.SetFocus, HWND, [HWND]),
        (user32.ShowWindow, BOOL, [HWND, INT]),
        (user32.GetWindowTextLengthW, INT, [HWND]),
        (user32.GetWindowTextW, INT, [HWND, wintypes.LPWSTR, INT]),
        (user32.GetWindowThreadProcessId, DWORD,
         [HWND, ctypes.POINTER(DWORD)]),
        (user32.PostMessageW, BOOL, [HWND, UINT, WPARAM, LPARAM]),
        (user32.AttachThreadInput, BOOL, [DWORD, DWORD, BOOL]),
        (user32.GetWindowRect, BOOL, [HWND, ctypes.POINTER(wintypes.RECT)]),
        (user32.GetCursorPos, BOOL, [ctypes.POINTER(wintypes.POINT)]),
        (user32.SetCursorPos, BOOL, [INT, INT]),
        (user32.GetSystemMetrics, INT, [INT]),
        (user32.GetDC, HDC, [HWND]),
        (user32.ReleaseDC, INT, [HWND, HDC]),
        (user32.LockWorkStation, BOOL, []),
        (user32.OpenClipboard, BOOL, [HWND]),
        (user32.CloseClipboard, BOOL, []),
        (user32.EmptyClipboard, BOOL, []),
        (user32.EnumClipboardFormats, UINT, [UINT]),
        (user32.GetClipboardData, HANDLE, [UINT]),
        (user32.SetClipboardData, HANDLE, [UINT, HANDLE]),
        (k32.CreateToolhelp32Snapshot, HANDLE, [DWORD, DWORD]),
        (k32.Process32FirstW, BOOL, [HANDLE, ctypes.c_void_p]),
        (k32.Process32NextW, BOOL, [HANDLE, ctypes.c_void_p]),
        (k32.OpenProcess, HANDLE, [DWORD, BOOL, DWORD]),
        (k32.TerminateProcess, BOOL, [HANDLE, UINT]),
        (k32.CloseHandle, BOOL, [HANDLE]),
        (k32.GetCurrentThreadId, DWORD, []),
        (k32.QueryFullProcessImageNameW, BOOL,
         [HANDLE, DWORD, wintypes.LPWSTR, ctypes.POINTER(DWORD)]),
        (k32.GlobalAlloc, HGLOBAL, [UINT, ctypes.c_size_t]),
        (k32.GlobalLock, ctypes.c_void_p, [HGLOBAL]),
        (k32.GlobalUnlock, BOOL, [HGLOBAL]),
        (k32.GlobalFree, HGLOBAL, [HGLOBAL]),
        (gdi32.CreateCompatibleDC, HDC, [HDC]),
        (gdi32.CreateCompatibleBitmap, HBITMAP, [HDC, INT, INT]),
        (gdi32.SelectObject, HANDLE, [HDC, HANDLE]),
        (gdi32.BitBlt, BOOL,
         [HDC, INT, INT, INT, INT, HDC, INT, INT, DWORD]),
        (gdi32.GetDIBits, INT,
         [HDC, HBITMAP, UINT, UINT, ctypes.c_void_p, ctypes.c_void_p, UINT]),
        (gdi32.DeleteObject, BOOL, [HANDLE]),
        (gdi32.DeleteDC, BOOL, [HDC]),
    ]
    for fn, restype, argtypes in sig:
        fn.restype = restype
        fn.argtypes = argtypes
    _win32_cache = (user32, k32, gdi32)
    return _win32_cache

def _send_input_keyboard(w_vk, w_scan, flags):
    """One SendInput keyboard event; raises if Windows rejects it."""
    import ctypes
    user32, _k32, _gdi32 = _win32()
    inp = _INPUT(1, _INPUT_UNION(ki=_KEYBDINPUT(w_vk, w_scan, flags, 0, 0)))
    sent = user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
    if sent != 1:
        raise OSError(ctypes.get_last_error(),
                      "SendInput failed (input blocked?)")

def _send_vk(vk):
    """Press+release a virtual key via SendInput (Windows only)."""
    for flags in (0, 0x0002):
        _send_input_keyboard(vk, 0, flags)

def _win_d():
    import ctypes
    VK_LWIN, KEYEVENTF_KEYUP = 0x5B, 0x0002
    for vk, flags in ((VK_LWIN, 0), (0x44, 0), (0x44, KEYEVENTF_KEYUP),
                      (VK_LWIN, KEYEVENTF_KEYUP)):
        # reuse _send_vk internals via keybd_event for held-key combo
        _win32()[0].keybd_event(vk, 0, flags, 0)

def _screenshot():
    import struct
    from datetime import datetime
    """Full-screen BMP via GDI BitBlt (no shell, no extra deps)."""
    import ctypes
    user32, _k32, gdi32 = _win32()
    SM_CXSCREEN, SM_CYSCREEN = 0, 1
    w = user32.GetSystemMetrics(SM_CXSCREEN)
    h = user32.GetSystemMetrics(SM_CYSCREEN)
    hdc_screen = user32.GetDC(0)
    hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
    hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, w, h)
    gdi32.SelectObject(hdc_mem, hbmp)
    SRCCOPY = 0x00CC0020
    gdi32.BitBlt(hdc_mem, 0, 0, w, h, hdc_screen, 0, 0, SRCCOPY)
    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_long),
                    ("biHeight", ctypes.c_long), ("biPlanes", ctypes.c_ushort),
                    ("biBitCount", ctypes.c_ushort),
                    ("biCompression", ctypes.c_uint32),
                    ("biSizeImage", ctypes.c_uint32),
                    ("biXPelsPerMeter", ctypes.c_long),
                    ("biYPelsPerMeter", ctypes.c_long),
                    ("biClrUsed", ctypes.c_uint32),
                    ("biClrImportant", ctypes.c_uint32)]
    bmi = BITMAPINFOHEADER()
    bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.biWidth, bmi.biHeight = w, -h  # top-down
    bmi.biPlanes, bmi.biBitCount = 1, 32
    buf = ctypes.create_string_buffer(w * h * 4)
    gdi32.GetDIBits(hdc_mem, hbmp, 0, h, buf, ctypes.byref(bmi), 0)
    gdi32.DeleteObject(hbmp); gdi32.DeleteDC(hdc_mem)
    user32.ReleaseDC(0, hdc_screen)
    out_dir = Path.home() / "Pictures" / "Aria"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"screenshot-{datetime.now():%Y%m%d-%H%M%S}.bmp"
    header_size = 14 + ctypes.sizeof(BITMAPINFOHEADER)
    with open(path, "wb") as f:
        f.write(b"BM" + struct.pack("<IHHI", header_size + len(buf), 0, 0, header_size))
        f.write(bytes(bmi)); f.write(buf.raw)
    return str(path)


def _running_pids(exe_names):
    """{pid: exe_name_lower} for exact exe names (Toolhelp snapshot,
    no shell). Empty on non-Windows / snapshot failure."""
    if not IS_WINDOWS:
        return {}
    wanted = {e.lower() for e in exe_names}
    try:
        import ctypes
        from ctypes import wintypes
        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                        ("th32ProcessID", wintypes.DWORD),
                        ("th32DefaultHeapID", ctypes.c_size_t),
                        ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                        ("th32ParentProcessID", wintypes.DWORD),
                        ("pcPriClassBase", ctypes.c_int32), ("dwFlags", wintypes.DWORD),
                        ("szExeFile", ctypes.c_wchar * 260)]
        _user32, k32, _gdi32 = _win32()
        snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
        if not snap or snap == ctypes.c_void_p(-1).value:
            return {}
        found = {}
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                exe = entry.szExeFile.lower()
                if exe in wanted:
                    found[entry.th32ProcessID] = exe
                ok = k32.Process32NextW(snap, ctypes.byref(entry))
            return found
        finally:
            k32.CloseHandle(snap)
    except Exception:
        return {}

def _spotify_running():
    """True if Spotify.exe is running (Toolhelp snapshot, no shell)."""
    return bool(_running_pids(["spotify.exe"]))

def _close_app(app):
    """Gracefully close an allowlisted app: WM_CLOSE to its top-level
    windows first (lets it save/prompt), wait, then terminate ONLY
    processes whose exe name exactly matches the allowlist entry.
    Never shell, never arbitrary processes, never our own pid.
    Returns (ok, note)."""
    display = APP_DISPLAY.get(app, app)
    exes = APP_CLOSE_EXES[app]
    pids = _running_pids(exes)
    if not pids:
        return True, f"{display} wasn't running"
    import ctypes
    from ctypes import wintypes
    user32, k32, _gdi32 = _win32()
    WM_CLOSE = 0x0010
    posted = []
    EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _enum(hwnd, _lparam):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids:
            title_len = user32.GetWindowTextLengthW(hwnd)
            if user32.IsWindowVisible(hwnd) or title_len > 0:
                if user32.PostMessageW(hwnd, WM_CLOSE, 0, 0):
                    posted.append(hwnd)
        return True
    try:
        user32.EnumWindows(EnumProc(_enum), 0)
    except Exception:
        pass
    # Grace period: app may show a save prompt — don't force-kill fast.
    deadline = time.monotonic() + 2.5
    while time.monotonic() < deadline:
        if not _running_pids(exes):
            return True, "Closed"
        time.sleep(0.15)
    # Never force-kill: a save prompt may be waiting (data loss).
    return False, (f"{display} is still open — it may be asking to "
                   f"save. I won't force-close it.")

def _open_spotify():
    """Open/focus Spotify via its URI scheme, exe fallback. No shell."""
    try:
        os.startfile("spotify:")
        return True
    except Exception:
        pass
    import shutil
    candidates, _ = APP_ALLOWLIST["spotify"]
    exe = next((c for c in candidates if shutil.which(c) or Path(c).exists()), None)
    if not exe:
        return False
    subprocess.Popen([exe], shell=False, close_fds=True)
    return True

def _music_sequence(action):
    """Background: ensure Spotify is up, let its media session register,
    THEN send the media key. A lone VK_MEDIA_PLAY_PAUSE does nothing when
    Spotify was just opened / has no active session yet (Ravi's bug)."""
    try:
        if action in ("play_music", "next_song", "prev_song"):
            was_running = _spotify_running()
            if not _open_spotify():
                _log_action(action, "", False, "Spotify not found on this PC")
                return
            if not was_running:
                for _ in range(40):  # wait up to ~4s for the process
                    if _spotify_running():
                        break
                    time.sleep(0.1)
                time.sleep(1.5)  # let the media session/queue restore
            else:
                time.sleep(0.25)  # focus + session wake (faster, Ravi)
        vk = {"play_music": 0xB3, "pause_music": 0xB3,
              "next_song": 0xB0, "prev_song": 0xB1}[action]
        _send_vk(vk)
        _log_action(action, "", True, f"media key sent ({action})")
    except Exception as e:
        _log_action(action, "", False, f"music sequence failed: {e}")

# ---------------- General PC automation (morning18) ----------------
# Typing, any-app launch, WhatsApp, shortcuts, click/scroll, files.
# Safety: plain text only, length cap, no shell/terminal typing, no
# delete/shutdown/payment actions exist, messages SEND only on explicit
# "send" in the command or a later "send it" confirmation (draft first).
TYPE_MAX_CHARS = 2000
TYPE_APPS = {"notepad", "vscode", "chrome", "edge", "paint", "explorer"}
APP_FOCUS_EXES = {**APP_CLOSE_EXES, "explorer": ["explorer.exe"],
                  "settings": ["systemsettings.exe"],
                  "whatsapp": ["whatsapp.exe"]}
TERMINAL_EXES = {"cmd.exe", "powershell.exe", "pwsh.exe", "windowsterminal.exe",
                 "wt.exe", "conhost.exe", "bash.exe", "mintty.exe",
                 "1password.exe", "keepass.exe", "bitwarden.exe"}
BLOCKED_LAUNCH = {"cmd", "command prompt", "powershell", "windows powershell",
                  "terminal", "windows terminal", "registry editor", "regedit",
                  "run", "windows script host", "wscript", "cscript"}
BLOCKED_FILE_EXTS = {".exe", ".bat", ".cmd", ".ps1", ".scr", ".msi", ".reg",
                     ".vbs", ".js", ".jar", ".com", ".pif", ".lnk"}
SHORTCUTS = {  # named keyboard shortcuts only (no arbitrary key combos)
    "copy": (0x11, 0x43), "paste": (0x11, 0x56), "cut": (0x11, 0x58),
    "select_all": (0x11, 0x41), "undo": (0x11, 0x5A), "redo": (0x11, 0x59),
    "save": (0x11, 0x53), "find": (0x11, 0x46), "new_tab": (0x11, 0x54),
    "close_tab": (0x11, 0x57), "refresh": (0x11, 0x52),
    "next_tab": (0x11, 0x09), "prev_tab": (0x11, 0x10, 0x09),
    "reopen_tab": (0x11, 0x10, 0x54),
    "address_bar": (0x11, 0x4C), "bold": (0x11, 0x42),
    "back": (0x12, 0x25), "forward": (0x12, 0x27),  # Alt+Left/Right
    "history": (0x11, 0x48),  # Ctrl+H browser history
    "italic": (0x11, 0x49), "print": (0x11, 0x50),
    "enter": (0x0D,), "escape": (0x1B,), "tab": (0x09,),
    "backspace": (0x08,), "delete_key": (0x2E,),
    "page_down": (0x22,), "page_up": (0x21,), "home": (0x24,), "end": (0x23,),
    "alt_tab": (0x12, 0x09), "close_window": (0x12, 0x73),  # Alt+F4
    "task_view": (0x5B, 0x09), "minimize_window": (0x5B, 0x28),
    "maximize_window": (0x5B, 0x26), "snap_left": (0x5B, 0x25),
    "snap_right": (0x5B, 0x27),
}
_pending_draft = {"app": None, "contact": "", "header": "",
                  "text_hash": "", "text_len": 0, "at": 0.0}

def _clean_type_text(text):
    """Plain text only: strip control chars (keep newline/tab), cap."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(c for c in text if c in "\n\t" or ord(c) >= 32)
    return text[:TYPE_MAX_CHARS]

def _window_list():
    """[(hwnd, pid, title)] visible top-level windows. Windows only."""
    if not IS_WINDOWS:
        return []
    import ctypes
    from ctypes import wintypes
    user32, _k32, _gdi32 = _win32()
    out = []
    EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _enum(hwnd, _l):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n > 0:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                out.append((hwnd, pid.value, buf.value))
        return True
    try:
        user32.EnumWindows(EnumProc(_enum), 0)
    except Exception:
        pass
    return out

def _foreground():
    """(hwnd, pid, title, exe_lower) of the foreground window."""
    if not IS_WINDOWS:
        return (0, 0, "", "")
    import ctypes
    from ctypes import wintypes
    user32, _k32, _gdi32 = _win32()
    hwnd = user32.GetForegroundWindow()
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    exe = ""
    # reverse-map pid -> exe via snapshot of known + terminal names
    known = set(TERMINAL_EXES)
    for v in APP_FOCUS_EXES.values():
        known.update(v)
    known.update({"whatsapp.exe", "applicationframehost.exe",
                  "aria-tauri.exe", "aria-server.exe", "aria.exe",
                  "msedgewebview2.exe", "explorer.exe"})
    exe = _running_pids(list(known)).get(pid.value, "")
    if not exe and pid.value:
        try:  # any app: full process image name (morning26 observer)
            import ctypes as _c
            _u, k32, _g = _win32()
            handle = k32.OpenProcess(0x1000, False, pid.value)
            if handle:
                size = wintypes.DWORD(512)
                path_buf = _c.create_unicode_buffer(512)
                if k32.QueryFullProcessImageNameW(
                        handle, 0, path_buf, _c.byref(size)):
                    exe = Path(path_buf.value).name.lower()
                k32.CloseHandle(handle)
        except Exception:
            pass
    return (hwnd, pid.value, buf.value, exe)

def _focus_hwnd(hwnd, timeout=3.0):
    """Bring hwnd to foreground (AttachThreadInput trick), verify."""
    import ctypes
    user32, k32, _gdi32 = _win32()
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    fg = user32.GetForegroundWindow()
    if fg == hwnd:
        return True
    cur = k32.GetCurrentThreadId()
    fg_thread = user32.GetWindowThreadProcessId(fg, None)
    tgt_thread = user32.GetWindowThreadProcessId(hwnd, None)
    attached = []
    for t in {fg_thread, tgt_thread}:
        if t and t != cur and user32.AttachThreadInput(cur, t, True):
            attached.append(t)
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        user32.SetFocus(hwnd)
    finally:
        for t in attached:
            user32.AttachThreadInput(cur, t, False)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if user32.GetForegroundWindow() == hwnd:
            return True
        time.sleep(0.1)
    return user32.GetForegroundWindow() == hwnd


# --- morning28: never click through Aria herself ---
# Ravi's screenshot: Aria app window foreground covering YouTube
# history, Live chose navigate+click_xy blind, click hit Aria and she
# still claimed "playing it for you". A click is only sent when the
# foreground process is NOT Aria and the point is not inside any Aria
# window rect; otherwise shrink her to overlay, bring the target
# (browser / first other window) foreground, wait, re-verify, and
# REFUSE (no click sent) if she still covers the point/foreground.
ARIA_EXES = {"aria-tauri.exe", "aria-server.exe", "aria.exe",
             "msedgewebview2.exe"}

def _is_aria_identity(title, exe):
    return (exe or "").lower() in ARIA_EXES or \
        (title or "").strip().lower() == "aria"

def _window_rect(hwnd):
    """(left, top, right, bottom) or None. Windows only."""
    if not hwnd or not IS_WINDOWS:
        return None
    try:
        import ctypes
        from ctypes import wintypes
        user32, _k, _g = _win32()
        rect = wintypes.RECT()
        if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return (rect.left, rect.top, rect.right, rect.bottom)
    except Exception:
        pass
    return None

def _aria_window_rects():
    """Rects of Aria's own visible windows (app + overlay)."""
    if not IS_WINDOWS:
        return []
    aria_pids = _running_pids(list(ARIA_EXES))
    rects = []
    for hwnd, pid, title in _window_list():
        if pid in aria_pids or (title or "").strip().lower() == "aria":
            rect = _window_rect(hwnd)
            if rect:
                rects.append(rect)
    return rects

def _point_in_rects(x, y, rects):
    return any(l <= x < r and t <= y < b for l, t, r, b in rects)

def _prepare_click_target(x=None, y=None, reason="click", wait=0.9):
    """(ok, note): safe to click/press now? Shrinks Aria to overlay
    and foregrounds the target first when she is foreground or covers
    the point; refuses when she still does. No-op off Windows/dry-run
    (mocked tests flip DRY_RUN and stub the window probes)."""
    if not IS_WINDOWS or DRY_RUN:
        return True, ""
    hwnd, _pid, title, exe = _foreground()
    covered = x is not None and _point_in_rects(
        x, y, _aria_window_rects())
    if hwnd and not _is_aria_identity(title, exe) and not covered:
        return True, ""
    # Aria foreground and/or covering the point: shrink + refocus.
    # Window switch takes 1.2-1.7s on Ravi's PC; a fixed 0.9s wait
    # clicked under her own window (log: every Spotify point
    # "under Aria"). Poll until she is actually out of the way.
    overlay_show_request(reason)
    deadline = time.monotonic() + max(wait, 3.0)
    while time.monotonic() < deadline:
        time.sleep(0.15)
        hwnd, _pid, title, exe = _foreground()
        covered = x is not None and _point_in_rects(
            x, y, _aria_window_rects())
        if not _is_aria_identity(title, exe) and not covered:
            return True, ""
    target = _agent_target_hwnd()
    if target:
        _focus_hwnd(target)
        time.sleep(0.2)
    hwnd, _pid, title, exe = _foreground()
    if _is_aria_identity(title, exe):
        return False, ("Blocked: Aria's window is still in front, so "
                       "no click was sent (unverified). "
                       "Shrink her to overlay and try again.")
    if x is not None and _point_in_rects(x, y, _aria_window_rects()):
        return False, ("Blocked: that point is under Aria's window, "
                       "so no click was sent (unverified).")
    return True, ""

_UNVERIFIED_TOOLS = {"click_xy", "click_rel", "click_text", "press",
                     "click_element", "screen_look", "click", "wait"}
# morning38 structured verification: a result is verified ONLY when
# its note matches an explicit proof pattern for that action.
# "unverified" is checked FIRST — the old substring bug ("verified"
# in "unverified") let WhatsApp send to an unverified chat and
# YouTube claim Playing from an unverified navigation. A bare
# "Done"/"Opened"/dry-run note proves nothing by itself.
_VERIFIED_PROOFS = {
    "open_app": (r"^Opened$", r"\(verified\b"),
    "open_app_any": (r"^Opened$", r"\(verified\b"),
    "close_app": (r"^Closed\b", r"wasn't running"),
    "spotify_search": (r"\(verified\b", r"^Searching \(verified\)$"),
    "spotify_search_play": (r"^Playing$",),
    "spotify_play_top": (r"^Playing$",),
    "spotify_resume": (r"^Playing$",),
    "play_music": (r"^Playing$",),
    "pause_music": (r"^Music paused$",),
    "next_song": (r"^Next song$",),
    "prev_song": (r"^Previous song$",),
    "youtube_play": (r"^Playing$",),
    "play_history_video": (r"^Playing$",),
    "youtube_history": (r"\(verified\b",),
    "youtube_search": (r"\(verified\b",),
    "google_search": (r"\(verified\b",),
    "navigate_url": (r"\(verified\b",),
    "open_url": (r"\(verified\b",),
    "goto_screen": (r"open \(verified\)$",),
    "whatsapp_chat": (r"^Chat open \(verified",),
    "whatsapp_open_first_chat": (r"\(verified header:",),
    "whatsapp_message": (r"^Sent \(verified", r"^Draft ready \(verified"),
    "whatsapp_draft_current": (r"^Sent \(verified",
                               r"^Draft ready \(verified"),
    "send_draft": (r"^Sent \(verified",),
    "screenshot": (r"^Saved$",),
    "tell_time": (r".",), "tell_date": (r".",),
    # OS key actions: the key was accepted by Windows and the
    # foreground was checked first; there is no state to read back.
    "volume_up": (r"^Volume Up$",),
    "volume_down": (r"^Volume Down$",),
    "volume_mute": (r"^Volume Mute$",),
    "lock_pc": (r"^Locked$",),
    "show_desktop": (r"^Done$",),
    "scroll": (r"^Done$",),
    "press_shortcut": (r"^[A-Z][A-Za-z ]+$",),
    "browser_tab": (r"\(verified\b",),
    "press_key": (r"^[a-z0-9+]+$",),
    "type_text": (r"^Typed$",),
    "open_and_type": (r"^Typed$",),
    "open_file": (r"\(verified\b",),
}
def _note_unverified(note):
    """True when a note explicitly says unverified/not verified.
    Checked before any 'verified' substring, everywhere."""
    n = (note or "").lower()
    return "unverified" in n or "not verified" in n or \
        "couldn't verify" in n or "could not verify" in n or \
        "deduped" in n or "already doing" in n or \
        "duplicate" in n and "suppressed" in n

def _result_verified(name, ok, note):
    """A completion claim needs a VERIFIED tool result: ok, not a
    blind/unverifiable tool, no unverified marker (checked first),
    and an explicit proof pattern for the action. Unknown actions
    and bare 'Done' notes never verify."""
    if not ok or name in _UNVERIFIED_TOOLS:
        return False
    if _note_unverified(note):
        return False
    if "(dry-run)" in (note or ""):
        return False
    proofs = _VERIFIED_PROOFS.get(name)
    if not proofs:
        return False
    return any(re.search(pat, note or "") for pat in proofs)

def _url_parts(url):
    u = (url or "").strip()
    if u and "://" not in u:
        u = "https://" + u
    p = urllib.parse.urlparse(u)
    host = (p.netloc or "").lower().split("@")[-1].split(":")[0]
    return host, (p.path or "/").rstrip("/") or "/", \
        urllib.parse.parse_qs(p.query or "")

def _is_youtube_host(host):
    return host in ("youtube.com", "www.youtube.com",
                    "m.youtube.com", "music.youtube.com")

def _url_matches(url, spec):
    """Structured URL predicate (morning38). spec is a dict
    {host, path, path_prefix, query:{k:v}} or a known string:
    'youtube_home'|'youtube_history'|'youtube_watch'|
    'youtube_search:<q>' or a legacy needle interpreted strictly:
    'youtube.com' means the YouTube HOME page (not any youtube URL —
    history/search/watch used to verify a homepage claim), 'watch'
    means path /watch with a v= id, 'feed/history' the exact history
    path. Plain substrings never match."""
    host, path, query = _url_parts(url)
    if not host:
        return False
    if isinstance(spec, dict):
        want_host = (spec.get("host") or "").lower()
        if want_host and host != want_host and \
                not host.endswith("." + want_host):
            return False
        if spec.get("path") is not None and \
                path != (spec["path"].rstrip("/") or "/"):
            return False
        if spec.get("path_prefix") and \
                not path.startswith(spec["path_prefix"]):
            return False
        for k, v in (spec.get("query") or {}).items():
            if v not in (query.get(k) or []):
                return False
        return True
    spec = str(spec or "")
    if spec in ("youtube_home", "youtube.com", "www.youtube.com",
                "https://www.youtube.com", "https://youtube.com"):
        return _is_youtube_host(host) and path == "/"
    if spec in ("youtube_history", "feed/history",
                "/feed/history"):
        return _is_youtube_host(host) and path == "/feed/history"
    if spec in ("youtube_watch", "watch", "/watch"):
        return _is_youtube_host(host) and path == "/watch" and \
            bool((query.get("v") or [""])[0])
    if spec.startswith("youtube_search:"):
        want = spec.split(":", 1)[1].strip().lower()
        got = ((query.get("search_query") or [""])[0]).strip().lower()
        return _is_youtube_host(host) and path == "/results" and \
            (not want or got == want)
    if spec in ("youtube_search", "results", "/results"):
        return _is_youtube_host(host) and path == "/results"
    # Generic needle: exact host or exact path only.
    needle = spec.strip().lower().strip("/")
    return bool(needle) and (host == needle or
                             host.endswith("." + needle) or
                             path.strip("/") == needle)

def _wait_app_window(app, timeout=6.0):
    """Wait for an allowlisted app's window; return hwnd or 0."""
    exes = APP_FOCUS_EXES.get(app, [])
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        pids = _running_pids(exes)
        picker = 0
        for hwnd, pid, title in _window_list():
            if pid in pids:
                if app == "chrome" and _is_chrome_picker_title(title):
                    picker = picker or hwnd
                    continue
                return hwnd
        if picker and time.monotonic() + 0.2 >= deadline:
            return picker
        time.sleep(0.2)
    return 0

def _launch_allowlisted(app):
    candidates, startfile = APP_ALLOWLIST[app]
    if startfile:
        os.startfile(startfile)
        return True
    import shutil
    exe = next((c for c in candidates if shutil.which(c) or Path(c).exists()), None)
    if not exe:
        return False
    args = _chrome_launch_args() if app == "chrome" else []
    subprocess.Popen([exe] + args, shell=False, close_fds=True)
    return True

# --- morning29: open_app means VERIFIED foreground -----------------
# Screenshot: "Open Spotify app" -> "Opened." while YouTube stayed
# foreground and Aria covered it; the next bare search went to
# YouTube. Launching a process is not opening the app for Ravi:
# shrink Aria to overlay, bring the app window front, and only
# report ok (and only then set session context) when the app is
# verified as the foreground window.
_APP_TITLE_HINTS = {
    "spotify": ("spotify",), "chrome": ("chrome",),
    "edge": ("edge",), "notepad": ("notepad",),
    "calculator": ("calculator",), "vscode": ("visual studio code",),
    "paint": ("paint",), "settings": ("settings",),
    "taskmanager": ("task manager",),
    "explorer": ("file explorer",), "whatsapp": ("whatsapp",)}

def _title_matches_app(app, title):
    """Exact-ish window-title identity (morning38): title equals the
    app name, or ends with ' - <App>' (document - App), or starts
    with '<App> - '. A title merely CONTAINING the app word (a
    browser article 'WhatsApp tricks', Aria's chat mentioning
    Spotify) is not that app."""
    title_l = re.sub(r"\s+", " ", (title or "").strip().lower())
    if not title_l:
        return False
    for hint in _APP_TITLE_HINTS.get(app, (app,)):
        if title_l == hint or title_l.endswith(" - " + hint) or \
                title_l.startswith(hint + " - ") or \
                title_l.startswith(hint + " | "):
            return True
    return False

def _app_identity_matches(app, title, exe):
    app = _norm_app_name(app)
    exe_l = (exe or "").lower()
    if _is_aria_identity(title, exe):
        return False
    if exe_l and exe_l in APP_FOCUS_EXES.get(app, []):
        return True
    if exe_l in ("chrome.exe", "msedge.exe"):
        # Browser foreground is the browser, not the site/app named
        # in the tab title — except WhatsApp Web's exact title.
        return app == "whatsapp" and \
            (title or "").strip().lower() == "whatsapp"
    if exe_l:
        # A known different exe is not this app, whatever its title.
        known = {e for v in APP_FOCUS_EXES.values() for e in v} | \
            {"whatsapp.exe"}
        if exe_l in known:
            return False
    return _title_matches_app(app, title)


# --- morning40: Chrome profile picker is not a browser window ---
# Screenshot: "open a new tab in my Chrome" -> "Who's using Chrome?"
# picker (guest/Ravi/robinhood), Couldn't. Bare chrome.exe launch
# with several profiles shows the picker; its title is exactly
# "Google Chrome" and it IS chrome.exe, so foreground checks passed
# and Ctrl+T landed nowhere. Rules: reuse an existing REAL Chrome
# window (EnumWindows, title "... - Google Chrome"), never launch
# a new instance while one runs; launch only with the last-used
# profile (--profile-directory) so no picker appears; if a picker
# is already up, click Ravi's profile and wait for the real window.
def _is_chrome_picker_title(title):
    t = re.sub(r"\s+", " ", (title or "").strip().lower())
    return t in ("google chrome", "who's using chrome?",
                 "who’s using chrome?")
def _chrome_profile_dir(user_data=None):
    """Last-used Chrome profile dir name ('Default', 'Profile 1'...).
    Reads Local State profile.last_used, validates shape + existence;
    falls back to Default. Pure/testable via user_data override."""
    if user_data is None:
        base = os.environ.get("LOCALAPPDATA", "")
        user_data = Path(base) / "Google" / "Chrome" / "User Data" \
            if base else Path("Google/Chrome/User Data")
    user_data = Path(user_data)
    try:
        state = json.loads((user_data / "Local State").read_text(
            encoding="utf-8", errors="ignore"))
        last = ((state.get("profile") or {}).get("last_used") or "")
    except Exception:
        last = ""
    if re.fullmatch(r"Default|Profile \d+|Guest Profile", last or "") \
            and (user_data / last).is_dir():
        return last
    if (user_data / "Default").is_dir():
        return "Default"
    return last if re.fullmatch(r"Default|Profile \d+", last or "") \
        else "Default"
def _chrome_launch_args():
    return [f"--profile-directory={_chrome_profile_dir()}",
            "--no-first-run"]
def _chrome_windows():
    """[(hwnd, title, is_picker)] for visible chrome.exe windows."""
    pids = _running_pids(["chrome.exe"])
    return [(hwnd, title, _is_chrome_picker_title(title))
            for hwnd, pid, title in _window_list() if pid in pids]
def _find_real_chrome_window(timeout=0.0):
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        for hwnd, _t, picker in _chrome_windows():
            if not picker:
                return hwnd
        if time.monotonic() >= deadline:
            return 0
        time.sleep(0.2)
def _find_chrome_picker():
    for hwnd, _t, picker in _chrome_windows():
        if picker:
            return hwnd
    return 0
def _dismiss_chrome_picker(hwnd):
    """Click Ravi's profile on the picker; return real hwnd or 0."""
    if not hwnd:
        return 0
    overlay_show_request("chrome_picker")
    _focus_hwnd(hwnd, timeout=1.5)
    clicked = False
    try:
        automation, UIA = _uia_automation()
        root_el = automation.ElementFromHandle(hwnd)
        els = root_el.FindAll(UIA.TreeScope_Descendants,
                              automation.CreateTrueCondition())
        best = None
        for i in range(min(els.Length, 300)):
            el = els.GetElement(i)
            try:
                name = (el.CurrentName or "").strip()
            except Exception:
                continue
            low = name.lower()
            # Ravi's card only — never guest/robinhood/Add.
            if low in ("ravi", "ravi ranjan") or \
                    low.startswith("ravi ranjan"):
                best = el
                if low == "ravi ranjan":
                    break
        if best is not None:
            if _invoke_patterns(best):
                clicked = True
            else:
                r = best.CurrentBoundingRectangle
                x, y = (r.left + r.right) // 2, (r.top + r.bottom) // 2
                safe, _why = _prepare_click_target(x, y, "chrome_picker")
                if safe:
                    _click_point(int(x), int(y))
                    clicked = True
    except Exception as e:
        print(f"[chrome] picker dismiss failed: {e}")
    if not clicked:
        return 0
    return _find_real_chrome_window(timeout=7.0)
def _ensure_real_chrome(timeout=9.0):
    """Real Chrome hwnd: reuse existing, dismiss picker, else launch
    with last-used profile. 0 when none appears. Never launches a
    second instance while a real window exists."""
    hwnd = _find_real_chrome_window()
    if hwnd:
        return hwnd
    picker = _find_chrome_picker()
    if picker:
        hwnd = _dismiss_chrome_picker(picker)
        if hwnd:
            return hwnd
    if not _launch_allowlisted("chrome"):
        return 0
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        hwnd = _find_real_chrome_window(timeout=0.6)
        if hwnd:
            return hwnd
        picker = _find_chrome_picker()
        if picker:
            hwnd = _dismiss_chrome_picker(picker)
            if hwnd:
                return hwnd
        time.sleep(0.2)
    return 0

def _find_app_window(app, timeout=0.0):
    """hwnd of app's visible window (exe match first, title second)."""
    app = _norm_app_name(app)
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        exes = APP_FOCUS_EXES.get(app, [])
        pids = _running_pids(exes) if exes else {}
        title_hit = 0
        picker_hit = 0
        for hwnd, pid, title in _window_list():
            if pid in pids:
                if app == "chrome" and _is_chrome_picker_title(title):
                    picker_hit = picker_hit or hwnd
                    continue
                return hwnd
            if not title_hit and _app_identity_matches(app, title, ""):
                title_hit = hwnd
        if title_hit:
            return title_hit
        if time.monotonic() >= deadline:
            return picker_hit
        time.sleep(0.2)

def _foreground_is_app(app):
    _hwnd, _pid, title, exe = _foreground()
    return _app_identity_matches(app, title, exe)

def _bring_app_front(app, hwnd=0, timeout=4.0):
    """Shrink Aria, focus app window, verify foreground. (ok, note)"""
    app = _norm_app_name(app)
    display = APP_DISPLAY.get(app, app.title())
    if _foreground_is_app(app) and not (
            app == "chrome" and _is_chrome_picker_title(_foreground()[2])):
        overlay_show_request("open_app")
        return True, "Opened"
    if app == "chrome":
        hwnd = _find_real_chrome_window() or hwnd
        if hwnd and _is_chrome_picker_title(
                dict((h, t) for h, t, _p in _chrome_windows()).get(hwnd, "")):
            hwnd = _dismiss_chrome_picker(hwnd)
    hwnd = hwnd or _find_app_window(app, timeout=timeout)
    if not hwnd:
        return False, (f"{display} window didn't appear "
                       "(unverified)")
    # Aria app window must not stay covering the target.
    overlay_show_request("open_app")
    for _attempt in range(3):
        _focus_hwnd(hwnd, timeout=1.2)
        deadline = time.monotonic() + 0.45
        while time.monotonic() < deadline:
            if _foreground_is_app(app) and not (
                    app == "chrome" and
                    _is_chrome_picker_title(_foreground()[2])):
                return True, "Opened"
            time.sleep(0.04)
        if _foreground_is_app(app) and not (
                app == "chrome" and
                _is_chrome_picker_title(_foreground()[2])):
            return True, "Opened"
        hwnd = _find_app_window(app, timeout=0.6) or hwnd
    return False, (f"{display} is running but I couldn't bring it "
                   "to the front (unverified)")

def _open_app_verified(app):
    """Open/focus allowlisted app; ok ONLY when verified foreground."""
    app = _norm_app_name(app)
    display = APP_DISPLAY.get(app, app.title())
    if app == "chrome":
        hwnd = _ensure_real_chrome()
        if not hwnd:
            return False, ("Chrome profile picker is up and I "
                           "couldn't open your profile (unverified)")
        return _bring_app_front(app, hwnd)
    hwnd = _find_app_window(app, timeout=0.4)
    if hwnd:
        return _bring_app_front(app, hwnd)
    if app == "spotify":
        launched = _open_spotify()
    else:
        launched = _launch_allowlisted(app)
    if not launched:
        return False, f"{display} not found on this PC"
    hwnd = _find_app_window(app, timeout=9.0)
    if not hwnd:
        return False, (f"{display} launched but its window didn't "
                       "appear (unverified)")
    return _bring_app_front(app, hwnd)

def _clipboard_get_text():
    """(text_or_None, has_nontext) — non-text clipboard must not be
    destroyed by a paste, so caller falls back to Unicode typing."""
    import ctypes
    user32, k32, _gdi32 = _win32()
    CF_UNICODETEXT = 13
    if not user32.OpenClipboard(None):
        return None, True
    try:
        formats, fmt = [], 0
        while True:
            fmt = user32.EnumClipboardFormats(fmt)
            if not fmt:
                break
            formats.append(fmt)
        # 1=text,13=unicode,16=locale,7=oem are text-family; others = rich
        has_nontext = any(f not in (1, 7, 13, 16) for f in formats)
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None, has_nontext
        ptr = k32.GlobalLock(handle)
        if not ptr:
            return None, has_nontext
        try:
            return ctypes.wstring_at(ptr), has_nontext
        finally:
            k32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()

def _clipboard_set_text(text):
    import ctypes
    user32, k32, _gdi32 = _win32()
    if not user32.OpenClipboard(None):
        return False
    try:
        user32.EmptyClipboard()
        if text is None:
            return True
        data = text.encode("utf-16-le") + b"\x00\x00"
        handle = k32.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE
        if not handle:
            return False
        ptr = k32.GlobalLock(handle)
        if not ptr:
            k32.GlobalFree(handle)
            return False
        ctypes.memmove(ptr, data, len(data))
        k32.GlobalUnlock(handle)
        if user32.SetClipboardData(13, handle):
            return True  # clipboard owns the handle now
        k32.GlobalFree(handle)
        return False
    finally:
        user32.CloseClipboard()

def _key_combo(vks):
    import ctypes
    KEYUP = 0x0002
    for vk in vks:
        _win32()[0].keybd_event(vk, 0, 0, 0)
        time.sleep(0.03)
    for vk in reversed(vks):
        _win32()[0].keybd_event(vk, 0, KEYUP, 0)
        time.sleep(0.03)

def _type_unicode(text):
    """SendInput KEYEVENTF_UNICODE per UTF-16 code unit (clipboard
    untouched). Surrogate pairs for emoji/astral chars included."""
    KEYEVENTF_UNICODE, KEYUP = 0x0004, 0x0002
    for ch in text:
        if ch == "\n":
            _key_combo((0x0D,))
            continue
        if ch == "\t":
            _key_combo((0x09,))
            continue
        units = ch.encode("utf-16-le")
        for i in range(0, len(units), 2):
            unit = int.from_bytes(units[i:i + 2], "little")
            for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYUP):
                _send_input_keyboard(0, unit, flags)
        time.sleep(0.004)

_type_lock = threading.RLock()  # serialize ALL typing/pasting
_TYPE_UNICODE_MAX = 200  # short text: Unicode typing only, no clipboard
def _paste_text(text):
    """Insert text via EXACTLY ONE method (morning20 garble fix):
    short text -> Unicode SendInput only (clipboard untouched, so no
    restore can race a second run); long text -> one clipboard paste
    with restore after a generous delay, Unicode only if the
    clipboard holds rich content or paste setup fails BEFORE any
    paste was sent. Never both, never a retry."""
    with _type_lock:
        if len(text) <= _TYPE_UNICODE_MAX:
            _type_unicode(text)
            return "typed"
        old, has_nontext = _clipboard_get_text()
        if has_nontext or not _clipboard_set_text(text):
            _type_unicode(text)
            return "typed"
        try:
            time.sleep(0.08)
            _key_combo((0x11, 0x56))  # Ctrl+V, once
            time.sleep(0.6)           # let the app consume the paste
            return "pasted"
        finally:
            _clipboard_set_text(old)  # restore (None = was empty)

def _type_into_focused(text, allow_newlines=True):
    """Type into foreground window. Refuses terminals/password
    managers/Aria itself. Returns (ok, note)."""
    with _type_lock:
        return _type_into_focused_locked(text, allow_newlines)
def _type_into_focused_locked(text, allow_newlines=True):
    hwnd, _pid, title, exe = _foreground()
    if exe in TERMINAL_EXES:
        return False, "I won't type into a terminal or password manager."
    if exe in ("aria-tauri.exe", "aria-server.exe", "aria.exe") or \
            title.strip().lower() == "aria":
        return False, ("My own window is focused — click the app "
                       "you want me to type in first, then ask again.")
    if not allow_newlines:
        text = text.replace("\n", " ")
    how = _paste_text(text)
    return True, "Typed"

def _open_and_type(app, text):
    with _type_lock:  # focus+type is one atomic unit vs other typing
        return _open_and_type_locked(app, text)
def _open_and_type_locked(app, text):
    display = APP_DISPLAY.get(app, app)
    hwnd = _wait_app_window(app, timeout=0.6)
    if not hwnd:
        if not _launch_allowlisted(app):
            return False, f"{display} not found on this PC"
        hwnd = _wait_app_window(app, timeout=8.0)
    if not hwnd:
        return False, f"{display} opened but its window didn't appear"
    if not _focus_hwnd(hwnd):
        return False, f"Couldn't focus {display} to type in it"
    time.sleep(0.45)  # let the editor/search box take focus
    if app in ("chrome", "edge"):
        _key_combo((0x11, 0x4C))  # Ctrl+L address bar
        time.sleep(0.2)
    ok, note = _type_into_focused(text, allow_newlines=True)
    return ok, ("Typed" if ok else note)

# --- any installed app by name (Start Menu shortcuts + App Paths) ---
def _find_installed_app(name):
    """Resolve a spoken app name to a Start Menu .lnk or App Paths exe.
    Returns path or None. Shell/terminal apps are refused by caller."""
    want = re.sub(r"[^a-z0-9 ]", "", name.lower()).strip()
    if not want:
        return None
    roots = [Path(os.environ.get("ProgramData", r"C:\ProgramData")) /
             r"Microsoft\Windows\Start Menu\Programs",
             Path(os.environ.get("APPDATA", "")) /
             r"Microsoft\Windows\Start Menu\Programs"]
    exact, contains = None, None
    for root in roots:
        if not root.exists():
            continue
        for lnk in root.rglob("*.lnk"):
            stem = re.sub(r"[^a-z0-9 ]", "", lnk.stem.lower()).strip()
            if stem == want:
                exact = exact or lnk
            elif want in stem and not any(b in stem for b in
                                          ("uninstall", "setup", "help")):
                contains = contains or lnk
    if exact or contains:
        return str(exact or contains)
    try:  # App Paths registry (chrome.exe etc.)
        import winreg
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                key = winreg.OpenKey(
                    hive, r"Software\Microsoft\Windows\CurrentVersion"
                          r"\App Paths\\" + want.replace(" ", "") + ".exe")
                path, _ = winreg.QueryValueEx(key, None)
                if path and Path(path).exists():
                    return path
            except OSError:
                continue
    except Exception:
        pass
    return None

def _open_any_app(name):
    """Open any installed app; ok only when verified foreground
    (morning29 — launching behind Aria/YouTube is not 'Opened')."""
    clean = re.sub(r"\s+(?:app|application)$", "",
                   (name or "").strip(), flags=re.I).strip()
    if clean.lower() in BLOCKED_LAUNCH or \
            any(b in clean.lower() for b in ("powershell", "command prompt")):
        return False, ("I won't open terminals or shell tools — "
                       "safety line.")
    app = _norm_app_name(clean)
    if app in APP_ALLOWLIST:
        return _open_app_verified(app)
    if app == "whatsapp":
        hwnd = _whatsapp_window(timeout=0.6)
        if hwnd:
            return _bring_app_front("whatsapp", hwnd)
        path = _find_installed_app(clean)
        try:
            os.startfile(path or "whatsapp:")
        except Exception:
            return False, ("WhatsApp didn't open — install WhatsApp "
                           "Desktop or log in at web.whatsapp.com once.")
        hwnd = _whatsapp_window(timeout=10.0)
        if not hwnd:
            return False, ("WhatsApp launched but its window didn't "
                           "appear (unverified)")
        return _bring_app_front("whatsapp", hwnd)
    # Already running? Bring it front instead of launching a copy.
    hwnd = _find_app_window(app, timeout=0.4)
    if hwnd:
        return _bring_app_front(app, hwnd)
    path = _find_installed_app(clean)
    if not path:
        return False, (f"I couldn't find an installed app called "
                       f"'{clean}'.")
    os.startfile(path)  # .lnk / exe from Start Menu or App Paths only
    hwnd = _find_app_window(app, timeout=9.0)
    if not hwnd:
        return False, (f"{clean} launched but its window didn't "
                       "appear (unverified)")
    return _bring_app_front(app, hwnd)


# --- morning35: general app understanding ---------------------------
# Ravi: "she should understand functionality of every app, not know
# nothing" + WhatsApp "go to archive" did nothing silently. Knowledge
# of common app layouts/flows is given to BOTH brains (Gemini Live
# system instruction + Groq planner observation), screen_look sends
# a screenshot to Live vision, and ANY "go to <section>" in the
# current app resolves generically: look (UIA+OCR) -> press the
# matching row -> verify the header -> scroll/retry. No per-app
# parser needed for a new section name.
APP_KNOWLEDGE = {
 "whatsapp": ("WhatsApp Desktop: left rail icons (Chats/Status/Communities/"
   "Calls/Settings), chat list pane with search box on top, filter chips "
   "(All/Unread/Favourites), then an 'Archived' row above the chats "
   "(scroll the chat list UP to reveal it if hidden), chat rows below. "
   "Right pane = open conversation, message box at bottom. Archived = "
   "press the Archived row; header then reads 'Archived'. Starred/"
   "Settings are in the left rail / menu. Draft first, send only when told."),
 "spotify": ("Spotify: left sidebar (Home/Search/Your Library/playlists), "
   "top search bar (Ctrl+K), main pane results with Songs/Playlists/"
   "Albums/Artists chips, top result card with a round play button, "
   "player bar at bottom (track title left, play/pause centre, "
   "progress bar). Search-only vs search-and-play are different; "
   "verify playing by Pause button + progress advancing + title."),
 "youtube": ("YouTube (browser): left nav (Home/Shorts/Subscriptions/You/"
   "History/Playlists/Watch Later), top search, video grid; history = "
   "youtube.com/feed/history same tab, first row = most recent video; "
   "clicking a title opens /watch. Homepage is youtube.com, never a search."),
 "browser": ("Chrome/Edge: address bar Ctrl+L (same tab), Ctrl+T new tab "
   "only when asked, Ctrl+H history, Alt+Left back, tabs on top. "
   "Navigate by URL when known; click visible links by their text."),
 "explorer": ("File Explorer: left navigation pane (Home/Downloads/"
   "Documents/Pictures/Desktop), address bar, file list centre; "
   "double-click folders/files; never open executables/scripts."),
 "settings": ("Windows Settings: left category list (System/Bluetooth/"
   "Network/Personalization/Apps/Accounts/Windows Update), search box "
   "on top; click the named category/setting row, verify its header."),
 "generic": ("Any app: read the visible UI first (screen_look: numbered "
   "elements + OCR + screenshot). Navigation rows/tabs/buttons are "
   "labelled with their destination; press the label that matches the "
   "request, scroll the list/pane if it is not visible, then look "
   "again to verify the new header/page before claiming done."),
}
def app_knowledge_for(app="", site=""):
    key = (site or app or "").strip().lower()
    if key in APP_KNOWLEDGE:
        return APP_KNOWLEDGE[key]
    if app == "browser":
        return APP_KNOWLEDGE["browser"]
    return APP_KNOWLEDGE.get((app or "").strip().lower(),
                             APP_KNOWLEDGE["generic"])

def _png_encode_rgb(width, height, rgb_rows):
    """Minimal PNG encoder (stdlib zlib) for screenshot vision."""
    import struct, zlib
    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff)
    raw = b"".join(b"\x00" + row for row in rgb_rows)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) +
            chunk(b"IDAT", zlib.compress(raw, 6)) +
            chunk(b"IEND", b""))

def _screenshot_png_bytes(max_width=1280):
    """Downscaled PNG screenshot bytes for Gemini Live vision, or
    None off Windows / on failure. GDI capture, stdlib PNG encode."""
    if not IS_WINDOWS or DRY_RUN:
        return None
    try:
        import ctypes
        user32, _k32, gdi32 = _win32()
        w = user32.GetSystemMetrics(0); h = user32.GetSystemMetrics(1)
        if w <= 0 or h <= 0:
            return None
        hdc_screen = user32.GetDC(0)
        hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
        hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, w, h)
        gdi32.SelectObject(hdc_mem, hbmp)
        gdi32.BitBlt(hdc_mem, 0, 0, w, h, hdc_screen, 0, 0, 0x00CC0020)
        class BMIH(ctypes.Structure):
            _fields_ = [("biSize", ctypes.c_uint32),
                        ("biWidth", ctypes.c_long),
                        ("biHeight", ctypes.c_long),
                        ("biPlanes", ctypes.c_ushort),
                        ("biBitCount", ctypes.c_ushort),
                        ("biCompression", ctypes.c_uint32),
                        ("biSizeImage", ctypes.c_uint32),
                        ("biXPelsPerMeter", ctypes.c_long),
                        ("biYPelsPerMeter", ctypes.c_long),
                        ("biClrUsed", ctypes.c_uint32),
                        ("biClrImportant", ctypes.c_uint32)]
        bmi = BMIH(); bmi.biSize = ctypes.sizeof(BMIH)
        bmi.biWidth, bmi.biHeight = w, -h
        bmi.biPlanes, bmi.biBitCount = 1, 32
        buf = ctypes.create_string_buffer(w * h * 4)
        gdi32.GetDIBits(hdc_mem, hbmp, 0, h, buf, ctypes.byref(bmi), 0)
        gdi32.DeleteObject(hbmp); gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(0, hdc_screen)
        step = max(1, (w + max_width - 1) // max_width)
        ow, oh = (w + step - 1) // step, (h + step - 1) // step
        raw = buf.raw; rows = []
        for oy in range(oh):
            y = min(h - 1, oy * step); base = y * w * 4
            row = bytearray()
            for ox in range(ow):
                i = base + min(w - 1, ox * step) * 4  # BGRA
                row += bytes((raw[i + 2], raw[i + 1], raw[i]))
            rows.append(bytes(row))
        return _png_encode_rgb(ow, oh, rows)
    except Exception as e:
        print(f"[screen] png capture failed: {e}", flush=True)
        return None

_LABEL_SYNONYMS = {"archive": "archived", "archives": "archived",
                   "archived messages": "archived",
                   "archive messages": "archived",
                   "favorites": "favourites", "favorite": "favourites",
                   "favourite": "favourites"}
def _norm_label(text):
    t = re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower())
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"^(?:the|my|go to|open|show) ", "", t).strip()
    return _LABEL_SYNONYMS.get(t, t)

def _label_match_score(target, text):
    """0 = no match; higher = better. Exact > prefix > token subset."""
    want, got = _norm_label(target), _norm_label(text)
    if not want or not got:
        return 0
    if got == want:
        return 100
    if got.startswith(want + " ") or want.startswith(got + " "):
        return 80
    wt, gt = set(want.split()), set(got.split())
    if wt and wt <= gt:
        return 60 + len(wt)
    if gt and gt <= wt:
        return 50 + len(gt)
    return 0

def _find_screen_element(elements, target):
    best, best_score = None, 0
    for el in elements or []:
        score = _label_match_score(target, el.get("text") or "")
        if score > best_score:
            # Prefer smaller rows over huge panes at equal score.
            b = el.get("bounds") or [0, 0, 0, 0]
            area = max(0, b[2] - b[0]) * max(0, b[3] - b[1])
            if area > 900 * 500:
                score -= 5
            if score > best_score:
                best, best_score = el, score
    return best if best_score >= 50 else None

def _scroll_at(x, y, delta):
    if not IS_WINDOWS or DRY_RUN:
        return False
    import ctypes
    from ctypes import wintypes
    user32, _k, _g = _win32()
    old = wintypes.POINT(); user32.GetCursorPos(ctypes.byref(old))
    user32.SetCursorPos(int(x), int(y)); time.sleep(0.08)
    user32.mouse_event(0x0800, 0, 0, int(delta), 0)
    time.sleep(0.35); user32.SetCursorPos(old.x, old.y)
    return True

def _header_label_matches(elements, rect, target, exclude_bounds=None):
    """True when an element in the window's header zone (top 18%)
    carries the target label exact-ish, excluding the clicked row."""
    if not rect:
        return False
    left, top, right, bottom = rect
    height = max(1, bottom - top)
    for e in elements or []:
        center = e.get("center") or [0, 0]
        if not (top <= center[1] <= top + height * 0.18):
            continue
        if exclude_bounds and e.get("bounds") == exclude_bounds:
            continue
        if _label_match_score(target, e.get("text") or "") >= 80:
            return True
    return False

def _goto_screen(target, app_hint=""):
    """Generic 'go to <section>' in the current app: shrink Aria,
    foreground the app, look (UIA then OCR), press the matching
    row, verify the destination header, scroll + retry. Never
    silent: honest note when the row cannot be found/verified."""
    target = (target or "").strip()[:60]
    label = _norm_label(target).title() or target
    if not target:
        return False, "Blocked: go to what?"
    if _AGENT_DANGER_CLICK.search(label):
        return False, f"Blocked: '{label}' needs confirmation"
    app = _norm_app_name(app_hint) if app_hint else ""
    if app == "whatsapp" or (not app and
            _effective_ctx().get("last_app") == "whatsapp"):
        hwnd, ok, note = _whatsapp_ensure_foreground()
        if not ok:
            return False, note
        app = "whatsapp"
    else:
        overlay_show_request("goto_screen")
        hwnd = _agent_target_hwnd()
        if hwnd:
            _focus_hwnd(hwnd, timeout=1.5)
        time.sleep(0.4)
        hwnd = _agent_target_hwnd()
    rect = _window_rect(hwnd) if hwnd else None
    # Scroll plan: WhatsApp Archived sits at the TOP of the chat
    # list (scroll up first); generic sections may be either way.
    scrolls = [0, 720, 720, -720, -720, -720]
    for attempt, delta in enumerate(scrolls):
        if delta and rect:
            # Chat-list pane for WhatsApp, window centre otherwise.
            fx = 0.18 if app == "whatsapp" else 0.5
            _scroll_at(rect[0] + (rect[2] - rect[0]) * fx,
                       rect[1] + (rect[3] - rect[1]) * 0.5, delta)
        look = screen_look(limit=140, ocr_fallback=False)
        el = _find_screen_element(look.get("elements"), target)
        if el is None:
            look = screen_look(limit=140, ocr_fallback=True,
                               force_ocr=True)
            el = _find_screen_element(look.get("elements"), target)
        if el is None:
            continue
        x, y = el["center"]
        safe, why = _prepare_click_target(x, y, "goto_screen")
        if not safe:
            return False, why
        if app and not _foreground_is_app(app):
            return False, (f"{label} row found but the app is not "
                           "in front, so no click was sent "
                           "(unverified)")
        _click_point(int(x), int(y))
        time.sleep(0.9)
        # Verify the destination HEADER (top zone, exact-ish label,
        # not the clicked row itself still sitting in a list) — the
        # old "label anywhere in all screen text" verified itself
        # from the row that was just clicked (morning38).
        for ocr in (False, True):
            after = screen_look(limit=140, ocr_fallback=ocr,
                                force_ocr=ocr)
            if _header_label_matches(after.get("elements"), rect,
                                     target, exclude_bounds=
                                     el.get("bounds")):
                return True, f"{label} open (verified)"
            _h, _p, title, _e = _foreground()
            if _norm_label(title) == _norm_label(target):
                return True, f"{label} open (verified)"
        return True, (f"Pressed {label} (unverified — check it "
                      "opened)")
    return False, (f"I couldn't find '{label}' on screen after "
                   "scrolling (unverified)")

# --- WhatsApp: open, find chat, draft, send only when told ---
# morning38 wrong-chat hardening (audit P0): the old flow clicked
# blind relative points (search box, message box, first chat), fell
# back to blind Down+Enter when no row matched, verified a chat by
# "contact name anywhere on screen" (the search results themselves
# satisfied it), and `"verified" in "unverified"` let an explicit
# send go to that unverified chat. Now: identity is the chat HEADER
# (right-pane top, exact normalized match), rows/boxes are clicked
# only as found elements, there is NO blind fallback, and a draft is
# bound to (header, text hash) — "send it" re-verifies both before
# Enter, or refuses.
def _whatsapp_window(timeout=8.0):
    """WhatsApp window by exe pid or exact 'WhatsApp' title only —
    a browser/Aria window merely mentioning WhatsApp is not it."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        pids = _running_pids(["whatsapp.exe"])
        title_hit = 0
        for hwnd, pid, title in _window_list():
            if pid in pids:
                return hwnd
            if (title or "").strip().lower() == "whatsapp":
                title_hit = title_hit or hwnd
        if title_hit:
            return title_hit
        time.sleep(0.25)
    return 0

def _whatsapp_ensure_foreground():
    """(hwnd, ok, note): WhatsApp verified foreground, Aria shrunk."""
    hwnd = _whatsapp_window(timeout=0.6)
    if not hwnd:
        ok, note = _open_any_app("whatsapp")
        if not ok:
            return 0, False, note
        hwnd = _whatsapp_window(timeout=4.0)
    if not hwnd:
        return 0, False, ("WhatsApp didn't open — install WhatsApp "
                          "Desktop or log in at web.whatsapp.com once.")
    ok, note = _bring_app_front("whatsapp", hwnd)
    return (hwnd if ok else 0), ok, note

def _click_rel(hwnd, fx, fy):
    """Click at a fraction of the window rect. Retained ONLY for
    explicit user-requested click_rel coordinates; WhatsApp/section
    flows must click found elements, never blind fractions."""
    import ctypes
    from ctypes import wintypes
    user32, _k32, _gdi32 = _win32()
    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return False
    x = int(rect.left + (rect.right - rect.left) * fx)
    y = int(rect.top + (rect.bottom - rect.top) * fy)
    old = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(old))
    user32.SetCursorPos(x, y)
    time.sleep(0.08)
    user32.mouse_event(0x0002, 0, 0, 0, 0)  # LEFTDOWN
    time.sleep(0.06)
    user32.mouse_event(0x0004, 0, 0, 0, 0)  # LEFTUP
    time.sleep(0.15)
    user32.SetCursorPos(old.x, old.y)
    return True

_WA_CHAT_LABELS = {
    "search", "search or start new chat", "archived", "communities",
    "chats", "status", "calls", "settings", "new chat", "new group",
    "type a message", "message", "whatsapp", "profile", "menu",
    "attach", "emoji", "voice message", "send", "online",
    "click here for contact info", "search or start a new chat",
    "typing...", "last seen", "end-to-end encrypted"}

def _wa_norm_name(text):
    return re.sub(r"\s+", " ", re.sub(
        r"[^a-z0-9+ ]+", " ", (text or "").lower())).strip()

def _whatsapp_header(elements, rect):
    """Open-chat header identity: the topmost named element in the
    right pane's header zone. '' when unreadable. Chat-list rows
    (left pane) and message bodies never count as identity."""
    if not rect:
        return ""
    left, top, right, bottom = rect
    width, height = right - left, bottom - top
    cands = []
    for el in elements or []:
        text = (el.get("text") or "").strip()
        center = el.get("center") or [0, 0]
        if len(text) < 2 or text.lower() in _WA_CHAT_LABELS:
            continue
        if center[0] < left + width * 0.42:
            continue  # left chat-list pane
        if not (top <= center[1] <= top + height * 0.16):
            continue  # header zone only
        if re.match(r"(online|last seen|typing|click here)", text, re.I):
            continue
        cands.append((center[1], center[0], text))
    cands.sort()
    return cands[0][2] if cands else ""

def _whatsapp_header_now(hwnd):
    try:
        look = screen_look(limit=140, ocr_fallback=False)
        return _whatsapp_header(look.get("elements"),
                                _window_rect(hwnd))
    except Exception:
        return ""

def _whatsapp_header_matches(header, contact):
    """EXACT normalized header == contact. 'Rohan' does not verify
    a header 'Rohan Sharma' (that may be a different person) —
    substring identity is how wrong-chat sends happen."""
    return bool(header and contact) and \
        _wa_norm_name(header) == _wa_norm_name(contact)

def _whatsapp_row_matches(text, contact):
    """Chat-list row names this contact: first line/segment exact,
    or contact followed by a preview separator. Substring anywhere
    in a message preview does not match."""
    first = re.split(r"[\n\r]", text or "")[0].strip()
    if _wa_norm_name(first) == _wa_norm_name(contact):
        return True
    # "Rohan Sharma  hi there  10:24" single-line row: name segment
    # before a double-space/time tail must still be exact.
    seg = re.split(r"\s{2,}|\s+\d{1,2}:\d{2}\b", first)[0].strip()
    return _wa_norm_name(seg) == _wa_norm_name(contact)

def _whatsapp_find_box(hwnd, kind):
    """Found search/message edit element, or None (never blind).
    kind='search': top of left pane; kind='message': bottom of
    right pane. Placeholder text or edit role in the right zone."""
    rect = _window_rect(hwnd)
    if not rect:
        return None
    left, top, right, bottom = rect
    width, height = right - left, bottom - top
    try:
        look = screen_look(limit=140, ocr_fallback=False)
    except Exception:
        return None
    best = None
    for el in look.get("elements") or []:
        text = (el.get("text") or "").strip().lower()
        center = el.get("center") or [0, 0]
        role = (el.get("role") or "").lower()
        if kind == "search":
            in_zone = center[0] <= left + width * 0.42 and \
                center[1] <= top + height * 0.16
            named = "search" in text
        else:
            in_zone = center[0] >= left + width * 0.42 and \
                center[1] >= top + height * 0.80
            named = text in ("type a message", "message") or \
                "type a message" in text
        if not in_zone or not (named or role == "edit"):
            continue
        score = (0 if named else 1, abs(center[1] - (
            top if kind == "search" else bottom)))
        if best is None or score < best[0]:
            best = (score, el)
    return best[1] if best else None

def _whatsapp_click_element(hwnd, el, reason):
    if el is None:
        return False, "element not found (unverified)"
    x, y = el["center"]
    safe, why = _prepare_click_target(x, y, reason)
    if not safe:
        return False, why
    if not _foreground_is_app("whatsapp"):
        return False, ("WhatsApp is not in front, so no click was "
                       "sent (unverified)")
    _click_point(int(x), int(y))
    return True, ""

def _whatsapp_draft_text(hwnd):
    """Current message-box text via the element handle's value, or
    None when unreadable. Used to bind/verify drafts by hash."""
    box = _whatsapp_find_box(hwnd, "message")
    if box is None:
        return None
    handle = _element_handles.get(box.get("ref") or "")
    if handle is not None:
        try:
            pat = handle.GetCurrentPattern(10002)  # ValuePattern
            if pat:
                from comtypes.gen import UIAutomationClient as UIA
                val = pat.QueryInterface(
                    UIA.IUIAutomationValuePattern).CurrentValue
                if val is not None:
                    return str(val)
        except Exception:
            pass
    text = (box.get("text") or "").strip()
    if text.lower() in ("type a message", "message"):
        return ""
    return text or None

def _draft_hash(text):
    return hashlib.sha256(
        (text or "").strip().encode("utf-8")).hexdigest()[:16]

def _bind_pending_draft(contact, header, message):
    _pending_draft.update(
        app="whatsapp", contact=contact or header or "",
        header=header or "", text_hash=_draft_hash(message),
        text_len=len((message or "").strip()),
        at=time.monotonic())

def _clear_pending_draft():
    _pending_draft.update(app=None, contact="", header="",
                          text_hash="", text_len=0, at=0.0)

def _whatsapp_open_chat(contact):
    """Open WhatsApp, search the contact, click the exact row, and
    verify the chat HEADER is exactly the contact. No blind
    Down+Enter, no blind box clicks: any step that cannot be
    verified fails closed with nothing typed. Returns (ok, note);
    ok with an unverified note means a chat is open but its header
    is not exactly the contact — draft only, never send."""
    hwnd, ok, note = _whatsapp_ensure_foreground()
    if not ok:
        return False, note
    time.sleep(0.8)
    header = _whatsapp_header_now(hwnd)
    if _whatsapp_header_matches(header, contact):
        return True, f"Chat open (verified header: {header})"
    box = _whatsapp_find_box(hwnd, "search")
    if box is None:
        return False, ("I couldn't find the WhatsApp search box, "
                       "so I didn't type or click blind "
                       "(unverified)")
    ok, why = _whatsapp_click_element(hwnd, box, "whatsapp_search")
    if not ok:
        return False, why
    time.sleep(0.3)
    _key_combo((0x11, 0x41))  # Ctrl+A clear any old search
    _paste_text(contact)
    time.sleep(1.4)           # results render
    cands = _whatsapp_chat_candidates(hwnd)
    match = next((el for el in cands
                  if _whatsapp_row_matches(el.get("text"), contact)),
                 None)
    if match is None:
        return False, (f"I couldn't find an exact chat row for "
                       f"'{contact}' in WhatsApp search, so I "
                       f"didn't open or type anything (unverified)")
    ok, why = _whatsapp_click_element(hwnd, match, "whatsapp_chat")
    if not ok:
        return False, why
    time.sleep(1.0)
    if not _foreground_is_app("whatsapp"):
        return False, ("WhatsApp lost focus before the chat opened "
                       "(unverified)")
    header = _whatsapp_header_now(hwnd)
    if _whatsapp_header_matches(header, contact):
        return True, f"Chat open (verified header: {header})"
    return True, (f"Chat open (unverified — header is "
                  f"'{header or 'unreadable'}', not exactly "
                  f"'{contact}'; draft only, will not send)")

def _whatsapp_chat_candidates(hwnd):
    """Left-pane chat rows from UIA, top-first. [] when unavailable."""
    rect = _window_rect(hwnd)
    if not rect:
        return []
    left, top, right, bottom = rect
    width, height = right - left, bottom - top
    try:
        look = screen_look(limit=120, ocr_fallback=False)
    except Exception:
        return []
    out = []
    for el in look.get("elements") or []:
        text = (el.get("text") or "").strip()
        bounds = el.get("bounds") or [0, 0, 0, 0]
        center = el.get("center") or [0, 0]
        if len(text) < 2 or text.lower() in _WA_CHAT_LABELS:
            continue
        # Chat list = left ~42% of the window, below the search row.
        if not (left <= center[0] <= left + width * 0.42):
            continue
        if not (top + height * 0.12 <= center[1] <= bottom - 20):
            continue
        if bounds[2] - bounds[0] < 40 or bounds[3] - bounds[1] < 12:
            continue
        out.append(el)
    out.sort(key=lambda e: (e["center"][1], e["center"][0]))
    # Dedupe same row (name + preview share a y band): keep first.
    deduped, seen_y = [], []
    for el in out:
        if any(abs(el["center"][1] - y) < 18 for y in seen_y):
            continue
        seen_y.append(el["center"][1]); deduped.append(el)
    return deduped

def _whatsapp_open_first_chat(kind="first"):
    """'open the group chat' / 'not this, open the first chat':
    click a FOUND chat row (no blind relative click), then capture
    the header identity for draft binding."""
    hwnd, ok, note = _whatsapp_ensure_foreground()
    if not ok:
        return False, note
    time.sleep(0.7)
    candidates = _whatsapp_chat_candidates(hwnd)
    target = None
    if candidates and kind == "group":
        for el in candidates:
            text = (el.get("text") or "").lower()
            if "group" in text or text.count(",") >= 2:
                target = el; break
    if target is None and candidates and kind != "group":
        target = candidates[0]
    if target is None and kind == "group" and candidates:
        return False, ("I couldn't tell which chat is the group, "
                       "so I didn't open a random chat (unverified)")
    if target is None:
        return False, ("I couldn't see any WhatsApp chat rows, so "
                       "I didn't click blind (unverified)")
    ok, why = _whatsapp_click_element(hwnd, target, "whatsapp_chat")
    if not ok:
        return False, why
    time.sleep(1.0)
    if not _foreground_is_app("whatsapp"):
        return False, ("WhatsApp lost focus after the chat click "
                       "(unverified)")
    header = _whatsapp_header_now(hwnd)
    if header:
        return True, f"Chat open (verified header: {header})"
    return True, ("First chat clicked (unverified — header "
                  "unreadable, check it's the right chat)")

def _whatsapp_type_draft(hwnd, message):
    """Click the FOUND message box and type. (ok, note)."""
    box = _whatsapp_find_box(hwnd, "message")
    if box is None:
        return False, ("I couldn't find the WhatsApp message box, "
                       "so nothing was typed (unverified)")
    ok, why = _whatsapp_click_element(hwnd, box, "whatsapp_message")
    if not ok:
        return False, why
    time.sleep(0.35)
    if not _foreground_is_app("whatsapp"):
        return False, ("WhatsApp is not in front, so nothing was "
                       "typed (unverified)")
    _paste_text(message)
    time.sleep(0.3)
    return True, ""

def _whatsapp_send_bound(hwnd, header, message):
    """Enter ONLY when the header still exactly matches the bound
    header AND the message-box text still hashes to the bound
    draft. Then verify the box cleared. (ok, note)."""
    now_header = _whatsapp_header_now(hwnd)
    if not header or _wa_norm_name(now_header) != _wa_norm_name(header):
        return False, (f"I won't send: the open chat header is "
                       f"'{now_header or 'unreadable'}', not the "
                       f"draft's chat '{header or 'unknown'}' "
                       f"(unverified)")
    current = _whatsapp_draft_text(hwnd)
    if current is None or _draft_hash(current) != _draft_hash(message):
        return False, ("I won't send: the message box text doesn't "
                       "match the draft I typed (unverified)")
    if not _foreground_is_app("whatsapp"):
        return False, "WhatsApp is not in front, so nothing was sent (unverified)"
    _key_combo((0x0D,))  # Enter sends in WhatsApp
    time.sleep(0.6)
    after = _whatsapp_draft_text(hwnd)
    _clear_pending_draft()
    if after is not None and not after.strip():
        return True, f"Sent (verified header: {header})"
    return True, ("Sent (unverified — couldn't confirm the "
                  "message box cleared)")

def _whatsapp_draft_current(message, send=False):
    """Type a draft into the CURRENT WhatsApp chat. The draft is
    bound to the current header + text hash; send (now or later via
    'send it') re-verifies both. An unreadable header means the
    draft can be typed for Ravi to see but never auto-sent."""
    hwnd, ok, note = _whatsapp_ensure_foreground()
    if not ok:
        return False, note
    message = _clean_type_text(message).replace("\n", " ").strip()
    if not message:
        return False, "Blocked: nothing to type"
    header = _whatsapp_header_now(hwnd)
    ok, why = _whatsapp_type_draft(hwnd, message)
    if not ok:
        return False, why
    _bind_pending_draft(header, header, message)
    if send:
        return _whatsapp_send_bound(hwnd, header, message)
    if header:
        return True, f"Draft ready (verified header: {header})"
    return True, ("Draft ready (unverified — header unreadable, "
                  "check the chat before sending)")

def _whatsapp_message(contact, message, send):
    ok, note = _whatsapp_open_chat(contact)
    if not ok:
        return ok, note
    hwnd, ok2, note2 = _whatsapp_ensure_foreground()
    if not ok2:
        return False, note2
    header = _whatsapp_header_now(hwnd)
    verified = _whatsapp_header_matches(header, contact) and \
        not _note_unverified(note)
    message = _clean_type_text(message).replace("\n", " ").strip()
    if not message:
        return (True, note) if verified else (True, note)
    ok, why = _whatsapp_type_draft(hwnd, message)
    if not ok:
        return False, why
    _bind_pending_draft(contact, header, message)
    if send and verified:
        return _whatsapp_send_bound(hwnd, header, message)
    if verified:
        return True, f"Draft ready (verified header: {header})"
    return True, ("Draft ready — check the chat is right, then "
                  "say send it (unverified header, will not "
                  "auto-send)")

def _send_pending_draft():
    """'send it': send ONLY the bound draft — same header, same
    text hash, still in the message box. Any drift refuses."""
    if _pending_draft.get("app") != "whatsapp" or \
            time.monotonic() - _pending_draft.get("at", 0.0) > 600:
        return False, "No WhatsApp draft waiting."
    header = _pending_draft.get("header") or ""
    text_hash = _pending_draft.get("text_hash") or ""
    if not header or not text_hash:
        return False, ("That draft isn't bound to a verified chat, "
                       "so I won't send it blind (unverified)")
    hwnd, ok, note = _whatsapp_ensure_foreground()
    if not ok:
        return False, "Couldn't focus WhatsApp to send the draft"
    now_header = _whatsapp_header_now(hwnd)
    if _wa_norm_name(now_header) != _wa_norm_name(header):
        return False, (f"I won't send: the open chat is "
                       f"'{now_header or 'unreadable'}', but the "
                       f"draft was for '{header}' (unverified)")
    current = _whatsapp_draft_text(hwnd)
    if current is None or _draft_hash(current) != text_hash:
        return False, ("I won't send: the message box no longer "
                       "holds that exact draft (unverified)")
    box = _whatsapp_find_box(hwnd, "message")
    if box is not None:
        ok, why = _whatsapp_click_element(hwnd, box,
                                          "whatsapp_message")
        if not ok:
            return False, why
    return _whatsapp_send_bound(hwnd, header, current)

_KEY_NAMES = {"enter": 0x0D, "return": 0x0D, "tab": 0x09,
              "escape": 0x1B, "esc": 0x1B, "space": 0x20,
              "backspace": 0x08, "delete": 0x2E, "home": 0x24,
              "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
              "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
              "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73,
              "f5": 0x74, "f6": 0x75, "f11": 0x7A, "f12": 0x7B}
def _press_key_spec(spec):
    """Generic press_key for the agent loop: named key or
    ctrl/alt/shift+key combo. No Win key, no delete combos."""
    spec = (spec or "").strip().lower().replace(" ", "")
    if spec in SHORTCUTS:
        _key_combo(SHORTCUTS[spec]); return True, spec
    parts = spec.split("+")
    mods = {"ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10}
    vks = []
    for part in parts[:-1]:
        if part not in mods:
            return False, f"Blocked: key combo '{spec}' is not allowed"
        vks.append(mods[part])
    key = parts[-1]
    if key in _KEY_NAMES:
        vks.append(_KEY_NAMES[key])
    elif len(key) == 1 and key.isalnum():
        vks.append(ord(key.upper()))
    else:
        return False, f"Blocked: key '{key}' is not allowed"
    if 0x2E in vks and len(vks) > 1:
        return False, "Blocked: delete combos are not allowed"
    _key_combo(tuple(vks))
    return True, spec

def _scroll(direction, amount=3):
    _hwnd, _pid, _title, _exe = _foreground()
    if _is_aria_identity(_title, _exe):
        return False, "Aria is in front, so I didn't scroll (unverified)"
    import ctypes
    from ctypes import wintypes
    user32, _k32, _gdi32 = _win32()
    hwnd, _p, _t, _e = _foreground()
    rect = wintypes.RECT()
    if hwnd and user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        user32.SetCursorPos((rect.left + rect.right) // 2,
                            (rect.top + rect.bottom) // 2)
    delta = 120 * max(1, min(10, amount)) * (1 if direction == "up" else -1)
    user32.mouse_event(0x0800, 0, 0, delta, 0)  # MOUSEEVENTF_WHEEL
    return True, "Done"

def _open_file(path):
    raw = path.strip().strip("\"'")
    if raw.lower() in ("downloads", "documents", "desktop", "pictures", "videos"):
        raw = str(Path.home() / raw.title())
    p = Path(os.path.expandvars(os.path.expanduser(raw)))
    if p.suffix.lower() in BLOCKED_FILE_EXTS:
        return False, "I won't open executable or script files."
    if not p.exists():
        return False, f"I couldn't find {p}."
    os.startfile(str(p))
    return True, "Opened (unverified — foreground not checked)"

# --- Spotify search+play, YouTube history, click visible text ---
def _spotify_log(step):
    print(f"[spotify] {step}", flush=True)

def _spotify_clean_query(query):
    """'Jaadu+by+Darshan+Raval' -> 'Jaadu by Darshan Raval'.
    Morning32 screenshot: the search box showed literal plus signs
    (URI %20 rendered as + by Spotify), so queries are decoded to
    plain spaces and typed/pasted, never plus-joined."""
    q = urllib.parse.unquote_plus(str(query or ""))
    return re.sub(r"\s+", " ", q.replace("+", " ")).strip()

def _spotify_window():
    """(hwnd, title) of Spotify's main window, (0, '') if none."""
    hwnd = _find_app_window("spotify", timeout=0.0)
    if not hwnd:
        return 0, ""
    for h, _pid, title in _window_list():
        if h == hwnd:
            return hwnd, title or ""
    return hwnd, ""

def _spotify_title_is_track(title):
    """Spotify window title is 'Spotify' idle/search, and
    '<track> - <artist>' (or with bullet) while a track is loaded."""
    t = (title or "").strip()
    return bool(t) and t.lower() not in ("spotify", "spotify premium") \
        and (" - " in t or "•" in t or "·" in t)

def _spotify_query_tokens(query):
    stop = {"by", "the", "a", "an", "song", "track", "official",
            "audio", "video", "lyrics", "feat", "ft"}
    return [w for w in re.findall(r"[a-z0-9]+", (query or "").lower())
            if len(w) > 1 and w not in stop]

def _spotify_norm_word(w):
    """Fuzzy word for Hinglish transcription variants (morning36
    screenshot): Jaadu==Jadu, Raval==Rawal, Toot==Tut,
    Jaaye==Jaai. Folds v/w, long vowels (aa/ee/oo), diphthongs
    (aaye/aai/ay/ai, au/aw) and doubled letters."""
    w = (w or "").lower().replace("w", "v")
    w = w.replace("aaye", "ai").replace("aai", "ai")
    w = re.sub(r"aa+", "a", w)
    w = re.sub(r"ee+", "i", w)
    w = re.sub(r"oo+", "u", w)
    w = w.replace("aye", "ai").replace("ay", "ai")
    w = w.replace("au", "o").replace("aw", "o")
    w = re.sub(r"(.)\1+", r"\1", w)
    return w

def _spotify_norm_words(text):
    return [_spotify_norm_word(w)
            for w in re.findall(r"[a-z0-9]+", (text or "").lower())]

def _spotify_parse_query(query):
    """'Jadu by Darshan Rawal' -> (title_tokens, artist_tokens,
    explicit). Explicit title/artist split means a candidate MUST
    match the title — artist-only playlist/artist cards are wrong
    answers, not fallbacks (morning31 screenshot)."""
    q = (query or "").strip()
    m = re.match(r"(.+?)\s+(?:by|from)\s+(.+)$", q, re.I)
    if m:
        return (_spotify_query_tokens(m.group(1)),
                _spotify_query_tokens(m.group(2)), True)
    m = re.match(r"(.+?)\s+-\s+(.+)$", q)
    if m:
        return (_spotify_query_tokens(m.group(1)),
                _spotify_query_tokens(m.group(2)), True)
    return _spotify_query_tokens(q), [], False

_SPOTIFY_REJECT = ("playlist", "public playlist", "this is ",
                   "monthly listeners", "artist", "album",
                   "podcast", "show", "profile", "discography",
                   "top tracks", "fans also like", "appears on",
                   "compilation", "single •", "ep •")

def _spotify_candidate_score(name, query="", w=0, h=0,
                             is_play=False):
    """Score one UIA element as the requested TRACK, or None to
    reject. Playlist/artist/album cards are rejected unless Ravi
    asked for that type. Explicit 'title by artist' requires a
    fuzzy title match (Jaadu/Jadu)."""
    low = (name or "").lower().strip()
    if not low:
        return None
    qlow = (query or "").lower()
    wants_type = any(k in qlow for k in
                     ("playlist", "album", "artist", "podcast",
                      "daily mix", "mix 1", "mix 2", "mix 3"))
    if not wants_type and any(k in low for k in _SPOTIFY_REJECT):
        return None
    title_tokens, artist_tokens, explicit = \
        _spotify_parse_query(query)
    words = set(_spotify_norm_words(name))
    title_hits = [tok for tok in title_tokens
                  if _spotify_norm_word(tok) in words]
    artist_hits = [tok for tok in artist_tokens
                   if _spotify_norm_word(tok) in words]
    if explicit and title_tokens and not title_hits:
        return None  # artist-only card/row is never the track
    score = 0
    if title_tokens and len(title_hits) == len(title_tokens):
        score += 80  # exact (fuzzy) track title
    score += len(title_hits) * 18
    score += len(artist_hits) * 14
    if artist_tokens and len(artist_hits) == len(artist_tokens):
        score += 20
    if re.search(r"\b\d{1,2}:\d{2}\b", name or ""):
        score += 10  # track row carries duration
    if is_play:
        score += 12 if title_hits else -25
    if w > 420:
        score += 6  # full-width track row
    if h > 90 and 0 < w < 420:
        score -= 35  # square-ish card (playlist/artist), not a row
    if explicit and score < 60:
        return None
    return score

def _spotify_strong_candidate(cand, query=""):
    """Strong enough to click for play: explicit queries need the
    title score; generic queries need a real track row/play."""
    if not cand:
        return False
    _t, _a, explicit = _spotify_parse_query(query)
    return cand[0] >= (60 if explicit else 18)

_SPOTIFY_NAV = {"home", "search", "your library", "create playlist",
                "liked songs", "play", "pause", "next", "previous",
                "shuffle", "repeat", "queue", "connect to a device",
                "miniplayer", "full screen", "go back", "go forward",
                "install app", "notifications", "settings", "more",
                "show all", "see all", "songs", "albums", "artists",
                "playlists", "podcasts", "profiles", "all", "music",
                "podcasts & shows", "follow", "following", "download",
                "add to playlist", "add to liked songs", "like",
                "open in app", "spotify", "search spotify"}

def _spotify_candidates(hwnd, query=""):
    """Track candidates in Spotify window via UIA, best first.
    Scoring/rejection in _spotify_candidate_score: exact fuzzy
    title wins, playlist/artist/album cards rejected.
    Returns [(score, top, name, x, y, el, is_play_button)]."""
    automation, UIA = _uia_automation()
    root = automation.ElementFromHandle(hwnd)
    cond = automation.CreateTrueCondition()
    elements = root.FindAll(UIA.TreeScope_Descendants, cond)
    rect_w = _window_rect(hwnd)
    win_top = rect_w[1] if rect_w else 0
    win_bottom = rect_w[3] if rect_w else 10 ** 9
    out = []
    play_buttons = []  # morning32: top-result pink play button
    for i in range(min(elements.Length, 6000)):
        el = elements.GetElement(i)
        try:
            name = (el.CurrentName or "").strip()
            ctype = el.CurrentControlType
            rect = el.CurrentBoundingRectangle
            off = el.CurrentIsOffscreen
        except Exception:
            continue
        if off or not name or len(name) < 2:
            continue
        w, h = rect.right - rect.left, rect.bottom - rect.top
        if w < 24 or h < 14 or h > 220 or w > 2600:
            continue
        if rect.top < win_top + 40 or rect.bottom > win_bottom - 54:
            continue  # title/search bar + bottom player bar
        low = name.lower().strip()
        if low in _SPOTIFY_NAV:
            continue
        is_play = bool(re.match(r"play\b", low)) and \
            low not in ("play", "play button")
        if low == "play" and w <= 90 and h <= 90:
            # Unnamed top-result play button (pink circle): pair it
            # with the track row on its line below.
            play_buttons.append((rect.left, rect.top, rect.right,
                                 rect.bottom, el))
            continue
        if low in ("play", "pause") or low.startswith(
                ("pause ", "next ", "previous ", "shuffle",
                 "repeat", "enable ", "disable ")):
            continue
        if ctype not in (50000, 50005, 50007, 50020, 50026):
            if not is_play:
                continue
        if re.fullmatch(r"\d{1,2}:\d{2}", low):
            continue
        score = _spotify_candidate_score(name, query, w, h, is_play)
        if score is None:
            continue
        out.append((score, rect.top, name,
                    (rect.left + rect.right) // 2,
                    (rect.top + rect.bottom) // 2, el, is_play,
                    (rect.left, rect.top, rect.right, rect.bottom)))
    # Pair each unnamed play button with the best track row on the
    # same line: that button is the top-result play control Ravi
    # sees (morning32 screenshot), clicking it plays that track.
    for left, top, right, bottom, el in play_buttons:
        cy = (top + bottom) // 2
        rows = [c for c in out if not c[6]
                and c[7][1] - 12 <= cy <= c[7][3] + 12
                and c[7][2] - c[7][0] > 300]
        if not rows:
            continue
        row = max(rows, key=lambda c: c[0])
        out.append((row[0] + 30, top, f"Play {row[2]}",
                    (left + right) // 2, cy, el, True,
                    (left, top, right, bottom)))
    out.sort(key=lambda c: (-c[0], c[1], c[3]))
    seen, deduped = set(), []
    for c in out:
        key = (c[2].lower(), c[3] // 24, c[4] // 24)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(c)
    return deduped

def _parse_clock(text):
    """'0:00' -> 0, '-4:09' -> -249, '1:02:03' -> 3723, else None."""
    m = re.fullmatch(r"(-?)(\d{1,2}):([0-5]\d)(?::([0-5]\d))?",
                     (text or "").strip())
    if not m:
        return None
    sign = -1 if m.group(1) else 1
    if m.group(4) is not None:
        return sign * (int(m.group(2)) * 3600 +
                       int(m.group(3)) * 60 + int(m.group(4)))
    return sign * (int(m.group(2)) * 60 + int(m.group(3)))

def _spotify_player_snapshot(hwnd):
    """Bottom player bar snapshot: play/pause button, elapsed and
    remaining clocks, progress slider value, loaded-track texts.
    Morning33 screenshot: Subhanallah loaded at 0:00 with the Play
    (paused) button showing, yet verify said Playing because a
    stray 'Pause' element + window title 'Spotify Free' passed.
    A snapshot alone never proves playing — progress must advance
    between two snapshots (see _spotify_verify_playing)."""
    _h, title = _spotify_window()
    snap = {"title": title, "playing": None, "elapsed": None,
            "remaining": None, "slider": None, "texts": [],
            "play_el": None, "play_point": None,
            "pause_el": None, "pause_point": None}
    try:
        automation, UIA = _uia_automation()
        root = automation.ElementFromHandle(hwnd)
        cond = automation.CreateTrueCondition()
        elements = root.FindAll(UIA.TreeScope_Descendants, cond)
        rect_w = _window_rect(hwnd)
        bottom = rect_w[3] if rect_w else 10 ** 9
        left = rect_w[0] if rect_w else 0
        right = rect_w[2] if rect_w else 10 ** 9
        mid = (left + right) // 2
        for i in range(min(elements.Length, 6000)):
            el = elements.GetElement(i)
            try:
                name = (el.CurrentName or "").strip()
                rect = el.CurrentBoundingRectangle
                ctype = el.CurrentControlType
            except Exception:
                continue
            if rect.top < bottom - 140:
                continue  # only the bottom player bar decides
            w, h = rect.right - rect.left, rect.bottom - rect.top
            low = name.lower()
            cx, cy = (rect.left + rect.right) // 2, \
                (rect.top + rect.bottom) // 2
            if low in ("play", "pause") and w <= 100 and h <= 100:
                # Centre transport button wins over any other
                # play/pause glyph in the bar.
                key = "play" if low == "play" else "pause"
                prev = snap[key + "_point"]
                if prev is None or abs(cx - mid) < abs(prev[0] - mid):
                    snap[key + "_el"] = el
                    snap[key + "_point"] = (cx, cy)
                continue
            clock = _parse_clock(name)
            if clock is not None:
                if clock < 0:
                    if snap["remaining"] is None:
                        snap["remaining"] = clock
                elif cx < mid and snap["elapsed"] is None:
                    snap["elapsed"] = clock
                continue
            if ctype == 50015 or "progress" in low or \
                    "seek" in low:  # slider / progress bar
                try:
                    pat = el.GetCurrentPattern(10003)  # RangeValue
                    if pat:
                        val = pat.QueryInterface(
                            UIA.IUIAutomationRangeValuePattern
                        ).CurrentValue
                        if w > 150:
                            snap["slider"] = float(val)
                except Exception:
                    pass
                continue
            if name and len(name) >= 2 and rect.left < left + 560 \
                    and low not in _SPOTIFY_NAV:
                snap["texts"].append(name)
        if snap["pause_point"] and not snap["play_point"]:
            snap["playing"] = True
        elif snap["play_point"] and not snap["pause_point"]:
            snap["playing"] = False
        elif snap["pause_point"] and snap["play_point"]:
            # Both glyphs exposed: the one nearer centre is the
            # transport button; the other is a row/miniplayer glyph.
            snap["playing"] = (
                abs(snap["pause_point"][0] - mid) <=
                abs(snap["play_point"][0] - mid))
    except Exception as e:
        _spotify_log(f"player snapshot failed: {e}")
    return snap

def _spotify_playing_state(hwnd):
    """(playing_bool_or_None, title) — snapshot shorthand. NOTE:
    True here only means a Pause button shows; claiming 'Playing'
    requires _spotify_verify_playing (progress advancing)."""
    snap = _spotify_player_snapshot(hwnd)
    return snap["playing"], snap["title"]

def _spotify_snapshot_matches(snap, query):
    """Loaded track matches the requested title (fuzzy). Window
    title 'Spotify Free'/'Spotify' never matches a query."""
    title_tokens, _a, _e = _spotify_parse_query(query)
    if not title_tokens:
        return True
    words = set(_spotify_norm_words(snap.get("title", "")))
    for text in snap.get("texts", []):
        words.update(_spotify_norm_words(text))
    hits = [tok for tok in title_tokens
            if _spotify_norm_word(tok) in words]
    # Morning36: ANY-token matching let a wrong loaded track pass
    # (one shared short word). Require most of the title: all of a
    # 1-2 word title, >=60% of a longer one. Shape of You never
    # matches Tut Jaai Raja Ji.
    need = len(title_tokens) if len(title_tokens) <= 2 else \
        -(-len(title_tokens) * 3 // 5)
    return len(hits) >= need

def _spotify_progress_advanced(a, b):
    """Progress moved between snapshots: elapsed up, remaining
    toward zero, or slider value up. Paused-at-0:00 never moves."""
    if a.get("elapsed") is not None and b.get("elapsed") is not None \
            and b["elapsed"] > a["elapsed"]:
        return True
    if a.get("remaining") is not None and \
            b.get("remaining") is not None and \
            b["remaining"] > a["remaining"]:
        return True
    if a.get("slider") is not None and b.get("slider") is not None \
            and b["slider"] > a["slider"] + 0.001:
        return True
    return False

def _spotify_click_player_button(hwnd, snap, which="play"):
    """Click the player-bar Play/Pause button once: UIA Invoke,
    then a safe mouse point, then the media key as last resort.
    Only called when the snapshot proves that button is showing,
    so this is never a blind toggle guess."""
    el = snap.get(which + "_el")
    if el is not None and _invoke_element(el):
        _spotify_log(f"player {which}: invoke")
        return True
    point = snap.get(which + "_point")
    if point:
        safe, why = _prepare_click_target(
            point[0], point[1], "spotify_resume", wait=0.45)
        if safe:
            _focus_hwnd(hwnd)
            _click_point(point[0], point[1])
            _spotify_log(f"player {which}: mouse {point}")
            return True
        _spotify_log(f"player {which} point unsafe: {why}")
    _send_vk(0xB3)  # media play/pause, state was proven above
    _spotify_log(f"player {which}: media key fallback")
    return True

def _spotify_verify_playing(hwnd, query="", timeout=5.0):
    """STRICT verify (morning33): 'Playing' only when the player
    shows Pause AND progress (elapsed/remaining/slider) advances
    between two snapshots >=1.1s apart AND the loaded track
    matches the query. Track loaded but paused (Play button,
    0:00): click player Play once and re-verify. A Pause glyph
    with title 'Spotify Free' proves nothing."""
    deadline = time.monotonic() + timeout
    baseline = None
    baseline_at = 0.0
    resumed = False
    last_title = ""
    while time.monotonic() < deadline:
        snap = _spotify_player_snapshot(hwnd)
        last_title = snap["title"]
        matches = _spotify_snapshot_matches(snap, query)
        if snap["playing"] is True and matches:
            now = time.monotonic()
            if baseline is None:
                baseline, baseline_at = snap, now
            elif now - baseline_at >= 1.1:
                if _spotify_progress_advanced(baseline, snap):
                    _spotify_log(
                        "verified playing: pause shown, progress "
                        f"{baseline.get('elapsed')}->{snap.get('elapsed')} "
                        f"rem {baseline.get('remaining')}->"
                        f"{snap.get('remaining')} title={last_title!r}")
                    return True, last_title
                # Pause shown but progress frozen: not playing.
                # Re-baseline once; if still frozen at deadline it
                # fails honestly instead of claiming Playing.
                baseline, baseline_at = snap, now
        elif snap["playing"] is False and matches and not resumed:
            # Loaded but paused (screenshot: 0:00, Play showing):
            # press Play once, then strict-verify from scratch.
            resumed = True
            baseline = None
            _spotify_log("track loaded paused; pressing player Play")
            _spotify_click_player_button(hwnd, snap, "play")
            time.sleep(0.4)
            continue
        else:
            baseline = None
        time.sleep(0.25)
    _spotify_log(f"verify FAILED query={query!r} "
                 f"title={last_title!r} resumed={resumed}")
    return False, last_title

def _spotify_resume(query=""):
    """'Why did you stop? Play.' / 'You didn't even play it once.'
    Believe Ravi: re-check the player and FIX it, never argue.
    Loaded+paused -> player Play + strict verify. Already playing
    -> strict verify, no toggle. Wrong/no track + known query ->
    search+play that track. Honest failure otherwise."""
    query = _spotify_clean_query(query) or \
        _ctx_query(_ctx_get(), "spotify")
    ok, note = _open_app_verified("spotify")
    if not ok:
        return False, note
    hwnd, _title = _spotify_window()
    if not hwnd:
        return False, "Spotify window not found (unverified)"
    if not query:
        query = _spotify_current_search_query(hwnd)
    if query:
        _spotify_remember(query)
    snap = _spotify_player_snapshot(hwnd)
    matches = _spotify_snapshot_matches(snap, query)
    _spotify_log(f"resume check query={query!r} "
                 f"playing={snap['playing']} "
                 f"elapsed={snap['elapsed']} matches={matches} "
                 f"title={snap['title']!r}")
    if matches and snap["playing"] is not None:
        verified, title = _spotify_verify_playing(
            hwnd, query, timeout=5.0)
        if verified:
            _music_note_verified("playing")
            return True, "Playing"
        return False, ("The track is loaded in Spotify but I "
                       "couldn't get it playing (unverified)")
    if query:
        return _spotify_search(query, play=True)
    if snap["playing"] is None:
        _send_vk(0xB3)
        verified, _t = _spotify_verify_playing(hwnd, "", timeout=4.0)
        if verified:
            return True, "Playing"
    return False, ("Spotify is open but nothing is loaded to play "
                   "(unverified)")

def _spotify_skip(action):
    """Next/prev verified: track title must change and playback
    re-verified. A media key alone proved nothing (morning33)."""
    ok, note = _open_app_verified("spotify")
    if not ok:
        return False, note
    hwnd, _t = _spotify_window()
    if not hwnd:
        return False, "Spotify window not found (unverified)"
    before = _spotify_player_snapshot(hwnd)
    _send_vk(0xB0 if action == "next_song" else 0xB1)
    deadline = time.monotonic() + 4.0
    while time.monotonic() < deadline:
        time.sleep(0.3)
        snap = _spotify_player_snapshot(hwnd)
        changed = (snap["title"] and before["title"]
                   and snap["title"] != before["title"]) or \
            (set(snap.get("texts") or []) !=
             set(before.get("texts") or []))
        if changed:
            if snap["playing"] is True:
                verified, _t2 = _spotify_verify_playing(
                    hwnd, "", timeout=3.0)
                if verified:
                    return True, ("Next song" if action == "next_song"
                                  else "Previous song")
            return True, ("Next song (unverified playback)"
                          if action == "next_song"
                          else "Previous song (unverified playback)")
    return False, "Track didn't change (unverified)"

def _spotify_open_search(query):
    """Open Spotify, shrink Aria to small overlay, search with the
    query as plain spaces. Morning32: spotify:search: URI rendered
    'Jaadu+by+Darshan+Raval' literally in the search box, so Ctrl+K
    + paste of the cleaned query is primary; the URI (cleaned query,
    percent-encoded) is only a fallback. Returns (hwnd, note)."""
    query = _spotify_clean_query(query)
    ok, note = _open_app_verified("spotify")
    if not ok:
        return 0, note
    hwnd, _title = _spotify_window()
    if not hwnd:
        return 0, "Spotify window not found (unverified)"
    ok, note = _spotify_ctrlk_search(hwnd, query)
    if ok:
        return hwnd, ""
    _spotify_log(f"ctrlk search failed ({note}); URI fallback")
    uri = "spotify:search:" + urllib.parse.quote(query, safe="")
    try:
        os.startfile(uri)
    except Exception as e:
        return 0, f"Spotify search failed: {e}"
    overlay_show_request("spotify_search")
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        hwnd, _title = _spotify_window()
        if hwnd and _foreground_is_app("spotify"):
            return hwnd, ""
        if hwnd:
            _focus_hwnd(hwnd, timeout=0.7)
            if _foreground_is_app("spotify"):
                return hwnd, ""
        time.sleep(0.12)
    return 0, "Spotify didn't come to the front (unverified)"

def _spotify_wait_candidates(hwnd, query, timeout=6.0,
                             require_strong=False):
    """Poll until a STRONG track candidate appears (play), not
    merely the first card Spotify renders — top-result playlist/
    artist cards load before the Songs rows (morning31). Scrolls
    the results down while waiting so track rows load/expose."""
    deadline = time.monotonic() + timeout
    last = []
    scrolls = 0
    # Morning32: results took >3s to expose; scrolling at 1.2s
    # intervals pushed the top result around. Give the top result
    # time to render first, scroll only as a later resort.
    next_scroll = time.monotonic() + 2.6
    while time.monotonic() < deadline:
        try:
            last = _spotify_candidates(hwnd, query)
        except Exception as e:
            _spotify_log(f"uia candidates failed: {e}")
            return []
        if last and (not require_strong
                     or _spotify_strong_candidate(last[0], query)):
            if scrolls and _foreground_is_app("spotify"):
                # Back to the top result before clicking it.
                try:
                    _key_combo((0x24,))  # Home
                    time.sleep(0.35)
                    fresh = _spotify_candidates(hwnd, query)
                    if fresh and _spotify_strong_candidate(
                            fresh[0], query):
                        return fresh
                except Exception:
                    pass
            return last
        if require_strong and scrolls < 3 \
                and time.monotonic() >= next_scroll \
                and _foreground_is_app("spotify"):
            scrolls += 1
            next_scroll = time.monotonic() + 1.6
            _spotify_log(f"no strong track yet; scroll {scrolls}")
            try:
                _key_combo((0x22,))  # PageDown in results
            except Exception:
                pass
        time.sleep(0.25)
    return last

def _spotify_ctrlk_search(hwnd, query):
    """Ctrl+K search with the cleaned plain-space query pasted, so
    the box shows 'Jaadu by Darshan Raval', never plus signs."""
    query = _spotify_clean_query(query)
    if not IS_WINDOWS or DRY_RUN:
        return True, ""
    if not _foreground_is_app("spotify"):
        ok, note = _bring_app_front("spotify", hwnd)
        if not ok:
            return False, note
    _key_combo((0x11, 0x4B))  # Ctrl+K
    time.sleep(0.35)
    _key_combo((0x11, 0x41))  # Ctrl+A
    _paste_text(query)
    return True, ""


def _spotify_current_search_query(hwnd):
    """Query currently in Spotify's search box, '' if unreadable.
    Morning36 context recovery: the search was typed by an
    improvised Live tool (type_text), so session last_query was
    empty and 'play it' resumed the wrong loaded track. The
    visible search box is ground truth for what Ravi searched."""
    if not hwnd or not IS_WINDOWS or DRY_RUN:
        return ""
    try:
        automation, UIA = _uia_automation()
        root = automation.ElementFromHandle(hwnd)
        cond = automation.CreateTrueCondition()
        elements = root.FindAll(UIA.TreeScope_Descendants, cond)
        rect_w = _window_rect(hwnd)
        top = rect_w[1] if rect_w else 0
        for i in range(min(elements.Length, 3000)):
            el = elements.GetElement(i)
            try:
                ctype = el.CurrentControlType
                rect = el.CurrentBoundingRectangle
                name = (el.CurrentName or "").strip()
            except Exception:
                continue
            if ctype != 50004:  # Edit only
                continue
            if rect.top > top + 180 or rect.bottom - rect.top > 90:
                continue  # search box lives in the top bar
            value = ""
            try:
                pat = el.GetCurrentPattern(10002)  # ValuePattern
                if pat:
                    value = (pat.QueryInterface(
                        UIA.IUIAutomationValuePattern
                    ).CurrentValue or "").strip()
            except Exception:
                pass
            text = value or name
            if text and text.lower() not in (
                    "search", "what do you want to play?",
                    "search spotify"):
                return _spotify_clean_query(text)
    except Exception as e:
        _spotify_log(f"search-box read failed: {e}")
    return ""

def _spotify_remember(query):
    """Persist Spotify query/track context on ATTEMPT, not only on
    success (morning36): a failed play must not erase what Ravi
    asked for, or the next 'play it' has no context."""
    q = _spotify_clean_query(query)
    if q:
        queries = _ctx_queries(_ctx_get()); queries["spotify"] = q
        _ctx_set(last_app="spotify", last_site="", last_url="",
                 page="search", queries=queries, query_app="spotify",
                 last_query=q, last_track=q, provenance="verified_action",
                 last_action="spotify_search_play")
    return q

def _spotify_prepare_click(hwnd, x, y):
    """Before ANY Spotify click (morning36): shrink Aria to the
    small overlay, bring Spotify foreground, and POLL until the
    point is actually uncovered — never click/invoke through her
    app window covering the results (screenshot: Aria foreground
    over the right half, click landed nowhere, wrong track
    resumed). Returns (ok, note); ok=False still allows a UIA
    Invoke when Spotify is foreground (invoke needs no point)."""
    overlay_show_request("spotify_click")
    if not IS_WINDOWS or DRY_RUN:
        return True, ""
    _bring_app_front("spotify", hwnd)
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if _foreground_is_app("spotify") and \
                not _point_in_rects(x, y, _aria_window_rects()):
            return True, ""
        time.sleep(0.12)
        if not _foreground_is_app("spotify"):
            _focus_hwnd(hwnd, timeout=0.6)
    if not _foreground_is_app("spotify"):
        return False, ("Spotify didn't come to the front "
                       "(unverified)")
    return False, "point still under Aria's window"

def _spotify_click_candidate(hwnd, cand):
    """Click a track candidate. Morning32 screenshot: Jaadu top
    result + pink play button were visible, but the row-centre
    point sat under Aria's large overlay and the click was
    refused. Order: UIA Invoke on a play button; the row's own
    play-button point (right end of a wide top-result row);
    a safe title-area point (double-click); Invoke as last resort
    when every mouse point is covered."""
    _score, _top, name, x, y, el, is_play = cand[:7]
    rect = cand[7] if len(cand) > 7 else None
    if is_play:
        # Morning36: shrink+foreground+poll BEFORE invoke too.
        _spotify_prepare_click(hwnd, x, y)
        if _foreground_is_app("spotify") or not IS_WINDOWS \
                or DRY_RUN:
            if _invoke_element(el):
                return "invoke-play"
    points = []
    if rect and not is_play and rect[2] - rect[0] > 500:
        # Wide top-result row: pink play button at its right end.
        points.append((rect[2] - 45, (rect[1] + rect[3]) // 2,
                       "mouse-play-button", 1))
        points.append((rect[0] + min(180, (rect[2] - rect[0]) // 4),
                       (rect[1] + rect[3]) // 2,
                       "mouse-double", 2))
    points.append((x, y, "mouse" if is_play else "mouse-double",
                   1 if is_play else 2))
    last_why = "no safe click point"
    for px, py, method, clicks in points:
        safe, why = _spotify_prepare_click(hwnd, px, py)
        if not safe:
            last_why = why
            _spotify_log(f"click point {px},{py} unsafe: {why}; "
                         "trying next point")
            continue
        _focus_hwnd(hwnd)
        for i in range(clicks):
            if i:
                time.sleep(0.09)
            _click_point(px, py)
        return method
    # Invoke only after shrink/foreground attempt, Spotify front.
    _spotify_prepare_click(hwnd, x, y)
    if (_foreground_is_app("spotify") or not IS_WINDOWS
            or DRY_RUN) and _invoke_element(el):
        return "invoke-covered"
    raise RuntimeError(last_why)

def _spotify_search(query, play=False):
    """Deterministic Spotify search/play (morning30).

    URI search -> poll UIA results (no fixed sleeps, no asking Ravi
    to wait) -> click first matching track/play button -> VERIFY
    playing via player Pause button / window title -> retry next
    candidates, then Ctrl+K fallback. 'Playing' only when verified.
    """
    t0 = time.monotonic()
    stages = {}
    def mark(stage):
        stages[stage] = int((time.monotonic() - t0) * 1000)
    query = _spotify_clean_query(query)
    if not query:
        return False, "Blocked: empty Spotify search"
    _spotify_remember(query)
    hwnd, note = _spotify_open_search(query)
    mark("foreground")
    if not hwnd:
        return False, note
    cands = _spotify_wait_candidates(
        hwnd, query, timeout=6.0, require_strong=play)
    mark("results")
    if play and not (cands
                     and _spotify_strong_candidate(cands[0], query)):
        cands = []  # weak/card results: Ctrl+K plain search retry
    if not cands:
        ok, note = _spotify_ctrlk_search(hwnd, query)
        if not ok:
            return False, note
        cands = _spotify_wait_candidates(
            hwnd, query, timeout=6.0, require_strong=play)
        mark("results_ctrlk")
    _spotify_log(f"query={query!r} play={play} candidates="
                 f"{len(cands)} stages={stages} top="
                 + " | ".join(c[2][:44] for c in cands[:3]))
    if not play:
        print(f"[latency] spotify-search total="
              f"{int((time.monotonic()-t0)*1000)}ms stages={stages}",
              flush=True)
        if cands:
            return True, "Searching (verified)"
        return False, ("Spotify search is open but results didn't "
                       "load (unverified)")
    if not cands or not _spotify_strong_candidate(cands[0], query):
        title_tokens, _a, _e = _spotify_parse_query(query)
        wanted = " ".join(title_tokens) or query
        return False, (f"I couldn't find the track '{wanted}' in "
                       "Spotify search (unverified) — I won't play "
                       "a playlist or artist instead")
    last_err = "no candidate verified playing"
    tried = {}
    for attempt in range(5):
        if attempt:
            # Re-fetch: elements/points go stale after a click or
            # navigation; never click a remembered rect blind.
            fresh = _spotify_wait_candidates(
                hwnd, query, timeout=4.0, require_strong=True)
            if fresh and _spotify_strong_candidate(fresh[0], query):
                cands = fresh
        # Same exact row may be retried once after search restore
        # (first click may only have selected it); then move on.
        strong = [c for c in cands
                  if _spotify_strong_candidate(c, query)
                  and tried.get((c[2].lower(), c[3] // 24,
                                 c[4] // 24), 0) < 2]
        if not strong:
            break
        cand = min(strong, key=lambda c: (
            tried.get((c[2].lower(), c[3] // 24, c[4] // 24), 0),
            -c[0], c[1]))
        key = (cand[2].lower(), cand[3] // 24, cand[4] // 24)
        tried[key] = tried.get(key, 0) + 1
        try:
            method = _spotify_click_candidate(hwnd, cand)
        except Exception as e:
            last_err = str(e)
            continue
        mark("click")
        _spotify_log(f"clicked ({method}) {cand[2][:70]!r}")
        verified, title = _spotify_verify_playing(
            hwnd, query, timeout=5.0)
        mark("verify")
        if verified:
            _music_note_verified("playing")
            _spotify_remember(query)
            print(f"[latency] spotify-play total="
                  f"{int((time.monotonic()-t0)*1000)}ms "
                  f"stages={stages} title={title[:70]!r}",
                  flush=True)
            return True, "Playing"
        last_err = f"clicked {cand[2][:50]!r}, title={title[:60]!r}"
        # Wrong/unverified: restore the search results before the
        # next candidate (a click may have opened album/playlist;
        # Alt+Left alone left stale elements — morning36). No blind
        # Enter: it played whatever row happened to be focused.
        if _foreground_is_app("spotify") or not IS_WINDOWS \
                or DRY_RUN:
            _spotify_ctrlk_search(hwnd, query)
    print(f"[latency] spotify-play FAILED total="
          f"{int((time.monotonic()-t0)*1000)}ms stages={stages} "
          f"err={last_err}", flush=True)
    return False, (f"I found '{query}' in Spotify but couldn't "
                   "verify it started playing (unverified)")

def _spotify_search_play(query):
    return _spotify_search(query, play=True)

def _spotify_play_top(query=""):
    """Follow-up 'play the song' / 'open that track': if a track is
    loaded, resume+strict-verify it; else play the top result of
    the last Spotify search. Never a blind media-key toggle, never
    'Playing' from an assumed state."""
    query = _spotify_clean_query(query) or \
        _ctx_query(_ctx_get(), "spotify")
    if not query:
        hwnd0, _t0 = _spotify_window()
        if hwnd0:
            query = _spotify_current_search_query(hwnd0)
    if query:
        _spotify_remember(query)
        # Loaded track may already be the requested one, paused at
        # 0:00 (morning33): resume it instead of re-searching.
        hwnd, _t = _spotify_window()
        if hwnd:
            snap = _spotify_player_snapshot(hwnd)
            if snap["playing"] is not None and \
                    _spotify_snapshot_matches(snap, query):
                return _spotify_resume(query)
        return _spotify_search(query, play=True)
    ok, note = _open_app_verified("spotify")
    if not ok:
        return False, note
    hwnd, _title = _spotify_window()
    if not hwnd:
        return False, "Spotify window not found (unverified)"
    snap = _spotify_player_snapshot(hwnd)
    if snap["playing"] is not None:
        return _spotify_resume("")
    cands = _spotify_wait_candidates(hwnd, "", timeout=3.0)
    for cand in cands[:5]:
        try:
            _spotify_click_candidate(hwnd, cand)
        except Exception:
            continue
        # Verify against the CLICKED candidate's name, never ''
        # (empty query matches any loaded track — morning36).
        cand_query = re.sub(r"^play\s+", "", cand[2], flags=re.I)
        verified, _t = _spotify_verify_playing(
            hwnd, cand_query, timeout=4.0)
        if verified:
            _music_note_verified("playing")
            _spotify_remember(cand_query)
            return True, "Playing"
    return False, ("Spotify is open but I couldn't start a track "
                   "(unverified)")

def _click_text_pick(candidates, target):
    """Pick a click target from [{text,bounds,center,el}] or refuse
    ambiguity (morning38): exact > prefix > contains, smaller
    element wins ties ONLY within the same text; two different
    texts at the best rank = ambiguous, click nothing. Returns
    (candidate_or_None, reason)."""
    want = re.sub(r"\s+", " ", (target or "").strip().lower())
    if not want:
        return None, "empty target"
    ranked = []
    for c in candidates or []:
        name = re.sub(r"\s+", " ", (c.get("text") or "").strip().lower())
        if not name or want not in name:
            continue
        rank = 0 if name == want else 1 if name.startswith(want) else 2
        b = c.get("bounds") or [0, 0, 0, 0]
        area = max(0, b[2] - b[0]) * max(0, b[3] - b[1])
        ranked.append((rank, area, name, c))
    if not ranked:
        return None, "not found"
    ranked.sort(key=lambda r: (r[0], r[1]))
    best_rank = ranked[0][0]
    best_texts = {r[2] for r in ranked if r[0] == best_rank}
    if len(best_texts) > 1 and best_rank > 0:
        return None, (f"ambiguous: {len(best_texts)} different "
                      f"elements match '{target}'")
    return ranked[0][3], ""

def _uia_click_text(target):
    """Find visible UI text via Windows UIAutomation and click the
    unambiguous best match. Ambiguous substring matches click
    nothing (morning38 blind-click hardening)."""
    if _AGENT_DANGER_CLICK.search((target or "").strip()):
        return False, f"'{target[:40]}' needs confirmation"
    try:
        import comtypes.client
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as UIA
        automation = comtypes.client.CreateObject(
            UIA.CUIAutomation, interface=UIA.IUIAutomation)
    except Exception as e:
        return False, (f"I can't read screen text yet (UIAutomation "
                       f"unavailable: {e}). Tell me the exact name and "
                       f"I'll search for it instead.")
    try:
        hwnd = _agent_target_hwnd()
        root = automation.ElementFromHandle(hwnd) if hwnd else \
            automation.GetRootElement()
        cond = automation.CreateTrueCondition()
        elements = root.FindAll(UIA.TreeScope_Descendants, cond)
        cands = []
        for i in range(min(elements.Length, 4000)):
            el = elements.GetElement(i)
            try:
                name = (el.CurrentName or "").strip()
                if el.CurrentIsOffscreen:
                    continue
            except Exception:
                continue
            if not name:
                continue
            rect = el.CurrentBoundingRectangle
            w, h = rect.right - rect.left, rect.bottom - rect.top
            if w <= 0 or h <= 0 or w > 2400 or h > 600:
                continue
            cands.append({"text": name,
                          "bounds": [rect.left, rect.top,
                                     rect.right, rect.bottom],
                          "center": [(rect.left + rect.right) // 2,
                                     (rect.top + rect.bottom) // 2],
                          "el": el})
        best, why = _click_text_pick(cands, target)
        if best is None:
            return False, (f"I couldn't click '{target}' — {why} "
                           f"(unverified).")
        x, y = best["center"]
        if _invoke_patterns(best["el"]):
            return True, "Clicked via UIA (unverified — outcome not checked)"
        safe, why = _prepare_click_target(x, y, "click_text")
        if not safe:
            return False, why
        _click_point(int(x), int(y))
        return True, "Clicked (unverified — outcome not checked)"
    except Exception as e:
        return False, f"Screen-text click failed: {e}"


def _browser_window():
    """hwnd of an open Chrome/Edge window, else 0."""
    hwnd = _find_real_chrome_window()
    if hwnd:
        return hwnd
    return _wait_app_window("edge", timeout=0.4)


# --- morning40: verified browser tab commands ---------------------
# Ravi: "Open a new tab in my Chrome." -> log shows only
# open_app:chrome ran (routing ate "new tab in my" and matched the
# app name), Aria stayed foreground over the anime tab, she said
# Done. Tab commands are now one verified action class: shrink
# Aria, browser verified foreground, snapshot tab count/title/
# address, send the key, poll for the state change, retry only
# new/reopen (a blind retry of close/next would close/skip another
# tab), honest unverified otherwise. Never plain Done unverified.
_TAB_KEYS = {"new": (0x11, 0x54), "close": (0x11, 0x57),
             "next": (0x11, 0x09), "prev": (0x11, 0x10, 0x09),
             "reopen": (0x11, 0x10, 0x54)}
_TAB_NOTES = {"new": "New tab open", "close": "Tab closed",
              "next": "Next tab", "prev": "Previous tab",
              "reopen": "Tab reopened"}

def _browser_tab_snapshot(hwnd):
    """{title,address,count,selected} for a browser window; count
    -1 / selected '' when UIA tab items are unreadable."""
    snap = {"title": "", "address": "", "count": -1, "selected": ""}
    if not hwnd:
        return snap
    for h, _pid, title in _window_list():
        if h == hwnd:
            snap["title"] = title or ""
            break
    try:
        snap["address"] = _browser_address(hwnd) or ""
    except Exception:
        pass
    try:
        automation, UIA = _uia_automation()
        root_el = automation.ElementFromHandle(hwnd)
        cond = automation.CreatePropertyCondition(
            UIA.UIA_ControlTypePropertyId, 50019)  # TabItem
        items = root_el.FindAll(UIA.TreeScope_Descendants, cond)
        names = []
        for i in range(min(items.Length, 200)):
            el = items.GetElement(i)
            try:
                if el.CurrentIsOffscreen:
                    continue
                name = (el.CurrentName or "").strip()
                names.append(name)
                try:
                    pat = el.GetCurrentPattern(10010)  # SelectionItem
                    if pat:
                        from comtypes.gen import UIAutomationClient as _U
                        if pat.QueryInterface(
                                _U.IUIAutomationSelectionItemPattern
                                ).CurrentIsSelected:
                            snap["selected"] = name
                except Exception:
                    pass
            except Exception:
                continue
        if names:
            snap["count"] = len(names)
    except Exception:
        pass
    return snap

def _tab_state_changed(op, before, after):
    """Pure verify predicate (unit-tested): did the tab state move
    the way op requires? Count wins; title/address/selected change
    is the fallback when UIA count is unreadable."""
    bc, ac = before.get("count", -1), after.get("count", -1)
    if op in ("new", "reopen"):
        if bc >= 0 and ac > bc:
            return True
        if bc >= 0 and ac >= 0:
            return False  # count readable and did not grow
        title = (after.get("title") or "").strip().lower()
        addr = (after.get("address") or "").strip().lower()
        if title in ("new tab", "new tab - google chrome",
                     "new tab - microsoft edge") or \
                addr in ("", "chrome://newtab/", "edge://newtab/",
                         "about:blank") and \
                (after.get("title") != before.get("title") or
                 after.get("address") != before.get("address")):
            return True
        return after.get("selected") not in ("", before.get("selected"))
    if op == "close":
        if bc >= 0 and ac >= 0:
            return ac < bc
        return bool(after.get("title")) and \
            after.get("title") != before.get("title")
    # next / prev / switch:N — selection or page must move
    if after.get("selected") and \
            after.get("selected") != before.get("selected"):
        return True
    return (after.get("title") != before.get("title") or
            after.get("address") != before.get("address")) and \
        bool(after.get("title") or after.get("address"))

def _browser_tab(op, browser=""):
    """Verified tab command. (ok, note); ok only when verified."""
    op = (op or "new").strip().lower()
    if op.startswith("switch:"):
        try:
            n = int(op.split(":", 1)[1])
        except ValueError:
            return False, "Blocked: which tab?"
        if not 1 <= n <= 8:
            return False, "Blocked: tab number 1-8"
        keys, note_op = (0x11, 0x30 + n), "switch"
    elif op in _TAB_KEYS:
        keys, note_op = _TAB_KEYS[op], op
    else:
        return False, f"Blocked: unknown tab command '{op}'"
    app = browser if browser in ("chrome", "edge") else ""
    if not app:
        _h, _p, _t, exe = _foreground()
        if exe == "chrome.exe":
            app = "chrome"
        elif exe == "msedge.exe":
            app = "edge"
        elif _find_app_window("chrome"):
            app = "chrome"
        elif _find_app_window("edge"):
            app = "edge"
        else:
            app = "chrome"
    display = APP_DISPLAY.get(app, app.title())
    # Shrink Aria first, then browser VERIFIED foreground — the key
    # must land in Chrome, never in Aria's own window.
    overlay_show_request("browser_tab")
    ok, note = _open_app_verified(app)
    if not ok:
        return False, note
    hwnd = ((_find_real_chrome_window(timeout=2.0) or
             _find_app_window(app, timeout=0.3)) if app == "chrome"
            else _find_app_window(app, timeout=2.0))
    if not hwnd or not _foreground_is_app(app) or (
            app == "chrome" and
            _is_chrome_picker_title(_foreground()[2])):
        return False, (f"{display} didn't come to the front "
                       "(unverified) — no tab key was sent")
    before = _browser_tab_snapshot(hwnd)
    attempts = 2 if note_op in ("new", "reopen") else 1
    for attempt in range(attempts):
        if not _foreground_is_app(app):
            ok, note = _bring_app_front(app, hwnd)
            if not ok:
                return False, note
        _key_combo(keys)
        deadline = time.monotonic() + (2.5 if attempt == 0 else 2.0)
        while time.monotonic() < deadline:
            time.sleep(0.25)
            hwnd = (((_find_real_chrome_window(timeout=0.3) or
                      _find_app_window(app, timeout=0.1))
                     if app == "chrome" else
                     _find_app_window(app, timeout=0.3)) or hwnd)
            after = _browser_tab_snapshot(hwnd)
            if _foreground_is_app(app) and \
                    _tab_state_changed(note_op, before, after):
                label = _TAB_NOTES.get(note_op, "Tab switched")
                return True, f"{label} (verified)"
        # No change seen: loop retries new/reopen once only.
    return False, (f"I sent the tab key to {display} but couldn't "
                   "verify the tab changed (unverified)")

def _url_spec_for_url(url):
    """Structured verify spec for a navigation target URL."""
    host, path, query = _url_parts(url)
    if _is_youtube_host(host):
        if path == "/feed/history":
            return "youtube_history"
        if path == "/results":
            return "youtube_search:" + ((query.get("search_query") or [""])[0])
        if path == "/watch":
            return "youtube_watch"
        if path == "/":
            return "youtube_home"
        return {"host": host, "path": path}
    if host.endswith("google.com") and path == "/search":
        return {"host": host, "path": "/search",
                "query": {"q": (query.get("q") or [""])[0]}}
    return {"host": host, "path": path}

def _browser_app_for_hwnd(hwnd):
    for h, _pid, title in _window_list():
        if h == hwnd:
            low = (title or "").lower()
            return "edge" if "microsoft edge" in low else "chrome"
    return "chrome"

def _navigate_browser(url, new_tab=False):
    """Navigate the SAME browser tab, verified (morning42).

    Screenshot/log: Aria app window foreground over Chrome history,
    "Go to YouTube Home" ran navigate_url but the address stayed
    youtube.com/feed/history. Old code only shrank Aria when the
    first _focus_hwnd FAILED; a focus that succeeded then lost the
    foreground (Aria always-on-top app window) sent Ctrl+L/URL/Enter
    nowhere useful, with no retry. Now: ALWAYS shrink Aria to the
    small overlay first, bring the real browser verified-foreground
    (profile-picker safe), re-check foreground is the browser (not
    Aria) immediately before every key burst, Ctrl+L + Ctrl+A +
    type + Enter, then poll the address bar for the structured
    target and RETRY the whole burst once. No key is ever sent
    while Aria is foreground. No browser yet: launch Chrome with
    Ravi's profile (never webbrowser.open -> picker/new window)."""
    overlay_show_request("navigate")
    hwnd = _browser_window()
    if not hwnd:
        ok, note = _open_app_verified("chrome")
        if not ok:
            ok, note = _open_app_verified("edge")
            if not ok:
                return False, note
        hwnd = _browser_window()
        if not hwnd:
            return False, ("Browser opened but its window didn't "
                           "appear (unverified)")
    app = _browser_app_for_hwnd(hwnd)
    spec = _url_spec_for_url(url)
    last_url = ""
    for attempt in range(2):
        # Shrink + verified foreground before ANY key.
        overlay_show_request("navigate")
        ok, note = _bring_app_front(app, hwnd)
        if not ok:
            # One more shrink/focus cycle: the shell switch takes
            # 1.2-1.7s on Ravi's PC and can race the first focus.
            time.sleep(0.9)
            hwnd = _browser_window() or hwnd
            app = _browser_app_for_hwnd(hwnd)
            ok, note = _bring_app_front(app, hwnd)
            if not ok:
                return False, note
        hwnd = _browser_window() or hwnd
        if not _foreground_is_app(app) or (
                app == "chrome" and
                _is_chrome_picker_title(_foreground()[2])):
            return False, ("Browser didn't stay in front "
                           "(unverified) — no navigation keys sent")
        time.sleep(0.35)
        if new_tab and attempt == 0:
            if not _foreground_is_app(app):
                continue
            _key_combo((0x11, 0x54))  # Ctrl+T
            time.sleep(0.55)
        if not _foreground_is_app(app):
            continue
        _key_combo((0x11, 0x4C))      # Ctrl+L address bar
        time.sleep(0.3)
        if not _foreground_is_app(app):
            continue
        _key_combo((0x11, 0x41))      # Ctrl+A select existing URL
        time.sleep(0.12)
        _paste_text(url)
        time.sleep(0.2)
        if not _foreground_is_app(app):
            continue
        _key_combo((0x0D,))           # Enter
        got, last_url = _wait_browser_url(hwnd, spec, timeout=3.5)
        print(f"[navigate] attempt={attempt + 1} url={url[:70]} "
              f"verified={got} address={last_url[:70]}", flush=True)
        if got:
            return True, "Done"
        # Address unreadable (UIA gap): do not claim, but a second
        # burst could double-navigate; only retry when we can READ
        # a wrong address (the screenshot case: still history).
        if not last_url:
            return True, "Done"
    return False, (f"Navigation unverified: address is "
                   f"{last_url[:90]}, expected {spec}")

_NAV_LABELS = {"home", "shorts", "subscriptions", "you", "history",
               "watch history", "playlists", "watch later", "liked videos",
               "your videos", "downloads", "trending", "music", "gaming",
               "news", "sports", "settings", "help", "send feedback",
               "clear all watch history", "pause watch history",
               "manage all history", "search", "voice search", "create",
               "notifications", "sign in", "skip navigation", "menu",
               "youtube home", "pause", "play", "mute", "full screen"}

def _history_log(step):
    print(f"[history] {step}")
    _log_action("play_history_video", "first", True, step[:180])

def _uia_automation():
    import comtypes.client
    comtypes.client.GetModule("UIAutomationCore.dll")
    from comtypes.gen import UIAutomationClient as UIA
    automation = comtypes.client.CreateObject(
        UIA.CUIAutomation, interface=UIA.IUIAutomation)
    return automation, UIA

def _browser_address(hwnd):
    """Current tab URL from the browser address bar via UIA (scoped to
    the browser window only), '' when unreadable. Morning24: verify
    /watch actually opened instead of claiming Done on history."""
    try:
        automation, UIA = _uia_automation()
        root = automation.ElementFromHandle(hwnd)
        cond = automation.CreateTrueCondition()
        elements = root.FindAll(UIA.TreeScope_Descendants, cond)
        for i in range(min(elements.Length, 800)):
            el = elements.GetElement(i)
            try:
                if el.CurrentControlType != 50004:  # Edit
                    continue
                name = (el.CurrentName or "").lower()
                if "address" not in name and "search" not in name:
                    continue
                pat = el.GetCurrentPattern(10002)  # ValuePattern
                if pat:
                    from comtypes.gen import UIAutomationClient as _U
                    val = pat.QueryInterface(_U.IUIAutomationValuePattern).CurrentValue
                    if val:
                        return str(val)
            except Exception:
                continue
    except Exception as e:
        _history_log(f"address read failed: {e}")
    return ""

def _wait_browser_url(hwnd, spec, timeout=6.0):
    """Poll the address bar until _url_matches(url, spec) — structured
    host/path/query, never a substring (morning38)."""
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        last = _browser_address(hwnd)
        if last and _url_matches(last, spec):
            return True, last
        time.sleep(0.4)
    return False, last

_HISTORY_EXCLUDE_PREFIX = (
    "clear ", "pause ", "manage ", "search", "skip ", "more actions",
    "watch later", "add to", "save to", "share", "download",
    "remove from", "not interested", "don't recommend")
_HISTORY_META_RE = re.compile(
    r"^(\d+:\d{2}(:\d{2})?|\d+(\.\d+)?[kmb]? views?|"
    r"\d+ (second|minute|hour|day|week|month|year)s? ago|"
    r"new|live|premiere|shorts?)$", re.I)
def _history_candidate_filter(rows, rect):
    """Pure history-video filter (morning38). rows are dicts
    {name,ctype,bounds,offscreen,el}; rect is the browser window
    rect so zones are RELATIVE (the old absolute left<200/top<110
    broke when the browser wasn't at the screen origin, and channel
    links / duration / menu buttons became 'videos'). Returns
    sorted [(top,left,name,x,y,el)], deduped by normalized title
    (thumbnail + title link of the same video count once)."""
    if not rect:
        return []
    left, top, right, bottom = rect
    width, height = max(1, right - left), max(1, bottom - top)
    out = []
    for row in rows or []:
        name = (row.get("name") or "").strip()
        bounds = row.get("bounds") or [0, 0, 0, 0]
        w, h = bounds[2] - bounds[0], bounds[3] - bounds[1]
        low = name.lower()
        if row.get("offscreen") or row.get("ctype") not in (50005, 50000):
            continue
        if len(name) < 8 or low in _NAV_LABELS:
            continue
        if any(low.startswith(x) for x in _HISTORY_EXCLUDE_PREFIX):
            continue
        if _HISTORY_META_RE.match(name):
            continue
        # Relative zones: below the top bar, right of the nav rail.
        if bounds[1] < top + height * 0.10:
            continue
        if bounds[0] < left + width * 0.12:
            continue
        if w < 120 or h < 14 or h > 180:
            continue
        if "aria" in low and "anime companion" in low:
            continue
        # Channel-name links are narrow/short; video titles are wide.
        if row.get("ctype") == 50005 and w < 160 and h < 28 \
                and len(name.split()) <= 3:
            continue
        out.append((bounds[1], bounds[0], name,
                    (bounds[0] + bounds[2]) // 2,
                    (bounds[1] + bounds[3]) // 2, row.get("el")))
    out.sort(key=lambda c: (c[0] // 40, c[1]))
    deduped, seen = [], set()
    for c in out:
        key = re.sub(r"[^a-z0-9]+", " ", c[2].lower()).strip()
        # Thumbnail link names often append duration/channel tail.
        key = re.sub(r"\s+\d+ \d{2}( \d{2})?$", "", key)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(c)
    return deduped

def _history_candidates(hwnd):
    """Video candidates on history page, UIA scoped to BROWSER window
    (morning24: whole-desktop scan picked Aria chat / covered points).
    Returns sorted [(top,left,name,x,y,el)] title/thumbnail links."""
    automation, UIA = _uia_automation()
    root = automation.ElementFromHandle(hwnd)
    cond = automation.CreateTrueCondition()
    elements = root.FindAll(UIA.TreeScope_Descendants, cond)
    rows = []
    for i in range(min(elements.Length, 8000)):
        el = elements.GetElement(i)
        try:
            rect = el.CurrentBoundingRectangle
            rows.append({
                "name": (el.CurrentName or "").strip(),
                "ctype": el.CurrentControlType,
                "bounds": [rect.left, rect.top, rect.right,
                           rect.bottom],
                "offscreen": bool(el.CurrentIsOffscreen), "el": el})
        except Exception:
            continue
    return _history_candidate_filter(rows, _window_rect(hwnd))


def _click_point(x, y):
    import ctypes
    from ctypes import wintypes
    user32, _k, _g = _win32()
    old = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(old))
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.12)
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    time.sleep(0.07)
    user32.mouse_event(0x0004, 0, 0, 0, 0)
    time.sleep(0.25)
    user32.SetCursorPos(old.x, old.y)

def _invoke_element(el):
    """UIA InvokePattern click (works even if point partially covered)."""
    try:
        pat = el.GetCurrentPattern(10000)  # InvokePattern
        if not pat:
            return False
        from comtypes.gen import UIAutomationClient as UIA
        pat.QueryInterface(UIA.IUIAutomationInvokePattern).Invoke()
        return True
    except Exception:
        return False

def _uia_click_first_video(hwnd=None):
    """Back-compat wrapper: click first candidate, no verification."""
    hwnd = hwnd or _browser_window()
    if not hwnd:
        return False, "No browser window"
    try:
        cands = _history_candidates(hwnd)
    except Exception as e:
        return False, f"I can't read the history page yet (UIAutomation unavailable: {e})"
    if not cands:
        return False, ("I couldn't spot a video title on the "
                       "history page — tell me its name "
                       "and I'll click it.")
    _t, _l, name, x, y, el = cands[0]
    if not _invoke_element(el):
        safe, why = _prepare_click_target(x, y, "history_video")
        if not safe:
            return False, why
        _click_point(x, y)
    vok, _vnote = _verify_browser_url("youtube_watch", "Playing",
                                      timeout=4.0)
    if vok and _result_verified("play_history_video", True, "Playing"):
        return True, "Playing"
    return False, ("Clicked a history video but couldn't verify "
                   "it opened (unverified)")

def _verify_browser_url(spec, ok_note, timeout=3.0):
    """(ok, note): verified only when the address bar structurally
    matches spec (_url_matches); readable-but-wrong = failure;
    unreadable = ok but explicitly unverified."""
    hwnd = _browser_window()
    if not hwnd:
        return True, f"{ok_note} (unverified — no browser window)"
    got, url = _wait_browser_url(hwnd, spec, timeout=timeout)
    if got:
        return True, f"{ok_note} (verified {url[:90]})"
    if url:
        return False, (f"Navigation unverified: address is "
                       f"{url[:90]}, expected {spec}")
    return True, f"{ok_note} (unverified — address unreadable)"

def _play_history_video():
    """'Play the last video I was playing' (morning24): ALWAYS load
    history fresh same-tab, browser foreground (Aria shrinks if she
    covers it), poll for candidates, click title/thumbnail, VERIFY
    URL becomes /watch, retry next candidates + scroll-to-top +
    keyboard. Done only when verified playing."""
    _history_log("start")
    ok, note = _navigate_browser("https://www.youtube.com/feed/history")
    if not ok:
        return ok, note
    hwnd = _browser_window()
    if not hwnd:
        return False, "No browser window to play in"
    if not _focus_hwnd(hwnd):
        _history_log("browser focus failed, shrinking Aria to overlay")
        overlay_show_request("play_history_video")
        time.sleep(1.4)
        hwnd = _browser_window() or hwnd
        _focus_hwnd(hwnd)
    got, url = _wait_browser_url(hwnd, "youtube_history", timeout=6.0)
    _history_log(f"history url={'ok' if got else 'unread'} {url[:80]}")
    # morning28: shrink Aria to overlay BEFORE any click and bring
    # the browser foreground — never click through her app window.
    overlay_show_request("play_history_video")
    time.sleep(0.9)
    hwnd = _browser_window() or hwnd
    _focus_hwnd(hwnd)
    time.sleep(1.6)  # list renders
    _focus_hwnd(hwnd)
    last_err = "no candidates"
    for attempt in range(4):
        try:
            cands = _history_candidates(hwnd)
        except Exception as e:
            return False, f"I can't read the history page yet (UIAutomation unavailable: {e})"
        _history_log(f"attempt {attempt+1} candidates={len(cands)} "
                     + " | ".join(c[2][:40] for c in cands[:3]))
        if not cands:
            last_err = "no video candidates on history page"
            time.sleep(1.5)
            continue
        # Try top few distinct candidates this attempt
        tried = 0
        for _t, _l, name, x, y, el in cands[:4]:
            _focus_hwnd(hwnd)
            method = "invoke" if _invoke_element(el) else "mouse"
            if method == "mouse":
                safe, why = _prepare_click_target(
                    x, y, "play_history_video")
                if not safe:
                    _history_log(f"click refused: {why}")
                    last_err = why
                    continue
                _focus_hwnd(hwnd)
                _click_point(x, y)
            tried += 1
            _history_log(f"clicked ({method}) {name[:60]!r} at {x},{y}")
            got, url = _wait_browser_url(hwnd, "youtube_watch", timeout=4.0)
            if got:
                _history_log(f"verified watch {url[:90]}")
                return True, "Playing"
            _history_log(f"not watch yet url={url[:80]}")
            if url and not _url_matches(url, "youtube_history"):
                # Navigated somewhere else (channel etc): go back
                _key_combo((0x12, 0x25))  # Alt+Left
                time.sleep(1.2)
                break
        if attempt == 1:
            # Scroll to top, list may have been mid-scroll
            _focus_hwnd(hwnd)
            _key_combo((0x24,))  # Home
            time.sleep(1.0)
        elif attempt == 2:
            # Keyboard fallback: click page body area then Tab+Enter
            # is unreliable; instead re-navigate history and retry.
            _navigate_browser("https://www.youtube.com/feed/history")
            time.sleep(2.2)
            hwnd = _browser_window() or hwnd
            _focus_hwnd(hwnd)
    _history_log(f"failed: {last_err}")
    return False, ("History is open but I couldn't start the first "
                   "video — tell me its name and I'll click it.")

def _youtube_search_url(title):
    return ("https://www.youtube.com/results?search_query="
            + urllib.parse.quote_plus(title[:200]))

def _youtube_click_candidates(title):
    """UIA search strings for the first result: full title, then a
    shorter prefix (the real title may differ slightly from what Ravi
    said, e.g. punctuation/subtitle)."""
    words = title.split()
    out = [title]
    if len(words) > 4:
        out.append(" ".join(words[:4]))
    return out

def _youtube_click_first(title):
    """Background: after the results page loads, click the matching
    video via UIA. Only while a YouTube page is foreground (so the
    same words in Aria's chat bubble can never be clicked); on any
    failure the search page simply stays open as the fallback."""
    try:
        for wait in (3.0, 2.0):  # results render; one recheck
            time.sleep(wait)
            _hwnd, _pid, fg_title, _exe = _foreground()
            if _title_is_youtube(fg_title):
                break
        else:
            _log_action("youtube_play", title, True,
                        "search page open; YouTube not foreground, "
                        "left it for Ravi to pick")
            return
        for cand in _youtube_click_candidates(title):
            ok, note = _uia_click_text(cand)
            if ok:
                _log_action("youtube_play", title, True,
                            f"clicked first match: {note}")
                return
        _log_action("youtube_play", title, True,
                    "search page open; no result auto-clicked, "
                    "left it for Ravi to pick")
    except Exception as e:
        _log_action("youtube_play", title, False,
                    f"auto-click failed, search page open: {e}")

def _youtube_play(title, new_tab=False):
    """Synchronous + verified: navigate, click first match, verify
    /watch. Never instant fake Playing (audit critical)."""
    ok, note = _navigate_browser(_youtube_search_url(title),
                                 new_tab=new_tab)
    if not ok:
        return False, note
    for wait in (2.5, 2.0):
        time.sleep(wait)
        _hwnd, _pid, fg_title, _exe = _foreground()
        if _title_is_youtube(fg_title):
            break
    else:
        return False, ("Search page open; YouTube not in front, "
                       "so I didn't play it (unverified)")
    for cand in _youtube_click_candidates(title):
        ok, note = _uia_click_text(cand)
        if ok:
            vok, vnote = _verify_browser_url("youtube_watch",
                                             "Playing", timeout=4.0)
            if vok and not _note_unverified(vnote) and \
                    _result_verified("youtube_play", True, "Playing"):
                return True, "Playing"
            return False, ("Clicked a result but couldn't verify "
                           "the video opened (unverified)")
    return False, ("Search page open; I couldn't spot that video "
                   "to click (unverified)")

def detect_music_keyword(text):
    """Server-side music keyword fallback (mirrors client). Order matters:
    'play the last track' = resume, NOT previous-track. Bare 'stop'/'again'
    are music commands (Ravi 2026-12-25) unless clearly dance/talking."""
    t = (text or "").lower().strip()
    if re.search(r"\b(video|youtube|history)\b", t) and "spotify" not in t:
        return None  # explicit video context wins over Spotify resume
    bare = re.sub(r"[^a-z ]", "", t).strip()
    bare = re.sub(r"\s+", " ", bare)
    if re.search(r"\bstop\b[^.]*\b(danc\w*|talking|speaking|singing)\b", t) or \
       re.search(r"\b(dance|dancing) stop\b", t):
        return None  # dance/talking stop, not music
    if re.search(r"\b(next|skip)( the)? (song|track)\b", t):
        return "next_song"
    if re.search(r"\b(previous|prev)( the)? (song|track)\b", t) or \
       re.search(r"\bgo back to (the )?(previous|last) (song|track)\b", t):
        return "prev_song"
    if bare in ("stop", "stop it", "pause", "pause it", "ruk", "ruko",
                "band karo", "band kar do", "music band karo",
                "gana band karo") or \
       re.search(r"\b(pause|stop)( the)? (music|song|track|spotify)\b", t) or \
       re.search(r"\b(music|gana) band (karo|kar do)\b", t):
        return "pause_music"
    if bare in ("again", "play again", "again play", "phir se",
                "phir se chalao", "dobara chalao") or \
       re.search(r"\b(play|resume|start)\b[^.]*\b(music|song|track|spotify)\b", t) or \
       re.search(r"\b(play|resume) (it|that|the current|current|the last|last|again)\b", t) or \
       re.search(r"^\s*(play|resume)\s*[.!]?\s*$", t) or \
       re.search(r"\b(gana|music) (chalao|bajao|play karo|laga do)\b", t):
        return "play_music"
    return None

_APP_NAME_RE = (r"(google chrome|microsoft edge|file explorer|"
                r"task ?manager|vs ?code|notepad|calculator|calc|explorer|"
                r"chrome|edge|spotify|vscode|code|paint|settings)")

_SITE_URLS = {"youtube": "https://www.youtube.com",
              "instagram": "https://www.instagram.com",
              "github": "https://github.com",
              "whatsapp": "https://web.whatsapp.com",
              "google": "https://www.google.com",
              "gmail": "https://mail.google.com"}
_DOMAIN_RE = re.compile(
    r"^(?:https?://)?((?:[a-z0-9-]+\.)+[a-z]{2,})(/\S*)?$")

def _clean_query(q):
    return (q or "").strip().strip("\"'").rstrip(".!?").strip()

def _domain_url(q):
    """'youtube.com' -> 'https://youtube.com', else None."""
    m = _DOMAIN_RE.match(_clean_query(q).lower())
    return "https://" + m.group(1) + (m.group(2) or "") if m else None

def detect_web_keyword(t):
    """Compound/search/open-site commands, brain-independent (Ravi:
    'open chrome and search youtube.com' opened Chrome but never
    searched, then brain Errno22). Returns (action, arg) or None."""
    # open youtube(.com) and search X -> YouTube search
    m = re.search(r"\bopen\s+(?:youtube(?:\.com)?)\b[^.]*?\bsearch\s+(?:for\s+)?(.+)$", t, re.I)
    if m:
        return ("youtube_search", _clean_query(m.group(1)))
    # open <browser> and search X -> domain opens, words google-search
    m = re.search(r"\bopen\s+(?:google chrome|chrome|microsoft edge|edge|browser)\b[^.]*?\bsearch\s+(?:for\s+)?(.+)$", t, re.I)
    if m:
        q = _clean_query(m.group(1))
        url = _domain_url(q)
        return ("open_url", url) if url else ("google_search", q)
    # search X on youtube / search youtube for X / youtube search X
    m = re.search(r"\bsearch\s+(?:for\s+)?(.+?)\s+on\s+youtube\b", t, re.I) or \
        re.search(r"\b(?:search youtube for|youtube search|play on youtube)\s+(.+)$", t, re.I)
    if m:
        return ("youtube_search", _clean_query(m.group(1)))
    # search X on google / google search X / search for X / search X
    m = re.search(r"\bsearch\s+(?:for\s+)?(.+?)\s+on\s+google\b", t, re.I) or \
        re.search(r"\b(?:google search|search google for|search for|search)\s+(.+)$", t, re.I)
    if m:
        q = _clean_query(m.group(1))
        if q:
            url = _domain_url(q)
            return ("open_url", url) if url else ("google_search", q)
    # open <site>.com / open youtube|instagram|github|...
    m = re.search(r"\bopen\s+(\S+\.\S+)", t, re.I)
    if m:
        url = _domain_url(m.group(1))
        if url:
            return ("open_url", url)
    m = re.search(r"\bopen\s+(youtube|instagram|github|google|gmail)\b", t, re.I) or \
        re.search(r"\bopen\s+(whatsapp)\s+web\b", t, re.I)
    if m:
        return ("open_url", _SITE_URLS[m.group(1)])
    return None

_QUOTE = r"[\"“”'‘’]"
def _extract_typed(rest):
    """Quoted text verbatim, else the rest (trailing please/period cut)."""
    rest = re.sub(r"^[-:\u2013\u2014]\s*", "", (rest or "").strip())
    m = re.match(_QUOTE + r"(.+?)" + _QUOTE + r"\s*(?:please)?[.!]?\s*$",
                 rest, re.S)
    if m:
        return m.group(1)
    m = re.match(_QUOTE + r"(.+)", rest, re.S)
    if m:
        return m.group(1).rstrip("\"“”'‘’ ")
    return re.sub(r"\s+please[.!]?$", "", rest).rstrip(".!").strip()

def detect_whatsapp_keyword(text):
    """WhatsApp commands. SEND only when the command says send/bhej;
    otherwise the message is typed as a draft for confirmation."""
    t = text.strip()
    # send (a) message to X on whatsapp saying Y  -> explicit send
    m = re.search(r"\bsend\s+(?:a\s+)?(?:message\s+)?to\s+(.+?)\s+on\s+whatsapp\b"
                  r"(?:\s+(?:saying|that|:)\s*(.+))?$", t, re.I)
    if m and m.group(2):
        return ("whatsapp_message",
                f"{m.group(1).strip()}|1|{_extract_typed(m.group(2))}")
    # send Y to X on whatsapp -> explicit send
    m = re.search(r"\bsend\s+(.+?)\s+to\s+(.+?)\s+on\s+whatsapp\b"
                  r"[.!]?$", t, re.I)
    if m:
        return ("whatsapp_message",
                f"{m.group(2).strip()}|1|{_extract_typed(m.group(1))}")
    # message/text X on whatsapp saying Y -> draft
    m = re.search(r"\b(?:message|text)\s+(.+?)\s+on\s+whatsapp\b"
                  r"(?:\s+(?:saying|that|:)\s*(.+))?$", t, re.I)
    if m:
        if m.group(2):
            return ("whatsapp_message",
                    f"{m.group(1).strip()}|0|{_extract_typed(m.group(2))}")
        return ("whatsapp_chat", m.group(1).strip())
    # open whatsapp ... chat with X ... type/write/say Y [and send]
    m = re.search(r"\bwhatsapp\b[^.]*?\bchat\s+with\s+(.+?)"
                  r"(?:\s+and\s+(type|write|say|send)\s+(.+))?$", t, re.I)
    if m:
        contact = m.group(1).strip().rstrip(".!")
        if m.group(3):
            send = "1" if m.group(2).lower() == "send" or \
                re.search(r"\band\s+send\s*(?:it)?[.!]?\s*$", t, re.I) else "0"
            return ("whatsapp_message",
                    f"{contact}|{send}|{_extract_typed(m.group(3))}")
        return ("whatsapp_chat", contact)
    # whatsapp pe X ko "Y" bhej do / likh do (Hinglish)
    m = re.search(r"\bwhatsapp\s+(?:pe|par)\s+(.+?)\s+ko\s+(.+?)\s+"
                  r"(bhej\s+do|bhejdo|likh\s+do|likhdo)\b", t, re.I)
    if m:
        send = "1" if m.group(3).lower().startswith("bhej") else "0"
        return ("whatsapp_message",
                f"{m.group(1).strip()}|{send}|{_extract_typed(m.group(2))}")
    return None

def detect_type_keyword(text):
    """open <app> and type X / type "X" [in <app>] / type this: X.
    Case is preserved exactly as Ravi wrote it."""
    t = text.strip()
    m = re.search(r"\bopen\s+" + _APP_NAME_RE +
                  r"\b[^.]*?\band\s+(type|write)\s+(.+)$", t, re.I)
    if m:
        app = APP_ALIASES.get(m.group(1).lower(), m.group(1).lower())
        rest = m.group(3).strip()
        # "write a poem" = compose request for the brain, not literal text
        if m.group(2).lower() == "write" and \
                re.match(r"(a|an|the)\s+\w+", rest, re.I) and \
                not re.match(_QUOTE, rest):
            return None
        typed = _extract_typed(rest)
        if typed:
            return ("open_and_type", f"{app}|{typed}")
    # Plain dictation (morning20): "[so now|now|please|...] type X"
    # types X into the FOCUSED/existing window — never opens an app,
    # never reuses an earlier text. ("So now type Avengers are good"
    # previously matched nothing, so the brain reopened Notepad with
    # the previous 9-char text.) Explicit "in <app>" still opens it.
    m = re.match(r"(?:(?:so\s+now|now|so|then|please|okay|ok|aria|"
                 r"hey\s+aria|can\s+you|could\s+you)[\s,]+)*"
                 r"type\s+(?:(?:this|the\s+following)\s*[:\-\u2013]\s*)?"
                 r"(.+)$", t, re.I | re.S)
    if m:
        rest = m.group(1).strip()
        if rest and not re.match(r"(?:of\b|(?:in|into)\s+"
                                 + _APP_NAME_RE + r"\b)", rest, re.I):
            am = re.match(r"(.+?)\s+(?:in|into)\s+" + _APP_NAME_RE +
                          r"\s*[.!]?$", rest, re.I | re.S)
            if am:
                app = APP_ALIASES.get(am.group(2).lower(),
                                      am.group(2).lower())
                typed = _extract_typed(am.group(1))
                if typed:
                    return ("open_and_type", f"{app}|{typed}")
            typed = _extract_typed(rest)
            if typed:
                return ("type_text", typed)
    m = re.search(r"\b(?:type|write)\s+" + _QUOTE + r"(.+?)" + _QUOTE +
                  r"(?:\s+in\s+" + _APP_NAME_RE + r")?\s*[.!]?\s*$", t, re.I | re.S)
    if m:
        if m.group(2):
            app = APP_ALIASES.get(m.group(2).lower(), m.group(2).lower())
            return ("open_and_type", f"{app}|{m.group(1)}")
        return ("type_text", m.group(1))
    m = re.search(r"\btype\s+(?:this|the following)\s*:\s*(.+)$", t, re.I | re.S)
    if m:
        return ("type_text", _extract_typed(m.group(1)))
    return None

def detect_general_keyword(text):
    """Scroll / shortcuts / copy-paste / files / folders / click."""
    t = text.strip(); low = t.lower()
    if re.fullmatch(r"(send it|send now|send the message|bhej do|bhejdo)[.!]?", low):
        return ("send_draft", "")
    m = re.search(r"\bscroll\s+(up|down)\b(\s+(more|a lot|lot))?", low)
    if m:
        return ("scroll", m.group(1) + ("|6" if m.group(2) else "|3"))
    m = re.search(r"\bpress\s+(ctrl\+[a-z]|enter|escape|esc|tab|backspace|"
                  r"page ?down|page ?up|home|end)\b", low)
    if m:
        key = m.group(1).replace(" ", "")
        named = {"ctrl+c": "copy", "ctrl+v": "paste", "ctrl+x": "cut",
                 "ctrl+a": "select_all", "ctrl+z": "undo", "ctrl+y": "redo",
                 "ctrl+s": "save", "ctrl+f": "find", "ctrl+t": "new_tab",
                 "ctrl+w": "close_tab", "ctrl+r": "refresh",
                 "ctrl+l": "address_bar", "ctrl+b": "bold",
                 "ctrl+i": "italic", "ctrl+p": "print", "esc": "escape",
                 "pagedown": "page_down", "pageup": "page_up"}
        name = named.get(key, key)
        if name in SHORTCUTS:
            return ("press_shortcut", name)
    for pat, name in ((r"^(copy( this| it)?|ctrl\+c)[.!]?$", "copy"),
                      (r"^(paste( this| it| here)?|ctrl\+v)[.!]?$", "paste"),
                      (r"^select all[.!]?$", "select_all"),
                      (r"^(undo|ctrl\+z)[.!]?$", "undo"),
                      (r"^(redo|ctrl\+y)[.!]?$", "redo"),
                      (r"^save( this| it| the file)?[.!]?$", "save"),
                      (r"^(close (the )?window|alt\+f4)[.!]?$", "close_window"),
                      (r"^(minimi[sz]e( the)?( window)?)[.!]?$", "minimize_window"),
                      (r"^(maximi[sz]e( the)?( window)?)[.!]?$", "maximize_window")):
        if re.match(pat, low):
            return ("press_shortcut", name)
    m = re.search(r"\bopen\s+(?:file\s+)?([a-z]:\\[^\"]+|\"[^\"]+\")", t, re.I)
    if m and ("\\" in m.group(1)):
        return ("open_file", m.group(1).strip("\""))
    m = re.search(r"\bopen\s+(?:my\s+)?(downloads|documents|desktop|pictures|videos)"
                  r"(?:\s+folder)?\b", low)
    if m:
        return ("open_file", str(Path.home() / m.group(1).title()))
    m = re.search(r"\bclick\s+(?:at\s+)?(\d{1,3})\s*[,x]\s*(\d{1,3})\s*%", low)
    if m:
        return ("click_rel", f"{min(100,int(m.group(1)))},{min(100,int(m.group(2)))}")
    if re.search(r"\bclick\s+(in\s+the\s+)?cent(er|re)\b", low):
        return ("click_rel", "50,50")
    return None


def detect_screen_keyword(text):
    """Spotify search+play, YouTube history, click visible text."""
    t = text.strip()
    # YouTube history
    if re.search(r"\b(open|show|go to)\b[^.]*\byoutube\b[^.]*\bhistory\b", t, re.I) or \
       re.search(r"\byoutube history\b", t, re.I):
        return ("youtube_history", "")
    # Spotify: open spotify search X and play / play X on spotify /
    # search X on spotify and play it
    m = re.search(r"\b(?:open\s+)?spotify\b[^.]*?\bsearch\s+(?:for\s+)?(.+?)"
                  r"(\s+and\s+(?:play|open)(?:\s+(?:it|that|this|the song|that song|the track|that track|song|track))?)?[.!]?$", t, re.I) or \
        re.search(r"\bsearch\s+(?:for\s+)?(.+?)\s+on\s+spotify\b"
                  r"(\s+and\s+(?:play|open)(?:\s+(?:it|that|this|the song|that song|the track|that track|song|track))?)?[.!]?$", t, re.I) or \
        re.search(r"\bplay\s+(.+?)\s+on\s+spotify\b[.!]?$", t, re.I)
    if m:
        play = bool(m.lastindex and m.lastindex >= 2 and m.group(2)) or \
            bool(re.match(r"\s*play\b", t, re.I))
        q = _clean_query(m.group(1))
        q = re.sub(r"\s+and\s+(?:play|open)(?:\s+(?:it|that|this|the song|that song|the track|that track|song|track))?$", "", q, flags=re.I)
        if q and q.lower() not in ("music", "song", "the song", "it"):
            # Search-only unless he said play (morning29).
            return ("spotify_search_play" if play
                    else "spotify_search", q)
    # click/open <visible text> on screen
    m = re.search(r"\b(?:click|open|tap)\s+(?:on\s+)?" + _QUOTE + r"(.+?)" +
                  _QUOTE + r"(?:\s+on\s+(?:the\s+)?screen)?[.!]?$", t, re.I) or \
        re.search(r"\b(?:click|tap)\s+(?:on\s+)?(.+?)(?:\s+on\s+(?:the\s+)?screen)?[.!]?$",
                  t, re.I) or \
        re.search(r"\bopen\s+(.+?)\s+on\s+(?:the\s+)?screen[.!]?$", t, re.I)
    if m:
        target = _extract_typed(m.group(1))
        if target and target.lower() not in ("it", "that", "this"):
            return ("click_text", target)
    return None

_CMD_PREFIX = (r"(?:(?:so\s+now|now|so|then|please|okay|ok|aria|"
               r"hey\s+aria|can\s+you|could\s+you)[\s,]+)*")
def detect_youtube_play_keyword(text):
    """'Play the <title> video' / 'play <title> on youtube' ->
    youtube_play (search results + auto-click first match), never
    just the YouTube home page (morning20 screenshot). Spotify/song
    commands are NOT captured: 'spotify' anywhere, or a song/music/
    track title without an explicit video/youtube marker, falls
    through to the Spotify/music paths."""
    t = (text or "").strip()
    if "spotify" in t.lower():
        return None
    m = re.match(_CMD_PREFIX + r"(?:open\s+youtube\s+and\s+)?"
                 r"(?:play|watch)\s+(?:the\s+)?(?:youtube\s+)?"
                 r"(?:video\s+)?" + _QUOTE + r"(.+?)" + _QUOTE +
                 r"(?:\s+(?:video|on\s+youtube))?\s*[.!]?$",
                 t, re.I | re.S)
    if m:
        title = m.group(1).strip()
        return ("youtube_play", title) if len(title) >= 3 else None
    m = re.match(_CMD_PREFIX + r"(?:open\s+youtube\s+and\s+)?"
                 r"(?:play|watch)\s+(.+?)\s*[.!]?$", t, re.I | re.S)
    if not m:
        return None
    title, explicit = m.group(1).strip(), False
    for pat in (r"\s+on\s+youtube$", r"\s+video$",
                r"\s+please$"):
        stripped = re.sub(pat, "", title, flags=re.I)
        if stripped != title:
            explicit = explicit or "please" not in pat
            title = stripped.strip()
    for pat in (r"^(?:the\s+)?youtube\s+(?:video\s+)?",
                r"^(?:the\s+)?video\s+"):
        stripped = re.sub(pat, "", title, flags=re.I)
        if stripped != title:
            explicit, title = True, stripped.strip()
    title = re.sub(r"^the\s+", "", title, flags=re.I).strip()
    low = title.lower()
    if len(title) < 3 or low in ("it", "that", "this", "again",
                                  "music", "song", "the song"):
        return None
    if re.match(r"(?:last|current|next|previous|prev)\b", low):
        return None  # music resume/skip, not a video title
    if not explicit and re.search(r"\b(?:song|music|track|audio)\b", low):
        return None  # song command -> Spotify/music paths
    if not explicit and len(title.split()) < 3:
        return None  # 'play kesariya' etc: ambiguous, brain/Spotify
    return ("youtube_play", title)

_YT_PAGES = {"history": "https://www.youtube.com/feed/history",
             "watch history": "https://www.youtube.com/feed/history",
             "subscriptions": "https://www.youtube.com/feed/subscriptions",
             "home": "https://www.youtube.com",
             "homepage": "https://www.youtube.com",
             "home page": "https://www.youtube.com",
             "main page": "https://www.youtube.com",
             "shorts": "https://www.youtube.com/shorts",
             "trending": "https://www.youtube.com/feed/trending",
             "library": "https://www.youtube.com/feed/library",
             "watch later": "https://www.youtube.com/playlist?list=WL",
             "liked videos": "https://www.youtube.com/playlist?list=LL",
             "playlists": "https://www.youtube.com/feed/playlists"}

# --- morning28: deterministic history-play + YouTube nav ---
# Root cause of the blind click: aria_fast only knew simple_fast_path/
# instant_router, neither routed "play the last video I was playing"
# to play_history_video, so Live improvised navigate+press/click_xy
# and claimed success. These phrases are now deterministic in EVERY
# entry point (aria_fast, instant router, chat, Live transcript
# intercept) and always run the verified play_history_video sequence.
def _norm_cmd(text):
    t = re.sub(r"\s+", " ", (text or "").strip().lower()
               .replace(",", " ")).strip(" .!?¿¡")
    t = re.sub(r"\s+please$", "", t).strip(" .!?")
    t = re.sub(r"^(?:(?:so now|now|so|then|please|okay|ok|aria|"
               r"hey aria|can you|could you|will you|"
               r"i want you to|i need you to)[\s,]+)+", "", t)
    t = re.sub(r"\s+please$", "", t).strip(" .!?")
    return t

def detect_history_play(text, ctx=None):
    """'play/open/watch/resume/continue the last/first/latest/
    previous video [I was playing/watching] [in my history]' and
    history-context 'play the last one' -> play_history_video.
    Never captures song/music/Spotify commands."""
    t = _norm_cmd(text)
    if not t or "spotify" in t:
        return None
    if re.search(r"\b(song|music|track|gana)\b", t) and \
            not re.search(r"\b(video|history)\b", t):
        return None
    # Compound lead-ins: the history part is the real command.
    t = re.sub(r"^(?:open|go to|show)(?: my)? youtube"
               r"(?: history)? and ", "", t)
    t = re.sub(r"^(?:open|go to|show)(?: my)?"
               r"(?: youtube)? history and ", "", t)
    ctx = ctx if ctx is not None else _ctx_get()
    in_ctx = ctx.get("page") == "history" or \
        ctx.get("last_site") == "youtube"
    verb = r"(?:play|open|watch|resume|continue|start)"
    ordinal = r"(?:last|first|latest|previous|top|recent|most recent)"
    # After a YouTube SEARCH, 'play the first video' = first search
    # result, NOT history (chain simulation morning42).
    if ctx.get("page") == "search" and re.fullmatch(
            rf"{verb}(?: the| my)? (?:first|top) video", t):
        q = _ctx_queries(ctx).get("youtube", "")
        if q:
            return ("youtube_play", q)
    hist = (r"(?: (?:in|on|from) (?:my )?(?:youtube )?"
            r"(?:watch )?history(?: page)?)?")
    was = r"(?: (?:that |which )?i was (?:playing|watching))?"
    patterns = [
        # play the last/first/latest/previous video [I was watching]
        # [in my history]  (+ 'play my last video', '... on youtube')
        rf"{verb}(?: the| my)? {ordinal}(?: youtube)? video{was}{hist}",
        rf"{verb}(?: the| my)? {ordinal} video"
        rf"(?: (?:in|on|from) youtube){hist}",
        rf"{verb}(?: the| my)? video{was}{hist}",
        rf"{verb}(?: the| my)? {ordinal} video"
        rf"(?: i (?:watched|played|was watching|was playing))?{hist}",
        # play the first video in/on/from history (no ordinal needed
        # is covered above via 'the video'; explicit history forms:)
        rf"{verb}(?: the| my)?(?: {ordinal})? video"
        rf" (?:in|on|from) (?:my )?(?:youtube )?(?:watch )?history"
        rf"(?: page)?",
        rf"{verb} (?:it|that|this)(?: one)?"
        rf" (?:in|on|from) (?:my )?(?:youtube )?(?:watch )?history",
        rf"{verb} from (?:my )?(?:youtube )?(?:watch )?history",
        # resume/continue watching [the last video / where I left off]
        rf"(?:resume|continue) watching(?: the| my)?"
        rf"(?: {ordinal})? video{hist}",
        rf"(?:resume|continue)(?: watching)? where i left off{hist}",
    ]
    if any(re.fullmatch(p, t) for p in patterns):
        # 'play the video' alone is too vague without history/was/ctx
        if t in ("play the video", "open the video", "watch the video",
                 "play video", "open video") and not in_ctx:
            return None
        return ("play_history_video", "first")
    # 'play the last one' — only with history/youtube context or an
    # explicit history tail.
    if re.fullmatch(rf"{verb}(?: the| my)? {ordinal}(?: one)?{was}"
                    rf"(?: (?:in|on|from) (?:my )?(?:youtube )?"
                    rf"(?:watch )?history)?", t):
        if in_ctx or "history" in t or "youtube" in t:
            return ("play_history_video", "first")
        # Browser already sitting on YouTube/history manually (no
        # session context): foreground title is the context.
        try:
            fg_title = (_foreground()[2] or "").lower()
        except Exception:
            fg_title = ""
        if "youtube" in fg_title or "history" in fg_title:
            return ("play_history_video", "first")
    if in_ctx and re.fullmatch(
            rf"{verb} (?:it|that|this)(?: one)?", t) and \
            ctx.get("page") == "history":
        return ("play_history_video", "first")
    if in_ctx and re.fullmatch(r"(?:resume|continue) watching", t):
        return ("play_history_video", "first")
    if re.fullmatch(rf"{verb}(?: the| my)? (?:last|latest|recently)"
                    rf" watched video{hist}", t):
        return ("play_history_video", "first")
    # Hinglish: 'last/pichla video chalao', 'history se last video
    # chalao/play karo'
    if re.fullmatch(r"(?:history se )?(?:last|pichla|previous|first|"
                    r"latest) video (?:chalao|play karo|laga do|"
                    r"kholo)", t):
        return ("play_history_video", "first")
    return None

def deterministic_youtube_command(text, ctx=None):
    """History-play + open YouTube/homepage/history, deterministic.
    Returns (action, arg) or None. Same-tab unless new tab asked."""
    hit = detect_history_play(text, ctx)
    if hit:
        return hit
    t = _norm_cmd(text)
    ctx = ctx if ctx is not None else _ctx_get()
    new_tab = bool(re.search(r"\bin (a )?new tab\b", t))
    suffix = "|newtab" if new_tab else ""
    t = re.sub(r"\s+in (a )?new tab$", "", t).strip()
    if re.fullmatch(r"(?:open|go to|show|take me to|bring me to|do|load|visit|navigate to|bring up)"
                    r"(?: my| the)? youtube(?:'s)?"
                    r"(?: homepage| home page| main page| home)?", t) or \
       re.fullmatch(r"(?:open|go to|show|take me to|bring me to|do|load|visit|navigate to|bring up)"
                    r"(?: my| the)? (?:homepage|home page|main page)"
                    r"(?: of youtube)?", t) and \
            ("youtube" in t or ctx.get("last_site") == "youtube") or \
       (ctx.get("last_site") == "youtube" and t in
            ("home", "homepage", "home page", "main page",
             "go home", "open home", "show home")):
        return ("navigate_url", "https://www.youtube.com" + suffix)
    if re.fullmatch(r"(?:open|go to|show|take me to|bring me to)"
                    r"(?: my| the)? (?:youtube )?(?:watch )?history"
                    r"(?: page)?", t) and \
            ("youtube" in t or ctx.get("last_site") in
                ("youtube", "") or ctx.get("page") == "history"):
        return ("youtube_history", "newtab" if new_tab else "")
    if t == "history" and ctx.get("last_site") in ("youtube", ""):
        return ("youtube_history", "")
    return None

def detect_whatsapp_chain(text, ctx=None):
    """WhatsApp follow-up chain (morning29 screenshot): 'open the
    group chat' -> 'not this, open the first chat' -> 'type a
    message how are you everyone?' Draft only unless he said send."""
    raw = (text or "").strip()
    ctx = _effective_ctx(ctx)
    in_wa = ctx.get("last_app") == "whatsapp"
    t = re.sub(r"\s+", " ", _norm_cmd(raw).replace(". ", " ")
               .replace(",", " ")).strip()
    explicit_wa = "whatsapp" in t
    if re.fullmatch(r"(?:open|show|go to)(?: the| my)?"
                    r"(?: whatsapp)? archived?(?: messages| chats)?", t) \
            and (in_wa or explicit_wa):
        return ("goto_screen", "Archived|whatsapp")
    if re.fullmatch(r"(?:open|show|go to)(?: the| my)?"
                    r"(?: whatsapp)? group chat", t) or \
       (in_wa and re.fullmatch(
           r"(?:open|show|go to)(?: the| my)? group(?: chat)?", t)):
        return ("whatsapp_open_first_chat", "group")
    if re.fullmatch(r"(?:not this(?: the first one| the one| one)? )?"
                    r"(?:open|show|go to)"
                    r"(?: the| my)?(?: whatsapp)? first chat", t) or \
       (in_wa and t in ("first one", "the first one",
                        "not this first one", "not this the first one",
                        "open first one", "open the first one")):
        return ("whatsapp_open_first_chat", "first")
    # type/write/send a message <text> in current chat. Case preserved
    # from the raw transcript; trailing '?' kept (it's his message).
    m = re.match(r"(?:(?:so now|now|so|then|please|okay|ok|aria|"
                 r"hey aria|can you|could you)[\s,]+)*"
                 r"(type|write|send)\s+(?:a\s+)?message\s*[:\-]?\s*(.+)$",
                 raw, re.I | re.S)
    if m and (in_wa or explicit_wa) and not re.match(
            r"to\s+.+\s+on\s+whatsapp\b", m.group(2).strip(), re.I):
        send = "1" if m.group(1).lower() == "send" else "0"
        typed = _extract_typed(m.group(2).strip())
        if typed:
            return ("whatsapp_draft_current", f"{send}|{typed}")
    if in_wa:
        m = re.match(r"(?:(?:so now|now|so|then|please|okay|ok|aria|"
                     r"hey aria|can you|could you)[\s,]+)*"
                     r"(type|write)\s+(.+)$", raw, re.I | re.S)
        if m and not re.search(r"\b(?:in|into)\s+(?:notepad|chrome|"
                               r"edge|vs ?code|paint)\b",
                               m.group(2), re.I):
            typed = _extract_typed(m.group(2).strip())
            if typed and typed.lower() not in ("a message", "message"):
                return ("whatsapp_draft_current", f"0|{typed}")
    return None


def detect_spotify_command(text, ctx=None):
    """Spotify search+play + follow-ups, deterministic (morning30
    screenshot: 'search Jaadu by Darshan Raval and play that song'
    only searched and said Done; 'play the song' asked permission
    to wait; 'open that track' couldn't). Never ask to wait: the
    action polls results internally and verifies playing."""
    raw = (text or "").strip()
    if not raw or re.search(r"\b(youtube|video|history)\b", raw, re.I) \
            and "spotify" not in raw.lower():
        return None
    ctx = _effective_ctx(ctx)
    in_spotify = ctx.get("last_app") == "spotify"
    last_query = _ctx_query(ctx, "spotify")
    t = _norm_cmd(raw)
    # Playback correction (morning33 screenshot): 'Why did you
    # stop? Play.' / "You didn't even play it once." Believe Ravi,
    # re-check + fix via spotify_resume — never argue, never
    # assure him it is playing. Needs Spotify/music context so a
    # video correction is not stolen.
    correction = re.search(
        r"\b(why did you stop|why (?:is|did) (?:it|the song|the track) "
        r"(?:stop|stopped|pause|paused)|you didn'?t (?:even )?play|"
        r"you did not play|it'?s not playing|it is not playing|"
        r"not playing|song (?:stopped|paused|isn'?t playing)|"
        r"track (?:stopped|paused)|music (?:stopped|paused)|"
        r"it stopped|it paused)\b", t)
    if correction and (in_spotify or last_query or re.search(
            r"\b(song|track|music|spotify|gana)\b", t)):
        return ("spotify_resume", last_query)
    # search <query> and play that song/it/track (case preserved)
    m = re.match(
        r"(?:(?:so now|now|so|then|please|okay|ok|aria|hey aria|"
        r"can you|could you|i said|i told you to|i asked you to)[\s,]+)*"
        r"(?:open\s+spotify\s+and\s+)?search\s+(?:for\s+)?(.+?)"
        r"\s+and\s+(?:play|open)\s+"
        r"(it|that|this|the song|that song|the track|that track|"
        r"song|track)(?:\s+on\s+spotify)?[.!]?$",
        raw, re.I | re.S)
    if m:
        tail = m.group(2).lower()
        if in_spotify or "spotify" in t or \
                tail in ("the song", "that song", "the track",
                         "that track", "song", "track"):
            q = _clean_query(m.group(1))
            q = re.sub(r"\s+on\s+spotify$", "", q, flags=re.I).strip()
            if q:
                return ("spotify_search_play", q)
    # Follow-ups in Spotify context / after a Spotify search.
    if re.fullmatch(
            r"(?:play|open|start|resume)(?: the| that| this)? "
            r"(?:song|track|first song|first track|top result|"
            r"first result|top song|top track)", t) or \
       re.fullmatch(r"(?:play|open|start) (?:it|that|this)"
                    r"(?: one)?", t) and in_spotify:
        if in_spotify or last_query:
            return ("spotify_play_top", last_query)
    # 'play <title> song/track' / 'play song <title>' in Spotify ctx
    if in_spotify:
        m = re.match(r"(?:play|open)\s+(.+?)\s+(?:song|track)[.!]?$",
                     raw, re.I) or \
            re.match(r"(?:play|open)\s+(?:the\s+)?(?:song|track)\s+"
                     r"(.+?)[.!]?$", raw, re.I)
        if m:
            q = _clean_query(m.group(1))
            if q and q.lower() not in ("it", "that", "this"):
                return ("spotify_search_play", q)
    # Morning36 screenshot: 'Play Toot Jaaye Raja Ji.' in Spotify
    # context matched NOTHING (no song/track suffix), so Live
    # improvised click_xy/type_text and 'play it' then resumed the
    # wrong loaded track. A named play in Spotify context — or
    # explicitly on Spotify — is a deterministic search+play.
    m = re.match(
        r"(?:(?:so now|now|so|then|please|okay|ok|aria|hey aria|"
        r"can you|could you)[\s,]+)*"
        r"(?:play|open|start)\s+(.+?)(?:\s+on\s+spotify)?[.!]?$",
        raw, re.I | re.S)
    if m:
        q = _clean_query(m.group(1))
        q = re.sub(r"\s+on\s+spotify$", "", q, flags=re.I).strip()
        generic = {"it", "that", "this", "music", "song", "track",
                   "the song", "the track", "again", "spotify",
                   "youtube", "video", "the video", "history",
                   "first", "last", "top", "the first", "the last",
                   "first one", "last one", "the first one",
                   "the last one", "first song", "first track",
                   "top result", "first result"} | _SECTION_WORDS
        explicit = "spotify" in t
        # Title overlaps the remembered search: context survived
        # even if foreground app reporting drifted.
        overlap = False
        if last_query and q:
            qt = {_spotify_norm_word(w)
                  for w in _spotify_query_tokens(q)}
            lt = {_spotify_norm_word(w)
                  for w in _spotify_query_tokens(last_query)}
            overlap = len(qt & lt) >= max(1, len(qt) // 2)
        if q and q.lower() not in generic and \
                not re.search(r"\b(video|youtube|history|chat|"
                              r"whatsapp)\b", q, re.I) and \
                _norm_app_name(q) not in APP_ALLOWLIST and \
                not re.match(r"(?:spotify|whatsapp|chrome|edge|"
                             r"notepad|calculator|vscode|paint|"
                             r"settings|explorer|taskmanager)\b",
                             q, re.I) and \
                (in_spotify or explicit or overlap):
            return ("spotify_search_play", q)
    if t in ("play", "resume", "play again", "again") and \
            (in_spotify or last_query):
        return ("spotify_play_top", last_query)
    return None

# --- morning38: single intent grammar pieces ---------------------
# Audit P0: no dance detector, compound "open Spotify and play X"
# searched/opened the literal sentence, generic objects ("open that
# track", "play the first one") became literal app names/searches,
# and resume/named/transport depended on which entry point asked.
# route_intent (below, after instant_router) is the ONE entry point;
# these helpers are its grammar: gesture, compound, generic-object
# and transport/resume resolution against per-app context.
_GESTURE_STYLES = ("idol", "hiphop", "latin", "belly", "ballet",
                   "disco", "robot", "freestyle")
_GESTURE_PHRASES = [
    (r"dance|nacho|nach|dance karo|nach ke dikhao", "dance"),
    (r"spin|twirl|ghumo|ghoom jao", "spin"),
    (r"wave(?: at me| for me| hello| hi)?|haath hilao", "wave"),
    (r"bow|jhuko", "bow"),
    (r"clap|taali bajao", "clap"),
    (r"wink", "wink"),
    (r"laugh|hanso", "laugh"),
    (r"giggle", "giggle"),
    (r"curtsy", "curtsy"),
    (r"hair ?flip|flip your hair", "hairflip"),
    (r"stretch", "stretch"),
    (r"yawn", "yawn"),
    (r"(?:act |look )?sleepy|so jao", "sleepy"),
    (r"sneeze", "sneeze"),
    (r"shrug", "shrug"),
    (r"nod(?: your head)?", "nod"),
    (r"shake your head", "shake"),
    (r"tilt your head|head tilt", "tilt"),
    (r"point at me", "point"),
    (r"sway", "sway"),
    (r"look around", "lookaround"),
    (r"fold your arms|folded arms", "folded"),
    (r"roll(?: your eyes)?", "roll"),
    (r"tap your foot|foot ?tap", "foottap"),
]
def detect_gesture(text):
    """Gesture request -> gesture name ('dance-hiphop', 'wave', ...)
    or None. Imperative/request forms only: 'do you like dancing?'
    is chat, 'dance for me' / 'can you dance' / 'nacho' is a dance.
    Stop/negation returns 'sway' (settles her; never a refusal)."""
    t = _norm_cmd(text)
    if not t:
        return None
    if re.fullmatch(r"(?:stop|stop dancing|stop the dance|dance stop|"
                    r"don'?t dance|do not dance|never dance|no dance|"
                    r"mat nacho|dance mat karo|no more dancing|"
                    r"bas karo)", t):
        return "sway"
    if re.fullmatch(r"(?:start|begin|keep|continue) dancing"
                    r"(?: for me| please| now)?", t) or \
            re.fullmatch(r"(?:show me your moves|dance with me|"
                         r"nacho na|dance karo na|"
                         r"dance kar ke dikhao|dancing karo)", t):
        return "dance"
    # Styled dance anywhere in a request: 'hiphop dance', 'dance
    # like an idol', 'do a robot dance for me'.
    style = None
    m = re.search(r"\b(idol|hip ?hop|latin|belly|ballet|disco|k ?pop|salsa|anime|"
                  r"robot|freestyle)\b", t)
    if m and re.search(r"\b(dance|dancing|nacho)\b", t):
        style = {"kpop": "idol", "salsa": "latin",
                     "anime": "idol"}.get(
                         m.group(1).replace(" ", ""),
                         m.group(1).replace(" ", ""))
    request = re.match(
        r"^(?:can you|could you|will you|would you|please|"
        r"i want you to|i need you to|show me|do|perform|give me|"
        r"let'?s see)?\s*(?:a |an |the |your |some )?", t)
    rest = t[request.end():] if request else t
    for pat, gesture in _GESTURE_PHRASES:
        if re.fullmatch(rf"(?:{pat})"
                        r"(?: for me| please| now| again|"
                        r" like an? \w+| style)?", rest) or \
           re.fullmatch(rf"(?:\w+ )?(?:{pat})"
                        r"(?: for me| please| now| again)?", rest) \
                and gesture == "dance":
            if gesture == "dance" and style:
                return "dance-" + style
            return gesture
    if re.fullmatch(r"(?:show me your|do your) dance", t) or \
            re.fullmatch(r"dance for me", t):
        return "dance-" + style if style else "dance"
    return None

def _clean_title(q):
    q = _clean_query(q)
    q = re.sub(r"^(?:the\s+)?(?:song|track|video)\s+", "", q,
               flags=re.I)
    q = re.sub(r"\s+(?:song|track|video)$", "", q, flags=re.I)
    return q.strip()

def detect_compound_command(text, ctx=None):
    """Compound 'open X and <do Y>' resolved to the Y action in X —
    never a literal app/search of the whole sentence. Unknown-app
    compounds return None for the agent loop, not open_app_any."""
    raw = (text or "").strip()
    t = _norm_cmd(raw)
    # open Spotify and play/search ...
    m = re.match(r"(?:open|launch|start) spotify(?: app)? and "
                 r"(?:play|start|open)\s+(.+)$", raw, re.I | re.S) or \
        re.match(r"(?:open|launch|start) spotify(?: app)?[,\s]+"
                 r"(?:play|start|open)\s+(.+)$", raw, re.I | re.S)
    if m:
        q = _clean_title(m.group(1))
        if q.lower() in ("it", "that", "this", "the song",
                         "the track", "music", "song", "track"):
            return ("spotify_play_top",
                    _ctx_query(_effective_ctx(ctx), "spotify"))
        return ("spotify_search_play", q)
    m = re.match(r"(?:open|launch|start) spotify(?: app)? and "
                 r"search\s+(?:for\s+)?(.+)$", raw, re.I | re.S)
    if m:
        q = m.group(1).strip()
        play = bool(re.search(r"\s+and\s+(?:play|open)\b", q, re.I))
        q = re.sub(r"\s+and\s+(?:play|open).*$", "", q,
                   flags=re.I)
        return ("spotify_search_play" if play else "spotify_search",
                _clean_query(q))
    # open YouTube and play/search/history ...
    m = re.match(r"(?:open|go to) youtube and (?:play|watch)\s+"
                 r"(.+)$", raw, re.I | re.S)
    if m:
        hit = detect_history_play("play " + m.group(1), ctx)
        if hit:
            return hit
        return ("youtube_play", _clean_title(m.group(1)))
    m = re.match(r"(?:open|go to) youtube and search\s+"
                 r"(?:for\s+)?(.+)$", raw, re.I | re.S)
    if m:
        q = _clean_query(m.group(1))
        if q.lower() in ("history", "watch history", "my history"):
            return ("youtube_history", "")
        if q.lower() in ("homepage", "home page", "home",
                         "youtube homepage"):
            return ("navigate_url", "https://www.youtube.com")
        return ("youtube_search", q)
    if re.fullmatch(r"(?:open|go to) youtube and "
                    r"(?:go to )?(?:my )?(?:watch )?history", t):
        return ("youtube_history", "")
    # open browser and search/play ...
    m = re.match(r"(?:open|launch|start) (?:google chrome|chrome|"
                 r"microsoft edge|edge|browser) and search\s+"
                 r"(?:for\s+)?(.+)$", raw, re.I | re.S)
    if m:
        q = _clean_query(m.group(1))
        url = _domain_url(q)
        if url:
            return ("open_url", url)
        if q.lower() in ("youtube", "youtube homepage",
                         "youtube home page"):
            return ("navigate_url", "https://www.youtube.com")
        return ("google_search", q)
    m = re.match(r"(?:open|launch|start) (?:google chrome|chrome|"
                 r"microsoft edge|edge|browser) and "
                 r"(?:play|watch)\s+(.+)$", raw, re.I | re.S)
    if m:
        return ("youtube_play", _clean_title(m.group(1)))
    # open WhatsApp and message/send/chat/type ...
    m = re.match(r"(?:open|launch|start) whatsapp and "
                 r"(?:message|text)\s+(.+?)\s+"
                 r"(?:saying|that|:)\s*(.+)$", raw, re.I | re.S)
    if m:
        return ("whatsapp_message",
                f"{m.group(1).strip()}|0|"
                f"{_extract_typed(m.group(2))}")
    m = re.match(r"(?:open|launch|start) whatsapp and send\s+"
                 r"(.+?)\s+to\s+(.+)$", raw, re.I | re.S)
    if m:
        return ("whatsapp_message",
                f"{m.group(2).strip()}|1|"
                f"{_extract_typed(m.group(1))}")
    m = re.match(r"(?:open|launch|start) whatsapp and "
                 r"(?:open\s+)?(?:the\s+)?(group|first) chat", t)
    if m:
        return ("whatsapp_open_first_chat", m.group(1))
    m = re.match(r"(?:open|launch|start) whatsapp and "
                 r"(type|write|send)\s+(?:a\s+)?message\s*[:\-]?\s*"
                 r"(.+)$", raw, re.I | re.S)
    if m:
        send = "1" if m.group(1).lower() == "send" else "0"
        return ("whatsapp_draft_current",
                f"{send}|{_extract_typed(m.group(2))}")
    # go to <app> <section> / open <app> archive|settings|...
    m = re.fullmatch(r"(?:go to|open|show) (whatsapp|spotify) "
                     r"(?:the |my )?(archive|archived|starred|"
                     r"settings|library|favourites|favorites|"
                     r"downloads|profile|communities|status|"
                     r"calls|chats|home|search|playlists|"
                     r"albums|artists|songs|liked|queue)", t)
    if m:
        label = {"archive": "Archived"}.get(m.group(2),
                                            m.group(2).title())
        return ("goto_screen", f"{label}|{m.group(1)}")
    return None

_SECTION_WORDS = {
    "archive", "archived", "starred", "favourites", "favorites",
    "library", "downloads", "profile", "communities", "status",
    "calls", "chats", "playlists", "albums", "artists", "songs",
    "liked", "queue", "subscriptions", "shorts", "trending",
    "watch later", "liked videos"}
def detect_generic_object_command(text, ctx=None):
    """Generic-object grammar resolved by context provenance:
    'play/open/click the first|last|that|it <song|track|video|chat|
    one|result>' and section objects. No context = explicit object
    type decides (song->Spotify resume, video->history); a bare
    generic object never becomes a literal app/search."""
    ctx = _effective_ctx(ctx)
    app, site, page = (ctx.get("last_app", ""),
                       ctx.get("last_site", ""), ctx.get("page", ""))
    t = _norm_cmd(text)
    m = re.fullmatch(
        r"(play|open|start|resume|continue|watch|click|tap|select|"
        r"choose|pick)(?: the| that| this| my)?"
        r"(?: (first|last|latest|top|next|previous|recent))?"
        r"(?: (song|track|video|chat|one|result|link|item|it))?", t)
    if m:
        verb, ordinal, obj = m.group(1), m.group(2), m.group(3)
        if obj in (None, "it") and verb in ("resume", "continue",
                                            "play", "start"):
            if verb == "play" and app == "spotify":
                return ("spotify_play_top",
                        _ctx_query(ctx, "spotify"))
            return detect_transport_command(text, ctx)
        if obj in ("song", "track") or \
                (obj in (None, "one", "result", "item")
                 and app == "spotify"):
            if verb in ("click", "tap", "select", "choose", "pick") \
                    and app != "spotify" and not obj:
                pass
            else:
                return ("spotify_play_top",
                        _ctx_query(ctx, "spotify"))
        if obj == "video" and verb in ("click", "tap", "select",
                                       "choose", "pick") and \
                site != "youtube":
            return None  # screen object, not history
        if obj == "video" or (obj in (None, "one", "result", "item")
                              and site == "youtube"):
            if page == "history" or ordinal in (
                    "first", "last", "latest", "recent", "previous"):
                return ("play_history_video", "first")
            if _ctx_query(ctx, "youtube"):
                return ("youtube_play", _ctx_query(ctx, "youtube"))
            if obj == "video":
                return ("play_history_video", "first")
            return None
        if obj == "chat" or (obj in (None, "one")
                             and app == "whatsapp"
                             and verb in ("open", "click", "tap",
                                          "select", "choose",
                                          "pick", "watch")):
            return ("whatsapp_open_first_chat",
                    "group" if "group" in t else "first")
        if obj in ("one", "result", "link", "item") and \
                verb in ("click", "tap", "select", "choose", "pick"):
            return None  # screen object: agent/screen_look owns it
        if obj in (None, "it") and verb in ("resume", "continue",
                                            "play", "start"):
            if verb == "play" and app == "spotify":
                return ("spotify_play_top",
                        _ctx_query(ctx, "spotify"))
            return detect_transport_command(text, ctx)
        return None
    # Section object in current app: open/go to/show <section>
    m = re.fullmatch(r"(?:go to|open|show)(?: the| my)? (.+)", t)
    if m:
        dest = re.sub(r"\s+(?:messages|chats|page|section|tab)$", "",
                      m.group(1).strip()).strip()
        if dest in _SECTION_WORDS:
            if site == "youtube" and dest in _YT_PAGES:
                if dest in ("history", "watch history"):
                    return ("youtube_history", "")
                return ("navigate_url", _YT_PAGES[dest])
            if app and app != "browser":
                label = {"archive": "Archived"}.get(
                    dest, dest.title())
                return ("goto_screen", f"{label}|{app}")
            return None
    return None

def detect_transport_command(text, ctx=None):
    """Resume/continue/pause/stop/next/previous per current app.
    YouTube watch page transport is the player key; Spotify is the
    verified resume/pause/skip; no context defaults to music
    resume/pause (Ravi's bare 'play'/'stop')."""
    ctx = _effective_ctx(ctx)
    app, site, page = (ctx.get("last_app", ""),
                       ctx.get("last_site", ""), ctx.get("page", ""))
    t = _norm_cmd(text)
    yt_watch = site == "youtube" and page == "watch"
    if t in ("resume", "continue", "play", "start",
             "resume it", "continue it", "play it", "start it",
             "resume playing", "continue playing",
             "continue watching", "resume watching"):
        if app == "whatsapp":
            return None
        if site == "youtube" and page == "history":
            return ("play_history_video", "first")
        if yt_watch:
            return ("press_key", "space")
        if app == "spotify" or _ctx_query(ctx, "spotify"):
            return ("spotify_resume", _ctx_query(ctx, "spotify"))
        if site == "youtube" and _ctx_query(ctx, "youtube"):
            return ("youtube_play", _ctx_query(ctx, "youtube"))
        return ("play_music", "")
    if t in ("pause", "stop", "pause it", "stop it",
             "pause the video", "stop the video"):
        if yt_watch or "video" in t and site == "youtube":
            return ("press_key", "space")
        return ("pause_music", "")
    if t in ("next", "skip", "next one", "skip it"):
        if yt_watch:
            return ("press_key", "shift+n")
        return ("next_song", "")
    if t in ("previous", "prev", "previous one", "go back one"):
        if yt_watch:
            return ("press_key", "shift+p")
        return ("prev_song", "")
    if t in ("next video", "skip video", "skip the video"):
        return ("press_key", "shift+n")
    if t in ("previous video", "prev video"):
        return ("press_key", "shift+p")
    return None

def detect_named_media_command(text, ctx=None):
    """Named song/video grammar in any context: 'play X song',
    'play song X', 'play X video', 'search X song/video'."""
    raw = (text or "").strip()
    if "spotify" in raw.lower() or "youtube" in raw.lower():
        return None  # explicit-platform detectors own those
    m = re.match(r"(?:play|open|start)\s+(?:the\s+)?"
                 r"(song|track|video)\s+(.+)$", raw, re.I | re.S) or \
        re.match(r"(?:play|open|start)\s+(.+?)\s+"
                 r"(song|track|video)[.!]?$", raw, re.I | re.S)
    if m:
        kind = (m.group(1) if m.group(1).lower() in
                ("song", "track", "video") else m.group(2)).lower()
        title = _clean_title(m.group(2) if kind == m.group(1).lower()
                             else m.group(1))
        if title and " and play" not in title.lower() and \
                title.lower() not in (
                "it", "that", "this", "first", "last"):
            return (("youtube_play", title) if kind == "video"
                    else ("spotify_search_play", title))
    m = re.match(r"search\s+(?:for\s+)?(.+?)\s+"
                 r"(song|track|video)[.!]?$", raw, re.I | re.S)
    if m and " and play" not in m.group(1).lower():
        title = _clean_title(m.group(1))
        if title:
            return (("youtube_search", title)
                    if m.group(2).lower() == "video"
                    else ("spotify_search", title))
    return None


_TAB_BROWSER_RE = r"(?:google chrome|chrome|microsoft edge|edge|browser)"
def detect_browser_tab_command(text, ctx=None):
    """Browser tab class (morning40): new/close/next/prev/reopen/
    switch-N tab, with or without naming Chrome/Edge. Runs FIRST —
    'open a new tab in my Chrome' must never become open_app:chrome
    (the exact log failure) or open_app_any:'new tab'."""
    t = _norm_cmd(text)
    if not t:
        return None
    browser = ""
    m = re.search(r"\b(google chrome|chrome|microsoft edge|edge)\b", t)
    if m:
        browser = "edge" if "edge" in m.group(1) else "chrome"
    suffix = "|" + browser if browser else ""
    t = re.sub(r"\s+(?:in|on)(?: my| the)? " + _TAB_BROWSER_RE +
               r"$", "", t)
    t = re.sub(r"^" + _TAB_BROWSER_RE + r" (?:ka |ki )?", "", t) \
        if "tab" in t else t
    # compound: open chrome and (open) a new tab
    if re.fullmatch(r"(?:open|launch|start) " + _TAB_BROWSER_RE +
                    r"(?: app)? and (?:open |create |add )?"
                    r"(?:a |another )?new tab", t):
        return ("browser_tab", "new" + suffix)
    if re.fullmatch(r"(?:open|create|add|make)(?: me)?"
                    r"(?: a| another| one more)?(?: new)? tab"
                    r"(?: in| on)?(?: my| the)?(?: " +
                    _TAB_BROWSER_RE + r")?", t) or \
       re.fullmatch(r"new tab(?: in| on)?(?: my| the)?(?: " +
                    _TAB_BROWSER_RE + r")?", t) or \
       t in ("ctrl+t", "press ctrl+t"):
        return ("browser_tab", "new" + suffix)
    if re.fullmatch(r"(?:reopen|restore)(?: the)?"
                    r"(?: last)?(?: closed)? tab", t) or \
            t in ("ctrl+shift+t", "press ctrl+shift+t"):
        return ("browser_tab", "reopen" + suffix)
    if re.fullmatch(r"(?:close(?: this| the| current)? tab|tab band karo|close tab)", t) or \
            t in ("ctrl+w", "press ctrl+w"):
        return ("browser_tab", "close" + suffix)
    if re.fullmatch(r"(?:go to |switch to |show )?(?:the )?next tab", t):
        return ("browser_tab", "next" + suffix)
    if re.fullmatch(r"(?:go to |switch to |show )?"
                    r"(?:the )?(?:previous|prev|last) tab", t):
        return ("browser_tab", "prev" + suffix)
    ordinals = {"first": 1, "second": 2, "third": 3, "fourth": 4,
                "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8}
    m = re.fullmatch(r"(?:go to|switch to|show|open)(?: the)? "
                     r"(first|second|third|fourth|fifth|sixth|"
                     r"seventh|eighth) tab", t) or \
        re.fullmatch(r"(?:go to|switch to|show|open) tab (\d)", t)
    if m:
        n = ordinals.get(m.group(1), None)
        if n is None:
            n = int(m.group(1))
        if 1 <= n <= 8:
            return ("browser_tab", f"switch:{n}" + suffix)
    return None


def detect_explicit_destination(text, ctx=None):
    """Explicit destination ALWAYS overrides session context
    (morning42 context-hijack class): 'open YouTube' / 'YouTube
    homepage' = youtube.com ROOT even when page=history, never
    restore the last page; 'open Google' in Spotify context is
    Google, not a Spotify search; 'go to Google homepage' in
    YouTube context is Google, not YouTube. Bare follow-ups
    ('go to history', 'search X', 'play it') still use context —
    they are not explicit destinations."""
    t = _norm_cmd(text)
    if not t or " and " in t:
        return None  # compounds have their own detector
    new_tab = bool(re.search(r"\bin (a )?new tab\b", t))
    suffix = "|newtab" if new_tab else ""
    t = re.sub(r"\s+in (a )?new tab$", "", t).strip()
    verb = (r"(?:(?:open|go to|show|take me to|bring me to|do|load|"
            r"visit|navigate to|bring up|launch|start)(?: my| the)? )?")
    # YouTube root / named YouTube page
    m = re.fullmatch(verb + r"youtube(?:\.com)?(?:'s)?"
                     r"(?: (homepage|home page|main page|home|"
                     r"history|watch history|subscriptions|shorts|"
                     r"trending|library|watch later|liked videos|"
                     r"playlists))?(?: page)?", t)
    if m:
        pg = m.group(1)
        if pg in (None, "homepage", "home page", "main page", "home"):
            return ("navigate_url", "https://www.youtube.com" + suffix)
        if pg in ("history", "watch history"):
            return ("youtube_history", "newtab" if new_tab else "")
        return ("navigate_url", _YT_PAGES[pg] + suffix)
    # Named sites root (google homepage = Google, never context site)
    m = re.fullmatch(verb + r"(google|gmail|instagram|github)"
                     r"(?:\.com)?(?: (?:homepage|home page|"
                     r"main page|home))?(?: page)?", t)
    if m:
        return ("navigate_url", _SITE_URLS[m.group(1)] + suffix)
    # Explicit domain
    m = re.fullmatch(verb + r"((?:[a-z0-9-]+\.)+[a-z]{2,}(?:/\S*)?)", t)
    if m and _domain_url(m.group(1)):
        return ("navigate_url", _domain_url(m.group(1)) + suffix)
    # Explicit apps (open Spotify/WhatsApp/Chrome in any context)
    m = re.fullmatch(r"(?:open|launch|start|bring up|switch to)"
                     r"(?: my| the)? (.+)", t)
    if not m and not (ctx and ctx.get("last_app") in
                      ("whatsapp", "spotify")):
        m = re.fullmatch(r"go to(?: my| the)? (.+)", t)
    if m:
        dest = m.group(1).strip()
        app = _norm_app_name(dest)
        if app in APP_ALLOWLIST:
            return ("open_app", app)
        if app == "whatsapp" or dest == "whatsapp":
            return ("open_app_any", "whatsapp")
    return None


def detect_basic_command(text, ctx=None):
    """Morning42 basic grammar the agent must never improvise:
    WhatsApp chat/message/confirm, bare named play = Spotify,
    Hinglish gana chalao, type-in-app routing."""
    raw = (text or "").strip()
    t = _norm_cmd(raw)
    m = re.fullmatch(r"search (?:in |on )?(youtube|google|spotify|"
                     r"whatsapp)(?: for)? (.+)", raw, re.I) or \
        re.fullmatch(r"search (.+?) (?:on|in) (youtube|google|"
                     r"spotify|whatsapp)", raw, re.I)
    if m:
        a, b = m.group(1), m.group(2)
        site, q = (a.lower(), b) if a.lower() in (
            "youtube", "google", "spotify", "whatsapp") else (b.lower(), a)
        if q.strip().lower() in ("homepage", "home page", "home"):
            return ("navigate_url", _SITE_URLS[site])
        return ({"youtube": "youtube_search", "google": "google_search",
                 "spotify": "spotify_search",
                 "whatsapp": "whatsapp_chat"}[site], q.strip())
    if re.fullmatch(r"(?:chrome|edge|browser)(?: me| mein| par)? "
                    r"new tab (?:kholo|open karo)", t):
        return ("browser_tab", "new|chrome")
    m = re.fullmatch(r"(.+?) (?:kholo|open karo|dikhao)", t)
    if m:
        dest = m.group(1).strip()
        hit = detect_explicit_destination("open " + dest, ctx)
        if hit:
            return hit
        if dest in ("history", "watch history"):
            return ("youtube_history", "")
        if dest in ("new tab", "tab"):
            return ("browser_tab", "new")
        return ("open_app_any", dest)
    if re.fullmatch(r"(?:yes send it|haan bhej do|send it now|"
                    r"bhej do)", t):
        return ("send_draft", "")
    m = re.fullmatch(r"send (?:a )?message to (.+?) saying (.+?)"
                     r"(?: on whatsapp)?", raw, re.I)
    if m:
        return ("whatsapp_message",
                f"{m.group(1).strip()}|1|{m.group(2).strip()}")
    m = re.fullmatch(r"(?:open )?(?:chat with|whatsapp chat with) "
                     r"(.+?)(?: on whatsapp)?", raw, re.I) or \
        re.fullmatch(r"open (.+?)'?s? chat(?: on whatsapp)?", raw, re.I)
    if m and m.group(1).strip().lower() not in (
            "first", "group", "the first", "the group", "a group"):
        return ("whatsapp_chat", m.group(1).strip())
    m = re.fullmatch(r"search (.+?) on whatsapp", raw, re.I)
    if m:
        return ("whatsapp_chat", m.group(1).strip())
    m = re.fullmatch(r"type (.+?) in whatsapp", raw, re.I)
    if m:
        return ("whatsapp_draft_current",
                "0|" + m.group(1).strip().strip('"'))
    m = re.fullmatch(r"type (.+?) in spotify", raw, re.I)
    if m:
        return ("spotify_search", m.group(1).strip())
    if re.fullmatch(r"play (?:a|any|some) (?:song|track|music)", t):
        return ("spotify_play_top", "")
    m = re.fullmatch(r"(.+?) gana (?:chalao|bajao|laga do)", t)
    if m and m.group(1) not in ("agla", "pichla", "koi", "ek"):
        return ("spotify_search_play", m.group(1).strip())
    # Bare named play defaults to Spotify (song), unless YouTube
    # context/video marker — history/video handled earlier.
    m = re.fullmatch(r"play (.+)", raw, re.I)
    if m:
        title = re.sub(r"\s+(?:please|on spotify)$", "",
                       m.group(1).strip().rstrip(".!?"), flags=re.I)
        if title.lower() in ("the song", "that song", "this song",
                             "the track", "it", "that", "music"):
            return None
        title = re.sub(r"^(?:the\s+)?song\s+", "", title, flags=re.I)
        title = re.sub(r"\s+song$", "", title, flags=re.I)
        ctx = ctx or {}
        if title and "video" not in title.lower() and \
                ctx.get("last_site") != "youtube" and \
                title.lower() not in ("it", "that", "this", "music",
                                      "the song", "the track",
                                      "that song", "this song") and \
                not title.lower().startswith(("it ", "that ",
                                              "the song")):
            return ("spotify_search_play", title)
    return None

def deterministic_context_command(text, ctx=None):
    """Context commands deterministic in EVERY entry point
    (morning29): YouTube nav/history-play, open-app (verified
    foreground), bare search in current app, WhatsApp chat chain.
    Live model tool choice can never reroute these."""
    hit = detect_explicit_destination(text, ctx)
    if hit:
        return hit
    hit = detect_basic_command(text, ctx)
    if hit:
        return hit
    for detector in (detect_browser_tab_command,
                     detect_compound_command,
                     detect_generic_object_command,
                     detect_named_media_command,
                     detect_transport_command):
        hit = detector(text, ctx)
        if hit:
            return hit
    hit = deterministic_youtube_command(text, ctx)
    if hit:
        return hit
    hit = detect_spotify_command(text, ctx)
    if hit:
        return hit
    hit = detect_whatsapp_keyword((text or "").strip())
    if hit:
        return hit
    hit = detect_whatsapp_chain(text, ctx)
    if hit:
        return hit
    hit = detect_type_keyword((text or "").strip())
    if hit:
        return hit
    # Explicit Spotify search (search-only unless play was said).
    hit = detect_screen_keyword((text or "").strip())
    if hit and hit[0] in ("spotify_search", "spotify_search_play"):
        return hit
    t = _norm_cmd(text)
    # Open a named app: 'open Spotify app' included. Sites/pages and
    # chat/file phrases are not apps.
    m = re.fullmatch(r"(?:open|launch|start|bring up|switch to) "
                     r"(.+)", t)
    if m:
        dest = m.group(1).strip()
        _ctx_app = _effective_ctx(ctx).get("last_app", "")
        _section = re.sub(r"^(?:the|my) ", "", dest).strip()
        _section = re.sub(r"\s+(?:messages|chats|page|section|tab)$",
                          "", _section).strip()
        app = _norm_app_name(dest)
        if app in APP_ALLOWLIST:
            # 'open settings' is the named app even inside WhatsApp;
            # 'go to settings' (detect_context) is the section.
            return ("open_app", app)
        if app == "whatsapp":
            return ("open_app_any", "whatsapp")
        if _ctx_app and _ctx_app != "browser" and _section in (
                "archive", "archived", "starred", "favourites",
                "favorites", "library", "downloads",
                "profile", "communities", "status", "calls",
                "chats", "home", "search", "playlists", "albums",
                "artists", "songs", "liked", "queue"):
            label = {"archive": "Archived"}.get(
                _section, _section.title())
            return ("goto_screen", f"{label}|{_ctx_app}")
        if " and " in dest or dest in _SECTION_WORDS or \
                re.fullmatch(r"(?:the )?(?:first|last|that|this|it)"
                             r"(?: one| song| track| video| chat|"
                             r" result)?", dest):
            return detect_context_keyword(text, ctx)
        if dest not in ("youtube", "google", "history", "homepage",
                        "home page", "main page", "subscriptions",
                        "the group chat", "group chat",
                        "the first chat", "first chat", "archive",
                        "archived", "it", "that",
                        "this", "downloads", "documents", "desktop",
                        "pictures", "videos") and \
                not re.search(r"\b(?:chat|file|folder|video|song|"
                              r"history|homepage)\b", dest) and \
                1 <= len(dest.split()) <= 4:
            return ("open_app_any", dest)
    return detect_context_keyword(text, ctx)

def detect_context_keyword(text, ctx=None):
    """Follow-up chain commands resolved against session context
    (morning21). 'open YouTube' -> 'go to history' -> 'play the last
    video' must work without repeating YouTube, in the same tab."""
    raw = (text or "").strip()
    # Whisper often inserts commas ("open youtube, homepage"); they
    # must not turn an explicit destination into a search query.
    t = re.sub(r"\s+", " ", raw.lower().replace(",", " ")).strip(" .!?")
    t = re.sub(r"\s+please$", "", t).strip(" .!?")
    t = re.sub(r"^(?:(?:so now|now|so|then|please|okay|ok|aria|hey aria|"
               r"can you|could you)[\s,]+)+", "", t)
    ctx = _effective_ctx(ctx)
    site, app, page = ctx.get("last_site", ""), ctx.get("last_app", ""), ctx.get("page", "")
    new_tab = bool(re.search(r"\bin (a )?new tab\b", t))
    suffix = "|newtab" if new_tab else ""
    t_clean = re.sub(r"\s+in (a )?new tab$", "", t).strip()
    t_clean = re.sub(r"\s+please$", "", t_clean).strip()
    hit = detect_whatsapp_chain(raw, ctx)
    if hit:
        return hit
    hit = detect_spotify_command(raw, ctx)
    if hit:
        return hit
    # Explicit YouTube homepage (morning25) wins over EVERYTHING:
    # history context, play/history parsers and the bare-search
    # fallback. Ravi asked for the homepage while page=history and
    # she reopened history, then searched "youtube, homepage".
    # Same tab unless he explicitly asked for a new tab.
    if re.fullmatch(r"(?:open|go to|show|take me to|bring me to|do|load|visit|navigate to|bring up)"
                    r"(?: my| the)? youtube(?:'s)?"
                    r"(?: homepage| home page| main page| home)?",
                    t_clean) and re.search(
                        r"\b(?:homepage|home page|main page|home)$",
                        t_clean) or \
       re.fullmatch(r"(?:open|go to|show|take me to|bring me to|do|load|visit|navigate to|bring up)"
                    r"(?: my| the)? (?:homepage|home page|main page)"
                    r"(?: of youtube)?", t_clean) and \
            ("youtube" in t_clean or site == "youtube") or \
       (site == "youtube" and t_clean in
            ("home", "homepage", "home page", "main page",
             "go home", "open home", "show home")):
        return ("navigate_url", "https://www.youtube.com" + suffix)
    hit = detect_history_play(raw, ctx)
    if hit:
        return hit
    # bare history follow-up
    if re.fullmatch(r"(?:go to|open|show)(?: my)? history", t_clean) or \
       t_clean == "history":
        if site and site != "youtube" and app == "browser":
            return ("press_shortcut", "history")  # Ctrl+H
        return ("youtube_history", suffix.strip("|"))
    # go to <youtube page> in context / explicit
    m = re.fullmatch(r"(?:go to|open|show|do|load|visit)(?: my)? (?:youtube )?"
                     r"(history|watch history|subscriptions|homepage|home page|main page|home|shorts|"
                     r"trending|library|watch later|liked videos|playlists)",
                     t_clean)
    if m and (site == "youtube" or "youtube" in t_clean or
              (not site and app in ("", "browser"))):
        pg = m.group(1)
        if pg in ("history", "watch history"):
            return ("youtube_history", suffix.strip("|"))
        return ("navigate_url", _YT_PAGES[pg] + suffix)
    # back / forward / refresh in context
    if t_clean in ("back", "go back", "previous page", "go to previous page"):
        return ("press_shortcut", "back")
    if t_clean in ("forward", "go forward", "next page"):
        return ("press_shortcut", "forward")
    if t_clean in ("refresh", "reload", "refresh it", "refresh the page",
                   "reload the page"):
        return ("press_shortcut", "refresh")
    # play/open it/that/this resolved by context
    if re.fullmatch(r"(?:play|open|watch) (?:it|that|this)(?: one)?", t_clean):
        if page == "history" or site == "youtube" and page == "history":
            return ("play_history_video", "first")
        if site == "youtube" and _ctx_query(ctx, "youtube"):
            return ("youtube_play", _ctx_query(ctx, "youtube"))
        if app == "spotify":
            return ("spotify_play_top", _ctx_query(ctx, "spotify"))
        if page == "history":
            return ("play_history_video", "first")
        return None
    # Bare search resolves in the CURRENT APP first (morning29):
    # after verified Spotify foreground, "search Darshan Raval" is a
    # Spotify search — never YouTube just because a YouTube tab is
    # still open behind. YouTube only in browser/YouTube context.
    m = re.fullmatch(r"search(?: for)? (.+)", t_clean)
    if m and re.search(r"\bon (youtube|google|spotify)$", m.group(1)):
        m = None  # explicit site: normal web/spotify detectors own it
    if m:
        raw_m = re.fullmatch(
            r"(?:(?:so now|now|so|then|please|okay|ok|aria|hey aria|"
            r"can you|could you)[\s,]+)*search(?: for)? (.+)",
            raw.strip().rstrip(".!?"), re.I)
        query = (raw_m.group(1) if raw_m else m.group(1)).strip()
        play = bool(re.search(
            r"\s+and\s+(?:play|open)(?:\s+(?:it|that|this|the song|"
            r"that song|the track|that track|song|track))?$",
            query, re.I))
        query = re.sub(
            r"\s+and\s+(?:play|open)(?:\s+(?:it|that|this|the song|"
            r"that song|the track|that track|song|track))?$",
            "", query, flags=re.I).strip()
        qlow = _clean_query(query).lower()
        # Destination-as-query guard: "search youtube homepage /
        # history / archive" means GO there, not search the words.
        if qlow in ("youtube homepage", "youtube home page",
                    "youtube home", "homepage", "home page") and \
                ("youtube" in qlow or site == "youtube"):
            return ("navigate_url",
                    "https://www.youtube.com" + suffix)
        if qlow in ("history", "watch history", "my history",
                    "youtube history") and \
                (site == "youtube" or app in ("", "browser")):
            return ("youtube_history", suffix.strip("|"))
        if app and app != "browser" and qlow in _SECTION_WORDS:
            label = {"archive": "Archived"}.get(qlow, qlow.title())
            return ("goto_screen", f"{label}|{app}")
        if app == "spotify":
            return ("spotify_search_play" if play else "spotify_search",
                    _clean_query(query))
        if app == "whatsapp":
            return ("whatsapp_chat", _clean_query(query))
        if app == "browser" and site == "youtube":
            return ("youtube_search", _clean_query(query) + suffix)
        if site == "youtube" and app in ("", "browser"):
            return ("youtube_search", _clean_query(query) + suffix)
    # go to <site/domain> same tab
    m = re.fullmatch(r"(?:go to|open) (.+)", t_clean)
    if m:
        dest = m.group(1).strip()
        dest_clean = re.sub(r"^(?:the|my) ", "", dest).strip()
        dest_clean = re.sub(r"\s+(?:messages|chats|page|section|tab)$",
                            "", dest_clean).strip() \
            if dest_clean not in ("watch later",) else dest_clean
        # whatsapp excluded: "open WhatsApp" = desktop app, not web
        url = _domain_url(dest) or (_SITE_URLS.get(dest)
                                    if dest != "whatsapp" else None)
        if url:
            return ("navigate_url", url + suffix)
        if re.search(r"\b(?:homepage|home page|main page)\b", dest) and \
                ("youtube" in dest or site == "youtube"):
            return ("navigate_url", "https://www.youtube.com" + suffix)
        if app and app != "browser" and dest_clean in (
                "archive", "archived", "starred", "favourites",
                "favorites", "settings", "library", "downloads",
                "profile", "communities", "status", "calls",
                "chats", "home", "search", "playlists", "albums",
                "artists", "songs", "liked", "queue"):
            return ("goto_screen", f"{dest_clean.title()}|{app}")
        app_dest = _norm_app_name(dest)
        if app_dest in APP_ALLOWLIST:
            return ("open_app", app_dest)
        if app_dest == "whatsapp":
            return ("open_app_any", "whatsapp")
        if dest_clean in _SECTION_WORDS and app == "browser":
            return ("goto_screen", dest_clean.title() + "|browser")
        if app == "browser" and site == "youtube" and \
                dest not in ("it", "that", "this") and \
                not re.fullmatch(_APP_NAME_RE, dest):
            return ("youtube_search", _clean_query(dest) + suffix)
        # Generic in-app navigation (morning35): 'go to archive /
        # settings / starred / downloads...' in the CURRENT app =
        # press that visible section row (UIA/OCR, scroll, verify).
        # Never silent, never a web search for an app section.
        if app and app != "browser" and \
                dest_clean not in ("it", "that", "this", "home") and \
                1 <= len(dest_clean.split()) <= 4 and \
                not re.search(r"\b(?:chat|file|folder|video|song|"
                              r"history|homepage)\b", dest_clean):
            return ("goto_screen",
                    f"{dest_clean.title()}|{app}")
        if app == "browser" and dest_clean in (
                "settings", "profile", "library", "downloads",
                "archive", "archived", "starred", "favourites",
                "favorites"):
            return ("goto_screen", dest_clean.title() + "|browser")
    return None

def detect_pc_keyword(text):
    """Deterministic PC keyword fallback: WhatsApp, typing, close/open,
    web, general automation, music, any-app. Works in mock mode and
    even if the brain forgets its tag. Mirrors client pcKeywordAction.
    Order matters: WhatsApp/type before open; close before music
    ("close Spotify" is not pause); music before open ("open Spotify"
    must not become play_music); any-app last."""
    raw = (text or "").strip()
    t = raw.lower()
    if re.match(r"(how (do|to|can) i|how to)\b", t):
        return None  # a how-to question, not a command
    hit = detect_context_keyword(raw)
    if hit:
        return hit
    for detector in (detect_screen_keyword, detect_whatsapp_keyword,
                     detect_type_keyword, detect_youtube_play_keyword):
        hit = detector(raw)
        if hit:
            return hit
    m = re.search(r"\b(?:close|quit|exit|kill|shut down|shut)\b[^.]*?\b"
                  + _APP_NAME_RE + r"\b", t) or \
        re.search(r"\b" + _APP_NAME_RE +
                  r"\b[^.]*?\b(?:band karo|band kar do|band kar|close karo)\b", t)
    if m:
        app = APP_ALIASES.get(m.group(1), m.group(1))
        return ("close_app", app)
    web = detect_web_keyword(raw)
    if web:
        if re.search(r"\bin (a )?new tab\b", t) and \
                web[0] in ("open_url", "youtube_search", "google_search"):
            return (web[0], web[1] + "|newtab")
        return web
    general = detect_general_keyword(raw)
    if general:
        return general
    music = detect_music_keyword(t)
    if music:
        return (music, "")
    m = re.search(r"\b(?:open|launch|start|kholo|chalao)\b[^.]*?\b"
                  + _APP_NAME_RE + r"\b", t)
    if m:
        app = APP_ALIASES.get(m.group(1), m.group(1))
        return ("open_app", app)
    # Any installed app by name: "open WhatsApp", "open VLC", ...
    m = re.match(r"(?:open|launch|start)\s+(.+?)(?:\s+please)?[.!]?$", raw, re.I)
    if m:
        name = m.group(1).strip()
        if 1 <= len(name.split()) <= 4 and not re.search(
                r"\b(the|a|an|my|this|that|door|window|chat|file|folder)\b",
                name, re.I):
            return ("open_app_any", name)
    return None

def keyword_reply(name, arg, ok, note):
    """Deterministic reply (morning38): the ONLY wording an action
    result gets, in chat and Live alike. Verified -> tiny
    confirmation. Ok-but-unverified -> honest check wording, never
    plain Done/Playing. Failed/deduped -> honest, never Done.
    An empty note is a caller-asserted legacy unit call; real
    execute_action notes are always present and proof-checked."""
    arg = arg or ""
    note = note or ""
    low = note.lower()
    if "duplicate suppressed" in low or "already doing" in low:
        return "[relaxed] Already on that — check it."
    if not ok:
        return "[sad] Couldn't do that."
    if name == "close_app" and "wasn't running" in low:
        return "[relaxed] It wasn't running."
    verified = bool(note) and _result_verified(name, ok, note)
    if name in ("whatsapp_message", "whatsapp_draft_current",
                "send_draft"):
        wants_send = "|1|" in arg or arg.startswith("1|") or \
            name == "send_draft"
        if wants_send:
            if low.startswith("sent (unverified"):
                return ("[relaxed] I pressed send but couldn't "
                        "confirm it landed — check the chat "
                        "before repeating, so it doesn't send twice.")
            if "draft" in low or _note_unverified(note):
                return ("[relaxed] Draft ready — I couldn't verify "
                        "the chat, so I didn't send. Check it, "
                        "then say 'send it'.")
            return "[happy] Done — sent."
        if _note_unverified(note):
            return ("[relaxed] Draft ready — check it's the right "
                    "chat before saying 'send it'.")
        return "[happy] Draft ready. Say 'send it' to send."
    if name == "whatsapp_chat":
        return ("[happy] Chat open." if verified else
                "[relaxed] I opened a chat but couldn't verify "
                "it's the right one — check it.")
    if not verified:
        return "[relaxed] Tried, couldn't verify."
    if name == "whatsapp_open_first_chat":
        return "[happy] Chat open."
    if name == "goto_screen":
        label = _norm_label(arg.split("|")[0]).title()
        return f"[happy] {label} open." if label else "[happy] Done."
    return {
        "play_music": "[happy] Playing.",
        "pause_music": "[relaxed] Paused.",
        "next_song": "[happy] Next.",
        "prev_song": "[happy] Previous.",
        "youtube_history": "[happy] History open.",
        "play_history_video": "[happy] Playing.",
        "youtube_play": "[happy] Playing.",
        "spotify_search_play": "[happy] Playing.",
        "spotify_play_top": "[happy] Playing.",
        "spotify_resume": "[happy] Playing.",
        "spotify_search": "[happy] Searching.",
        "youtube_search": "[happy] Searching.",
        "gesture": "[happy] Done.",
        "browser_tab": "[happy] Done.",
    }.get(name, "[happy] Done.")

def _gesture_reply(gesture):
    """Deterministic gesture reply — playful, never a refusal."""
    base = (gesture or "").split("-")[0]
    return {
        "dance": "[happy] Okay, watch this!",
        "spin": "[happy] Wheee!",
        "wave": "[happy] Hi hi!",
        "bow": "[happy] At your service.",
        "clap": "[happy] Yay!",
        "wink": "[happy] *wink*",
        "laugh": "[happy] Haha!",
        "giggle": "[happy] Hehe~",
        "sway": "[relaxed] Okay, settling down.",
    }.get(base, "[happy] Okay!")

def _deterministic_reply(name, arg, ok, note):
    return keyword_reply(name, arg, ok, note)

def execute_action(cfg, name, arg=""):
    """Run one allowlisted action. Returns (ok, human note). Never shell."""
    name = ACTION_ALIASES.get((name or "").strip().lower(), (name or "").strip().lower())
    arg = (arg or "").strip()
    url = None
    _t_action = time.monotonic()
    def done(ok, note):
        print(f"[latency] action {name} "
              f"{int((time.monotonic()-_t_action)*1000)}ms ok={ok}",
              flush=True)
        if ok:
            _ctx_update(name, arg, url, provenance=(
                "verified_action" if _result_verified(name, ok, note)
                else "unverified_action"))
        log_arg = arg
        if name in ("type_text", "open_and_type", "whatsapp_message",
                    "whatsapp_draft_current"):
            log_arg = f"<{len(arg)} chars redacted>"  # never log typed text
        _log_action(name, log_arg, ok, note)
        return ok, note
    if not cfg.get("pc_control", True):
        return done(False, "PC control is off in Settings")
    if name not in NO_ARG_ACTIONS and name not in ARG_ACTIONS:
        return done(False, f"Blocked: unknown action '{name}'")
    # Validate first (also in dry-run, so blocked things stay blocked).
    if name in ("open_app", "close_app"):
        app = _norm_app_name(arg)
        if app not in APP_ALLOWLIST:
            return done(False, f"Blocked: app '{arg}' is not on the allowlist")
        if name == "close_app" and app not in APP_CLOSE_EXES:
            return done(False, f"Blocked: I won't close "
                               f"{APP_DISPLAY.get(app, app)} — that would "
                               f"take the Windows taskbar/desktop with it")
        arg = app
    elif name in ("open_url", "navigate_url"):
        url = arg[:-7] if arg.endswith("|newtab") else arg
        url = url if "://" in url else "https://" + url
        p = urllib.parse.urlparse(url)
        if p.scheme != "https" or not p.netloc or "." not in p.netloc:
            return done(False, "Blocked: only https:// URLs are allowed")
    elif name in ("youtube_search", "google_search", "youtube_play"):
        if not arg:
            return done(False, "Blocked: empty search")
        new_tab = arg.endswith("|newtab")
        arg = (arg[:-7] if new_tab else arg)[:200]
        q = urllib.parse.quote_plus(arg)
        url = ("https://www.youtube.com/results?search_query=" + q
               if name in ("youtube_search", "youtube_play")
               else "https://www.google.com/search?q=" + q)
    if name == "type_text":
        arg = _clean_type_text(arg)
        if not arg.strip():
            return done(False, "Blocked: nothing to type")
    elif name == "open_and_type":
        app, _, typed = arg.partition("|")
        app = APP_ALIASES.get(app.strip().lower(), app.strip().lower())
        if app not in TYPE_APPS:
            return done(False, f"Blocked: I can type in "
                               f"{', '.join(sorted(TYPE_APPS))}, not '{app}'")
        typed = _clean_type_text(typed)
        if not typed.strip():
            return done(False, "Blocked: nothing to type")
        arg = f"{app}|{typed}"
    elif name == "whatsapp_message":
        parts = arg.split("|", 2)
        if len(parts) != 3 or not parts[0].strip():
            return done(False, "Blocked: whatsapp_message needs contact|send|text")
        arg = f"{parts[0].strip()[:80]}|{'1' if parts[1] == '1' else '0'}|" \
              f"{_clean_type_text(parts[2]).replace(chr(10), ' ')}"
    elif name == "whatsapp_chat":
        arg = arg.strip()[:80]
        if not arg:
            return done(False, "Blocked: which contact?")
    elif name == "whatsapp_open_first_chat":
        arg = "group" if arg.strip().lower() == "group" else "first"
    elif name == "whatsapp_draft_current":
        send, sep, typed = arg.partition("|")
        if not sep:
            send, typed = "0", arg
        typed = _clean_type_text(typed).replace(chr(10), " ").strip()
        if not typed:
            return done(False, "Blocked: nothing to type")
        arg = f"{'1' if send == '1' else '0'}|{typed}"
    elif name == "open_app_any":
        arg = arg.strip()[:60]
        if not arg:
            return done(False, "Blocked: which app?")
        if arg.lower() in BLOCKED_LAUNCH or \
                any(b in arg.lower() for b in ("powershell", "command prompt")):
            return done(False, "Blocked: I won't open terminals or shell tools")
    elif name == "browser_tab":
        arg = arg.strip().lower()
        if not re.fullmatch(r"(new|close|next|prev|reopen|switch:[1-8])"
                            r"(\|(chrome|edge))?", arg):
            return done(False, f"Blocked: unknown tab command '{arg}'")
    elif name == "press_shortcut":
        arg = arg.strip().lower()
        if arg not in SHORTCUTS:
            return done(False, f"Blocked: shortcut '{arg}' is not allowed")
    elif name == "scroll":
        direction, _, amt = arg.partition("|")
        if direction not in ("up", "down"):
            return done(False, "Blocked: scroll up or down")
        arg = f"{direction}|{amt if amt.isdigit() else '3'}"
    elif name == "click_rel":
        if not re.fullmatch(r"\d{1,3},\d{1,3}", arg.strip()):
            return done(False, "Blocked: click needs x,y percent")
        arg = arg.strip()
    elif name == "click_xy":
        if not re.fullmatch(r"\d{1,5},\d{1,5}", arg.strip()):
            return done(False, "Blocked: click_xy needs x,y pixels")
        arg = arg.strip()
    elif name == "press_key":
        arg = arg.strip().lower()[:40]
        if not arg or "win" in arg.split("+"):
            return done(False, "Blocked: which key?")
    elif name == "goto_screen":
        arg = arg.strip()[:80]
        if not arg.split("|")[0].strip():
            return done(False, "Blocked: go to what?")
    elif name in ("spotify_search", "spotify_search_play",
                  "spotify_play_top", "spotify_resume", "click_text"):
        arg = arg.strip()[:200]
        if not arg and name not in ("spotify_play_top", "spotify_resume"):
            return done(False, "Blocked: empty search/click text")
    elif name == "youtube_history":
        arg = "newtab" if arg == "newtab" else ""
    elif name == "play_history_video":
        arg = "first"
    elif name == "open_file":
        if Path(arg).suffix.lower() in BLOCKED_FILE_EXTS:
            return done(False, "Blocked: I won't open executable or script files")
    if _action_deduped(name, arg):
        # Duplicate suppressed is NOT success for this call
        # (morning38 dedupe-ok bug): ok=False, no context update,
        # no Done claim. The first run owns the result.
        return done(False, "Already doing that (unverified — "
                           "duplicate suppressed)")
    if name in MUSIC_ACTIONS:
        allowed, gate_note = _music_gate(name)
        if not allowed:
            return done(False, gate_note + " (unverified — "
                               "duplicate suppressed)")
    if arg == "spotify" and name in ("open_app", "close_app"):
        _music_reset_assumption()
    if DRY_RUN:
        what = {"open_app": f"open {arg}, shrink Aria, verify it is foreground",
                "close_app": f"close {arg} (WM_CLOSE, then terminate "
                             f"{'/'.join(APP_CLOSE_EXES.get(arg, []))} if needed)",
                "open_url": f"open {url}",
                "youtube_search": f"search YouTube for '{arg}'",
                "youtube_play": f"open {url} and click the first "
                                f"matching video (fallback: search page)",
                "google_search": f"search Google for '{arg}'",
                "screenshot": "take a screenshot to Pictures\\Aria",
                "lock_pc": "lock the PC", "show_desktop": "show desktop (Win+D)",
                "play_music": "open Spotify, wait for its session, send media-play",
                "pause_music": "send media-pause",
                "next_song": "open Spotify, wait, send next-track",
                "prev_song": "open Spotify, wait, send previous-track",
                "type_text": f"type {len(arg)} chars into the focused window "
                             f"(unicode typing if short, else one "
                             f"clipboard paste restored; no terminals)",
                "open_and_type": f"open {arg.split('|',1)[0]}, focus it, type "
                                 f"{len(arg.partition('|')[2])} chars",
                "open_app_any": f"find and open installed app '{arg}' "
                                f"(Start Menu / App Paths)",
                "whatsapp_chat": f"open WhatsApp, search '{arg}', open chat",
                "whatsapp_open_first_chat": f"WhatsApp foreground, click {arg} chat row, focus message box",
                "whatsapp_draft_current": ("type draft in current WhatsApp chat"
                    + (" and SEND (explicit)" if arg.startswith("1|")
                       else " only (no send without confirmation)")),
                "whatsapp_message": ("open WhatsApp chat with "
                    f"{arg.split('|',1)[0]}, type draft"
                    + (" and SEND (explicit)" if "|1|" in arg
                       else " only (no send without confirmation)")),
                "send_draft": "send the pending WhatsApp draft (confirmed)",
                "press_shortcut": f"press shortcut {arg}",
                "browser_tab": f"shrink Aria, {arg.split(chr(124))[1] if chr(124) in arg else 'browser'} verified foreground, snapshot tabs, {arg.split(chr(124))[0]} tab key, verify tab state changed",
                "scroll": f"scroll {arg}",
                "click_rel": f"click at {arg}% of the focused window",
                "open_file": f"open file/folder {arg}",
                "spotify_search": f"Spotify verified foreground, search '{arg}' (no play)",
                "spotify_search_play": f"spotify:search URI '{arg}', wait UIA results, click first track, verify playing",
                "spotify_play_top": f"play top Spotify result for '{arg}' (last search), verify playing",
                "spotify_resume": "re-check Spotify player, press Play if loaded paused, strict-verify progress advancing",
                "click_text": f"find '{arg}' on screen (UIAutomation) and click it",
                "click_xy": f"click at pixel {arg}",
                "press_key": f"press key {arg}",
                "youtube_history": "navigate SAME tab to youtube.com/feed/history (Ctrl+L)",
                "navigate_url": f"navigate SAME tab to {url} (Ctrl+L; new tab only if asked)",
                "play_history_video": "go to YouTube history same tab, click first (most recent) video via UIA",
                "goto_screen": f"shrink Aria, foreground app, screen_look UIA+OCR, press '{arg.split('|')[0]}' row (scroll/retry), verify header",
                }.get(name, name.replace("_", " "))
        return done(True, f"(dry-run) would {what}")
    try:
        if name == "type_text":
            ok, note = _type_into_focused(arg, allow_newlines=False)
            return done(ok, note)
        if name == "open_and_type":
            app, _, typed = arg.partition("|")
            ok, note = _open_and_type(app, typed)
            return done(ok, note)
        if name == "open_app_any":
            ok, note = _open_any_app(arg)
            return done(ok, note)
        if name == "whatsapp_chat":
            ok, note = _whatsapp_open_chat(arg)
            return done(ok, note)
        if name == "whatsapp_open_first_chat":
            ok, note = _whatsapp_open_first_chat(arg)
            return done(ok, note)
        if name == "whatsapp_draft_current":
            send, _, typed = arg.partition("|")
            ok, note = _whatsapp_draft_current(typed, send == "1")
            return done(ok, note)
        if name == "whatsapp_message":
            contact, send, message = arg.split("|", 2)
            ok, note = _whatsapp_message(contact, message, send == "1")
            return done(ok, note)
        if name == "send_draft":
            ok, note = _send_pending_draft()
            return done(ok, note)
        if name == "browser_tab":
            op, _, browser = arg.partition("|")
            ok, note = _browser_tab(op, browser)
            return done(ok, note)
        if name == "press_shortcut":
            if arg not in ("minimize_window", "maximize_window",
                           "close_window", "alt_tab", "task_view",
                           "snap_left", "snap_right"):
                safe, why = _prepare_click_target(
                    reason="press_shortcut")
                if not safe:
                    return done(False, why)
            if arg in ("new_tab", "close_tab", "next_tab",
                       "prev_tab", "reopen_tab"):
                op = {"new_tab": "new", "close_tab": "close",
                      "next_tab": "next", "prev_tab": "prev",
                      "reopen_tab": "reopen"}[arg]
                ok, note = _browser_tab(op)
                return done(ok, note)
            _key_combo(SHORTCUTS[arg])
            return done(True, arg.replace("_", " ").title())
        if name == "scroll":
            direction, _, amt = arg.partition("|")
            ok, note = _scroll(direction, int(amt or 3))
            return done(ok, note)
        if name == "click_rel":
            hwnd, _p, title, exe = _foreground()
            if not hwnd or _is_aria_identity(title, exe):
                safe, why = _prepare_click_target(reason="click_rel")
                if not safe:
                    return done(False, why)
                hwnd, _p, _t, _e = _foreground()
            if not hwnd:
                return done(False, "No focused window to click in")
            x, y = (int(v) for v in arg.split(","))
            rect = _window_rect(hwnd)
            if rect:
                px = int(rect[0] + (rect[2] - rect[0]) * x / 100.0)
                py = int(rect[1] + (rect[3] - rect[1]) * y / 100.0)
                safe, why = _prepare_click_target(px, py, "click_rel")
                if not safe:
                    return done(False, why)
                hwnd, _p, _t, _e = _foreground() or (hwnd, 0, "", "")
            ok = _click_rel(hwnd, x / 100.0, y / 100.0)
            return done(ok, f"Clicked at {arg}% "
                            "(unverified — outcome not checked)")
        if name == "open_file":
            ok, note = _open_file(arg)
            return done(ok, note)
        if name in ("spotify_search", "spotify_search_play"):
            ok, note = _spotify_search(
                arg, play=name == "spotify_search_play")
            return done(ok, note)
        if name == "spotify_play_top":
            ok, note = _spotify_play_top(arg)
            return done(ok, note)
        if name == "spotify_resume":
            ok, note = _spotify_resume(arg)
            return done(ok, note)
        if name == "click_text":
            ok, note = _uia_click_text(arg)
            return done(ok, note)
        if name == "goto_screen":
            tgt, _, hint = arg.partition("|")
            ok, note = _goto_screen(tgt, hint)
            return done(ok, note)
        if name == "click_xy":
            x, y = (int(v) for v in arg.split(","))
            safe, why = _prepare_click_target(x, y, "click_xy")
            if not safe:
                return done(False, why)
            _click_point(x, y)
            return done(True, "Clicked (unverified — outcome "
                              "not checked)")
        if name == "press_key":
            safe, why = _prepare_click_target(reason="press_key")
            if not safe:
                return done(False, why)
            ok, note = _press_key_spec(arg)
            return done(ok, note)
        if name == "youtube_play":
            ok, note = _youtube_play(arg, new_tab=arg.endswith("|newtab"))
            return done(ok, note)
        if name == "play_history_video":
            ok, note = _play_history_video()
            return done(ok, note)
        if name == "youtube_history":
            ok, note = _navigate_browser(
                "https://www.youtube.com/feed/history",
                new_tab=(arg == "newtab"))
            if ok:
                ok, note = _verify_browser_url(
                    "youtube_history", "History open")
            return done(ok, note)
        if name == "close_app":
            ok, note = _close_app(arg)
            return done(ok, note)
        if name == "open_app":
            # Verified foreground or honest failure (morning29);
            # context is set by done() only on ok.
            ok, note = _open_app_verified(arg)
            return done(ok, note)
        if url:
            ok, note = _navigate_browser(
                url, new_tab=arg.endswith("|newtab"))
            if ok:
                # Structured destination predicate (morning38):
                # home != history != search != watch, google search
                # query must match, other sites host+path must match.
                host, path, query = _url_parts(url)
                if _is_youtube_host(host):
                    if path == "/feed/history":
                        spec = "youtube_history"
                    elif path == "/results":
                        spec = "youtube_search:" + (
                            (query.get("search_query") or [""])[0])
                    elif path == "/watch":
                        spec = "youtube_watch"
                    elif path == "/":
                        spec = "youtube_home"
                    else:
                        spec = {"host": host, "path": path}
                elif host.endswith("google.com") and path == "/search":
                    spec = {"host": host, "path": "/search",
                            "query": {"q": (query.get("q")
                                            or [""])[0]}}
                else:
                    spec = {"host": host, "path": path}
                ok, note = _verify_browser_url(spec, "Done")
            return done(ok, note)
        if name == "play_music":
            # Synchronous + strict-verified (morning33): no assumed
            # state, no background toggle, no fake Playing.
            ok, note = _spotify_resume(
                _ctx_query(_ctx_get(), "spotify"))
            return done(ok, note)
        if name == "pause_music":
            hwnd, _t = _spotify_window()
            if hwnd:
                snap = _spotify_player_snapshot(hwnd)
                if snap["playing"] is False:
                    _music_note_verified("paused")
                    return done(True, "Music paused")
                if snap["playing"] is True:
                    _spotify_click_player_button(hwnd, snap, "pause")
                    time.sleep(0.4)
                    snap2 = _spotify_player_snapshot(hwnd)
                    if snap2["playing"] is False:
                        _music_note_verified("paused")
                        return done(True, "Music paused")
                    return done(False, "Couldn't verify pause "
                                       "(unverified)")
            _send_vk(0xB3)
            time.sleep(0.5)
            hwnd, _t = _spotify_window()
            if hwnd:
                snap = _spotify_player_snapshot(hwnd)
                if snap["playing"] is False:
                    _music_note_verified("paused")
                    return done(True, "Music paused")
            _music_reset_assumption()
            return done(False, "Couldn't verify pause (unverified)")
        if name in MUSIC_ACTIONS:  # next/prev: verify track change
            ok, note = _spotify_skip(name)
            return done(ok, note)
        if name in VK:
            # volume keys: 4 presses = noticeable step; media: 1 press
            for _ in range(4 if name.startswith("volume_") and name != "volume_mute" else 1):
                _send_vk(VK[name])
            return done(True, name.replace("_", " ").title())
        if name == "show_desktop":
            _win_d(); return done(True, "Done")
        if name == "lock_pc":
            import ctypes
            _win32()[0].LockWorkStation()
            return done(True, "Locked")
        if name == "screenshot":
            shot = _screenshot()
            if shot and Path(shot).exists() and Path(shot).stat().st_size > 0:
                return done(True, "Saved")
            return done(False, "Screenshot failed (unverified)")
    except Exception as e:
        return done(False, f"Action failed: {e}")
    return done(False, "Blocked")


# ---------------- General PC agent loop (morning26) ----------------
# Ravi: "you are doing this for every command? can't we do something
# that solves everything?" Yes: observe -> plan -> act -> observe ->
# verify/replan, with GENERIC tools only. New sites/apps/requests need
# no new parser: the Groq brain plans from the live screen (foreground
# window, browser URL, UIA visible elements) + session context, one
# batch of steps at a time, and the loop verifies the goal from a
# fresh observation before claiming Done. Deterministic fast paths
# remain only for simple safe commands (volume/media/scroll/copy...);
# the old per-command parsers stay as mock/no-key fallback only.
AGENT_TOOLS = {"navigate_url", "click_element", "click_xy", "type_text",
               "press_key", "open_app", "close_app", "scroll", "wait",
               "media", "open_file", "screen_look", "press",
               "goto_screen"}
AGENT_MAX_STEPS = 8
AGENT_MAX_REPLANS = 4
_AGENT_CONFIRM_WORDS = re.compile(
    r"\b(send|delete|remove|pay|buy|purchase|checkout|order|confirm|"
    r"post|publish|submit)\b", re.I)
_AGENT_DANGER_CLICK = re.compile(
    r"^(send|delete|remove|pay|buy|purchase|checkout|place order|"
    r"confirm order|post|publish|submit|sign out|log out)\b", re.I)
_pending_agent = {"command": "", "step": None, "at": 0.0}
_agent_lock = threading.Lock()  # one PC agent run at a time

def _agent_target_hwnd():
    """Window to observe/click: foreground unless it's Aria herself,
    else the browser, else the first other visible window."""
    hwnd, _pid, title, exe = _foreground()
    if hwnd and exe not in ("aria-tauri.exe", "aria-server.exe",
                            "aria.exe", "msedgewebview2.exe") \
            and title.strip().lower() != "aria":
        return hwnd
    bw = _browser_window()
    if bw:
        return bw
    for h, _p, t in _window_list():
        if t.strip().lower() != "aria":
            return h
    return hwnd or 0

_UIA_ROLES = {50000: "button", 50001: "calendar", 50002: "checkbox",
              50003: "combobox", 50004: "edit", 50005: "link",
              50006: "image", 50007: "listitem", 50008: "list",
              50009: "menu", 50010: "menubar", 50011: "menuitem",
              50012: "progressbar", 50013: "radio", 50014: "scrollbar",
              50015: "slider", 50016: "spinner", 50017: "statusbar",
              50018: "tab", 50019: "tabitem", 50020: "text",
              50021: "toolbar", 50022: "tooltip", 50023: "tree",
              50024: "treeitem", 50025: "custom", 50026: "group",
              50027: "thumb", 50028: "datagrid", 50029: "dataitem",
              50030: "document", 50031: "splitbutton", 50032: "window",
              50033: "pane", 50034: "header", 50035: "headeritem",
              50036: "table", 50037: "titlebar", 50038: "separator"}

# --- morning37: Freefall lessons (MIT, see NOTICE.md) ---
# Element refs: every observed element carries a stable ref
# (role+text+bounds). Before acting on a ref the element is re-read;
# if role/name/frame changed the action is refused as stale_target
# instead of clicking whatever moved into that spot. Live UIA
# handles are kept server-side by ref so Invoke/Toggle/Select
# (background addressing, no mouse hijack) is tried before any
# pixel click. Unknown outcome != failed and != done: the batch
# stops and the decider re-observes. Settle = poll until the
# observation signature is stable, never a blind fixed sleep.
_element_handles = {}
_element_gen = {"n": 0}
_element_lock = threading.Lock()

def _element_ref(text, role, bounds):
    raw = f"{role}|{(text or '').strip().lower()}|{bounds}"
    return hashlib.sha1(raw.encode()).hexdigest()[:12]

def _stamp_elements(elements, generation=None):
    if generation is None:
        with _element_lock:
            _element_gen["n"] += 1
            generation = _element_gen["n"]
    for e in elements or []:
        e.setdefault("ref", _element_ref(e.get("text"), e.get("role"),
                                         e.get("bounds")))
        e["gen"] = generation
    return generation

def _obs_signature(obs):
    els = tuple((e.get("ref") or _element_ref(e.get("text"),
                 e.get("role"), e.get("bounds")))
                for e in (obs or {}).get("elements") or [])
    fg = (obs or {}).get("foreground") or {}
    return ((obs or {}).get("url") or "", fg.get("title") or "",
            fg.get("exe") or "", els)

def _settle_observe(observer, timeout=2.5, poll=0.15, quiet_polls=2):
    """Poll observer until signature stable for quiet_polls reads
    or timeout. Returns (observation, waited_ms, settled_bool).
    Dry-run: single read, no waiting (mocked tests stay fast)."""
    t0 = time.monotonic()
    obs = observer()
    if DRY_RUN or timeout <= 0:
        return obs, 0, True
    sig, stable = _obs_signature(obs), 1
    deadline = t0 + timeout
    while time.monotonic() < deadline:
        time.sleep(poll)
        obs = observer()
        new = _obs_signature(obs)
        stable = stable + 1 if new == sig else 1
        sig = new
        if stable >= quiet_polls:
            return obs, int((time.monotonic() - t0) * 1000), True
    return obs, int((time.monotonic() - t0) * 1000), False

def _invoke_patterns(el):
    """Background addressing first: Invoke, Toggle, SelectionItem,
    ExpandCollapse. True when a pattern acted (no mouse moved)."""
    if el is None:
        return False
    try:
        from comtypes.gen import UIAutomationClient as UIA
    except Exception:
        return False
    for pat_id, iface, method in (
            (10000, "IUIAutomationInvokePattern", "Invoke"),
            (10015, "IUIAutomationTogglePattern", "Toggle"),
            (10010, "IUIAutomationSelectionItemPattern", "Select"),
            (10005, "IUIAutomationExpandCollapsePattern", "Expand")):
        try:
            pat = el.GetCurrentPattern(pat_id)
            if pat:
                getattr(pat.QueryInterface(getattr(UIA, iface)),
                        method)()
                return True
        except Exception:
            continue
    return False

def _fresh_ref_check(el, fresh_elements):
    """(status, fresh_el): 'ok' same ref still present unchanged,
    'stale' ref gone/moved/renamed, 'unknown' no fresh read."""
    if fresh_elements is None:
        return "unknown", None
    ref = (el or {}).get("ref")
    if not ref:
        return "unknown", None
    for fe in fresh_elements:
        if fe.get("ref") == ref:
            return "ok", fe
    return "stale", None

def _uia_elements(hwnd, limit=120):
    """Visible named UIA elements in ONE window (browser-scoped when
    the target is a browser): [{i,text,role,bounds,center}]. Password
    fields are excluded; text is capped. [] when UIA unavailable."""
    if not hwnd or not IS_WINDOWS:
        return []
    try:
        automation, UIA = _uia_automation()
        root = automation.ElementFromHandle(hwnd)
        cond = automation.CreateTrueCondition()
        elements = root.FindAll(UIA.TreeScope_Descendants, cond)
    except Exception as e:
        print(f"[agent] uia observe failed: {e}", flush=True)
        return []
    out, seen = [], set()
    for i in range(min(elements.Length, 6000)):
        if len(out) >= limit:
            break
        el = elements.GetElement(i)
        try:
            if el.CurrentIsOffscreen or el.CurrentIsPassword:
                continue
            name = (el.CurrentName or "").strip()
            rect = el.CurrentBoundingRectangle
            ctype = el.CurrentControlType
        except Exception:
            continue
        w, h = rect.right - rect.left, rect.bottom - rect.top
        if not name or w <= 0 or h <= 0 or w > 2600 or h > 900:
            continue
        if ctype in (50032, 50033, 50030) and len(name) > 80:
            continue  # window/pane/document containers, not targets
        key = (name.lower(), rect.left, rect.top)
        if key in seen:
            continue
        seen.add(key)
        bounds = [int(rect.left), int(rect.top),
                  int(rect.right), int(rect.bottom)]
        role = _UIA_ROLES.get(ctype, str(ctype))
        ref = _element_ref(name[:120], role, bounds)
        with _element_lock:
            if len(_element_handles) > 400:
                _element_handles.clear()
            _element_handles[ref] = el
        out.append({"i": len(out), "text": name[:120], "role": role,
                    "ref": ref, "bounds": bounds,
                    "center": [int((rect.left + rect.right) // 2),
                               int((rect.top + rect.bottom) // 2)]})
    out.sort(key=lambda e: (e["bounds"][1] // 24, e["bounds"][0]))
    for n, e in enumerate(out):
        e["i"] = n
    return out

def observe_screen():
    """One observation for the planner: foreground window, browser
    URL (when a browser is the target/open), visible UIA elements,
    session context, open window titles. No screenshot is taken or
    sent anywhere; element text goes to Groq with the plan request."""
    hwnd, pid, title, exe = _foreground()
    target = _agent_target_hwnd()
    url = ""
    bw = _browser_window() if IS_WINDOWS else 0
    if bw and (target == bw or exe in ("chrome.exe", "msedge.exe")):
        url = _browser_address(bw)
    elements = _uia_elements(target)
    generation = _stamp_elements(elements)
    ctx = _effective_ctx()
    return {"foreground": {"title": title[:160], "exe": exe, "pid": pid},
            "target_is_browser": bool(bw and target == bw),
            "url": url[:300], "elements": elements,
            "generation": generation,
            "app_knowledge": app_knowledge_for(
                ctx.get("last_app", ""), ctx.get("last_site", "")),
            "context": {k: v for k, v in ctx.items() if k != "at"},
            "windows": [t[:80] for _h, _p, t in _window_list()[:14]]}

_AGENT_SYSTEM = """You are the PC-control planner for Aria, a desktop companion on Ravi's Windows PC. Given his command, session context, the foreground window, the current browser URL and the visible UI elements, output ONLY a JSON object (no markdown, no prose):
{"is_pc_command":true,"goal":"short goal","done":false,"reply":"Done.","verify":{"url_contains":[],"url_not_contains":[],"title_contains":[],"element_contains":[],"element_not_contains":[],"exe_contains":[]},"steps":[{"tool":"navigate_url","args":{"url":"https://example.com"}}]}
Tools (generic only):
- navigate_url {url, new_tab?} same browser tab unless new_tab true. https only. Use for ANY site/page: homepage, history, subscriptions, a named site, a search-results URL you construct.
- click_element {ref} preferred (ref from elements; stale refs are refused, re-observe then) or {index} or {text} exact visible text. Element clicks use UIA Invoke in the background before any mouse click. A batch stops after an element click with unknown outcome: plan ONE element click per batch, then re-observe. Never repeat the same step a third time.
- click_xy {x,y} absolute pixels (element centers are given).
- type_text {text} into the focused field, exact case.
- press_key {key} e.g. "enter","tab","escape","ctrl+k","ctrl+l","ctrl+a","alt+left","down","space".
- open_app {name} any installed app by name (verified foreground; Aria shrinks). close_app {name}.
- CONTEXT: context.last_app is the verified foreground app. Bare "search X" searches THERE: Spotify context = Spotify search (never a YouTube search URL), WhatsApp = chat search, YouTube only when last_app=browser and last_site=youtube. Opening a desktop app clears the old browser site.
- scroll {direction:"down"|"up", amount:3}
- wait {seconds:1.5} after navigation/app launch before clicking.
- media {action:"play"|"pause"|"next"|"previous"|"volume_up"|"volume_down"|"mute"}
- open_file {path}
- goto_screen {target, app?} go to a named section/row in the CURRENT app (Archived, Settings, Starred, Library...): shrinks Aria, foregrounds app, screen_look UIA+OCR, presses matching row, scrolls/retries, verifies header. Prefer this for ANY "go to/open <section>" inside an app.
- screen_look {} numbered visible elements (UIA+OCR); press {number} clicks one. Unknown app/section: screen_look FIRST, plan from what is actually visible + observation.app_knowledge (how this app is laid out), act, re-observe, verify, retry with scroll if not found. Never guess a layout you have not seen, never stay silent on a PC command.
Rules:
- Plan the NEXT batch only (1-4 steps). After each step the system re-observes; if the screen changed unexpectedly you will be asked to replan with the new observation and step history. Prefer click_element by index from the CURRENT elements; never invent an index.
- If the goal is already achieved in the observation, return done:true and steps:[].
- Always give verify when possible: url_contains for pages (e.g. ["/watch"] after playing a video, ["youtube.com"] and url_not_contains ["/feed/history","/results"] for a homepage), element_contains for text that should appear, title_contains for app windows.
- Context chain: follow-ups ("go to history", "play the last one", "search that", "open it") refer to context/foreground/URL. Same tab always unless Ravi says new tab.
- To play a specific/first/last item on a page: navigate to the list page if needed, wait, then click_element the item title/thumbnail from elements. To search in an app: open_app (verified foreground), press its search shortcut, type_text; only press enter/click a result when Ravi said play/open it. WhatsApp chain: open first/group chat = screen_look left-pane chat rows, press the first/group row; "type a message X" = click message box, type_text X as a draft, never enter.
- Messaging: open the app, open the chat, type the message as a DRAFT and stop (done with verify element_contains the draft text). Press enter/send ONLY if Ravi explicitly said send in this command.
- SAFETY: never plan passwords, payments/purchases, deleting, shutdown/restart, terminal/shell use. If the command needs those, return done:true, steps:[], reply explaining briefly you cannot.
- If it is not a PC command (chat/question/dance), is_pc_command:false, steps:[].
- reply: ONE tiny confirmation ("Done." / "Playing." / "Draft ready. Say 'send it' to send.") — never URLs, steps, or his name.
- Elements may be empty (UIA unavailable): then use navigate_url/open_app/press_key/type_text keyboard flow and verify by URL/title."""

def _parse_agent_plan(raw):
    """Extract the JSON plan object from planner output, or None."""
    if isinstance(raw, dict):
        return raw
    text = (raw or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        plan = json.loads(text[start:end + 1])
    except Exception:
        return None
    return plan if isinstance(plan, dict) else None

_groq_breaker = {"until": 0.0, "reason": "", "status": 0}
def _groq_breaker_open():
    return time.monotonic() < _groq_breaker["until"]
def _groq_trip_breaker(status, seconds):
    _groq_breaker.update(until=time.monotonic() + seconds,
                         reason=f"HTTP {status}", status=status)
def groq_agent_plan(cfg, command, observation, history):
    """One planner call (non-streaming, JSON). Raises on HTTP error.
    Morning38: 429/auth never retry (that burns quota and hammers a
    dead key) and trip a breaker so later commands fail fast to the
    honest reply instead of queueing planner calls; only a likely
    response_format 400 retries once without it."""
    if _groq_breaker_open():
        raise RuntimeError(
            f"planner breaker open ({_groq_breaker['reason']})")
    user = {"command": command, "observation": observation,
            "steps_done": history[-8:]}
    body = {"model": cfg.get("groq_model") or "openai/gpt-oss-20b",
            "messages": [{"role": "system", "content": _AGENT_SYSTEM},
                         {"role": "user",
                          "content": json.dumps(user)[:14000]}],
            "stream": False, "temperature": 0, "max_tokens": 700,
            "reasoning_effort": "low",
            "response_format": {"type": "json_object"}}
    status, _h, data = https_post(
        "api.groq.com", "/openai/v1/chat/completions",
        json.dumps(body).encode(),
        {"Authorization": f"Bearer {cfg['groq_api_key']}",
         "Content-Type": "application/json", "User-Agent": _UA},
        timeout=45)
    if status == 429:
        _groq_trip_breaker(status, 120)
        raise RuntimeError("planner HTTP 429 (rate limited)")
    if status in (401, 403):
        _groq_trip_breaker(status, 300)
        raise RuntimeError(f"planner HTTP {status} (auth)")
    if status == 400:
        # Some models reject response_format: retry once without it.
        body.pop("response_format", None)
        status, _h, data = https_post(
            "api.groq.com", "/openai/v1/chat/completions",
            json.dumps(body).encode(),
            {"Authorization": f"Bearer {cfg['groq_api_key']}",
             "Content-Type": "application/json", "User-Agent": _UA},
            timeout=45)
    if status == 429:
        _groq_trip_breaker(status, 120)
    if status >= 400:
        raise RuntimeError(f"planner HTTP {status}")
    content = json.loads(data)["choices"][0]["message"]["content"]
    plan = _parse_agent_plan(content)
    if plan is None:
        raise RuntimeError("planner returned unparseable plan")
    return plan

def _agent_verify(verify, observation):
    """True/False when verify has checks, None when it has none."""
    if not isinstance(verify, dict):
        return None
    checks = []
    url = (observation.get("url") or "").lower()
    title = ((observation.get("foreground") or {}).get("title")
             or "").lower()
    texts = " \n ".join((e.get("text") or "").lower()
                        for e in observation.get("elements") or [])
    raw_url = observation.get("url") or ""
    for needle in verify.get("url_contains") or []:
        n = str(needle).lower()
        # Structured for known destinations: "youtube.com" means
        # YouTube home, not history/search/an evil host containing
        # the string (morning38 verified-substring class).
        if "youtube" in n or n in ("watch", "history"):
            spec = ("youtube_history" if "history" in n else
                    "youtube_watch" if "watch" in n else
                    "youtube_home")
            checks.append(_url_matches(raw_url, spec))
        else:
            checks.append(n in url)
    for needle in verify.get("url_not_contains") or []:
        n = str(needle).lower()
        if "youtube" in n or n in ("watch", "history"):
            spec = ("youtube_history" if "history" in n else
                    "youtube_watch" if "watch" in n else
                    "youtube_home")
            checks.append(not _url_matches(raw_url, spec))
        else:
            checks.append(n not in url)
    for needle in verify.get("title_contains") or []:
        checks.append(str(needle).lower() in title)
    for needle in verify.get("element_contains") or []:
        checks.append(str(needle).lower() in texts)
    for needle in verify.get("element_not_contains") or []:
        checks.append(str(needle).lower() not in texts)
    exe = ((observation.get("foreground") or {}).get("exe")
           or "").lower()
    for needle in verify.get("exe_contains") or []:
        checks.append(str(needle).lower() in exe)
    return all(checks) if checks else None

def _decide_outcome(verify, observation, step_ok, note=""):
    """Decider verdict for one step: 'verified' | 'failed' |
    'unknown'. Unknown (no checks, or note says unverified) is
    never reported as done and never as failed — failed invites
    repeating an action that may already have happened."""
    if not step_ok:
        return "failed"
    v = _agent_verify(verify, observation)
    if v is True:
        return "verified"
    if v is False:
        return "unknown"  # acted, goal not seen yet: re-observe
    if "unverified" in (note or "").lower():
        return "unknown"
    return "unknown"

def _agent_step_safety(step, command, observation):
    """(allowed, needs_confirmation, reason). Hard blocks never run;
    send/delete/payment-style steps need Ravi's explicit word in the
    command or a later confirmation."""
    tool = str(step.get("tool") or "")
    args = step.get("args") or {}
    if tool not in AGENT_TOOLS:
        return False, False, f"unknown tool '{tool}'"
    cmd = (command or "").lower()
    explicit = bool(_AGENT_CONFIRM_WORDS.search(cmd)) and not re.search(
        r"\b(don'?t|do not|never|mat|nahi)\b[^.]{0,20}\b"
        r"(send|bhej|message|post|delete)\b", cmd)
    fg_exe = ((observation or {}).get("foreground") or {}).get("exe", "")
    if tool == "open_app":
        name = str(args.get("name") or "").lower()
        if name in BLOCKED_LAUNCH or "powershell" in name \
                or "command prompt" in name or name in ("cmd", "terminal"):
            return False, False, "terminals/shell tools are blocked"
    if tool == "navigate_url":
        url = str(args.get("url") or "")
        p = urllib.parse.urlparse(
            url if "://" in url else "https://" + url)
        if p.scheme != "https" or not p.netloc or "." not in p.netloc:
            return False, False, "only https URLs"
    if tool == "type_text":
        text = str(args.get("text") or "")
        if fg_exe in TERMINAL_EXES:
            return False, False, "won't type into a terminal/password manager"
        if re.search(r"\b(password|otp|pin|cvv|card number)\b", cmd) \
                and not explicit:
            return False, True, "typing secrets needs confirmation"
    if tool == "click_element":
        text = str(args.get("text") or "")
        if not text and isinstance(args.get("index"), int):
            els = (observation or {}).get("elements") or []
            if 0 <= args["index"] < len(els):
                text = els[args["index"]].get("text") or ""
        if _AGENT_DANGER_CLICK.search(text.strip()) and not explicit:
            return False, True, f"clicking '{text[:40]}' needs confirmation"
    if tool == "click_xy":
        try:
            x, y = int(args.get("x") or 0), int(args.get("y") or 0)
        except (TypeError, ValueError):
            return False, False, "click_xy needs numeric x,y"
        els = (observation or {}).get("elements") or []
        hit = None
        for el in els:
            b = el.get("bounds") or []
            if len(b) == 4 and b[0] <= x <= b[2] and \
                    b[1] <= y <= b[3]:
                hit = el
                break
            c = el.get("center") or []
            if len(c) == 2 and abs(c[0] - x) <= 24 and \
                    abs(c[1] - y) <= 24:
                hit = el
                break
        if hit is None:
            return False, True, ("click_xy target is not inside any "
                                 "observed element — blind click "
                                 "needs confirmation")
        if _AGENT_DANGER_CLICK.search(
                (hit.get("text") or "").strip()) and not explicit:
            return False, True, (
                f"clicking '{(hit.get('text') or '')[:40]}' "
                "needs confirmation")
    if tool == "press_key":
        key = str(args.get("key") or "").lower().replace(" ", "")
        if key in ("enter", "return") and not explicit and (
                "whatsapp" in fg_exe or "whatsapp" in
                ((observation or {}).get("context") or {})
                .get("last_app", "")):
            return False, True, "sending the message needs confirmation"
        if "delete" in key or key in ("ctrl+alt+delete",):
            return False, False, "delete keys are blocked"
    if tool == "open_file":
        if Path(str(args.get("path") or "")).suffix.lower() \
                in BLOCKED_FILE_EXTS:
            return False, False, "executable/script files are blocked"
    if re.search(r"\b(delete|remove|shutdown|shut down|restart|"
                 r"format|wipe)\b", cmd) and tool not in ("wait",):
        # The command itself asks for a destructive act: confirm first,
        # and even then only generic UI steps run (no delete tool).
        if not re.search(r"\b(yes|confirm|do it)\b", cmd):
            return False, True, "destructive request needs confirmation"
    return True, False, ""

def execute_agent_step(cfg, step, observation, command=""):
    """Map one generic tool step onto the existing allowlisted
    execute_action primitives. Returns (ok, note)."""
    tool = str(step.get("tool") or "")
    args = step.get("args") or {}
    if tool == "wait":
        secs = max(0.0, min(5.0, float(args.get("seconds") or 1.0)))
        _obs, waited, settled = _settle_observe(
            observe_screen, timeout=secs)
        return True, (f"settled in {waited}ms" if settled
                      else f"waited {secs:g}s (still changing)")
    if tool == "navigate_url":
        url = str(args.get("url") or "")
        if args.get("new_tab"):
            url += "|newtab"
        return execute_action(cfg, "navigate_url", url)
    if tool == "click_element":
        els = (observation or {}).get("elements") or []
        el = None
        if args.get("ref"):
            el = next((e for e in els if e.get("ref") == args["ref"]),
                      None)
            if el is None:
                return False, ("stale_target: element ref no longer "
                               "on screen — re-observe, do not retry "
                               "the dead ref")
        elif isinstance(args.get("index"), int):
            idx = args["index"]
            if not (0 <= idx < len(els)):
                return False, f"element index {idx} not on screen"
            el = els[idx]
        if el is not None:
            handle = _element_handles.get(el.get("ref") or "")
            if handle is not None and _invoke_patterns(handle):
                return True, (f"Invoked '{(el.get('text') or '')[:40]}' "
                              "via UIA (unverified — outcome not "
                              "checked)")
            x, y = el["center"]
            return execute_action(cfg, "click_xy", f"{x},{y}")
        return execute_action(cfg, "click_text",
                              str(args.get("text") or ""))
    if tool == "click_xy":
        return execute_action(cfg, "click_xy",
                              f"{int(args.get('x') or 0)},"
                              f"{int(args.get('y') or 0)}")
    if tool == "type_text":
        return execute_action(cfg, "type_text", str(args.get("text") or ""))
    if tool == "press_key":
        return execute_action(cfg, "press_key", str(args.get("key") or ""))
    if tool == "open_app":
        name = str(args.get("name") or "")
        app = _norm_app_name(name)
        if app in APP_ALLOWLIST:
            return execute_action(cfg, "open_app", app)
        return execute_action(cfg, "open_app_any", name)
    if tool == "close_app":
        return execute_action(cfg, "close_app", str(args.get("name") or ""))
    if tool == "scroll":
        direction = "up" if str(args.get("direction")) == "up" else "down"
        amount = args.get("amount") or 3
        return execute_action(cfg, "scroll", f"{direction}|{amount}")
    if tool == "media":
        action = {"play": "play_music", "pause": "pause_music",
                  "next": "next_song", "previous": "prev_song",
                  "prev": "prev_song", "volume_up": "volume_up",
                  "volume_down": "volume_down",
                  "mute": "volume_mute"}.get(str(args.get("action") or ""))
        if not action:
            return False, "unknown media action"
        return execute_action(cfg, action, "")
    if tool == "open_file":
        return execute_action(cfg, "open_file", str(args.get("path") or ""))
    if tool == "screen_look":
        look = screen_look()
        listing = "; ".join(f"{e['i']}. {e['text']}"
                            for e in look["elements"][:40])
        return True, listing or "no elements found"
    if tool == "press":
        return screen_press(args.get("number"), cfg=cfg)
    if tool == "goto_screen":
        tgt = str(args.get("target") or "")
        hint = str(args.get("app") or "")
        return execute_action(cfg, "goto_screen",
                              tgt + ("|" + hint if hint else ""))
    return False, f"unknown tool '{tool}'"

def run_pc_agent(cfg, command, planner=None, observer=None,
                 executor=None, max_steps=AGENT_MAX_STEPS,
                 max_replans=AGENT_MAX_REPLANS, confirmed_step=None):
    """General loop: observe -> plan -> execute step -> re-observe ->
    verify; replan on failure/unexpected screen, up to max_steps.
    planner/observer/executor injectable for tests. Returns
    {ok, reply, actions, needs_confirmation, steps}."""
    planner = planner or (lambda c, o, h: groq_agent_plan(cfg, c, o, h))
    observer = observer or observe_screen
    executor = executor or (
        lambda step, obs: execute_agent_step(cfg, step, obs, command))
    history, actions = [], []
    # Morning42: deterministic BASIC commands never consult the
    # planner/observer (homepage died on planner 429). Explicit
    # destinations, gestures, tabs and instant simples execute
    # directly; genuinely generic commands still plan.
    if not confirmed_step:
        _det = detect_explicit_destination(command)
        _ges = detect_gesture(command)
        if _det and _det[0] != "gesture":
            _ok, _note = execute_action(cfg, _det[0], _det[1])
            return {"ok": _ok, "reply": _note if _ok else "Couldn't do that.",
                    "actions": [{"tool": _det[0], "arg": _det[1],
                                 "ok": _ok, "note": _note}],
                    "needs_confirmation": None, "steps": 1,
                    "outcome": "verified" if _ok else "unknown",
                    "latency": {"total_ms": 0}}
        if _ges:
            return {"ok": True, "reply": _gesture_reply(_ges),
                    "gesture": _ges, "actions": [],
                    "needs_confirmation": None, "steps": 0,
                    "outcome": "verified",
                    "latency": {"total_ms": 0}}
    clocks = {"observe_ms": 0, "plan_ms": 0, "execute_ms": 0,
              "settle_ms": 0}
    t_start = time.monotonic()
    _t = time.monotonic()
    observation = observer()
    clocks["observe_ms"] += int((time.monotonic() - _t) * 1000)
    queue = [confirmed_step] if confirmed_step else []
    verify, reply, replans = None, "Done.", 0
    step_counts = {}
    def _finish(result):
        result["latency"] = dict(
            clocks, total_ms=int((time.monotonic() - t_start) * 1000))
        print(f"[latency] agent total={result['latency']['total_ms']}ms "
              f"observe={clocks['observe_ms']} plan={clocks['plan_ms']} "
              f"execute={clocks['execute_ms']} "
              f"settle={clocks['settle_ms']}", flush=True)
        return result
    while len(actions) < max_steps:
        if not queue:
            if replans > max_replans:
                break
            replans += 1
            try:
                _t = time.monotonic()
                plan = planner(command, observation, history)
                clocks["plan_ms"] += int(
                    (time.monotonic() - _t) * 1000)
            except Exception as e:
                print(f"[agent] planner failed: {e}", flush=True)
                # Morning42: a deterministic command must NEVER die
                # with the planner (429). Route again here — covers
                # any entry point that reached the agent first.
                _route = route_intent(command)
                if _route["kind"] == "action" and not actions:
                    _ok, _note = execute_action(
                        cfg, _route["name"], _route["arg"])
                    actions.append({"name": _route["name"],
                                    "ok": bool(_ok), "note": _note})
                    return _finish({
                        "ok": bool(_ok),
                        "reply": keyword_reply(
                            _route["name"], _route["arg"], _ok, _note),
                        "actions": actions, "steps": history,
                        "needs_confirmation": False,
                        "outcome": ("verified" if _result_verified(
                            _route["name"], _ok, _note) else "unknown"),
                        "note": f"planner failed ({e}); "
                                "deterministic route ran"})
                return _finish({"ok": False,
                        "reply": "Couldn't do that.",
                        "actions": actions, "steps": history,
                        "needs_confirmation": False,
                        "outcome": "failed",
                        "planner_error": True,
                        "note": f"planner failed: {e}"})
            plan = _parse_agent_plan(plan) or {}
            if plan.get("is_pc_command") is False:
                return _finish({"ok": False, "reply": "",
                        "actions": actions, "steps": history,
                        "needs_confirmation": False,
                        "not_pc_command": True})
            reply = sanitize_spoken_text(str(plan.get("reply") or "Done.")) \
                or "Done."
            verify = plan.get("verify") or verify
            if _agent_verify(verify, observation) is True:
                return _finish({"ok": True, "reply": reply,
                        "actions": actions, "steps": history,
                        "needs_confirmation": False,
                        "outcome": "verified"})
            if plan.get("done") and not plan.get("steps"):
                # Morning38: planner "done" with no verify checks is
                # UNKNOWN, never ok/Done (audit P0).
                ok = _agent_verify(verify, observation)
                return _finish({"ok": ok is True,
                        "reply": reply if ok is True else
                        "I couldn't verify that worked — check it.",
                        "actions": actions,
                        "steps": history,
                        "needs_confirmation": False,
                        "outcome": ("verified" if ok is True else
                                    "unknown" if ok is None
                                    else "failed"),
                        "note": "" if ok is True else
                        "goal not verified on screen"})
            queue = [s for s in (plan.get("steps") or [])
                     if isinstance(s, dict)][:4]
            if not queue:
                break
        step = queue.pop(0)
        allowed, needs_confirm, reason = _agent_step_safety(
            step, command, observation)
        if not allowed:
            if needs_confirm:
                _pending_agent.update(command=command, step=step,
                                      at=time.monotonic())
                return _finish({"ok": False,
                        "reply": "Should I go ahead with that?",
                        "actions": actions, "steps": history,
                        "needs_confirmation": True, "note": reason})
            history.append({"step": step, "ok": False, "note": reason})
            queue = []  # replan around the blocked step
            continue
        tool = str(step.get("tool") or "step")
        sig = tool + "|" + json.dumps(step.get("args") or {},
                                      sort_keys=True, default=str)
        step_counts[sig] = step_counts.get(sig, 0) + 1
        if step_counts[sig] > 2 and tool != "wait":
            # Repeat guard: same action a third time without the
            # goal verifying = stuck. Stop honestly instead of
            # clicking/typing the same thing forever.
            history.append({"step": step, "ok": False,
                            "note": "repeat guard: same step 3x",
                            "outcome": "unknown"})
            return _finish({"ok": False,
                    "reply": "Couldn't finish that — I kept "
                             "repeating the same step, so I stopped.",
                    "actions": actions, "steps": history,
                    "needs_confirmation": False,
                    "outcome": "unknown",
                    "note": f"repeat guard stopped {sig[:80]}"})
        _t = time.monotonic()
        ok, note = executor(step, observation)
        clocks["execute_ms"] += int((time.monotonic() - _t) * 1000)
        actions.append({"name": tool, "ok": bool(ok), "note": note})
        history.append({"step": step, "ok": bool(ok), "note": note})
        print(f"[agent] {tool} ok={ok} {note[:100]}", flush=True)
        if tool == "wait":
            _t = time.monotonic()
            observation = observer()
            clocks["observe_ms"] += int(
                (time.monotonic() - _t) * 1000)
        else:
            # Settle, not a blind sleep: poll until the screen
            # signature is stable (bounded), then decider checks.
            observation, waited, _settled = _settle_observe(
                observer, timeout=2.5)
            clocks["settle_ms"] += waited
        outcome = _decide_outcome(verify, observation, ok, note)
        history[-1]["outcome"] = outcome
        if outcome == "verified":
            return _finish({"ok": True, "reply": reply,
                    "actions": actions, "steps": history,
                    "needs_confirmation": False,
                    "outcome": "verified"})
        if not ok:
            queue = []  # failed step: replan from the fresh screen
        elif queue and tool in ("click_element", "press",
                                "click_xy") and \
                str(queue[0].get("tool")) in (
                    "click_element", "press", "click_xy"):
            # Batch-stop (Freefall): an element click whose outcome
            # is unknown must not be followed blindly by another
            # element click from the same stale table. Stop the
            # batch, re-observe, replan with fresh refs.
            print("[agent] batch-stop: unknown click outcome, "
                  "replanning with fresh elements", flush=True)
            queue = []
    ok = _agent_verify(verify, observation)
    return _finish({"ok": ok is True,
            "reply": reply if ok is True else "Couldn't finish that.",
            "actions": actions, "steps": history,
            "needs_confirmation": False,
            "outcome": "verified" if ok is True else "unknown",
            "note": "" if ok is True else
            "goal not verified after "
            f"{len(actions)} steps / {replans} plans"})

_SIMPLE_FAST_RE = [
    (re.compile(r"^(volume up|increase (the )?volume( a bit)?|louder|volume badhao|awaaz badhao|awaaz tez karo|sound badhao|volume tez karo)( please)?[.!]?$"), ("volume_up", "")),
    (re.compile(r"^(volume down|decrease (the )?volume|quieter|volume kam karo|awaaz kam karo|volume slow karo)( please)?[.!]?$"), ("volume_down", "")),
    (re.compile(r"^(mute|unmute)( karo)?[.!]?$"), ("volume_mute", "")),
    (re.compile(r"^((next|skip)( the)? (song|track)|skip this song|next karo|agla (gana|song)( chalao)?)[.!]?$"), ("next_song", "")),
    (re.compile(r"^((previous|prev)( the)? (song|track)|pichla (gana|song)( chalao)?)[.!]?$"), ("prev_song", "")),
    (re.compile(r"^(stop|stop it|pause|pause it|pause the music|stop the music)[.!]?$"), ("pause_music", "")),
    (re.compile(r"^(play|resume|play again|again)[.!]?$"), ("play_music", "")),
    (re.compile(r"^(take (a )?)?screenshot[.!]?$"), ("screenshot", "")),
    (re.compile(r"^(show desktop|minimi[sz]e (all|everything))[.!]?$"), ("show_desktop", "")),
    (re.compile(r"^(copy|paste|cut|select all|undo|redo|save)( this| it| here)?[.!]?$"), None),
    (re.compile(r"^(refresh|reload|back|go back|forward|go forward)[.!]?$"), None),
    (re.compile(r"^scroll (up|down)( more| a lot)?[.!]?$"), None),
]
def simple_fast_path(text, ctx=None):
    """Deterministic ONLY for simple safe commands; everything else
    goes to the general agent loop. Returns (name, arg) or None.
    A pure gesture returns ("gesture", name) — callers must not
    execute_action it; route_intent is the preferred entry."""
    det = deterministic_context_command(text, ctx)
    if det:
        return det
    gesture = detect_gesture(text)
    if gesture and not is_pc_command(text):
        return ("gesture", gesture)
    t = re.sub(r"\s+", " ", (text or "").strip().lower())
    t = re.sub(r"^(?:aria|hey aria|please|okay|ok)[\s,]+", "", t)
    if _effective_ctx(ctx).get("last_app") == "whatsapp" and \
            t in ("resume", "continue", "play", "play it",
                  "resume it", "continue it"):
        return None  # voice-note ambiguity in WhatsApp context
    for pattern, action in _SIMPLE_FAST_RE:
        m = pattern.match(t)
        if not m:
            continue
        if action:
            return action
        if t.startswith("scroll"):
            return ("scroll", ("up" if " up" in t else "down") +
                    ("|6" if "more" in t or "lot" in t else "|3"))
        word = t.split()[0]
        shortcut = {"copy": "copy", "paste": "paste", "cut": "cut",
                    "select": "select_all", "undo": "undo",
                    "redo": "redo", "save": "save",
                    "refresh": "refresh", "reload": "refresh",
                    "back": "back", "go": "back" if "back" in t
                    else "forward", "forward": "forward"}.get(word)
        if shortcut:
            return ("press_shortcut", shortcut)
    return instant_router(text, ctx)

_PC_COMMAND_RE = re.compile(
    r"\b(open|launch|start|close|quit|go to|goto|navigate|click|tap|"
    r"play|pause|resume|search|type|write|scroll|send|message|text|"
    r"show|bring|switch|press|hit|select|choose|pick|download|upload|"
    r"refresh|reload|back|forward|history|homepage|home page|"
    r"subscriptions|watch later|whatsapp|spotify|youtube|browser|"
    r"chrome|edge|notepad|calculator|explorer|vs ?code|paint|"
    r"settings|task ?manager|website|site|page|tab|window|app|"
    r"folder|file|song|video|music|chat|kholo|chalao|bajao|laga do|"
    r"band karo)\b", re.I)
def is_pc_command(text):
    """Broad gate for the agent loop (planner double-checks with
    is_pc_command:false). Questions/chat/dance stay conversational."""
    t = (text or "").strip()
    if not t or re.match(r"(how (do|to|can) i|how to|what|why|when|"
                         r"who|where is|tell me|explain)\b", t, re.I):
        return False
    if re.search(r"\bdanc\w*\b|\bspin\b|\btwirl\b|\bwave\b", t, re.I) \
            and not re.search(r"\b(open|play|search|click|youtube|"
                              r"spotify)\b", t, re.I):
        return False
    return bool(_PC_COMMAND_RE.search(t))


# ---------------- Fast combo (morning27) ----------------
# Clean-room synthesis of three reference architectures Ravi asked us
# to study (no code copied from any of them):
#  1. Instant local router: known commands execute in plain code, no
#     model, no network (simple_fast_path, expanded below).
#  2. Gemini Live ears/brain: mic PCM16/16kHz streams to a persistent
#     Live WebSocket while Ravi speaks; the model that heard him calls
#     generic tools directly. Gemini audio is discarded; the output
#     transcript is spoken by Fish/Kokoro (her voice never changes).
#     Groq Whisper->planner chain remains the quota/disconnect fallback.
#  3. Numbered screen tools: screen_look lists visible UIA elements
#     (Windows OCR fallback when UIA is empty), press(number) clicks.
#  4. Voice recognition: WeSpeaker ResNet34 (VoxCeleb, CC BY 4.0)
#     ONNX locally; 3-line enrollment, voiceprint only on this PC,
#     gate holds tool execution + spoken reply for non-owner voices.
# Safety unchanged: confirm send/delete/payment, draft-first messages,
# no terminals/passwords/shutdown, type_text never presses Enter.

# --- 1. Instant local router (expanded) ---
_INSTANT_TIME_RE = re.compile(
    r"^(what(?:'s| is)? (the )?time|time|samay|kitne baje( hain)?)[.!?]?$")
_INSTANT_DATE_RE = re.compile(
    r"^(what(?:'s| is)? (the )?date|date|aaj ki date|today'?s date)[.!?]?$")
_INSTANT_OPEN_RE = re.compile(
    r"^(?:open|launch|start|kholo|chalao) ([a-z0-9 .+-]{2,40})[.!]?$")
_INSTANT_CLOSE_RE = re.compile(
    r"^(?:close|quit|exit|band karo) ([a-z0-9 .+-]{2,40})[.!]?$")
_INSTANT_SIMPLE = [
    (re.compile(r"^(lock( the)? (pc|computer|screen)?|pc lock karo)[.!]?$"),
     ("lock_pc", "")),
    (re.compile(r"^(minimi[sz]e( this| the)? window|minimi[sz]e)[.!]?$"),
     ("press_shortcut", "minimize_window")),
    (re.compile(r"^(maximi[sz]e( this| the)? window|maximi[sz]e)[.!]?$"),
     ("press_shortcut", "maximize_window")),
    (re.compile(r"^(close (this|the) window|window band karo)[.!]?$"),
     ("press_shortcut", "close_window")),
    (re.compile(r"^(new tab)[.!]?$"), ("press_shortcut", "new_tab")),
    (re.compile(r"^(switch window|alt tab)[.!]?$"),
     ("press_shortcut", "alt_tab")),
    (re.compile(r"^(volume (full|max)|full volume|awaaz (full|tez) karo)[.!]?$"),
     ("volume_up", "")),
    (re.compile(r"^(awaaz (kam|dhire) karo|volume kam karo)[.!]?$"),
     ("volume_down", "")),
    (re.compile(r"^(awaaz (band|mute) karo|mute karo)[.!]?$"),
     ("volume_mute", "")),
    (re.compile(r"^(gana (band|rok) karo|gana roko|gana rok do|music band karo|music rok do|band karo|ruk jao|ruko|pause karo|song pause karo)[.!]?$"),
     ("pause_music", "")),
    (re.compile(r"^(gana chalao|music chalao|gana bajao)[.!]?$"),
     ("play_music", "")),
    (re.compile(r"^(agla gana|next gana)[.!]?$"), ("next_song", "")),
    (re.compile(r"^(pichla gana|previous gana)[.!]?$"), ("prev_song", "")),
]
_INSTANT_NOT_APPS = {"youtube", "google", "history",
                     "homepage", "home page", "subscriptions", "that",
                     "it", "this", "the video", "video", "song"}

def instant_router(text, ctx=None):
    """Expanded instant path. Returns (name, arg) or None. tell_time /
    tell_date are answered locally without execute_action."""
    det = deterministic_context_command(text, ctx)
    if det:
        return det
    gesture = detect_gesture(text)
    if gesture and not is_pc_command(text):
        return ("gesture", gesture)
    t = re.sub(r"\s+", " ", (text or "").strip().lower())
    t = re.sub(r"^(?:aria|hey aria|please|okay|ok)[\s,]+", "", t)
    if _INSTANT_TIME_RE.match(t):
        return ("tell_time", "")
    if _INSTANT_DATE_RE.match(t):
        return ("tell_date", "")
    for pattern, action in _INSTANT_SIMPLE:
        if pattern.match(t):
            return action
    m = _INSTANT_OPEN_RE.match(t)
    if m:
        name = m.group(1).strip()
        app = _norm_app_name(name)
        if app in APP_ALLOWLIST:
            return ("open_app", app)
        if name not in _INSTANT_NOT_APPS and " " not in name \
                and name not in BLOCKED_LAUNCH:
            return ("open_app_any", name)
        return None
    m = _INSTANT_CLOSE_RE.match(t)
    if m:
        app = _norm_app_name(m.group(1))
        if app in APP_CLOSE_EXES:
            return ("close_app", app)
    return None

def instant_reply(name, arg, ok, note):
    from datetime import datetime
    if name == "tell_time":
        return "It's " + datetime.now().strftime("%I:%M %p").lstrip("0") + "."
    if name == "tell_date":
        return "Today is " + datetime.now().strftime("%A, %d %B %Y") + "."
    return keyword_reply(name, arg, ok, note)

# --- morning38: ONE intent entry point ---------------------------
_CONSEQUENTIAL_ACTIONS = {
    "send_draft", "close_app", "lock_pc", "type_text",
    "open_and_type", "open_file", "click_text", "click_rel",
    "press_key", "press_shortcut"}
def _is_consequential(name, arg=""):
    """Actions that change/send/close/type: voice gate fails closed
    for these when voice ID is enrolled but unjudged (morning38)."""
    if name in _CONSEQUENTIAL_ACTIONS:
        # Plain transport/navigation keys are not consequential.
        if name in ("press_key", "press_shortcut") and \
                (arg or "").lower() in (
                    "space", "shift+n", "shift+p", "refresh",
                    "new|chrome", "new|edge", "new", "next", "prev",
                    "next|chrome", "prev|chrome", "next|edge",
                    "prev|edge",
                    "back", "forward", "copy", "select_all",
                    "escape", "tab"):
            return False
        return True
    if name == "browser_tab":
        return (arg or "").lower().startswith("close")
    if name == "whatsapp_message":
        return "|1|" in (arg or "")
    if name == "whatsapp_draft_current":
        return (arg or "").startswith("1|")
    return False

def route_intent(text, ctx=None):
    """Single intent router for chat, Live, aria_fast and tools.

    Returns {kind, name, arg, gesture, expression, reply,
    consequential, source}. kind: gesture | action | answer |
    pc_agent | chat. Gesture+action compounds carry both. A pure
    gesture is NOT a PC command; an unknown PC command is pc_agent
    (agent loop), never a literal app/search of the sentence."""
    raw = (text or "").strip()
    if re.match(r"(?:don'?t|do not|never|mat)\s+"
                r"(?:send|message|text|type|open|close|play|"
                r"call|delete)\b", _norm_cmd(raw)):
        return {"kind": "answer", "name": "negated", "arg": "",
                "gesture": None, "expression": "relaxed",
                "reply": "Okay, I won't.",
                "consequential": False, "source": "route"}
    if re.match(r"(?:what|why|how|when|who|is|are|do you|"
                r"can i)\b", _norm_cmd(raw)) and \
            not re.search(r"\b(?:open|play|search|go to|close)\b.*"
                          r"\b(?:please|now)$", _norm_cmd(raw)):
        return {"kind": "chat", "name": None, "arg": "",
                "gesture": None, "expression": "neutral",
                "reply": None, "consequential": False,
                "source": "route"}
    gesture = detect_gesture(raw)
    # Gesture+action compound: "dance and play Kesariya on spotify"
    # routes the action and carries the gesture.
    m = re.match(r"^(.+?)\s+(?:and|aur|phir)\s+(.+)$", raw, re.I | re.S)
    if m and detect_gesture(m.group(1)) and \
            not detect_gesture(m.group(2)):
        gesture = detect_gesture(m.group(1))
        raw = m.group(2).strip()
    elif m and detect_gesture(m.group(2)) and \
            not detect_gesture(m.group(1)):
        # 'play Kesariya and dance': action + carried gesture, the
        # gesture words never enter the media query.
        gesture = detect_gesture(m.group(2))
        raw = m.group(1).strip()
    det = deterministic_context_command(raw, ctx)
    if not det:
        simple = simple_fast_path(raw, ctx)
        if simple and simple[0] != "gesture":
            det = simple
    if not det and _effective_ctx(ctx).get("last_app") == "whatsapp" \
            and _norm_cmd(raw) in ("resume", "continue", "play",
                                   "play it", "resume it",
                                   "continue it"):
        hit = None  # voice-note ambiguity, not music resume
    elif not det:
        hit = detect_pc_keyword(raw)
        if hit and not (hit[0] == "open_app_any" and (
                " and " in hit[1].lower() or
                hit[1].strip().lower() in _SECTION_WORDS or
                re.fullmatch(r"(?:the )?(?:first|last|that|this|it)"
                             r"(?: one| song| track| video| chat|"
                             r" result)?", hit[1].strip().lower()))):
            det = hit
    if gesture and det and det[0] in ("click_text", "click_rel",
                                       "open_app_any"):
        det = None  # pure gesture utterance, never a screen click
    if det:
        name, arg = det
        if name in ("tell_time", "tell_date"):
            return {"kind": "answer", "name": name, "arg": arg,
                    "gesture": gesture, "expression": "happy",
                    "reply": instant_reply(name, arg, True, ""),
                    "consequential": False, "source": "route"}
        return {"kind": "action", "name": name, "arg": arg,
                "gesture": gesture, "expression": "happy",
                "reply": None,
                "consequential": _is_consequential(name, arg),
                "source": "route"}
    if gesture and is_pc_command(raw):
        return {"kind": "pc_agent", "name": None, "arg": "",
                "gesture": gesture, "expression": "happy",
                "reply": None, "consequential": True,
                "source": "route"}
    if gesture:
        return {"kind": "gesture", "name": "gesture",
                "arg": gesture, "gesture": gesture,
                "expression": "happy",
                "reply": _gesture_reply(gesture),
                "consequential": False, "source": "route"}
    if is_pc_command(raw):
        return {"kind": "pc_agent", "name": None, "arg": "",
                "gesture": None, "expression": "neutral",
                "reply": None, "consequential": True,
                "source": "route"}
    return {"kind": "chat", "name": None, "arg": "",
            "gesture": None, "expression": "neutral",
            "reply": None, "consequential": False,
            "source": "route"}

# --- 3. Numbered screen tools (UIA + Windows OCR fallback) ---
_screen_cache = {"elements": [], "at": 0.0, "source": ""}
_screen_lock = threading.Lock()

def _ocr_elements(limit=80):
    """Windows.Media.Ocr over a screenshot, via a FIXED PowerShell
    script (no user text interpolated; path passed by environment).
    Returns [{text,bounds,center,role:'ocr'}] or [] anywhere it fails.
    This is an internal fixed helper, not a user shell command."""
    if not IS_WINDOWS or DRY_RUN:
        return []
    try:
        shot = _screenshot()
    except Exception:
        return []
    script = r"""
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null=[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$null=[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
$null=[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
function Await($op,$type){$m=[System.WindowsRuntimeSystemExtensions].GetMethods()|Where-Object{$_.Name-eq'AsTask'-and$_.GetParameters().Count-eq1-and$_.GetParameters()[0].ParameterType.Name-eq'IAsyncOperation`1'}|Select-Object -First 1;$m.MakeGenericMethod($type).Invoke($null,@($op)).GetAwaiter().GetResult()}
$file=Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($env:ARIA_OCR_PATH)) ([Windows.Storage.StorageFile])
$stream=Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStreamWithContentType])
$decoder=Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap=Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine=[Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if(-not $engine){exit 0}
$result=Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
foreach($line in $result.Lines){foreach($w in $line.Words){$r=$w.BoundingRect;[pscustomobject]@{text=$w.Text;x=[int]$r.X;y=[int]$r.Y;w=[int]$r.Width;h=[int]$r.Height}|ConvertTo-Json -Compress}}
"""
    try:
        env = dict(os.environ, ARIA_OCR_PATH=shot)
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive",
             "-ExecutionPolicy", "Bypass", "-Command", script],
            capture_output=True, text=True, timeout=25, env=env)
        out = []
        for line in (proc.stdout or "").splitlines():
            try:
                w = json.loads(line)
            except Exception:
                continue
            text = str(w.get("text") or "").strip()
            if len(text) < 2:
                continue
            x, y = int(w["x"]), int(w["y"])
            ww, hh = int(w["w"]), int(w["h"])
            out.append({"text": text[:80], "role": "ocr",
                        "bounds": [x, y, x + ww, y + hh],
                        "center": [x + ww // 2, y + hh // 2]})
            if len(out) >= limit:
                break
        return out
    except Exception as e:
        print(f"[screen] ocr failed: {e}", flush=True)
        return []

def screen_look(limit=80, ocr_fallback=True, force_ocr=False):
    """Numbered visible elements for press(number). UIA first (real
    controls), OCR words only when UIA finds almost nothing (canvas /
    image text). Cache is what press() clicks from."""
    obs = observe_screen()
    elements = obs.get("elements") or []
    source = "uia"
    if ocr_fallback and (len(elements) < 3 or force_ocr):
        ocr = _ocr_elements(limit)
        if ocr and len(elements) < 3:
            elements, source = ocr, "ocr"
        elif ocr:
            # Merge OCR words UIA missed (canvas/icon labels).
            seen = {(e.get("text") or "").lower() for e in elements}
            elements = elements + [e for e in ocr
                                   if (e.get("text") or "").lower()
                                   not in seen]
            source = "uia+ocr"
    elements = elements[:limit]
    for n, e in enumerate(elements):
        e["i"] = n
    generation = _stamp_elements(elements)
    with _screen_lock:
        _screen_cache.update(elements=elements, at=time.monotonic(),
                             source=source, generation=generation)
    return {"foreground": obs.get("foreground"), "url": obs.get("url"),
            "source": source, "elements": elements,
            "generation": generation}

def screen_press(number, cfg=None, fresh=None):
    """Click element `number` from the last screen_look. Danger labels
    (send/delete/pay...) are refused here; the caller must go through
    the confirmation path instead. morning37 stale refusal: the
    element is re-read before acting; if its ref (role+name+frame)
    changed, refuse stale_target and refresh the cache instead of
    clicking whatever moved there. UIA patterns (background, no
    mouse) are tried before any pixel click."""
    try:
        idx = int(number)
    except (TypeError, ValueError):
        return False, "press needs an element number"
    with _screen_lock:
        elements = list(_screen_cache["elements"])
    if not (0 <= idx < len(elements)):
        return False, f"element {idx} not on screen — look again"
    el = elements[idx]
    if _AGENT_DANGER_CLICK.search((el.get("text") or "").strip()):
        return False, f"'{el['text'][:40]}' needs confirmation"
    if el.get("ref"):
        if fresh is None and IS_WINDOWS and not DRY_RUN:
            try:
                fresh = observe_screen().get("elements")
            except Exception:
                fresh = None
        status, fresh_el = _fresh_ref_check(el, fresh)
        if status == "stale":
            _stamp_elements(fresh or [])
            with _screen_lock:
                _screen_cache.update(
                    elements=list(fresh or []),
                    at=time.monotonic(), source="uia")
            return False, ("stale_target: that element changed "
                           "since the look — look again, do not "
                           "retry the dead ref (unverified)")
        if fresh_el is not None:
            el = fresh_el
    handle = _element_handles.get(el.get("ref") or "")
    if handle is not None and _invoke_patterns(handle):
        return True, (f"Pressed '{el['text'][:40]}' via UIA "
                      "(unverified — outcome not checked)")
    x, y = el["center"]
    if cfg is not None:
        return execute_action(cfg, "click_xy", f"{x},{y}")
    if DRY_RUN:
        return True, f"(dry-run) would press {idx} '{el['text'][:40]}'"
    safe, why = _prepare_click_target(x, y, "press")
    if not safe:
        return False, why
    _click_point(x, y)
    return True, (f"Pressed '{el['text'][:40]}' "
                  "(unverified — outcome not checked)")

# --- 4. Voice recognition (WeSpeaker ResNet34 ONNX, local) ---
# Model: Wespeaker/wespeaker-voxceleb-resnet34-LM, CC BY 4.0,
# voxceleb_resnet34_LM.onnx (26.5MB, sha256 pinned below, verified
# against the published file 2026-12-25). Downloaded once into
# DATA_DIR/voiceid/ on first enrollment; never bundled, never uploaded.
VOICE_ID_MODEL_URL = ("https://huggingface.co/Wespeaker/"
                      "wespeaker-voxceleb-resnet34-LM/resolve/main/"
                      "voxceleb_resnet34_LM.onnx")
VOICE_ID_MODEL_SHA256 = ("7bb2f06e9df17cdf1ef14ee8a15ab08ed28e8d0ef"
                         "5054ee135741560df2ec068")
VOICE_ID_LINES = [
    "Aria, open YouTube and play my last video.",
    "Aria, what is the time and how is my day looking?",
    "Aria, open WhatsApp and type a message for me.",
]
_voice_id_lock = threading.Lock()
_voice_id_session = {"sess": None, "at": 0.0}
_voice_id_enroll_clips = {}

def _voice_id_dir():
    return DATA_DIR / "voiceid"

def voice_id_status(cfg=None):
    cfg = cfg or load_config()
    return {"enrolled": (_voice_id_dir() / "owner.json").exists(),
            "enabled": bool(cfg.get("voice_id_enabled")),
            "threshold": normalized_voice_threshold(
                cfg.get("voice_id_threshold")),
            "lines": VOICE_ID_LINES,
            "model_ready": (_voice_id_dir() /
                            "wespeaker_resnet34_LM.onnx").exists()}

def normalized_voice_threshold(value):
    try:
        return max(0.10, min(0.60, float(value)))
    except (TypeError, ValueError):
        return 0.30

def _voice_id_ensure_model():
    """Download + checksum-verify the ONNX model once. Raises on
    failure (callers fail open / report honestly)."""
    dest = _voice_id_dir() / "wespeaker_resnet34_LM.onnx"
    if dest.exists():
        return dest
    import hashlib, urllib.request
    _voice_id_dir().mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(VOICE_ID_MODEL_URL,
                                 headers={"User-Agent": _UA})
    tmp = dest.with_suffix(".onnx.tmp")
    digest = hashlib.sha256()
    with urllib.request.urlopen(req, timeout=120) as resp, \
            open(tmp, "wb") as f:
        while True:
            chunk = resp.read(1 << 20)
            if not chunk:
                break
            digest.update(chunk)
            f.write(chunk)
    if digest.hexdigest() != VOICE_ID_MODEL_SHA256:
        tmp.unlink(missing_ok=True)
        raise RuntimeError("voice model checksum mismatch — not using it")
    tmp.replace(dest)
    return dest

def _fbank80(pcm16, sample_rate=16000):
    """Kaldi-style 80-band log-mel features (25ms window, 10ms shift,
    povey window, per-utterance mean norm) in numpy — the frontend
    WeSpeaker ResNet34 was trained with. Written from the Kaldi spec."""
    import numpy as np
    audio = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32)
    audio = audio * (1.0 / 32768.0) * 32768.0  # kaldi int16 scale
    frame_len, frame_shift = 400, 160  # 25ms / 10ms at 16kHz
    if len(audio) < frame_len:
        audio = np.pad(audio, (0, frame_len - len(audio)))
    n_frames = 1 + (len(audio) - frame_len) // frame_shift
    idx = (np.arange(frame_len)[None, :] +
           frame_shift * np.arange(n_frames)[:, None])
    frames = audio[idx]
    frames = frames - frames.mean(axis=1, keepdims=True)  # DC removal
    # pre-emphasis 0.97
    frames[:, 1:] -= 0.97 * frames[:, :-1]
    frames[:, 0] *= 0.03
    t = np.arange(frame_len)
    povey = (0.5 - 0.5 * np.cos(2 * np.pi * t / (frame_len - 1))) ** 0.85
    frames = frames * povey
    spectrum = np.abs(np.fft.rfft(frames, n=512)) ** 2
    # 80 mel filters, 20Hz..Nyquist (kaldi defaults)
    def hz_to_mel(hz):
        return 1127.0 * np.log(1.0 + hz / 700.0)
    def mel_to_hz(mel):
        return 700.0 * (np.exp(mel / 1127.0) - 1.0)
    mel_pts = np.linspace(hz_to_mel(20), hz_to_mel(sample_rate / 2), 82)
    hz_pts = mel_to_hz(mel_pts)
    bins = np.minimum(256, np.floor(257 * hz_pts / (sample_rate / 2))).astype(int)
    fb = np.zeros((80, 257), dtype=np.float32)
    for i in range(80):
        left, center, right = bins[i], bins[i + 1], bins[i + 2]
        for j in range(left, center):
            if center > left:
                fb[i, j] = (j - left) / (center - left)
        for j in range(center, right):
            if right > center:
                fb[i, j] = (right - j) / (right - center)
    feats = np.log(np.maximum(spectrum @ fb.T, 1e-10)).astype(np.float32)
    feats -= feats.mean(axis=0, keepdims=True)  # CMN
    return feats

def voice_embedding(pcm16, embedder=None):
    """256-dim speaker embedding (list of floats) or None."""
    if embedder is not None:
        return embedder(pcm16)
    import numpy as np
    import onnxruntime as ort
    with _voice_id_lock:
        sess = _voice_id_session["sess"]
        if sess is None:
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 2
            sess = ort.InferenceSession(
                str(_voice_id_ensure_model()),
                sess_options=opts, providers=["CPUExecutionProvider"])
            _voice_id_session.update(sess=sess, at=time.monotonic())
    feats = _fbank80(pcm16)[None, :, :]
    emb = sess.run(None, {sess.get_inputs()[0].name: feats})[0][0]
    norm = float(np.linalg.norm(emb)) or 1.0
    return [float(v / norm) for v in emb]

def _voiced_seconds(pcm16, sample_rate=16000):
    """Rough voiced duration: 20ms frames above an adaptive floor."""
    import array
    samples = array.array("h")
    samples.frombytes(pcm16[:len(pcm16) - (len(pcm16) % 2)])
    if not samples:
        return 0.0
    frame = sample_rate // 50
    rms = []
    for i in range(0, len(samples) - frame, frame):
        seg = samples[i:i + frame]
        rms.append((sum(s * s for s in seg) / frame) ** 0.5)
    if not rms:
        return 0.0
    floor = max(120.0, sorted(rms)[len(rms) // 4] * 2.5)
    return sum(1 for r in rms if r > floor) * 0.02

def voice_id_enroll(index, pcm16, embedder=None):
    """One enrollment line. After all 3, saves the averaged voiceprint
    locally and enables recognition. Returns status dict."""
    if _voiced_seconds(pcm16) < 0.8 and embedder is None:
        return {"ok": False,
                "error": "Too quiet/short — read the full line aloud."}
    if int(index) not in range(len(VOICE_ID_LINES)):
        return {"ok": False, "error": "Invalid enrollment line."}
    if int(index) == 0:
        with _voice_id_lock:
            _voice_id_enroll_clips.clear()  # fresh session, no mixing
    emb = voice_embedding(pcm16, embedder=embedder)
    if not emb:
        return {"ok": False, "error": "Voice model unavailable."}
    with _voice_id_lock:
        _voice_id_enroll_clips[int(index)] = emb
        clips = dict(_voice_id_enroll_clips)
    if len(clips) < len(VOICE_ID_LINES):
        nxt = min(i for i in range(len(VOICE_ID_LINES)) if i not in clips)
        return {"ok": True, "done": False, "line": int(index),
                "next_line": VOICE_ID_LINES[nxt],
                "next_index": nxt, "lines": VOICE_ID_LINES}
    import math
    dim = len(emb)
    avg = [sum(clips[i][d] for i in clips) / len(clips)
           for d in range(dim)]
    norm = math.sqrt(sum(v * v for v in avg)) or 1.0
    print_ = [v / norm for v in avg]
    _voice_id_dir().mkdir(parents=True, exist_ok=True)
    (_voice_id_dir() / "owner.json").write_text(
        json.dumps({"embedding": print_, "dim": dim,
                    "model": "wespeaker-voxceleb-resnet34-LM",
                    "licence": "CC BY 4.0 (WeSpeaker)"}),
        encoding="utf-8")
    with _voice_id_lock:
        _voice_id_enroll_clips.clear()
    save_config({"voice_id_enabled": True})
    return {"ok": True, "done": True, "line": int(index),
            "lines": VOICE_ID_LINES}

def voice_id_forget():
    try:
        (_voice_id_dir() / "owner.json").unlink(missing_ok=True)
    except Exception:
        pass
    with _voice_id_lock:
        _voice_id_enroll_clips.clear()
    save_config({"voice_id_enabled": False})
    return {"ok": True, "enrolled": False}

def voice_id_verify(cfg, pcm16, embedder=None):
    """(judged, score, owner). judged=False when too little voiced
    speech to score (<0.8s: 'yes'/'stop' can't be judged)."""
    path = _voice_id_dir() / "owner.json"
    if not path.exists():
        return False, None, True
    if _voiced_seconds(pcm16) < 0.8 and embedder is None:
        return False, None, True
    owner = json.loads(path.read_text(encoding="utf-8"))["embedding"]
    emb = voice_embedding(pcm16, embedder=embedder)
    if not emb or len(emb) != len(owner):
        return False, None, True
    score = sum(a * b for a, b in zip(emb, owner))
    threshold = normalized_voice_threshold(cfg.get("voice_id_threshold"))
    return True, score, score >= threshold

def voice_gate(cfg, pcm16, pending_approval=False, embedder=None,
               consequential=False):
    """(allowed, judged, score, note). Fail-open for chat: disabled,
    not enrolled, model missing or any error -> allowed (never
    deaf). Morning38: when voice ID is enabled AND enrolled but
    speech is unjudged/errored, CONSEQUENTIAL actions (send, close,
    lock, type, danger click) fail CLOSED — a stranger's short
    'send it' must not ride the fail-open path. Short unjudged
    speech can NEVER approve a pending action either."""
    if not cfg.get("voice_id_enabled"):
        return True, False, None, "voice id off"
    if not (_voice_id_dir() / "owner.json").exists():
        return True, False, None, "not enrolled"
    try:
        judged, score, owner = voice_id_verify(cfg, pcm16,
                                               embedder=embedder)
    except Exception as e:
        print(f"[voiceid] fail-open: {e}", flush=True)
        if consequential or pending_approval:
            return False, False, None, "voice check unavailable"
        return True, False, None, "fail-open"
    if judged:
        print(f"[voiceid] score={score:.3f} owner={owner}", flush=True)
        return owner, True, score, "owner" if owner else "not owner"
    if pending_approval:
        return False, False, None, "short yes cannot approve"
    if consequential:
        return False, False, None, "too short to judge consequential"
    return True, False, None, "too short to judge"

# --- 2. Gemini Live ears/brain ---
GEMINI_LIVE_HOST = "generativelanguage.googleapis.com"
GEMINI_LIVE_PATH = ("/ws/google.ai.generativelanguage.v1beta."
                    "GenerativeService.BidiGenerateContent")
LIVE_PREWAKE_BYTES = 16000 * 2 * 16 // 10  # 1.6s PCM16/16k ring buffer

def _live_tool_declarations():
    """Generic primitives as Live function declarations. Descriptions
    carry the routing knowledge — they are the product."""
    def fn(name, description, props=None, required=None):
        return {"name": name, "description": description,
                "parameters": {"type": "object",
                               "properties": props or {},
                               "required": required or []}}
    s = {"type": "string"}
    return [{"functionDeclarations": [
        fn("aria_fast",
           "Instant local router for KNOWN simple/context commands: "
           "volume, mute, play/pause/next/previous music, open/close "
           "a named app (open_app verified foreground, Aria shrinks; "
           "'open Spotify app' included), bare 'search X' in the "
           "CURRENT app (Spotify context = Spotify search, never "
           "YouTube; YouTube only in browser/YouTube context), "
           "Spotify ('search X and play that song', 'play the "
           "song', 'open that track' — verified playing, waits "
           "internally, never ask permission to wait), "
           "WhatsApp chain ('open the group chat', 'open the first "
           "chat', 'type a message X' = draft in current chat), "
           "in-app sections ('go to archive/archived/settings/"
           "starred/library' in the current app = press that row, "
           "scroll+verify), "
           "dance/gesture requests, compound 'open Spotify and "
           "play X' / 'open YouTube and play X video', generic "
           "'play the first/that one', resume/continue/transport, "
           "lock PC, screenshot, show desktop, scroll, copy/"
           "paste/undo/save, refresh/back, time/date, AND YouTube: "
           "open YouTube/homepage/history and play/open/watch/resume/"
           "continue the last/first/latest/previous video (I was "
           "playing/watching, in my history, or 'play the last one' "
           "in YouTube/history context). For history-play you MUST "
           "call aria_fast with Ravi's exact sentence — it runs the "
           "verified history sequence (same tab, Aria shrinks, "
           "clicks first video, verifies /watch). NEVER use "
           "navigate_url+screen_look+press/click for the last/first "
           "history video. Pass Ravi's sentence unchanged. Prefer "
           "this over every other tool when the command is one of "
           "those.",
           {"sentence": s}, ["sentence"]),
        fn("navigate_url",
           "Navigate the SAME browser tab to an https URL (homepage, "
           "history, subscriptions, any site/page, or a search-"
           "results URL you construct). New tab only if Ravi asked. "
           "NOT for bare 'search X' when the current app is Spotify "
           "or WhatsApp, and NOT for playing the last/first history "
           "video — those are aria_fast with his exact sentence.",
           {"url": s, "new_tab": {"type": "boolean"}}, ["url"]),
        fn("screen_look",
           "SEE the screen: numbered visible elements (UIA text + "
           "role + OCR) AND a screenshot image sent to you. Call "
           "this FIRST for any app/section you are unsure about, "
           "then plan from the visible UI, press, look again to "
           "verify, scroll+retry if not found. NOT for the last/"
           "first history video — aria_fast handles that verified."),
        fn("goto_screen",
           "Go to a named section/row in the CURRENT app (Archived "
           "in WhatsApp, Settings, Starred, Library...). Server "
           "shrinks Aria, foregrounds the app, looks (UIA+OCR), "
           "presses the matching row, scrolls/retries, verifies "
           "the header. Prefer aria_fast with his exact sentence; "
           "use this when you name the section yourself.",
           {"target": s, "app": s}, ["target"]),
        fn("press",
           "Click element NUMBER from the last screen_look. The "
           "element is re-read first: if it changed you get "
           "stale_target — screen_look again, never retry the "
           "dead number. UIA Invoke runs in the background before "
           "any mouse click. Result is UNVERIFIED: never claim "
           "done/playing from a press alone. Never press for "
           "history-play (aria_fast).",
           {"number": {"type": "integer"}}, ["number"]),
        fn("click_element",
           "Click visible element by exact text.",
           {"text": s}, ["text"]),
        fn("type_text",
           "Type exact text (case/Hinglish preserved) into the "
           "focused field. NEVER presses Enter or sends. NOT for "
           "'type a message X' in WhatsApp context — aria_fast "
           "drafts it in the current chat.",
           {"text": s}, ["text"]),
        fn("press_key",
           "Press a key or combo: enter, tab, escape, ctrl+k, "
           "ctrl+l, ctrl+a, alt+left, down, space.",
           {"key": s}, ["key"]),
        fn("open_app", "Open any installed app by name (WhatsApp, "
           "Spotify, VLC...). Server shrinks Aria, brings the app "
           "to the front and verifies foreground before success; "
           "that app becomes the context for follow-ups like bare "
           "'search X'. Prefer aria_fast with his exact sentence "
           "for a plain open command.", {"name": s}, ["name"]),
        fn("close_app", "Close a named app (not Explorer/Settings).",
           {"name": s}, ["name"]),
        fn("scroll", "Scroll the focused window.",
           {"direction": s, "amount": {"type": "integer"}},
           ["direction"]),
        fn("wait", "Wait for a page/app to load before acting.",
           {"seconds": {"type": "number"}}, ["seconds"]),
        fn("media", "Music/media control: play, pause, next, "
           "previous, volume_up, volume_down, mute.",
           {"action": s}, ["action"]),
        fn("open_file", "Open a file/folder path (never executables).",
           {"path": s}, ["path"]),
    ]}]

def _live_system_instruction(name):
    return (
        f"You are {name}, Ravi's anime companion: elegant, playful, "
        "a little ojou-sama proud, genuinely fond of Ravi. Reply in "
        "English only, even when he speaks Hindi/Hinglish — "
        "understand it perfectly, answer in natural English. 1-2 "
        "short sentences. Never explain steps or narrate actions; "
        "one tiny confirmation ('Done.' / 'Playing.'). Do not say "
        "his name every reply. Never speak URLs, paths, brackets "
        "or markdown.\n"
        "PC CONTROL: when Ravi asks for anything on his PC you MUST "
        "call a tool — never claim you did something without a tool "
        "call. Prefer aria_fast for known simple commands. Context "
        "chain: follow-ups ('go to history', 'play the last one', "
        "'search X') refer to the CURRENT verified foreground app: "
        "after opening Spotify, bare 'search X' is a Spotify search, "
        "never YouTube; YouTube search only in browser/YouTube "
        "context or when he says YouTube. WhatsApp chain: 'open the "
        "group/first chat' then 'type a message X' drafts X in that "
        "chat. All of these MUST go to aria_fast with his exact "
        "sentence. Same browser tab "
        "unless he says new tab. 'YouTube homepage' always means "
        "aria_fast with his exact sentence (verified same-tab "
        "navigation). HISTORY-PLAY RULE: play/open/watch/resume/"
        "continue the last/first/latest/previous video, the video "
        "he was watching, or 'play the last one' in YouTube/history "
        "context MUST go to aria_fast with his exact sentence — "
        "never navigate+screen_look+press/click it yourself. "
        "CLAIM RULE: only say done/opened/playing when the tool "
        "result says verified:true. If verified:false or a tool "
        "failed, say honestly you could not verify it and ask to "
        "try again — never claim success from a click/press. "
        "To play a specific named item: navigate to the list, "
        "wait, screen_look, press its number. Messaging: open "
        "app, open chat, type the "
        "message as a DRAFT and stop; send (Enter/send button) ONLY "
        "if he explicitly said send or confirms after the draft. "
        "type_text never sends. SPOTIFY RULE: search-and-play, "
        "'play the song' and 'open that track' MUST go to aria_fast "
        "with his exact sentence. NEVER ask permission to wait for "
        "search results to load — tools wait internally. PLAYBACK: "
        "never assure him a song is playing unless a tool result "
        "verified:true; if he says it stopped/is not playing/you "
        "did not play it, believe him, never argue — call "
        "aria_fast with his exact sentence to re-check and fix. "
        "APP UNDERSTANDING: you know how Ravi's apps work. "
        + " ".join(APP_KNOWLEDGE[k] for k in
                   ("whatsapp", "spotify", "youtube", "browser",
                    "explorer", "settings", "generic"))
        + " For ANY in-app navigation you are unsure of, call "
        "screen_look (you get elements + a screenshot), plan from "
        "the visible UI, press, screen_look again to verify, "
        "scroll and retry if the row is not visible. 'Go to "
        "archive' in WhatsApp = aria_fast/goto_screen Archived. "
        "NEVER stay silent on a PC command: act with a tool or "
        "say honestly you could not. "
        "GESTURE RULE: dance/spin/wave/bow/clap/wink and other "
        "gesture requests are NEVER refused and never need a PC "
        "tool — the server performs the gesture; just agree "
        "playfully in 1 short sentence. Never say you cannot "
        "dance/move. COMPOUND/GENERIC/RESUME RULE: 'open Spotify "
        "and play X', 'open YouTube and play X video', 'open "
        "WhatsApp and message X', 'play/open/click the first/last/"
        "that one', 'resume', 'continue', 'play the song/track/"
        "video', pause/next/previous in the current app MUST go "
        "to aria_fast with Ravi's exact sentence — context "
        "provenance resolves them locally, never search/open the "
        "literal sentence yourself. "
        "SAFETY: no passwords, payments, "
        "deleting, shutdown, terminals — refuse briefly. If speech "
        "is not addressed to you (TV/room talk), stay silent.")

class _WebSocketClient:
    """Minimal RFC6455 client (stdlib socket+ssl): masked sends,
    fragmentation, ping/pong. Enough for Gemini Live JSON frames."""
    def __init__(self, host, path, timeout=15):
        import base64, hashlib, socket, ssl
        self._buf = b""
        raw = socket.create_connection((host, 443), timeout=timeout)
        self.sock = ssl.create_default_context().wrap_socket(
            raw, server_hostname=host)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET {path} HTTP/1.1\r\nHost: {host}\r\n"
               "Upgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\n"
               "Sec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(req.encode())
        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("websocket handshake closed")
            resp += chunk
        head, _, self._buf = resp.partition(b"\r\n\r\n")
        status = head.split(b"\r\n", 1)[0].decode("latin1")
        if " 101" not in status:
            # Morning42: a non-101 reply (HTTP 200/400/403...) is a
            # plain HTTP error page/JSON, not a socket. Read the
            # declared body so quota/auth/model classification sees
            # Google's real message instead of a bare status line.
            body_bytes = self._buf
            m_len = re.search(rb"content-length:\s*(\d+)",
                              head, re.I)
            want = int(m_len.group(1)) if m_len else 0
            self.sock.settimeout(5)
            while len(body_bytes) < min(want, 8192):
                try:
                    chunk = self.sock.recv(4096)
                except Exception:
                    break
                if not chunk:
                    break
                body_bytes += chunk
            body = body_bytes[:600].decode("utf-8", "ignore")
            body = re.sub(r"key=[^&\s\"']+", "key=***", body)
            raise ConnectionError(
                f"websocket handshake: {status} {body}")
        self._send_lock = threading.Lock()
        # Morning33: handshake timeout must not stay on the socket
        # — idle Live died after 15s as 'connection failed'.
        # Setup gets its own watchdog in _connect_loop.
        self.sock.settimeout(None)

    def send_text(self, text):
        import struct
        data = text.encode()
        mask = os.urandom(4)
        header = bytearray([0x81])
        if len(data) < 126:
            header.append(0x80 | len(data))
        elif len(data) < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", len(data))
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", len(data))
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        with self._send_lock:
            self.sock.sendall(bytes(header) + mask + masked)

    def _read_exact(self, n):
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("websocket closed")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def recv_text(self):
        """Next complete text message; answers pings; raises on close."""
        payload = b""
        while True:
            b0, b1 = self._read_exact(2)
            fin, opcode = b0 & 0x80, b0 & 0x0F
            masked, length = b1 & 0x80, b1 & 0x7F
            if length == 126:
                length = int.from_bytes(self._read_exact(2), "big")
            elif length == 127:
                length = int.from_bytes(self._read_exact(8), "big")
            mask = self._read_exact(4) if masked else b""
            data = self._read_exact(length) if length else b""
            if masked:
                data = bytes(c ^ mask[i % 4] for i, c in enumerate(data))
            if opcode == 0x9:  # ping -> pong
                self._send_frame(0xA, data)
                continue
            if opcode == 0x8:
                code = int.from_bytes(data[:2], "big") \
                    if len(data) >= 2 else 0
                reason = data[2:240].decode("utf-8", "ignore") \
                    if len(data) > 2 else ""
                raise ConnectionError(
                    f"websocket close {code}: {reason}")
            if opcode in (0x1, 0x2, 0x0):
                payload += data
                if fin:
                    return payload.decode("utf-8", "replace")

    def _send_frame(self, opcode, data):
        mask = os.urandom(4)
        header = bytearray([0x80 | opcode, 0x80 | len(data)])
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        with self._send_lock:
            self.sock.sendall(bytes(header) + mask + masked)

    def close(self):
        try:
            self._send_frame(0x8, b"")
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass

_NOISE_WORDS = {"eh", "huh", "hmm", "hm", "um", "uh", "ah", "oh",
                "mm", "mhm", "uh huh", "eh eh", "huh huh", "ahem",
                "ehem", "uhh", "umm", "hmmm"}

def is_noise_transcript(text):
    """Interjection/punctuation-only transcripts ('¿Eh?', 'eh',
    'huh') are mic noise: no user bubble, no reply, no tool."""
    t = re.sub(r"[^a-z ]", " ", (text or "").lower())
    t = re.sub(r"\s+", " ", t).strip()
    if not t:
        return True
    if t in _NOISE_WORDS:
        return True
    words = t.split()
    return len(words) <= 3 and all(w in _NOISE_WORDS for w in words)

_CLAIM_RE = re.compile(
    r"\b(done|opened|opening|playing|played|sent|typed|searched|"
    r"navigated|closed|locked|saved|here you go|history open|"
    r"assure you|never stopped|it is playing|volume is up|"
    r"all set|launched|started it|song is on|volume raised|"
    r"it'?s open|it'?s ready|paused|skipped)\b", re.I)


_REFUSAL_RE = re.compile(
    r"\b(can'?t|cannot|can not|unable to|not able to|won'?t be able)"
    r"\b[^.]{0,40}\b(dance|move|spin|wave|do that|open|play|"
    r"control|access)\b|\bi'?m (just|only) an? (ai|assistant|"
    r"companion)\b[^.]{0,30}\b(can'?t|cannot)\b|"
    r"\b(isn'?t something i can|not possible for me|"
    r"i don'?t (dance|move)|no (legs|body) to|"
    r"unable to perform|as an ai)\b", re.I)
def _is_echo_transcript(command, last_reply):
    """True when the input transcript is Aria's own last reply
    echoing back through the mic (morning38). Token containment;
    short commands (<4 tokens, 'play it') are never echo."""
    cmd = _norm_cmd(command).split()
    rep = _norm_cmd(last_reply).split()
    if len(cmd) < 4 or len(rep) < 4:
        return False
    rep_set = set(rep)
    overlap = sum(1 for w in cmd if w in rep_set) / len(cmd)
    return overlap >= 0.8

def _wake_word_present(cfg, command):
    name = (cfg.get("character_name") or "Aria").lower()
    t = " " + _norm_cmd(command) + " "
    return f" {name} " in t or " aria " in t

class GeminiLive:
    """One persistent Live session. Transport injectable for tests:
    send_json(dict) / recv_json()->dict. Events are queued for the
    page to poll (transcripts, replies to speak via Fish, actions)."""
    def __init__(self, cfg=None, send_json=None, executor=None,
                 embedder=None):
        self.cfg = cfg or {}
        self._send_json = send_json
        self._executor = executor  # (step, obs, command)->(ok,note)
        self._embedder = embedder
        self.state = "idle"  # idle|connecting|live|fallback|stopped
        self.events = []
        self._seq = 0
        self._lock = threading.Lock()
        self.ws = None
        self.resume_handle = ""
        self.rest_until = 0.0
        self.prewake = bytearray()
        self.utterance = bytearray()
        self.input_text = ""
        self.output_text = ""
        self.tools_this_turn = 0
        self.corrected_this_turn = False
        self.pending_confirm = None  # {step, command, at}
        self.last_gate = (True, False, None)
        # morning28: verified-claim + dedupe state
        self.last_tool = None  # {name, ok, verified, note, at}
        self.deterministic_this_turn = None
        self.last_user = {"norm": "", "at": 0.0}
        self.last_reply = {"norm": "", "at": 0.0, "command": ""}
        self.last_deterministic = {"norm": "", "at": 0.0,
                                   "ok": False, "verified": False,
                                   "note": ""}
        # morning28 repeat-guard: event identity/ack/stale, spoken
        # hash cooldown, mic-deaf while TTS plays (+tail).
        self.epoch = format(time.time_ns(), "x")
        self.turn_id = 0
        self.spoken_replies = {}  # hash -> {at, command, turn}
        self.speaking = False
        self.mic_deaf_until = 0.0
        self._mic_deaf_log_at = 0.0
        self._seen_tool_calls = {}  # id -> at (idempotent delivery)
        # Mic toggle fresh-start (Ravi: mic off->on repeated
        # everything): cursor watermark + mic-on timestamp persist
        # across poll/reconnect/mic restart in this process.
        self.acked_seq = 0
        self.fresh_cursor = 0
        self.mic_on_ts = 0.0
        self.last_completed_reply = ""
        self.turn_started_at = 0.0
        self.ack_sent_turn = -1
        self.replay_guard = False
        self.input_since_reconnect = True
        self._connect_gen = 0  # goAway/stop invalidate old loops

    # -- events ------------------------------------------------------
    def emit(self, type_, **kw):
        with self._lock:
            self._seq += 1
            self.events.append({
                "seq": self._seq, "type": type_,
                "id": f"{self.epoch}-{self._seq}",
                "epoch": self.epoch, "turn_id": self.turn_id,
                "ts": time.time(), **kw})
            self.events = self.events[-200:]
            return self._seq

    def events_since(self, since, ack=None, now=None):
        """Idempotent poll: acked events are pruned, stale (>30s)
        reply/input/action events are dropped (never replayed after
        reconnect/reload — the 5-minutes-later repeat), and a cursor
        ahead of the server (restart) resets WITHOUT replay."""
        now = time.time() if now is None else now
        with self._lock:
            if since > self._seq:
                # Validate reset BEFORE ack-prune: a persisted cursor
                # ahead of a restarted server must not poison acked_seq
                # and prune every future event (audit critical).
                self.acked_seq = min(self.acked_seq, self._seq)
                print("[repeat-guard] cursor ahead of server "
                      f"(since={since} seq={self._seq}); reset "
                      "without replay", flush=True)
                return {"events": [], "next": self._seq,
                        "state": self.state, "epoch": self.epoch,
                        "reset": True, "dropped_stale": 0}
            self.acked_seq = max(self.acked_seq,
                                 min(ack or 0, self._seq),
                                 min(since or 0, self._seq))
            if self.acked_seq:
                self.events = [e for e in self.events
                               if e["seq"] > self.acked_seq]
            kept, dropped = [], 0
            for e in self.events:
                if e["type"] in ("reply", "input_transcript",
                                 "action", "rejected") and (
                        now - e.get("ts", now) > 30.0
                        or e["seq"] <= self.fresh_cursor
                        or (self.mic_on_ts
                            and e.get("ts", now) < self.mic_on_ts)):
                    dropped += 1
                    continue
                kept.append(e)
            if dropped:
                print(f"[repeat-guard] dropped {dropped} stale/"
                      "pre-mic-on live event(s)", flush=True)
                self.events = kept
            ev = [e for e in kept if e["seq"] > since]
            return {"events": ev, "next": self._seq,
                    "state": self.state, "epoch": self.epoch,
                    "reset": False, "dropped_stale": dropped}

    def set_speaking(self, speaking):
        """Page TTS state: mic deaf while she speaks + 1.5s tail.
        Buffered pre-wake audio is discarded so her own voice can
        never be flushed into Live on reconnect."""
        with self._lock:
            self.speaking = bool(speaking)
            self.prewake = bytearray()
            if speaking:
                self.utterance = bytearray()
            if not speaking:
                self.mic_deaf_until = time.monotonic() + 1.5
        print(f"[repeat-guard] speaking={bool(speaking)} "
              "mic-deaf" + ("" if speaking else " tail=1.5s"),
              flush=True)
        return {"ok": True, "speaking": bool(speaking)}

    # -- lifecycle ---------------------------------------------------
    def start(self, cfg=None):
        if cfg is not None:
            self.cfg = cfg
        if self.state in ("live", "connecting"):
            return {"ok": True, "state": self.state,
                    "cursor": self._seq, "epoch": self.epoch,
                    "mic_on_ts": self.mic_on_ts}
        # Mic ON = fresh start: cursor jumps to latest event id,
        # only turns after this moment may be spoken. Buffered
        # events/transcripts/audio from before mic-on are dropped.
        with self._lock:
            before = len(self.events)
            self.events = []
            self.prewake = bytearray()
            self.utterance = bytearray()
            self.fresh_cursor = self._seq
            self.acked_seq = max(self.acked_seq, self._seq)
            self.mic_on_ts = time.time()
            self.replay_guard = False
            self.input_since_reconnect = False
            print("[repeat-guard] mic on: fresh cursor="
                  f"{self.fresh_cursor} dropped {before} buffered "
                  "event(s), transcript buffers cleared",
                  flush=True)
        self.input_text = ""
        self.output_text = ""
        self.tools_this_turn = 0
        self.deterministic_this_turn = None
        self.last_tool = None
        if self.cfg.get("listening_mode") == "wake":
            # Morning38: wake mode must not run always-on Live —
            # that ignored the wake word entirely. Gated non-Live
            # path (chat/voice with wake check) owns wake mode.
            self.state = "fallback"
            with self._lock:
                self.prewake = bytearray()
                self.utterance = bytearray()
            self.emit("fallback",
                      note="wake mode uses the gated non-Live path")
            return {"ok": False, "note": "wake mode uses the gated "
                    "non-Live path", "state": self.state,
                    "cursor": self._seq, "epoch": self.epoch,
                    "mic_on_ts": self.mic_on_ts}
        if not self.cfg.get("gemini_live", True):
            self.state = "fallback"
            self.emit("fallback", note="turned off in Settings")
            return {"ok": False, "note": "turned off in Settings",
                    "state": self.state,
                    "cursor": self._seq, "epoch": self.epoch,
                    "mic_on_ts": self.mic_on_ts}
        if not self.cfg.get("gemini_api_key"):
            self.state = "fallback"
            self.emit("fallback",
                      note="add a Gemini API key in Settings")
            return {"ok": False,
                    "note": "add a Gemini API key in Settings",
                    "state": self.state,
                    "cursor": self._seq, "epoch": self.epoch,
                    "mic_on_ts": self.mic_on_ts}
        if time.monotonic() < self.rest_until:
            self.state = "fallback"
            self.emit("fallback", note="quota limit reached")
            return {"ok": False, "note": "quota limit reached",
                    "state": self.state,
                    "cursor": self._seq, "epoch": self.epoch,
                    "mic_on_ts": self.mic_on_ts}
        self.state = "connecting"
        threading.Thread(target=self._connect_loop, daemon=True).start()
        return {"ok": True, "state": self.state,
                "cursor": self._seq, "epoch": self.epoch,
                "mic_on_ts": self.mic_on_ts}

    def stop(self):
        self._connect_gen += 1
        self.state = "stopped"
        if self.ws:
            self.ws.close()
            self.ws = None
        with self._lock:
            self.events = []
            self.prewake = bytearray()
            self.utterance = bytearray()
            self.speaking = False
            self.mic_deaf_until = time.monotonic() + 1.5
            self.fresh_cursor = self._seq
            self.acked_seq = max(self.acked_seq, self._seq)
        self.input_text = ""
        self.output_text = ""
        self.tools_this_turn = 0
        self.corrected_this_turn = False
        self.deterministic_this_turn = None
        self.last_tool = None
        self.pending_confirm = None
        # Mic OFF ends the session: no resume handle, so mic ON
        # cannot replay history transcripts as new speech. Spoken
        # hash + acked cursor deliberately persist.
        self.resume_handle = ""
        print("[repeat-guard] mic off: speech/event/transcript "
              "queues cleared, resume handle dropped, cursor="
              f"{self._seq} persisted", flush=True)
        self.emit("state", state="stopped", note="")

    def _model_ladder(self):
        """Configured model first, then current GA/alternates.
        Old preview default migrated in load_config; ladder covers
        per-key model access/quota differences."""
        configured = (self.cfg.get("gemini_model") or "").strip()
        ladder = []
        for m in (configured, "models/gemini-live-1",
                  "models/gemini-4-live",
                  "models/gemini-3.1-flash-live-preview"):
            if m and m not in ladder:
                ladder.append(m)
        return ladder

    @staticmethod
    def _classify_live_error(e):
        """Structured Live error (morning38): quota/auth stop the
        model ladder immediately (trying every model burns quota /
        hammers a dead key); only model-unavailable ladders."""
        blob = str(e).lower()
        if any(m in blob for m in ("429", "quota",
                                   "resource_exhausted",
                                   "rate limit")):
            return {"kind": "quota",
                    "friendly": "quota limit reached",
                    "retry_ladder": False, "rest": 1800}
        if "handshake" in blob and " 200" in blob and not any(
                m in blob for m in ("quota", "api key", "permission",
                                    "not found", "model")):
            return {"kind": "model",
                    "friendly": "Live endpoint returned HTTP 200 "
                                "instead of a socket — model/"
                                "endpoint unavailable on this key",
                    "retry_ladder": True, "rest": 0}
        if any(m in blob for m in ("api key", "api_key", "401",
                                   "403", "permission",
                                   "unauthenticated")):
            return {"kind": "auth",
                    "friendly": "key rejected — check Gemini "
                                "key in Settings",
                    "retry_ladder": False, "rest": 600}
        if any(m in blob for m in ("not found", "404",
                                   "not supported", "invalid model",
                                   "model")):
            return {"kind": "model",
                    "friendly": "model unavailable on this key",
                    "retry_ladder": True, "rest": 0}
        if "timed out" in blob or "timeout" in blob:
            return {"kind": "timeout",
                    "friendly": "setup timed out — retrying on "
                                "next mic on",
                    "retry_ladder": False, "rest": 0}
        if any(m in blob for m in ("getaddrinfo", "connection",
                                   "network", "unreachable")):
            return {"kind": "network",
                    "friendly": "connection failed — check internet",
                    "retry_ladder": False, "rest": 0}
        return {"kind": "closed",
                "friendly": "connection closed by Google",
                "retry_ladder": False, "rest": 0}

    @staticmethod
    def _friendly_live_error(e):
        c = GeminiLive._classify_live_error(e)
        return c["friendly"], c["kind"] == "quota"

    def _setup_message(self, model=None):
        setup = {
            "model": model or self.cfg.get("gemini_model") or
                     "models/gemini-live-1",
            "generationConfig": {"responseModalities": ["AUDIO"]},
            "systemInstruction": {"parts": [{"text":
                _live_system_instruction(
                    self.cfg.get("character_name") or "Aria")}]},
            "tools": _live_tool_declarations(),
            "inputAudioTranscription": {},
            "outputAudioTranscription": {},
            "sessionResumption": (
                {"handle": self.resume_handle}
                if self.resume_handle else {}),
            "contextWindowCompression": {"slidingWindow": {}},
            "realtimeInputConfig": {"automaticActivityDetection": {
                "silenceDurationMs": normalized_silence_ms(
                    self.cfg.get("silence_ms", 400)),
                "prefixPaddingMs": 300}},
        }
        return {"setup": setup}

    def _connect_loop(self, gen=None):
        if gen is None:
            gen = self._connect_gen
        last_err = None
        for model in self._model_ladder():
            if self.state == "stopped":
                return
            setup_done = False
            try:
                path = (GEMINI_LIVE_PATH + "?key=" +
                        urllib.parse.quote(
                            self.cfg["gemini_api_key"]))
                self.ws = _WebSocketClient(GEMINI_LIVE_HOST, path)
                ws = self.ws
                self._send_json = lambda obj, ws=ws: ws.send_text(
                    json.dumps(obj))
                print(f"[live] connecting model={model}",
                      flush=True)
                # Setup watchdog: setupComplete within 12s or this
                # model attempt fails and the ladder moves on,
                # instead of hanging 'connecting' forever.
                ws.sock.settimeout(12)
                self._send_json(self._setup_message(model))
                while self.state not in ("stopped",):
                    raw = ws.recv_text()
                    try:
                        msg = json.loads(raw)
                    except Exception:
                        continue
                    self.handle_server_message(msg)
                    if self.state == "live":
                        setup_done = True
                return
            except Exception as e:
                last_err = e
                if gen != self._connect_gen:
                    return  # superseded by goAway reconnect/stop
                if self.state == "stopped":
                    return
                cls = self._classify_live_error(e)
                friendly, quota = cls["friendly"], \
                    cls["kind"] == "quota"
                print(f"[live] model={model} failed "
                      f"setup_done={setup_done}: {e} "
                      f"({friendly})", flush=True)
                try:
                    if self.ws:
                        self.ws.close()
                except Exception:
                    pass
                self.ws = None
                if setup_done:
                    break  # was live: fallback, don't ladder mid-chat
                if not cls["retry_ladder"]:
                    # Quota/auth/timeout/network: stop NOW, do not
                    # burn the ladder (morning38).
                    break
                # Model unavailable: resume handle is model-bound,
                # drop it and try the next model.
                self.resume_handle = ""
                self.state = "connecting"
                continue
        if self.state == "stopped" or gen != self._connect_gen:
            return
        cls = self._classify_live_error(last_err or "")
        friendly = cls["friendly"]
        if cls["rest"]:
            self.rest_until = time.monotonic() + cls["rest"]
        self.state = "fallback"
        print(f"[live] unavailable: {friendly} "
              f"err={last_err}", flush=True)
        self.emit("fallback", note=friendly)

    # -- input -------------------------------------------------------
    def feed_audio(self, pcm16):
        """Browser mic PCM16/16k. Always ring-buffered (pre-wake);
        streamed immediately when live. Utterance copy feeds voice ID
        in parallel — tool execution/reply held until gate passes.
        Mic-deaf while TTS speaks + tail: audio is discarded, never
        buffered or sent (her own voice must not re-trigger her)."""
        if self.cfg.get("listening_mode") == "wake":
            with self._lock:
                self.prewake = bytearray()
                self.utterance = bytearray()
            return False
        if self.state in ("stopped", "idle", "fallback"):
            with self._lock:
                self.prewake = bytearray()
            return False
        if self.speaking or time.monotonic() < self.mic_deaf_until:
            with self._lock:
                self.prewake = bytearray()
            now = time.monotonic()
            if now - self._mic_deaf_log_at > 5.0:
                self._mic_deaf_log_at = now
                print("[repeat-guard] mic deaf: discarded audio "
                      "during TTS/tail", flush=True)
            return False
        self.input_since_reconnect = True
        with self._lock:
            self.prewake += pcm16
            del self.prewake[:-LIVE_PREWAKE_BYTES]
            self.utterance += pcm16
            del self.utterance[:-16000 * 2 * 20]  # cap 20s
        if self.state == "live" and self._send_json:
            import base64
            self._send_json({"realtimeInput": {"audio": {
                "data": base64.b64encode(pcm16).decode(),
                "mimeType": "audio/pcm;rate=16000"}}})
            return True
        return False

    def feed_text(self, text):
        if self.state == "live" and self._send_json:
            self.turn_id += 1
            self.input_since_reconnect = True
            self.input_text = text
            self._send_json({"realtimeInput": {"text": text}})
            return True
        return False

    def _flush_prewake(self):
        # Clear BEFORE sending: setup/reconnect must never replay
        # the same buffered audio twice (morning38).
        with self._lock:
            data = bytes(self.prewake)
            self.prewake = bytearray()
        if data and self._send_json:
            import base64
            self._send_json({"realtimeInput": {"audio": {
                "data": base64.b64encode(data).decode(),
                "mimeType": "audio/pcm;rate=16000"}}})

    # -- tool execution ----------------------------------------------
    def _gate(self, pending_approval=False, consequential=False,
              action=None):
        if action:
            consequential = consequential or _is_consequential(
                action[0], action[1] if len(action) > 1 else "")
        allowed, judged, score, note = voice_gate(
            self.cfg, bytes(self.utterance),
            pending_approval=pending_approval,
            embedder=self._embedder,
            consequential=consequential)
        self.last_gate = (allowed, judged, score)
        return allowed, judged, score, note

    def _record_tool(self, name, ok, note, verified=None):
        if verified is None:
            verified = _result_verified(name, ok, note)
        self.last_tool = {"name": name, "ok": bool(ok),
                          "verified": bool(verified),
                          "note": note or "", "at": time.monotonic()}
        return bool(verified)

    def _run_deterministic(self, action, command):
        """Execute a deterministic YouTube command directly (history-
        play / homepage / history), bypassing model tool choice.
        Returns (ok, verified, note). Dedupes identical repeats."""
        name, arg = action
        norm = _norm_cmd(command)
        last = self.last_deterministic
        if norm and norm == last["norm"] and \
                time.monotonic() - last["at"] < 4.0 and \
                self.deterministic_this_turn is None:
            # Same command repeated within seconds: already ran.
            self.deterministic_this_turn = action
            self.tools_this_turn += 1
            self._record_tool(name, last["ok"], last["note"],
                              verified=last["verified"])
            return last["ok"], last["verified"], last["note"]
        allowed, judged, score, note = self._gate(action=action)
        if not allowed:
            self.emit("rejected", note=note, score=score)
            self._record_tool(name, False, "owner voice not verified",
                              verified=False)
            return False, False, "owner voice not verified"
        if self._executor is not None:
            ok, note2 = self._executor(
                {"tool": name, "args": {"arg": arg}}, {}, command)
        else:
            ok, note2 = execute_action(self.cfg, name, arg)
        verified = _result_verified(name, ok, note2)
        self.deterministic_this_turn = action
        self.tools_this_turn += 1
        self._record_tool(name, ok, note2, verified=verified)
        self.last_deterministic = {"norm": norm,
                                   "at": time.monotonic(),
                                   "ok": bool(ok),
                                   "verified": verified,
                                   "note": note2}
        self.emit("action", name=name, ok=bool(ok), note=note2)
        return bool(ok), verified, note2

    def _deterministic_for_tool(self, name, args, command):
        """Deterministic action this tool call must be diverted to,
        or None. Catches the model improvising navigate+press/click
        for history-play even when the transcript is still partial."""
        route = route_intent(command)
        if route["kind"] == "action":
            return (route["name"], route["arg"])
        cmd = (command or "").lower()
        url = str((args or {}).get("url") or "")
        playish = re.search(r"\b(play|watch|resume|continue|open)\b",
                            cmd) and re.search(
                                r"\b(video|last|first|latest|"
                                r"previous|history)\b", cmd)
        if name == "navigate_url" and "feed/history" in url and \
                playish and "history" in cmd:
            return ("play_history_video", "first")
        if name in ("press", "click_element", "click_xy") and \
                playish and (_ctx_get().get("page") == "history"
                             or "history" in cmd
                             or "video" in cmd):
            return ("play_history_video", "first")
        return None

    def _emit_ack(self):
        """Instant earcon ack (client plays a short blip) the moment
        a PC command/tool starts — Ravi hears she got it before the
        action + Fish confirmation finish. Once per turn."""
        if self.ack_sent_turn == self.turn_id:
            return
        self.ack_sent_turn = self.turn_id
        if not self.turn_started_at:
            self.turn_started_at = time.monotonic()
        self.emit("ack", note="working")

    def execute_tool(self, name, args):
        """Run one Live tool call through safety + voice gate.
        Returns (ok, result_dict_for_model)."""
        args = args or {}
        command = self.input_text or ""
        if command and is_noise_transcript(command):
            return False, {"result": "ignored noise transcript",
                           "verified": False}
        if command and _is_echo_transcript(
                command, self.last_completed_reply):
            return False, {"result": "ignored echo of my own reply",
                           "verified": False}
        if self.cfg.get("listening_mode") == "wake" and command \
                and not _wake_word_present(self.cfg, command):
            return False, {"result": "wake word not heard",
                           "verified": False}
        # Gesture via aria_fast/tool: perform it, never refuse.
        _sentence = str(args.get("sentence") or command or "")
        _route = route_intent(_sentence) if _sentence else None
        if _route and _route["kind"] == "gesture":
            gesture = _route["gesture"]
            base = gesture.split("-")[0]
            self.tools_this_turn += 1
            self._record_tool("gesture", True,
                              f"gesture {gesture}", verified=True)
            self.emit("action", name=base, gesture=gesture,
                      ok=True, note=f"gesture {gesture}")
            return True, {"result": _gesture_reply(gesture),
                          "verified": True, "gesture": gesture}
        # morning28/29 intercept: history-play / YouTube nav, open
        # app, bare search in current app and WhatsApp chain are
        # deterministic. Whatever tool the model chose (navigate,
        # screen_look, press, click...), run the verified sequence
        # instead, once; later tool calls this turn are no-ops.
        det = self._deterministic_for_tool(name, args, command)
        if det is None and name == "aria_fast":
            _r = route_intent(str(args.get("sentence") or ""))
            if _r["kind"] in ("action", "answer"):
                det = (_r["name"], _r["arg"])
                command = str(args.get("sentence") or command)
        if det:
            if self.deterministic_this_turn:
                last = self.last_tool or {}
                return bool(last.get("ok")), {
                    "result": "already handled deterministically; "
                              "do not call more tools",
                    "verified": bool(last.get("verified"))}
            ok, verified, note2 = self._run_deterministic(det, command)
            return ok, {"result": note2, "verified": verified,
                        "deterministic": det[0]}
        # Pending confirmation approval: only judged owner 'yes'.
        if self.pending_confirm and name == "aria_fast":
            pass
        if name == "aria_fast":
            sentence = str(args.get("sentence") or command)
            simple = simple_fast_path(sentence) or \
                instant_router(sentence)
            if not simple or simple[0] == "gesture":
                return False, {"result": "not an instant command; "
                                         "use generic tools"}
            allowed, judged, score, note = self._gate(action=simple)
            if not allowed:
                self.emit("rejected", note=note, score=score)
                return False, {"result": "owner voice not verified"}
            if simple[0] in ("tell_time", "tell_date"):
                self.tools_this_turn += 1
                self._record_tool(simple[0], True, "answered locally",
                                  verified=True)
                return True, {"result": instant_reply(
                    simple[0], "", True, ""), "verified": True}
            ok, note2 = execute_action(self.cfg, simple[0], simple[1])
            self.tools_this_turn += 1
            verified = self._record_tool(simple[0], ok, note2)
            self.emit("action", name=simple[0], ok=ok, note=note2)
            return ok, {"result": note2, "verified": verified}
        if name == "screen_look":
            allowed, judged, score, note = self._gate()
            if not allowed:
                self.emit("rejected", note=note, score=score)
                return False, {"result": "owner voice not verified"}
            overlay_show_request("screen_look")
            time.sleep(0.5)  # Aria out of the screenshot
            look = screen_look(limit=120, ocr_fallback=True,
                               force_ocr=True)
            # Screenshot to Live vision: model sees the actual UI,
            # not just element names (morning35 app understanding).
            png = _screenshot_png_bytes()
            if png and self._send_json:
                import base64
                self._send_json({"realtimeInput": {"video": {
                    "data": base64.b64encode(png).decode(),
                    "mimeType": "image/png"}}})
            self.tools_this_turn += 1
            self._record_tool("screen_look", True, "observed",
                              verified=False)
            listing = "\n".join(
                f"{e['i']}. [{e['role']}] {e['text']}"
                for e in look["elements"][:60])
            ctx = _effective_ctx()
            return True, {"result": listing or "(no elements found)",
                          "url": look.get("url") or "",
                          "source": look["source"],
                          "app_knowledge": app_knowledge_for(
                              ctx.get("last_app", ""),
                              ctx.get("last_site", "")),
                          "screenshot_sent": bool(png),
                          "verified": False}
        if name == "press":
            step = {"tool": "click_element",
                    "args": {"index": args.get("number")}}
            # press uses screen cache, not agent observation indices
            with _screen_lock:
                els = list(_screen_cache["elements"])
            idx = args.get("number")
            text = els[idx]["text"] if isinstance(idx, int) \
                and 0 <= idx < len(els) else ""
            if _AGENT_DANGER_CLICK.search(text.strip()) and \
                    not re.search(r"\b(send it|yes|confirm|go ahead)\b",
                                  command.lower()):
                self.pending_confirm = {
                    "step": {"tool": "press", "args": args},
                    "command": command, "at": time.monotonic()}
                return False, {"result": "needs_confirmation",
                               "ask": f"Should I press '{text[:40]}'?"}
            allowed, judged, score, note = self._gate(
                consequential=True)
            if not allowed:
                self.emit("rejected", note=note, score=score)
                return False, {"result": "owner voice not verified"}
            ok, note2 = screen_press(idx, cfg=self.cfg)
            self.tools_this_turn += 1
            self._record_tool("press", ok, note2, verified=False)
            self.emit("action", name="press", ok=ok, note=note2)
            return ok, {"result": note2, "verified": False}
        if name == "goto_screen":
            allowed, judged, score, note = self._gate()
            if not allowed:
                self.emit("rejected", note=note, score=score)
                return False, {"result": "owner voice not verified"}
            tgt = str(args.get("target") or "")
            hint = str(args.get("app") or "")
            ok, note2 = execute_action(
                self.cfg, "goto_screen",
                tgt + ("|" + hint if hint else ""))
            self.tools_this_turn += 1
            verified = self._record_tool("goto_screen", ok, note2)
            self.emit("action", name="goto_screen", ok=bool(ok),
                      note=note2)
            return bool(ok), {"result": note2, "verified": verified}
        step = {"tool": name, "args": args}
        obs = {"foreground": {}, "elements": [], "context": _effective_ctx()}
        allowed_s, needs_confirm, reason = _agent_step_safety(
            step, command, obs)
        if not allowed_s:
            if needs_confirm:
                self.pending_confirm = {"step": step,
                                        "command": command,
                                        "at": time.monotonic()}
                return False, {"result": "needs_confirmation",
                               "ask": "Should I go ahead with that?"}
            self._record_tool(name, False, reason, verified=False)
            return False, {"result": f"blocked: {reason}",
                           "verified": False}
        allowed, judged, score, note = self._gate(
            consequential=name in (
                "click_element", "click_xy", "click_text",
                "type_text", "close_app", "open_file", "press_key",
                "send_draft"))
        if not allowed:
            self.emit("rejected", note=note, score=score)
            return False, {"result": "owner voice not verified"}
        executor = self._executor or (
            lambda st, o, c: execute_agent_step(self.cfg, st, o, c))
        ok, note2 = executor(step, obs, command)
        self.tools_this_turn += 1
        verified = self._record_tool(name, ok, note2)
        self.emit("action", name=name, ok=bool(ok), note=note2)
        return bool(ok), {"result": note2, "verified": verified}

    def confirm_pending(self, approved, pcm16=None):
        """Owner confirmation for a held send/delete/payment step.
        Voice approval requires a judged owner match (short 'yes'
        alone never approves); typed UI approval passes pcm16=None."""
        pending = self.pending_confirm
        if not pending:
            return False, "nothing pending"
        if time.monotonic() - pending["at"] > 300:
            self.pending_confirm = None
            return False, "confirmation expired"
        if not approved:
            self.pending_confirm = None
            return True, "cancelled"
        if pcm16 is not None:
            allowed, judged, score, note = voice_gate(
                self.cfg, pcm16, pending_approval=True,
                embedder=self._embedder)
            if not allowed:
                return False, note
        self.pending_confirm = None
        step = pending["step"]
        if step["tool"] == "press":
            ok, note = screen_press(step["args"].get("number"),
                                    cfg=self.cfg)
            # danger label was confirmed by owner: click directly
            if not ok and "needs confirmation" in note:
                with _screen_lock:
                    els = list(_screen_cache["elements"])
                idx = step["args"].get("number")
                if isinstance(idx, int) and 0 <= idx < len(els):
                    x, y = els[idx]["center"]
                    ok, note = execute_action(
                        self.cfg, "click_xy", f"{x},{y}")
            return ok, note
        executor = self._executor or (
            lambda st, o, c: execute_agent_step(self.cfg, st, o, c))
        return executor(step, {"foreground": {}, "elements": []},
                        pending["command"] + " (confirmed: yes)")

    # -- server messages ---------------------------------------------
    def handle_server_message(self, msg):
        if not isinstance(msg, dict):
            return
        if "setupComplete" in msg:
            self.state = "live"
            print("[live] setup complete", flush=True)
            if self.ws is not None:
                try:
                    self.ws.sock.settimeout(None)  # idle is fine
                except Exception:
                    pass
            self.emit("state", state="live", note="")
            self._flush_prewake()
            return
        upd = msg.get("sessionResumptionUpdate") or {}
        if upd.get("newHandle"):
            self.resume_handle = upd["newHandle"]
        if "goAway" in msg:
            # Reconnect with resume handle; browser keeps streaming
            # into the pre-wake buffer meanwhile.
            self.emit("state", state="connecting", note="resuming")
            with self._lock:
                self.prewake = bytearray()
                self.events = [e for e in self.events
                               if e["type"] in ("state", "fallback")]
            self.replay_guard = True
            self.input_since_reconnect = False
            self.input_text = ""
            self.output_text = ""
            print("[repeat-guard] reconnect: buffered audio/events "
                  "dropped, transcript replay guard armed",
                  flush=True)
            self._connect_gen += 1  # old loop must not fallback
            gen = self._connect_gen
            if self.ws:
                self.ws.close()
            self.state = "connecting"
            threading.Thread(target=self._connect_loop, args=(gen,),
                             daemon=True).start()
            return
        tool_call = msg.get("toolCall") or {}
        if tool_call.get("functionCalls"):
            self._emit_ack()
            responses = []
            for call in tool_call["functionCalls"]:
                call_id = str(call.get("id") or "")
                if call_id and call_id in self._seen_tool_calls:
                    print("[repeat-guard] duplicate toolCall "
                          f"{call_id} ignored", flush=True)
                    responses.append({
                        "name": call.get("name"), "id": call.get("id"),
                        "response": {"result": "duplicate tool call "
                                               "ignored",
                                     "verified": False}})
                    continue
                if call_id:
                    self._seen_tool_calls[call_id] = time.monotonic()
                    cutoff = time.monotonic() - 600
                    self._seen_tool_calls = {
                        k: v for k, v in
                        self._seen_tool_calls.items() if v > cutoff}
                ok, result = self.execute_tool(
                    call.get("name") or "", call.get("args") or {})
                responses.append({"name": call.get("name"),
                                  "id": call.get("id"),
                                  "response": result})
            if self._send_json:
                self._send_json({"toolResponse": {
                    "functionResponses": responses}})
            return
        content = msg.get("serverContent") or {}
        in_tr = (content.get("inputTranscription") or {}).get("text")
        if in_tr:
            if not self.input_text:
                self.turn_id += 1  # new turn identity
                self.turn_started_at = time.monotonic()
            self.input_text = (self.input_text + in_tr)[-500:]
            if not is_noise_transcript(self.input_text):
                if is_pc_command(self.input_text):
                    self._emit_ack()
                self.emit("input_transcript", text=self.input_text,
                          final=False)
        out_tr = (content.get("outputTranscription") or {}).get("text")
        if out_tr:
            self.output_text = (self.output_text + out_tr)[-1000:]
        # modelTurn text parts (TEXT modality) count as reply too;
        # inlineData audio is deliberately discarded (Fish voice).
        for part in ((content.get("modelTurn") or {}).get("parts")
                     or []):
            if part.get("text"):
                self.output_text = (self.output_text +
                                    part["text"])[-1000:]
        if content.get("interrupted"):
            self.output_text = ""
            return
        if content.get("turnComplete"):
            self._finish_turn()

    def _finish_turn(self):
        reply = sanitize_spoken_text(self.output_text)
        command = self.input_text.strip()
        # Noise transcript ('¿Eh?'): no bubble, no reply, no tool.
        if command and is_noise_transcript(command):
            self._reset_turn()
            return
        # Echo: her own last reply heard back is not a command.
        if command and _is_echo_transcript(
                command, self.last_completed_reply):
            print("[repeat-guard] dropped echo transcript",
                  flush=True)
            self._reset_turn()
            return
        if self.cfg.get("listening_mode") == "wake" and command \
                and not _wake_word_present(self.cfg, command):
            self._reset_turn()
            return
        route = route_intent(command) if command else None
        reply_gesture = None
        if route and route["kind"] == "gesture":
            # Dance/gesture: perform + playful reply, whatever the
            # model said (refusal gate, morning38).
            gesture = route["gesture"]
            reply_gesture = gesture
            self.emit("action", name=gesture.split("-")[0],
                      gesture=gesture, ok=True,
                      note=f"gesture {gesture}")
            reply = sanitize_spoken_text(_gesture_reply(gesture))
            self.tools_this_turn += 1
            self._record_tool("gesture", True,
                              f"gesture {gesture}", verified=True)
        elif route and route.get("gesture"):
            reply_gesture = route["gesture"]
        # Voice gate on the spoken reply itself: non-owner speech
        # gets no answer and no action (tools already gated).
        allowed, judged, score, note = self._gate()
        if not allowed:
            self.emit("rejected", note=note, score=score)
            self._reset_turn()
            return
        norm = _norm_cmd(command)
        now = time.monotonic()
        # Session-resume replay: model re-emits history transcript/
        # reply with no new user input since reconnect -> silent.
        if self.replay_guard and not self.input_since_reconnect and \
                (_norm_cmd(reply) == self.last_completed_reply
                 and reply or norm and
                 norm == self.last_user["norm"]):
            print("[repeat-guard] suppressed session-resume "
                  "transcript replay", flush=True)
            self.replay_guard = False
            self._reset_turn()
            return
        if self.input_since_reconnect:
            self.replay_guard = False
        # Dedupe identical user command repeated within seconds
        # (double final transcript): no second bubble/action/claim.
        if norm and norm == self.last_user["norm"] and \
                now - self.last_user["at"] < 4.0 and \
                not self.corrected_this_turn:
            self._reset_turn()
            return
        # Deterministic intercept at turn end: model claimed/said
        # something without (or with the wrong) tools — run the
        # verified sequence directly and force an honest reply.
        det = ((route["name"], route["arg"])
               if route and route["kind"] == "action" else None)
        # Morning36: model improvised click_xy/type_text for a
        # deterministic Spotify command and never verified — run
        # the deterministic sequence anyway at turn end.
        _det_unverified = det and det[0] in (
            "spotify_search_play", "spotify_play_top",
            "spotify_resume") and not (
            self.last_tool and self.last_tool.get("verified")
            and self.last_tool.get("name") in (
                "spotify_search_play", "spotify_play_top",
                "spotify_resume"))
        if det and not self.deterministic_this_turn and \
                (self.tools_this_turn == 0 or _det_unverified):
            ok, verified, note2 = self._run_deterministic(det, command)
            if det[0] == "play_history_video":
                reply = "Playing." if verified else (
                    "History is open, but I couldn't start the "
                    "first video. Tell me its name and I'll click it."
                    if ok or "history" in (note2 or "").lower()
                    else "I couldn't play that video. "
                         "Want me to try again?")
            elif det[0] == "youtube_history":
                reply = "History open." if verified else (
                    "I opened history, but I couldn't verify it. "
                    "Want me to try again?" if ok else
                    "I couldn't open history. Want me to try again?")
            elif det[0] in ("spotify_search_play", "spotify_play_top",
                            "spotify_resume"):
                reply = "Playing." if verified else (
                    "I found it in Spotify but couldn't verify it "
                    "started. Want me to try again?")
            elif det[0] == "spotify_search":
                reply = "Searching." if verified else (
                    "Spotify search didn't load. Want me to try again?")
            else:
                reply = sanitize_spoken_text(
                    keyword_reply(det[0], det[1], ok, note2))
        elif det and self.deterministic_this_turn:
            # Model reply after deterministic run: only the verified
            # result may be claimed, whatever the model said.
            last = self.last_tool or {}
            if last.get("verified"):
                reply = ("Playing." if det[0] in (
                             "play_history_video",
                             "spotify_search_play", "spotify_play_top",
                             "spotify_resume")
                         else "History open."
                         if det[0] == "youtube_history"
                         else "Searching."
                         if det[0] == "spotify_search" else "Done.")
            elif det[0] == "play_history_video":
                reply = ("History is open, but I couldn't start the "
                         "first video. Tell me its name and I'll "
                         "click it.")
            else:
                reply = ("I couldn't verify that worked. "
                         "Want me to try again?")
        elif reply and _REFUSAL_RE.search(reply) and route and \
                route["kind"] in ("action", "pc_agent", "gesture"):
            # Never refuse a doable PC action/dance (morning38).
            reply = ("I couldn't do that yet. Want me to try again?"
                     if self.tools_this_turn == 0 else
                     "I couldn't verify that worked. "
                     "Want me to try again?")
        elif reply and _CLAIM_RE.search(reply) and command and \
                is_pc_command(command):
            # Claim suppression (morning28): a completion claim is
            # allowed ONLY after a verified tool result. A blind
            # click/press, an unverified navigation, a failed tool,
            # or no tool at all must not become "playing/done".
            last = self.last_tool or {}
            if not (self.tools_this_turn and last.get("verified")):
                if self.tools_this_turn == 0 and \
                        not self.corrected_this_turn and \
                        self._send_json:
                    self.corrected_this_turn = True
                    self.output_text = ""
                    self._send_json({"clientContent": {
                        "turns": [{"role": "user", "parts": [{"text":
                            "System check: you claimed completion "
                            "but no tool ran. Call the correct tool "
                            "now (aria_fast for history-play/YouTube), "
                            "or say honestly that you did not do "
                            "it."}]}],
                        "turnComplete": True}})
                    return
                if self.tools_this_turn == 0:
                    reply = "I didn't actually do that. Try me again?"
                elif last.get("name") in ("press", "click_xy",
                                          "click_element",
                                          "click_text", "click_rel"):
                    reply = ("I clicked, but I couldn't verify it "
                             "worked. Want me to try again?")
                elif not last.get("ok"):
                    reply = ("That didn't work. "
                             "Want me to try again?")
                else:
                    reply = ("I couldn't verify that worked. "
                             "Want me to try again?")
        if not reply and command and is_pc_command(command) and \
                self.tools_this_turn == 0:
            # Never silent (morning35 archive screenshot): model
            # said/did nothing for a PC command. One correction
            # round (screen_look/aria_fast), then honest reply.
            if not self.corrected_this_turn and self._send_json:
                self.corrected_this_turn = True
                self.output_text = ""
                self._send_json({"clientContent": {
                    "turns": [{"role": "user", "parts": [{"text":
                        "System check: Ravi gave a PC command and "
                        "you stayed silent. Act now: aria_fast with "
                        "his exact sentence, or screen_look then "
                        "press/goto_screen from the visible UI. "
                        "Never stay silent on a PC command."}]}],
                    "turnComplete": True}})
                return
            reply = "I couldn't do that. Want me to try again?"
        if reply and re.search(
                r"may i wait|shall i wait|wait a moment for|"
                r"results haven.t loaded|haven.t loaded yet",
                reply, re.I) and command and is_pc_command(command):
            # Never ask permission to wait (morning30 screenshot):
            # deterministic path above already waited internally.
            reply = ("Playing." if self.last_tool and
                     self.last_tool.get("verified") else
                     "That didn't work. Want me to try again?")
        # Dedupe repeated identical assistant claim for the same
        # command within seconds ('playing it for you' twice).
        reply_norm = _norm_cmd(reply)
        if reply and _CLAIM_RE.search(reply) and \
                reply_norm == self.last_reply["norm"] and \
                now - self.last_reply["at"] < 8.0 and \
                norm == self.last_reply["command"]:
            reply = ""
        # Spoken-reply hash cooldown (repeat loop): the same
        # substantive reply is not spoken again within 10 minutes
        # unless Ravi repeats the same command. Short confirmations
        # (Done./Playing.) are exempt — they legitimately recur.
        if reply and not det and len(reply_norm.split()) >= 5:
            import hashlib
            digest = hashlib.sha256(
                reply_norm.encode()).hexdigest()[:16]
            prev = self.spoken_replies.get(digest)
            if prev and time.time() - prev["at"] < 600 and \
                    not (norm and norm == prev["command"]):
                print("[repeat-guard] suppressed repeated reply "
                      f"hash={digest} age="
                      f"{time.time() - prev['at']:.0f}s "
                      f"text={reply[:60]!r}", flush=True)
                reply = ""
            else:
                self.spoken_replies[digest] = {
                    "at": time.time(), "command": norm,
                    "turn": self.turn_id}
                cutoff = time.time() - 600
                self.spoken_replies = {
                    k: v for k, v in self.spoken_replies.items()
                    if v["at"] > cutoff}
        if command:
            self.emit("input_transcript", text=command, final=True)
            self.last_user = {"norm": norm, "at": now}
        if self.turn_started_at:
            print("[latency] live-turn "
                  f"{int((time.monotonic()-self.turn_started_at)*1000)}ms "
                  f"tools={self.tools_this_turn} "
                  f"command={command[:60]!r}", flush=True)
        if reply:
            self.emit("reply", text=reply, final=True,
                      gesture=reply_gesture)
            self.last_completed_reply = reply_norm
            self.last_reply = {"norm": reply_norm, "at": now,
                               "command": norm}
        self._reset_turn()

    def _reset_turn(self):
        self.turn_started_at = 0.0
        self.input_text = ""
        self.output_text = ""
        self.tools_this_turn = 0
        self.corrected_this_turn = False
        self.deterministic_this_turn = None
        self.last_tool = None
        with self._lock:
            self.utterance = bytearray()

_live = GeminiLive()

def live_status():
    return {"state": _live.state,
            "enabled": bool(load_config().get("gemini_live", True)),
            "has_key": bool(load_config().get("gemini_api_key"))}


# ---------------- HTTP server ----------------
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    _QUIET_PATHS = ("/api/overlay", "/api/live/audio",
                    "/api/live/events", "/api/health")
    def log_message(self, fmt, *args):  # never log headers/keys
        if self.path.split("?")[0].startswith(self._QUIET_PATHS):
            return  # polls many times/sec: log spam + CPU (morning33)
        print(f"{self.command} {self.path.split('?')[0]}", flush=True)
    def handle_error(self, request, client_address):
        # Browser/webview aborts (window switch) are routine, not
        # tracebacks in the log.
        import sys as _sys
        if isinstance(_sys.exc_info()[1],
                      (ConnectionAbortedError, ConnectionResetError,
                       BrokenPipeError)):
            return
        super().handle_error(request, client_address)

    def send_bytes(self, data, mime, status=200, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, obj, status=200):
        self.send_bytes(json.dumps(obj).encode(), "application/json", status)

    def read_body(self):
        return self.rfile.read(int(self.headers.get("Content-Length", 0)))

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            f = ROOT / "static" / "index.html"
            if not f.exists():
                return self.send_json(
                    {"error": f"index.html missing at {f}"}, 500)
            self.send_bytes(f.read_bytes(), "text/html; charset=utf-8",
                            extra={"Cache-Control": "no-cache"})
        elif path.startswith("/vendor/"):
            # Vendored three.js/three-vrm: local, immutable-cached so
            # launches never wait on a CDN again. Whitelist by name.
            name = path[len("/vendor/"):]
            f = ROOT / "static" / "vendor" / name
            if "/" not in name and name.endswith(".js") and f.exists():
                # ETag revalidate, NOT immutable: an updated vendor file
                # under the same name must never be masked by the
                # persistent profile cache (version skew = black canvas).
                st = f.stat()
                etag = f'"{st.st_size}-{int(st.st_mtime)}"'
                if self.headers.get("If-None-Match") == etag:
                    self.send_response(304)
                    self.send_header("ETag", etag)
                    self.send_header("Cache-Control",
                                     "max-age=0, must-revalidate")
                    self.end_headers()
                else:
                    self.send_bytes(
                        f.read_bytes(), "text/javascript; charset=utf-8",
                        extra={"ETag": etag, "Cache-Control":
                               "max-age=0, must-revalidate"})
            else:
                self.send_json({"error": "not found"}, 404)
        elif path in ("/avatar.vrm", "/avatar.glb", "/avatar.model"):
            f = active_avatar_path()  # imported custom .vrm/.glb or bundled Aria
            if f.exists():
                st = f.stat()
                etag = f'"{st.st_size}-{int(st.st_mtime)}"'
                if self.headers.get("If-None-Match") == etag:
                    self.send_response(304)
                    self.send_header("ETag", etag)
                    self.send_header("Cache-Control", "max-age=0, must-revalidate")
                    self.end_headers()
                else:
                    self.send_bytes(f.read_bytes(), "model/gltf-binary",
                                    extra={"ETag": etag,
                                           "Cache-Control":
                                           "max-age=0, must-revalidate"})
            else:
                self.send_json({"error": "avatar model missing"}, 404)
        elif path == "/api/avatar":
            self.send_json({"ok": True, **avatar_status()})
        elif path == "/api/health":
            cfg = load_config()
            model, _ = find_kokoro_files(cfg)
            self.send_json({"ok": True, "app": "aria-avatar",
                            "build": BUILD_ID, "port": PORT, "pid": os.getpid(),
                            "groq": bool(cfg["groq_api_key"]),
                            "fish": bool(cfg["fish_api_key"]),
                            "elevenlabs": bool(cfg.get("elevenlabs_api_key")),
                            "gemini_live": bool(cfg.get("gemini_live", True))
                            and bool(cfg.get("gemini_api_key")),
                            "voice_id": voice_id_status(cfg),
                            "kokoro_models": bool(model),
                            "engine": cfg["voice_engine"], "name": cfg["character_name"],
                            "quality_mode": normalized_quality_mode(cfg.get("quality_mode")),
                            "ram_profile": 3,
                            **avatar_status(cfg)})
        elif path == "/api/overlay":
            self.send_json(_overlay_state())
        elif path == "/api/config":
            cfg = load_config()
            self.send_json({
                "has_groq_key": bool(cfg["groq_api_key"]),
                "has_fish_key": bool(cfg["fish_api_key"]),
                "fish_voice_id": cfg["fish_voice_id"],
                "has_elevenlabs_key": bool(cfg.get("elevenlabs_api_key")),
                "has_gemini_key": bool(cfg.get("gemini_api_key")),
                "gemini_live": bool(cfg.get("gemini_live", True)),
                "gemini_model": cfg.get("gemini_model", ""),
                "voice_id_enabled": bool(cfg.get("voice_id_enabled")),
                "voice_id_threshold": normalized_voice_threshold(
                    cfg.get("voice_id_threshold")),
                "voice_id_enrolled": voice_id_status(cfg)["enrolled"],
                "voice_id_lines": VOICE_ID_LINES,
                "pc_agent": bool(cfg.get("pc_agent", True)),
                "elevenlabs_voice_id": cfg.get("elevenlabs_voice_id", ""),
                "voice_engine": cfg["voice_engine"],
                "kokoro_voice": cfg["kokoro_voice"],
                "kokoro_pitch_semitones": cfg["kokoro_pitch_semitones"],
                "character_name": cfg["character_name"],
                "listening_mode": cfg.get("listening_mode", "always"),
                "wake_word": cfg.get("wake_word", ""),
                "pc_control": bool(cfg.get("pc_control", True)),
                "auto_peek": bool(cfg.get("auto_peek", True)),
                "auto_peek_seconds": int(cfg.get("auto_peek_seconds", 90)),
                "auto_overlay_after_action": bool(cfg.get("auto_overlay_after_action", True)),
                "quality_mode": normalized_quality_mode(cfg.get("quality_mode")),
                "ram_profile": 3,
                "fps_cap": normalized_fps_cap(cfg.get("fps_cap", 30)),
                "silence_ms": normalized_silence_ms(cfg.get("silence_ms", 400)),
                **avatar_status(cfg),
            })
        elif path == "/api/voiceid":
            self.send_json({"ok": True, **voice_id_status()})
        elif path == "/api/live/events":
            qs = urllib.parse.parse_qs(
                urllib.parse.urlparse(self.path).query)
            try:
                since = int((qs.get("since") or ["0"])[0])
            except ValueError:
                since = 0
            try:
                ack = int((qs.get("ack") or ["-1"])[0])
            except ValueError:
                ack = -1
            self.send_json(_live.events_since(
                since, ack=ack if ack >= 0 else None))
        elif path == "/api/live/status":
            self.send_json({"ok": True, **live_status()})
        else:
            self.send_json({"error": "not found"}, 404)

    def do_POST(self):
        path = self.path.split("?")[0]
        cfg = load_config()
        try:
            if path == "/api/avatar":
                # Raw .vrm/.glb bytes (fetch(file) from Settings). Localhost only
                # server; still validate magic/structure before saving.
                length = int(self.headers.get("Content-Length", 0) or 0)
                if length <= 0:
                    return self.send_json({"ok": False, "error": "empty upload"}, 400)
                if length > MAX_AVATAR_BYTES:
                    return self.send_json({"ok": False, "error": "file too large (max 100 MB)"}, 413)
                data = self.rfile.read(length)
                ok, error, meta = validate_avatar(data)
                if not ok:
                    return self.send_json({"ok": False, "error": error}, 400)
                kind = meta.get("type", "vrm")
                dest = CUSTOM_AVATAR_PATHS[kind]
                DATA_DIR.mkdir(parents=True, exist_ok=True)
                tmp = dest.with_suffix(dest.suffix + ".tmp")
                tmp.write_bytes(data)
                tmp.replace(dest)  # atomic: never half an avatar
                for other_kind, other in CUSTOM_AVATAR_PATHS.items():
                    if other_kind != kind and other.exists():
                        other.unlink()  # one custom companion at a time
                filename = urllib.parse.unquote(self.headers.get("X-Filename", ""))[:120]
                save_config({"avatar_source": "custom",
                             "avatar_custom_type": kind,
                             "avatar_custom_name": filename or meta.get("name") or ("custom." + kind)})
                return self.send_json({"ok": True, **avatar_status(), "meta": meta})
            elif path == "/api/avatar/default":
                self.read_body()
                save_config({"avatar_source": "default"})
                return self.send_json({"ok": True, **avatar_status()})
            elif path == "/api/config":
                updates = json.loads(self.read_body() or b"{}")
                # Empty key fields mean "keep existing"
                for k in ("groq_api_key", "fish_api_key", "elevenlabs_api_key",
                          "gemini_api_key"):
                    if not updates.get(k):
                        updates.pop(k, None)
                if updates.get("voice_engine") not in (None, "auto", "fish", "elevenlabs", "kokoro"):
                    updates.pop("voice_engine")
                if updates.get("listening_mode") not in (None, "off", "always", "wake"):
                    updates.pop("listening_mode")
                if "quality_mode" in updates:
                    if updates["quality_mode"] in QUALITY_MODES + ("smooth",):
                        # legacy 'smooth' accepted, stored as 'balanced'
                        updates["quality_mode"] = normalized_quality_mode(
                            updates["quality_mode"])
                    else:
                        updates.pop("quality_mode")  # invalid: keep saved tier
                if "fps_cap" in updates:
                    fps_cap = valid_fps_cap(updates["fps_cap"])
                    if fps_cap is None:
                        updates.pop("fps_cap")  # invalid: keep saved cap
                    else:
                        updates["fps_cap"] = fps_cap
                if "silence_ms" in updates:
                    updates["silence_ms"] = normalized_silence_ms(updates["silence_ms"])
                if "character_name" in updates:
                    updates["character_name"] = str(updates["character_name"])[:40].strip() or "Aria"
                if updates.get("avatar_source") not in (None, "default", "custom"):
                    updates.pop("avatar_source")
                if updates.get("avatar_source") == "custom" and not custom_avatar_path(cfg)[0]:
                    updates.pop("avatar_source")  # nothing imported yet
                if "wake_word" in updates:
                    updates["wake_word"] = str(updates["wake_word"])[:40].strip()
                if "pc_control" in updates:
                    updates["pc_control"] = bool(updates["pc_control"])
                if "pc_agent" in updates:
                    updates["pc_agent"] = bool(updates["pc_agent"])
                if "gemini_live" in updates:
                    updates["gemini_live"] = bool(updates["gemini_live"])
                if "voice_id_enabled" in updates:
                    updates["voice_id_enabled"] = bool(
                        updates["voice_id_enabled"])
                if "voice_id_threshold" in updates:
                    updates["voice_id_threshold"] = \
                        normalized_voice_threshold(
                            updates["voice_id_threshold"])
                if "gemini_model" in updates:
                    updates["gemini_model"] = str(
                        updates["gemini_model"])[:80].strip() or \
                        DEFAULTS["gemini_model"]
                if "auto_peek" in updates:
                    updates["auto_peek"] = bool(updates["auto_peek"])
                if "auto_overlay_after_action" in updates:
                    updates["auto_overlay_after_action"] = bool(
                        updates["auto_overlay_after_action"])
                if "auto_peek_seconds" in updates:
                    try:
                        updates["auto_peek_seconds"] = max(30, min(600, int(updates["auto_peek_seconds"])))
                    except (TypeError, ValueError):
                        updates.pop("auto_peek_seconds")
                save_config(updates)
                self.send_json({"ok": True})
            elif path == "/api/overlay/show":
                req = json.loads(self.read_body() or b"{}")
                self.send_json(overlay_show_request(req.get("reason", "action")))
            elif path == "/api/overlay/size":
                req = json.loads(self.read_body() or b"{}")
                name = req.get("size")
                if name not in ("S", "M", "L", "cycle"):
                    return self.send_json({"error": "size S/M/L/cycle"}, 400)
                self.send_json(overlay_size(name))
            elif path in ("/api/overlay", "/api/overlay/confirm",
                          "/api/overlay/phase"):
                req = json.loads(self.read_body() or b"{}")
                peek, seq = req.get("peek"), req.get("seq")
                if not isinstance(peek, bool) or not _valid_seq(seq):
                    return self.send_json(
                        {"error": "peek (bool) and seq (int) required"}, 400)
                if path == "/api/overlay":
                    self.send_json(overlay_request(peek, seq))
                else:
                    geom = req.get("geometry")
                    if geom is not None:
                        if not isinstance(geom, dict) or not all(
                                isinstance(geom.get(k), int)
                                and not isinstance(geom.get(k), bool)
                                for k in ("x", "y", "w", "h")):
                            return self.send_json(
                                {"error": "geometry must be {x,y,w,h} ints"}, 400)
                        geom = {k: geom[k] for k in ("x", "y", "w", "h")}
                    if path == "/api/overlay/confirm":
                        self.send_json(overlay_confirm(seq, peek, geom))
                    else:
                        phase = req.get("phase")
                        progress = req.get("progress")
                        direction = req.get("direction", 1)
                        if phase not in OVERLAY_PHASES or \
                                not isinstance(progress, (int, float)) or \
                                isinstance(progress, bool) or \
                                direction not in (-1, 1):
                            return self.send_json(
                                {"error": "phase/progress/direction invalid"}, 400)
                        self.send_json(overlay_phase(
                            seq, phase, max(0.0, min(1.0, float(progress))),
                            direction, geom))
            elif path == "/api/action":
                req = json.loads(self.read_body() or b"{}")
                name, arg = req.get("name", ""), req.get("arg", "")
                if not name and req.get("action"):  # "open_app:chrome" form
                    parts = str(req["action"]).split(":", 1)
                    name = parts[0]; arg = parts[1] if len(parts) > 1 else ""
                ok, note = execute_action(cfg, name, arg)
                self.send_json({"ok": ok, "note": note}, 200 if ok else 400)
            elif path == "/api/live/start":
                self.read_body()
                self.send_json(_live.start(cfg))
            elif path == "/api/live/stop":
                self.read_body()
                _live.stop()
                self.send_json({"ok": True, "state": _live.state})
            elif path == "/api/live/audio":
                pcm = self.read_body()
                if len(pcm) > 16000 * 2 * 5:
                    return self.send_json(
                        {"error": "audio chunk too large"}, 413)
                if _live.state in ("idle", "fallback"):
                    _live.start(cfg)
                self.send_json({"ok": True,
                                "streamed": _live.feed_audio(pcm),
                                "state": _live.state})
            elif path == "/api/live/text":
                req = json.loads(self.read_body() or b"{}")
                if _live.state in ("idle", "fallback"):
                    _live.start(cfg)
                self.send_json({"ok": _live.feed_text(
                    str(req.get("text") or "")[:500]),
                    "state": _live.state})
            elif path == "/api/live/speaking":
                req = json.loads(self.read_body() or b"{}")
                self.send_json(_live.set_speaking(
                    bool(req.get("speaking"))))
            elif path == "/api/live/confirm":
                req = json.loads(self.read_body() or b"{}")
                ok, note = _live.confirm_pending(
                    bool(req.get("approved")))
                self.send_json({"ok": ok, "note": note})
            elif path == "/api/voiceid/enroll":
                pcm = self.read_body()
                try:
                    index = int(self.headers.get("X-Line-Index", "0"))
                except ValueError:
                    index = 0
                if len(pcm) > 16000 * 2 * 15:
                    return self.send_json(
                        {"error": "clip too long"}, 413)
                try:
                    result = voice_id_enroll(index, pcm)
                except Exception as e:
                    result = {"ok": False, "error": str(e)}
                self.send_json(result, 200 if result.get("ok") else 400)
            elif path == "/api/voiceid/forget":
                self.read_body()
                self.send_json(voice_id_forget())
            elif path == "/api/chat":
                self.handle_chat(cfg)
            elif path == "/api/tts":
                req = json.loads(self.read_body() or b"{}")
                text = sanitize_spoken_text(req.get("text", ""))[:600]
                if not text:
                    return self.send_json({"error": "empty text"}, 400)
                # Stream Fish audio chunk-by-chunk: browser starts playing
                # (MediaSource) before the sentence finishes generating.
                t_tts = time.time()
                mime, engine, chunks = tts_stream(cfg, text)
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("X-Voice-Engine", engine)
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                sent = 0
                try:
                    for chunk in chunks:
                        if not chunk:
                            continue
                        if not sent:
                            print(f"[latency] {engine}-tts first-byte "
                                  f"{int((time.time()-t_tts)*1000)}ms",
                                  flush=True)
                        self.wfile.write(b"%X\r\n%s\r\n" % (len(chunk), chunk))
                        self.wfile.flush()
                        sent += len(chunk)
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass  # browser moved on; nothing to salvage
                print(f"[latency] {engine}-tts total "
                      f"{int((time.time()-t_tts)*1000)}ms bytes={sent}",
                      flush=True)
            elif path == "/api/transcribe":
                if not cfg["groq_api_key"]:
                    return self.send_json({"error": "Groq key needed for mic. Add it in Settings."}, 400)
                audio = self.read_body()
                try:
                    heard = groq_transcribe(
                        cfg, audio,
                        self.headers.get("Content-Type", "audio/webm"))
                except RuntimeError as e:
                    return self.send_json(
                        {"error": str(e),
                         "code": getattr(e, "status", 500)},
                        getattr(e, "status", 500)
                        if getattr(e, "status", 500) in (401, 403, 429)
                        else 500)
                self.send_json(heard)
            else:
                self.send_json({"error": "not found"}, 404)
        except Exception as e:
            try: self.send_json({"error": str(e)}, 500)
            except Exception: pass

    def handle_chat(self, cfg):
        req = json.loads(self.read_body() or b"{}")
        history = req.get("history", [])[-12:]  # last 6 turns (faster TTFT)
        persona = PERSONA_GLB if avatar_status(cfg)["avatar_type"] == "glb" else PERSONA
        messages = [{"role": "system", "content": persona.format(name=cfg["character_name"])}]
        for m in history:
            if m.get("role") in ("user", "assistant") and m.get("content"):
                messages.append({"role": m["role"], "content": strip_tags(m["content"]) if m["role"] == "assistant" else m["content"]})
        messages.append({"role": "user", "content": req.get("message", "")})

        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        def emit(obj):
            chunk = (json.dumps(obj) + "\n").encode()
            self.wfile.write(b"%X\r\n%s\r\n" % (len(chunk), chunk))
            self.wfile.flush()
        # --- morning26 routing: simple fast path -> general PC agent
        # loop -> conversational brain. Per-command parsers below are
        # now only the mock/no-Groq-key fallback.
        _msg = str(req.get("message", "") or "")
        def _finish(reply, actions, expression="happy",
                    gesture=None):
            reply = sanitize_spoken_text(reply) or "Done."
            tag = f"[{gesture}] " if gesture else ""
            emit({"type": "delta",
                  "text": f"[{expression}] {tag}{reply}"})
            emit({"type": "done", "reply": reply,
                  "expression": expression, "gesture": gesture,
                  "actions": actions,
                  "mock": not bool(cfg["groq_api_key"])})
            self.wfile.write(b"0\r\n\r\n")
        # Voice-marked chat (morning38): typed chat is trusted;
        # transcribed-voice requests fail closed for consequential
        # actions when voice ID is enrolled but no owner proof was
        # supplied by the client voice path.
        _voice_marked = bool(req.get("voice")) or str(
            req.get("source") or req.get("input_mode") or ""
        ).lower() == "voice"
        def _voice_blocked(name, arg=""):
            return (_voice_marked and _is_consequential(name, arg)
                    and cfg.get("voice_id_enabled")
                    and (_voice_id_dir() / "owner.json").exists()
                    and not req.get("voice_owner_verified"))
        if cfg.get("pc_control", True):
            _bare = re.sub(r"[^a-z ]", "", _msg.lower()).strip()
            if _pending_agent.get("step") and \
                    time.monotonic() - _pending_agent["at"] < 300:
                if _bare in ("yes", "yes please", "confirm", "do it",
                             "send it", "send", "go ahead", "ok",
                             "okay"):
                    _cmd = _pending_agent["command"]
                    _step = _pending_agent["step"]
                    _pending_agent.update(command="", step=None, at=0.0)
                    with _agent_lock:
                        _res = run_pc_agent(
                            cfg, _cmd + " (confirmed: yes)",
                            confirmed_step=_step)
                    _acts = list(_res["actions"])
                    if _res.get("note"):
                        _acts.append({"name": "agent", "ok": False,
                                      "note": _res["note"]})
                    return _finish(_res["reply"], _acts,
                                   "happy" if _res["ok"] else "sad")
                if _bare in ("no", "cancel", "stop", "leave it",
                             "never mind"):
                    _pending_agent.update(command="", step=None, at=0.0)
                    return _finish("Okay, leaving it.", [])
            _route = route_intent(_msg)
            if _route["kind"] == "gesture":
                return _finish(_route["reply"], [], "happy",
                               gesture=_route["gesture"])
            if _route["kind"] in ("action", "answer"):
                _name, _arg = _route["name"], _route["arg"]
                if req.get("pc_keyword_done"):
                    return _finish(keyword_reply(
                        _name, _arg,
                        bool(req.get("pc_keyword_ok", True)), ""), [],
                        gesture=_route.get("gesture"))
                if _voice_blocked(_name, _arg):
                    return _finish(
                        "I couldn't verify your voice for that, "
                        "so I didn't do it.",
                        [{"name": _name, "ok": False,
                          "note": "voice gate: consequential "
                                  "unverified"}], "sad",
                        gesture=_route.get("gesture"))
                emit({"type": "progress", "text": "Working…"})
                if _route["kind"] == "answer":
                    return _finish(_route["reply"], [],
                                   gesture=_route.get("gesture"))
                _ok, _note = execute_action(cfg, _name, _arg)
                return _finish(keyword_reply(_name, _arg, _ok, _note),
                               [{"name": _name, "ok": _ok,
                                 "note": _note}],
                               "happy" if _ok else "sad",
                               gesture=_route.get("gesture"))
            if cfg["groq_api_key"] and cfg.get("pc_agent", True) \
                    and not req.get("pc_keyword_done") \
                    and is_pc_command(_msg):
                emit({"type": "progress", "text": "Working…"})
                with _agent_lock:
                    _res = run_pc_agent(cfg, _msg)
                if not _res.get("not_pc_command"):
                    # Morning38: planner failure/unknown never falls
                    # through to the brain, which could claim Done
                    # or emit its own action tags.
                    _acts = list(_res["actions"])
                    if _res.get("note"):
                        _acts.append({"name": "agent", "ok": False,
                                      "note": _res["note"]})
                    return _finish(_res["reply"] or
                                   "Couldn't do that.", _acts,
                                   "happy" if _res["ok"] else "sad")
        full = ""
        t_chat = time.time(); first_token_logged = False
        # Deterministic keyword fallback (morning15): close/open app +
        # music run even in mock mode (no Groq key) or if the brain
        # forgets its tag. Client already ran it -> don't double-fire;
        # the client reports "close_app:spotify" + ok so the mock reply
        # can confirm honestly instead of a random practice line.
        client_raw = str(req.get("pc_keyword_action") or "")
        client_name, _, client_arg = client_raw.partition(":")
        client_action = ACTION_ALIASES.get(client_name.lower(),
                                           client_name.lower())
        if "|" not in client_arg:
            client_arg = APP_ALIASES.get(client_arg.lower(), client_arg)
        kw = None if req.get("pc_keyword_done") else \
            detect_pc_keyword(req.get("message", ""))
        actions = []
        kw_reply = None
        if kw:
            ok, note = execute_action(cfg, kw[0], kw[1])
            actions.append({"name": kw[0], "ok": ok, "note": note})
            kw_reply = keyword_reply(kw[0], kw[1], ok, note)
        elif client_action in ("close_app", "open_app", "open_url",
                               "youtube_search", "google_search",
                               "type_text", "open_and_type", "open_app_any",
                               "whatsapp_chat", "whatsapp_message",
                               "send_draft", "press_shortcut", "scroll",
                               "click_rel", "open_file", "spotify_search",
                               "spotify_search_play",
                               "spotify_play_top",
                               "whatsapp_open_first_chat",
                               "whatsapp_draft_current",
                               "click_text", "youtube_history",
                               "youtube_play", "navigate_url",
                               "play_history_video") or \
                client_action in MUSIC_ACTIONS:
            if req.get("pc_keyword_ok", True):
                _ctx_update(client_action, client_arg)
            kw_reply = keyword_reply(
                client_action, client_arg,
                bool(req.get("pc_keyword_ok", True)),
                "" if req.get("pc_keyword_ok", True)
                else "Check the note above.")
        try:
            if cfg["groq_api_key"]:
                for delta in groq_chat_stream(cfg, messages):
                    if not first_token_logged:
                        first_token_logged = True
                        print(f"[latency] groq-chat first-token "
                              f"{int((time.time()-t_chat)*1000)}ms", flush=True)
                    full += delta
                    emit({"type": "delta", "text": delta})
            else:
                # Mock mode: a PC command gets a real confirmation, not a
                # random line; she still speaks it via TTS/Kokoro.
                reply = kw_reply or \
                    MOCK_REPLIES[int(time.time()) % len(MOCK_REPLIES)]
                for word in reply.split(" "):
                    full += word + " "
                    emit({"type": "delta", "text": word + " "})
                    time.sleep(0.04)
        except Exception as e:
            # Log full traceback + stage to app.log; chat gets one clear
            # line. A keyword action already ran and its confirmation
            # still replies/speaks; with no action, she apologises in
            # character instead of going silent.
            import traceback
            print(f"[brain] error stage=chat-stream "
                  f"kw={kw} client={client_action or '-'}: {e!r}",
                  flush=True)
            try:
                traceback.print_exc()
            except Exception:
                pass
            blob = str(e).lower()
            if getattr(e, "errno", None) == 22 or "errno 22" in blob:
                friendly = ("Brain error: Windows invalid-argument "
                            "(Errno 22) — details in %APPDATA%\\Aria\\"
                            "app.log. Your command still ran if shown above.")
            elif any(m in blob for m in ("getaddrinfo", "connection",
                    "timed out", "timeout", "unreachable", "network")):
                friendly = ("Brain network error: couldn't reach Groq — "
                            "check the internet connection.")
            elif "http 401" in blob or "http 403" in blob:
                friendly = ("Brain key error: Groq rejected the saved "
                            "key — re-check it in Settings.")
            elif "http 429" in blob:
                friendly = "Brain quota error: Groq rate limit — wait a moment and try again."
            else:
                friendly = f"Brain error: {e}"
            emit({"type": "error", "error": friendly})
            if not full:
                full = kw_reply or ("[relaxed] Sorry, my brain hit "
                                    "a snag there. Try me again?")
                emit({"type": "delta", "text": full})
        m = EXPRESSION_RE.search(full)
        g = GESTURE_RE.search(full)
        # Brain action tags: skip the one the keyword fallback (server or
        # client) already ran — same action name, one execution only.
        # Server _music_gate is the backstop for music toggles.
        done_names = {a["name"] for a in actions}
        if client_action:
            done_names.add(client_action)
        for am in ACTION_RE.finditer(full):
            if len(actions) >= 3:
                break
            tag = ACTION_ALIASES.get(am.group(1).lower(), am.group(1).lower())
            if tag in done_names:
                continue
            # Keyword web/search/open already ran: a brain tag for any
            # of that group would double-open/double-search.
            _web = {"open_url", "youtube_search", "google_search",
                    "open_app", "close_app", "type_text", "open_and_type",
                    "open_app_any", "whatsapp_chat", "whatsapp_message",
                    "send_draft", "press_shortcut", "scroll", "click_rel",
                    "open_file", "youtube_play", "youtube_history",
                    "navigate_url", "play_history_video",
                    "spotify_search", "spotify_search_play",
                    "spotify_play_top",
                    "whatsapp_open_first_chat",
                    "whatsapp_draft_current", "click_text"}
            if tag in _web and done_names & _web:
                continue
            if req.get("pc_keyword_done") and not client_action \
                    and tag in MUSIC_ACTIONS:
                continue  # old client: boolean only, music already ran
            if _is_consequential(tag, am.group(2) or "") and \
                    not is_pc_command(_msg) and \
                    not detect_gesture(_msg):
                actions.append({"name": tag, "ok": False,
                                "note": "blocked: consequential "
                                        "brain tag without explicit "
                                        "user request"})
                continue
            if _voice_blocked(tag, am.group(2) or ""):
                actions.append({"name": tag, "ok": False,
                                "note": "voice gate: consequential "
                                        "unverified"})
                continue
            ok, note = execute_action(cfg, am.group(1), am.group(2) or "")
            actions.append({"name": am.group(1).lower(), "ok": ok, "note": note})
            done_names.add(tag)
        _done_reply = (sanitize_spoken_text(full) if actions
                       else strip_tags(full))
        _verified_any = any(
            _result_verified(a["name"], a.get("ok"), a.get("note"))
            for a in actions)
        if _REFUSAL_RE.search(_done_reply) and (
                is_pc_command(_msg) or detect_gesture(_msg)):
            _done_reply = ("I couldn't do that yet. "
                           "Want me to try again?")
        elif _CLAIM_RE.search(_done_reply) and is_pc_command(_msg) \
                and not _verified_any:
            _done_reply = ("I couldn't verify that worked. "
                           "Want me to try again?")
        emit({"type": "done",
              "reply": _done_reply,
              "expression": m.group(1).lower() if m else "neutral",
              "gesture": g.group(1).lower() if g else None,
              "actions": actions,
              "mock": not bool(cfg["groq_api_key"])})
        self.wfile.write(b"0\r\n\r\n")

def run_server(port=None):
    """Serve forever. Called directly (dev) or in a thread inside the
    packaged app (one process = lower RAM than a second Python).
    Bind errors propagate so overlay.py can retry on a free port."""
    global PORT
    if port is not None:
        PORT = int(port)
    _ensure_stdio()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    for name, path in resource_paths().items():
        print(f"[boot] resource {name}={path} exists={path.exists()}",
              flush=True)
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer.allow_reuse_address = True
    _srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"[boot] server-ready port={PORT}", flush=True)
    print(f"Anime avatar running at http://127.0.0.1:{PORT}  (Ctrl+C to stop)",
          flush=True)
    threading.Thread(target=preconnect_apis, daemon=True).start()
    threading.Thread(target=keepalive_refresh_loop, daemon=True).start()
    _srv.serve_forever()

if __name__ == "__main__":
    run_server()
