#!/usr/bin/env python3
"""morning42: single route_intent (gesture/compound/generic/resume/
named/transport), structured verified (unverified first), WhatsApp
exact-header send + draft binding, per-app context provenance,
agent unknown != Done, Groq breaker, Live quota/auth ladder stop,
wake gate, voice-gate consequential fail-closed, echo, prewake,
config atomic+backup, dedupe/assumed-state honesty."""
import json, os, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
os.environ["ARIA_DATA_DIR"] = tempfile.mkdtemp(prefix="aria38-")
os.environ["ARIA_DRY_RUN"] = "1"
sys.path.insert(0, str(ROOT))
import server as S
fails = []
def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name,
          extra if not cond else "")
    if not cond: fails.append(name)
CFG = dict(S.DEFAULTS, pc_control=True, pc_agent=True,
           groq_api_key="test")
check("build id", S.BUILD_ID == "2026-12-25-morning42", S.BUILD_ID)
src = (ROOT / "server.py").read_text(encoding="utf-8")

SP = {"last_app": "spotify", "page": "search",
      "queries": {"spotify": "Jaadu", "youtube": "lofi"}}
YT = {"last_app": "browser", "last_site": "youtube",
      "page": "history",
      "queries": {"spotify": "Jaadu", "youtube": "lofi"}}
YTW = dict(YT, page="watch")
WA = {"last_app": "whatsapp"}
NONE = {}

def route(cmd, ctx=NONE):
    r = S.route_intent(cmd, dict(ctx))
    return r["kind"], r["name"], r["arg"]

# --- gesture matrix -------------------------------------------------
for cmd, want in [("dance for me", "dance"), ("dance", "dance"),
                  ("do a hiphop dance", "dance-hiphop"),
                  ("can you dance", "dance"),
                  ("nacho", "dance"), ("dance karo", "dance"),
                  ("spin for me", "spin"), ("wave", "wave"),
                  ("bow", "bow"), ("clap", "clap"),
                  ("stop dancing", "sway")]:
    r = S.route_intent(cmd, {})
    check(f"gesture {cmd!r}", r["kind"] == "gesture"
          and r["gesture"] == want, r)
check("dance not pc command", not S.is_pc_command("dance for me"))
check("dance question chat",
      S.route_intent("do you like dancing", {})["kind"] == "chat")
check("persona never refuse dance",
      "NEVER refuse a dance" in S.PERSONA
      and "NEVER refuse a dance" in S.PERSONA_GLB)
check("live instruction gesture+aria_fast",
      "GESTURE RULE" in S._live_system_instruction("Aria")
      and "aria_fast" in S._live_system_instruction("Aria")
      and "resume" in S._live_system_instruction("Aria"))

# --- compound matrix ------------------------------------------------
for cmd, want in [
        ("open Spotify and play Kesariya",
         ("action", "spotify_search_play", "Kesariya")),
        ("open spotify and play the song Kesariya",
         ("action", "spotify_search_play", "Kesariya")),
        ("open spotify, search Kesariya and play it",
         ("action", "spotify_search_play", "Kesariya")),
        ("open YouTube and play Kesariya video",
         ("action", "youtube_play", "Kesariya")),
        ("open youtube and search history",
         ("action", "youtube_history", "")),
        ("open WhatsApp and message Rohan saying hi",
         ("action", "whatsapp_message", "Rohan|0|hi")),
        ("send hi to Rohan on whatsapp",
         ("action", "whatsapp_message", "Rohan|1|hi")),
        ("open chrome and search youtube.com",
         ("action", "open_url", "https://youtube.com")),
        ("play Kesariya song",
         ("action", "spotify_search_play", "Kesariya")),
        ("play song Kesariya",
         ("action", "spotify_search_play", "Kesariya")),
        ("search Jaadu and play that song",
         ("action", "spotify_search_play", "Jaadu"))]:
    check(f"compound {cmd!r}", route(cmd) == want, route(cmd))

# --- generic / resume / transport per context -----------------------
check("spotify play it", route("play it", SP)
      == ("action", "spotify_play_top", "Jaadu"), route("play it", SP))
check("spotify resume", route("resume", SP)[1] == "spotify_resume")
check("youtube history resume", route("resume", YT)
      == ("action", "play_history_video", "first"))
check("youtube watch pause key", route("pause", YTW)
      == ("action", "press_key", "space"))
check("youtube watch next key", route("next video", YTW)
      == ("action", "press_key", "shift+n"))
check("whatsapp resume none", route("resume", WA)[0] != "action",
      route("resume", WA))
check("play song uses spotify query in yt ctx",
      route("play the song", YT)
      == ("action", "spotify_play_top", "Jaadu"),
      route("play the song", YT))
check("open that track no ctx not literal app",
      route("open that track")[1] == "spotify_play_top",
      route("open that track"))
check("open first one no ctx not literal",
      route("open the first one")[1] != "open_app_any",
      route("open the first one"))
check("open archive whatsapp", route("open archive", WA)
      == ("action", "goto_screen", "Archived|whatsapp"))
check("open settings named app in whatsapp",
      route("open settings", WA) == ("action", "open_app", "settings"))
check("go to settings whatsapp section",
      route("go to settings", WA)
      == ("action", "goto_screen", "Settings|whatsapp"))
check("search archive whatsapp section",
      route("search archive", WA)
      == ("action", "goto_screen", "Archived|whatsapp"))
check("search youtube homepage navigates",
      route("search youtube homepage", SP)[1] == "navigate_url")
check("bare search spotify ctx",
      route("search Kesariya", SP)
      == ("action", "spotify_search", "Kesariya"))
check("bare search youtube ctx",
      route("search Kesariya", YT)
      == ("action", "youtube_search", "Kesariya"))
check("bare search whatsapp ctx",
      route("search Kesariya", WA)
      == ("action", "whatsapp_chat", "Kesariya"))

# --- per-app context provenance chain -------------------------------
S._ctx_set(last_app="", last_site="", page="", last_url="",
           last_query="", last_track="", queries={}, query_app="",
           provenance="")
S._ctx_update("spotify_search", "Jaadu", provenance="verified_action")
S._ctx_update("youtube_search", "lofi", provenance="verified_action")
ctx = S._ctx_get()
check("per-app queries kept",
      S._ctx_query(ctx, "spotify") == "Jaadu"
      and S._ctx_query(ctx, "youtube") == "lofi", ctx)
S._ctx_update("open_app", "spotify", provenance="verified_action")
check("return to spotify restores query",
      S._ctx_get()["last_query"] == "Jaadu", S._ctx_get())
S._ctx_update("navigate_url", "https://www.youtube.com",
              provenance="verified_action")
check("youtube home clears yt query not spotify",
      S._ctx_query(S._ctx_get(), "youtube") == ""
      and S._ctx_query(S._ctx_get(), "spotify") == "Jaadu",
      S._ctx_get())

# --- structured verified --------------------------------------------
check("unverified first", S._note_unverified("Chat open (unverified)")
      and not S._result_verified(
          "whatsapp_chat", True, "Chat open (unverified)"))
check("bare done not verified",
      not S._result_verified("open_app", True, "Done"))
check("dry-run not verified", not S._result_verified(
      "open_app", True, "(dry-run) would open notepad"))
check("blind click not verified",
      not S._result_verified("click_xy", True, "Clicked"))
check("explicit proof verified", S._result_verified(
      "spotify_search_play", True, "Playing"))
check("url home exact", S._url_matches(
      "https://www.youtube.com/", "youtube_home")
      and not S._url_matches(
          "https://www.youtube.com/feed/history", "youtube_home"))
check("url history exact", S._url_matches(
      "https://www.youtube.com/feed/history", "youtube_history"))
check("url watch needs v", S._url_matches(
      "https://www.youtube.com/watch?v=abc", "youtube_watch")
      and not S._url_matches(
          "https://www.youtube.com/watch", "youtube_watch"))
check("url evil host", not S._url_matches(
      "https://youtube.com.evil.example/", "youtube_home"))
check("url search query exact", S._url_matches(
      "https://www.youtube.com/results?search_query=lofi+beats",
      "youtube_search:lofi beats")
      and not S._url_matches(
          "https://www.youtube.com/results?search_query=lofi",
          "youtube_search:lofi beats"))

# --- deterministic reply --------------------------------------------
check("reply verified playing", "Playing" in S.keyword_reply(
      "spotify_search_play", "Jaadu", True, "Playing"))
check("reply unverified not done",
      "couldn't verify" in S.keyword_reply(
          "open_app", "chrome", True, "Opened (unverified)"))
check("reply failed honest", "Couldn't" in S.keyword_reply(
      "open_app", "chrome", False, "nope"))
check("reply dedupe", "Already on that" in S.keyword_reply(
      "type_text", "hi", False,
      "Already doing that (unverified — duplicate suppressed)"))
check("reply wa send unverified draft", "didn't send" in
      S.keyword_reply("whatsapp_message", "Rohan|1|hi", True,
                      "Draft ready (unverified)"))

# --- WhatsApp exact header / row / draft binding --------------------
check("wa header exact", S._whatsapp_header_matches("Rohan", "Rohan")
      and not S._whatsapp_header_matches("Rohan Sharma", "Rohan"))
check("wa row exact first line",
      S._whatsapp_row_matches("Rohan\nsee you", "Rohan")
      and not S._whatsapp_row_matches("Priya\nRohan said hi", "Rohan"))
check("wa title identity", not S._title_matches_app(
      "whatsapp", "How to use WhatsApp on desktop - Blog")
      and S._title_matches_app("whatsapp", "WhatsApp"))
S._pending_draft.clear()
S._bind_pending_draft("Rohan", "Rohan", "hi there")
check("draft bound hash", S._pending_draft["header"] == "Rohan"
      and S._pending_draft["text_hash"] == S._draft_hash("hi there"))
# send-it refuses changed header (mocked window/header/box)
orig = (S._whatsapp_window, S._foreground_is_app,
        S._whatsapp_header_now, S._whatsapp_draft_text)
S._whatsapp_window = lambda **k: 123
S._foreground_is_app = lambda app: True
S._whatsapp_header_now = lambda hwnd: "Priya"
S._whatsapp_draft_text = lambda hwnd: "hi there"
ok, note = S._send_pending_draft()
check("send-it changed header refused", not ok, note)
S._whatsapp_header_now = lambda hwnd: "Rohan"
S._whatsapp_draft_text = lambda hwnd: "changed"
ok, note = S._send_pending_draft()
check("send-it changed text refused", not ok, note)
(S._whatsapp_window, S._foreground_is_app,
 S._whatsapp_header_now, S._whatsapp_draft_text) = orig
S._clear_pending_draft()

# --- history candidates ---------------------------------------------
rect = (100, 50, 1100, 850)
def hrow(name, bounds, ctype=50005):
    return {"name": name, "bounds": bounds, "ctype": ctype,
            "offscreen": False, "el": None}
rows = [
    hrow("History", [120, 70, 220, 100]),
    hrow("12:34", [300, 200, 360, 230], 50000),
    hrow("Lo-fi Beats to Study", [300, 200, 700, 240]),
    hrow("Lo-fi Beats to Study", [300, 250, 700, 290]),
    hrow("Chill Channel", [300, 300, 420, 324]),
    hrow("1.2M views - 3 days ago", [300, 340, 600, 370], 50000),
    hrow("Rain Sounds for Sleep", [300, 400, 700, 440]),
]
cands = S._history_candidate_filter(rows, rect)
texts = [c[2] for c in cands]
check("history candidates filtered",
      texts[:1] == ["Lo-fi Beats to Study"]
      and "Rain Sounds for Sleep" in texts
      and "History" not in texts and "12:34" not in texts, texts)

# --- click text ambiguity -------------------------------------------
els = [{"text": "Play", "bounds": [0, 0, 50, 20], "center": [25, 10]},
       {"text": "Play all", "bounds": [0, 30, 90, 50],
        "center": [45, 40]}]
check("click text exact wins",
      S._click_text_pick(els, "Play")[0]["text"] == "Play")
els2 = [{"text": "Delete chat", "bounds": [0, 0, 90, 20],
         "center": [45, 10]},
        {"text": "Delete media", "bounds": [0, 30, 90, 50],
         "center": [45, 40]}]
check("click text ambiguous none",
      S._click_text_pick(els2, "Delete")[0] is None)

# --- agent unknown / click_xy / groq breaker ------------------------
def obs(elements=None):
    return {"foreground": {"title": "", "exe": "chrome.exe"},
            "url": "", "elements": elements or [], "context": {}}
res = S.run_pc_agent(
    CFG, "do the thing",
    planner=lambda c, o, h: {"is_pc_command": True, "done": True,
                             "steps": [], "reply": "Done.",
                             "verify": {}},
    observer=lambda: obs(), executor=lambda st, o: (True, "ok"))
check("agent unknown not done", not res["ok"]
      and res["outcome"] == "unknown"
      and "couldn't verify" in res["reply"], res)
res = S.run_pc_agent(
    CFG, "open history",
    planner=lambda c, o, h: {
        "is_pc_command": True, "done": True, "steps": [],
        "reply": "History open.",
        "verify": {"url_contains": ["youtube history"]}},
    observer=lambda: dict(obs(), url="https://www.youtube.com/"
                                     "feed/history"),
    executor=lambda st, o: (True, "ok"))
check("agent verified done ok", res["ok"]
      and res["outcome"] == "verified", res)
allowed, confirm, _ = S._agent_step_safety(
    {"tool": "click_xy", "args": {"x": 10, "y": 10}}, "click", obs())
check("click_xy blind blocked", not allowed and confirm)
allowed, confirm, _ = S._agent_step_safety(
    {"tool": "click_xy", "args": {"x": 400, "y": 200}}, "click",
    obs([{"text": "Play", "bounds": [300, 180, 500, 220],
          "center": [400, 200]}]))
check("click_xy in element allowed", allowed)

calls = {"n": 0}
orig_post = S.https_post
def fake_429(*a, **k):
    calls["n"] += 1
    return 429, {}, b"rate limited"
S.https_post = fake_429
S._groq_breaker.update(until=0.0, reason="", status=0)
try:
    S.groq_agent_plan(CFG, "open x", obs(), [])
    check("groq 429 raises", False)
except RuntimeError:
    check("groq 429 raises", True)
check("groq 429 one call + breaker", calls["n"] == 1
      and S._groq_breaker_open(), calls)
try:
    S.groq_agent_plan(CFG, "open x", obs(), [])
except RuntimeError:
    pass
check("groq breaker no network", calls["n"] == 1, calls)
S._groq_breaker.update(until=0.0, reason="", status=0)
seq = [(400, {}, b"bad format"),
       (200, {}, json.dumps({"choices": [{"message": {
           "content": json.dumps({"is_pc_command": True,
                                  "steps": []})}}]}).encode())]
S.https_post = lambda *a, **k: seq.pop(0)
plan = S.groq_agent_plan(CFG, "open x", obs(), [])
check("groq 400 retry once", plan["is_pc_command"] is True
      and not seq)
S.https_post = orig_post
S._groq_breaker.update(until=0.0, reason="", status=0)

# --- Live classify / wake / gate / echo / prewake -------------------
cls = S.GeminiLive._classify_live_error("429 quota exhausted")
check("live quota stops ladder", cls["kind"] == "quota"
      and not cls["retry_ladder"] and cls["rest"] > 0, cls)
cls = S.GeminiLive._classify_live_error("401 api key invalid")
check("live auth stops ladder", cls["kind"] == "auth"
      and not cls["retry_ladder"], cls)
cls = S.GeminiLive._classify_live_error("404 model not found")
check("live model ladders", cls["kind"] == "model"
      and cls["retry_ladder"], cls)

live = S.GeminiLive(cfg=dict(S.DEFAULTS, gemini_api_key="k",
                             listening_mode="wake"))
out = live.start()
check("wake forces fallback", not out["ok"]
      and live.state == "fallback", out)
live.prewake = bytearray(b"x" * 100)
check("wake feed discards", live.feed_audio(b"y" * 100) is False
      and not live.prewake)

# voice gate consequential fail-closed (enrolled, unjudged)
orig_dir = S._voice_id_dir
tmp = Path(tempfile.mkdtemp(prefix="aria38-voice-"))
(tmp / "owner.json").write_text("{}")
S._voice_id_dir = lambda: tmp
cfg_v = dict(S.DEFAULTS, voice_id_enabled=True)
allowed, judged, _, note = S.voice_gate(
    cfg_v, b"\x00" * 100, consequential=True,
    embedder=lambda pcm: None)
check("voice consequential fail-closed", not allowed, note)
allowed, judged, _, note = S.voice_gate(
    cfg_v, b"\x00" * 100, consequential=False,
    embedder=lambda pcm: None)
check("voice chat fail-open", allowed, note)
S._voice_id_dir = orig_dir

check("echo overlap", S._is_echo_transcript(
      "history is open but I could not start the video",
      "History is open, but I couldn't start the first video."))
check("echo short command exempt",
      not S._is_echo_transcript("play it", "Playing it for you now"))

sent = []
live = S.GeminiLive(cfg=dict(S.DEFAULTS, gemini_api_key="k"),
                    send_json=sent.append)
live.state = "live"
live.prewake = bytearray(b"a" * 64)
live._flush_prewake()
live._flush_prewake()
check("prewake cleared after flush", len(sent) == 1
      and not live.prewake, sent)
live.utterance = bytearray(b"b" * 64)
live.set_speaking(True)
check("speaking clears utterance+prewake", not live.utterance)

# Live dance gesture event (base action + styled gesture field)
live = S.GeminiLive(cfg=dict(S.DEFAULTS, gemini_api_key="k"),
                    send_json=lambda o: None)
live.state = "live"
live.input_text = "do a hiphop dance"
live.output_text = "I can't dance."
live._finish_turn()
ev = live.events_since(0)["events"]
check("live dance gesture action", any(
      e["type"] == "action" and e["name"] == "dance"
      and e.get("gesture") == "dance-hiphop" for e in ev), ev)
check("live dance reply not refusal", any(
      e["type"] == "reply" and "can't" not in e["text"]
      for e in ev), ev)

# --- config atomic + backup -----------------------------------------
orig_data = S.CONFIG_PATH
tmpd = Path(tempfile.mkdtemp(prefix="aria38-cfg-"))
S.CONFIG_PATH = tmpd / "config.json"
try:
    S.save_config({"character_name": "Aria", "silence_ms": 400})
    S.save_config({"character_name": "Aria2", "silence_ms": 500})
    check("config backup exists",
          (tmpd / "config.json.bak").exists())
    (tmpd / "config.json").write_text("{corrupt")
    cfg = S.load_config()
    check("config corrupt loads backup",
          cfg.get("character_name") == "Aria", cfg)
    check("config no temp left",
          not list(tmpd.glob("*.tmp*")), list(tmpd.iterdir()))
finally:
    S.CONFIG_PATH = orig_data

# --- dedupe + assumed state -----------------------------------------
S._recent_actions.clear()
ok1, _ = S.execute_action(CFG, "type_text", "hello morning42")
ok2, note2 = S.execute_action(CFG, "type_text", "hello morning42")
check("dedupe not ok", ok1 and not ok2
      and "duplicate suppressed" in note2, note2)
S._recent_actions.clear()
S._music_state.update(assumed=None, since=0.0, last={})
S._music_gate("play_music")
check("music gate no assumed state",
      S._music_state["assumed"] is None, S._music_state)

print(f"\n{len(fails)} failures: {fails}" if fails else "\nALL PASS")
sys.exit(1 if fails else 0)
