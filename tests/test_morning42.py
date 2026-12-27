#!/usr/bin/env python3
"""morning42: YouTube homepage screenshot.
New Tab exists, history active, Aria foreground: "Do YouTube
homepage" went to planner (429), "Go to YouTube Home" navigate
unverified still history. Live quota start showed "HTTP 200"."""
import importlib.util, os
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
os.environ["ARIA_DRY_RUN"] = "1"
spec = importlib.util.spec_from_file_location("srv", ROOT / "server.py")
S = importlib.util.module_from_spec(spec); spec.loader.exec_module(S)
fails = []
def check(n, c, x=""):
    print(("PASS " if c else "FAIL ") + n, x if not c else "")
    if not c: fails.append(n)

ctx = {"last_app": "browser", "last_site": "youtube", "page": "history"}
for phrase in ["Do YouTube homepage.", "Go to YouTube Home.",
               "open youtube homepage", "do homepage",
               "load youtube home", "visit youtube homepage",
               "navigate to youtube homepage", "go home"]:
    r = S.route_intent(phrase, ctx)
    check(f"route {phrase!r}", r["kind"] == "action"
          and r["name"] == "navigate_url"
          and r["arg"] == "https://www.youtube.com", str(r))

# Planner must never be consulted for a deterministic command.
def boom(*a):
    raise RuntimeError("planner HTTP 429 (rate limited)")
res = S.run_pc_agent({"pc_control": True}, "Do YouTube homepage.",
                     planner=boom, observer=lambda: {})
check("planner 429 -> deterministic fallback",
      res["actions"] and res["actions"][0].get("name",res["actions"][0].get("tool")) == "navigate_url",
      str(res))

# Navigate: shrink first, verified foreground, Ctrl+L/A/type/Enter,
# wrong address (history) -> retry burst -> root verified.
calls = []
S.overlay_show_request = lambda reason="": calls.append(("shrink", reason))
S._browser_window = lambda: 123
S._browser_app_for_hwnd = lambda hwnd: "chrome"
S._bring_app_front = lambda app, hwnd=0: (calls.append(("front", app)), (True, "Opened"))[1]
S._foreground_is_app = lambda app: True
S._foreground = lambda: (123, 1, "(1) Watch history - YouTube - Google Chrome", "chrome.exe")
S._is_chrome_picker_title = lambda t: False
S._key_combo = lambda vks: calls.append(("key", vks))
S._paste_text = lambda text: calls.append(("type", text))
waits = iter([(False, "youtube.com/feed/history"),
              (True, "youtube.com")])
S._wait_browser_url = lambda hwnd, spec, timeout=3.5: next(waits)
S.time.sleep = lambda *_: None
ok, note = S._navigate_browser("https://www.youtube.com")
check("navigate retry verifies root", ok and note == "Done", note)
check("shrink before keys", calls[0][0] == "shrink"
      and calls.index(("key", (0x11, 0x4C))) > 0, str(calls))
check("two Ctrl+L bursts", calls.count(("key", (0x11, 0x4C))) == 2, str(calls))
check("typed url twice", calls.count(("type", "https://www.youtube.com")) == 2, str(calls))

# Aria still foreground: no keys sent, honest failure.
calls.clear()
S._bring_app_front = lambda app, hwnd=0: (False, "Chrome didn't come to front (unverified)")
ok, note = S._navigate_browser("https://www.youtube.com")
check("no foreground = no keys", not ok
      and not any(c[0] in ("key", "type") for c in calls), str(calls))

# Live start quota: note present, never bare HTTP 200.
live = S.GeminiLive.__new__(S.GeminiLive)
import threading, time
live.cfg = {"gemini_live": True, "gemini_api_key": "x",
            "listening_mode": "always"}
live.state = "idle"; live._lock = threading.Lock(); live.events = []
live.prewake = bytearray(); live.utterance = bytearray(); live._seq = 0
live.acked_seq = 0; live.mic_on_ts = 0; live.replay_guard = False
live.input_since_reconnect = False; live.epoch = 1
live.rest_until = time.monotonic() + 600
live.emit = lambda *a, **k: None
out = live.start()
check("live quota note", out["ok"] is False
      and out.get("note") == "quota limit reached", str(out))
cls = S.GeminiLive._classify_live_error(
    Exception("websocket handshake: HTTP/1.1 200 OK {}"))
check("handshake 200 classified", cls["kind"] == "model"
      and cls["retry_ladder"], str(cls))
cls = S.GeminiLive._classify_live_error(
    Exception("websocket handshake: HTTP/1.1 403 Forbidden API key"))
check("handshake 403 auth", cls["kind"] == "auth", str(cls))

for fp, want in [("server.py", "morning42"), ("overlay.py", "morning42"),
                 ("static/index.html", "morning42"),
                 ("tauri-prototype/src-tauri/src/main.rs", "tauri34"),
                 ("tauri-prototype/src-tauri/src/main.rs", "morning42")]:
    check(f"marker {fp} {want}", want in (ROOT / fp).read_text())
# --- explicit destination overrides context (context-hijack class) ---
for _ctx in ({"last_app":"browser","last_site":"youtube","page":"history"}, {"last_app": "spotify", "last_site": "youtube",
                     "page": "history"},
             {"last_app": "whatsapp", "last_site": "", "page": ""}):
    for _t, _want in [
            ("open YouTube", ("navigate_url", "https://www.youtube.com")),
            ("youtube homepage", ("navigate_url", "https://www.youtube.com")),
            ("open youtube subscriptions",
             ("navigate_url", "https://www.youtube.com/feed/subscriptions")),
            ("open google", ("navigate_url", "https://www.google.com")),
            ("go to google homepage",
             ("navigate_url", "https://www.google.com")),
            ("open spotify", ("open_app", "spotify")),
            ("go to history", ("youtube_history", ""))]:
        _r = S.route_intent(_t, _ctx)
        assert (_r["name"], _r["arg"]) == _want, (_ctx, _t, _r)
print("explicit destination overrides context ok")

# expanded basic matrix (all audits, morning42)
_cases = [
 ("don't send hello to Rohan on whatsapp", {}, "negated"),
 ("band karo", {}, "pause_music"),
 ("do not dance", {}, "gesture"),
 ("start dancing", {}, "gesture"),
 ("close this tab in chrome", {}, "browser_tab"),
 ("search youtube for kesariya", {"last_app":"spotify"}, "youtube_search"),
 ("youtube kholo", {}, "navigate_url"),
 ("play Jaadu", {}, "spotify_search_play"),
 ("Jaadu gana chalao", {}, "spotify_search_play"),
 ("volume badhao", {}, "volume_up"),
 ("gana roko", {}, "pause_music"),
 ("yes send it", {}, "send_draft"),
 ("open chat with Rohan on whatsapp", {}, "whatsapp_chat"),
 ("go to settings", {"last_app":"whatsapp"}, "goto_screen"),
 ("take screenshot", {}, "screenshot"),
]
for _t,_c,_want in _cases:
    _r=S.route_intent(_t,_c)
    check(f"matrix {_t}", _r["name"]==_want, str(_r))
print("FAILURES", fails if fails else "none")
raise SystemExit(1 if fails else 0)
