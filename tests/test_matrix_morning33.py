"""Basic-functions matrix (morning33 comprehensive audit).

Every basic command through every deterministic entry point must agree,
execute dry-run safely, and never fake-verify. Isolated data dir so
test order cannot pollute context (older suites failed in sequence).
"""
import os, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
os.environ["ARIA_DATA_DIR"] = tempfile.mkdtemp(prefix="aria-matrix-")
os.environ["ARIA_DRY_RUN"] = "1"
sys.path.insert(0, str(ROOT))
import server as S

fails = []
def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name, extra if not cond else "")
    if not cond:
        fails.append(name)

def ctx(app="", site="", page="", q=""):
    return {"last_app": app, "last_site": site, "last_url": "",
            "last_action": "", "last_query": q, "page": page, "at": 0}

# (command, ctx, expected action name or None)
CASES = [
    ("open Spotify", ctx(), "open_app"),
    ("open Spotify app", ctx(), "open_app"),
    ("close Spotify", ctx(), "close_app"),
    ("open WhatsApp", ctx(), "open_app_any"),
    ("open notepad", ctx(), "open_app"),
    ("open YouTube", ctx(), "navigate_url"),
    ("open my YouTube homepage", ctx(site="youtube", page="history"), "navigate_url"),
    ("go to history", ctx(site="youtube"), "youtube_history"),
    ("go to my history", ctx(site="youtube"), "youtube_history"),
    ("play the last video I was playing", ctx(site="youtube", page="history"), "play_history_video"),
    ("search Darshan Raval", ctx(app="spotify"), "spotify_search"),
    ("search Jaadu by Darshan Raval and play that song", ctx(app="spotify"), "spotify_search_play"),
    ("search Subhanallah and play the song", ctx(app="spotify"), "spotify_search_play"),
    ("play the song", ctx(app="spotify", q="Jaadu"), "spotify_play_top"),
    ("open that track", ctx(app="spotify", q="Jaadu"), "spotify_play_top"),
    ("pause the music", ctx(app="spotify"), "pause_music"),
    ("next song", ctx(app="spotify"), "next_song"),
    ("previous song", ctx(app="spotify"), "prev_song"),
    ("volume up", ctx(), "volume_up"),
    ("awaaz kam karo", ctx(), "volume_down"),
    ("mute", ctx(), "volume_mute"),
    ("scroll down", ctx(), "scroll"),
    ("go back", ctx(site="youtube"), "press_shortcut"),
    ("refresh", ctx(site="youtube"), "press_shortcut"),
    ("open notepad and type I am good", ctx(), "open_and_type"),
    ("type Avengers are good", ctx(app="notepad"), "type_text"),
    ("open the group chat", ctx(app="whatsapp"), "whatsapp_open_first_chat"),
    ("open the first chat", ctx(app="whatsapp"), "whatsapp_open_first_chat"),
    ("type a message how are you everyone?", ctx(app="whatsapp"), "whatsapp_draft_current"),
    ("what is the time", ctx(), "tell_time"),
    ("lock the pc", ctx(), "lock_pc"),
    ("take a screenshot", ctx(), "screenshot"),
    ("show desktop", ctx(), "show_desktop"),
]
for cmd, c, want in CASES:
    S._ctx.update(c)
    got = S.simple_fast_path(cmd) or S.instant_router(cmd)
    check(f"route {cmd!r}", bool(got) and got[0] == want,
          f"got={got} want={want}")

# WhatsApp draft never sends without explicit send
S._ctx.update(ctx(app="whatsapp"))
hit = S.simple_fast_path("type a message how are you everyone?")
check("whatsapp draft no-send", bool(hit) and hit[1].startswith("0|"), str(hit))

# Safety blocks
for name, arg in [("open_app", "powershell"), ("open_file", "C:\\x.exe"),
                  ("navigate_url", "http://example.com"),
                  ("unknown_action_xyz", "")]:
    ok, note = S.execute_action({"pc_control": True}, name, arg)
    check(f"blocked {name}", not ok, note)

# Fake-Done classes: dedupe + unverified never verify
check("click_xy unverified", not S._result_verified("click_xy", True, "Clicked"))
check("unverified note", not S._result_verified("open_app", True, "Opened (unverified)"))
check("verified open", S._result_verified("open_app", True, "Opened"))

# Spoken sanitizer: no URL/bracket/tag/name spam
spoken = S.sanitize_spoken_text(
    "[happy] Done, Ravi. youtube.com/feed/history close bracket "
    "[action:navigate_url:https://www.youtube.com] History open.")
check("spoken clean", "youtube.com" not in spoken and "bracket" not in spoken
      and "[action" not in spoken, spoken)

# Build/packaging/legal markers
check("build id", S.BUILD_ID == "2026-12-25-morning42", S.BUILD_ID)
notice = (ROOT / "NOTICE.md").read_text(encoding="utf-8")
for term in ["ITACHI", "MIT", "OpenUltron", "Apache", "WeSpeaker",
             "CC BY 4.0", "Mark-LVIII", "no code or assets copied"]:
    check(f"notice {term}", term in notice)
sidecar = (ROOT / "tauri-prototype/scripts/build-sidecar.ps1").read_text()
check("sidecar build derived", "$ExpectedBuild = $Matches[1]" in sidecar
      and "morning32" not in sidecar)
buildall = (ROOT / "tauri-prototype/scripts/build-all.ps1").read_text()
check("build-all kokoro+no stale", "-WithKokoro" in buildall
      and "morning32" not in buildall and "tauri24" not in buildall)
page = (ROOT / "static/index.html").read_text(encoding="utf-8")
check("page build", "2026-12-25-morning42" in page)
check("auto-overlay shrink in overlay", "still shrink to S via server" in page)
check("settings save guard", "_settingsLoadFailed" in page)
src = (ROOT / "server.py").read_text(encoding="utf-8")
check("log spam quiet", '"/api/live/audio"' in src and "_QUIET_PATHS" in src)
check("click poll wait", "Poll until she is actually out of the way" in src)
check("pause no assumed noop", "already assumed paused" not in src)
check("spotify skip verified", "def _spotify_skip" in src)

print(f"\n{len(fails)} FAILURES: {fails}" if fails else "\nALL PASS")
sys.exit(1 if fails else 0)
