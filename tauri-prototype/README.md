# Aria — Tauri v2 / WebView2 app

**Build marker: `2026-12-25-tauri34`** shell + page/server
**`2026-12-25-morning42`** (Settings footer shows both:
`Build 2026-12-25-morning42 · shell 2026-12-25-tauri34`; also
`%APPDATA%\Aria\tauri.log`).

Same page, same brain, lighter engine. Qt WebEngine measured
**1,035 MB**; tauri1 WebView2 measured **999.6 MB total (GPU process
696.8 MB, renderer 261 MB)** on Ravi's PC; budget is **≤400 MB**.
tauri4 forced SwiftShader software GL for everyone and it was
**laggy** (morning12), so tauri5 made the GPU path follow the
Settings quality tier instead. **Not claimed ≤400 MB in any tier
until measured on Ravi's PC** (§5) — the GPU-process number may
include shared VRAM/DWM surfaces Task Manager attributes to that
process, so only the before/after on the same machine, same method,
counts.

## morning42 / tauri34 — audit fixes (shell + build)

- **Drag/resize no longer lost on switch:** geometry is captured
  (guard/debounce bypassed, no-change rects not re-persisted)
  before the overlay is destroyed, before already-active enforce,
  and on hide/quit/restart; a drag inside the enforce-guard window
  clears the guard and the debounced capture defers instead of
  dropping it.
- **No stale seq replay:** peek, size and show seqs all baseline on
  the first successful `/api/overlay` poll, so a long-lived/reused
  server's old requests don't fire on the first overlay show.
- **Reused server is owned:** an expected-build server found on
  :8765 is reused by pid and killed on Quit/restart (no invisible
  orphan); a right-build server with no pid is killed and replaced
  with an owned sidecar. Boot waits for the *expected* build, not
  just any healthy Aria server (manual `ARIA_TAURI_NO_SIDECAR`
  dev server exempt, and never killed).
- **Always on top** is applied at overlay creation and on every
  show/restore, not hardcoded on — toggling it off survives
  app↔overlay switches and tray-hide.
- **Pending peek** is cleared by hide/app/wake/show/failed switch
  instead of leaking into a later unrelated overlay show.
- **Size during a peek transition is queued**, not dropped, and
  applied when the transition settles (or persisted on switch/hide
  teardown). Switching to the app also tears down peek/transition
  state instead of leaving it moving a destroyed window.
- **Build cannot false-succeed:** `build-all.ps1` cross-checks
  server/page/shell markers and required inputs first, checks
  `$LASTEXITCODE` after npm/cargo/tauri, and verifies sidecar, dev
  exe and NSIS installer exist and were written by *this* run
  before printing success.

## morning20 / tauri12 — command execution fix

- Deterministic `play <title> video` -> YouTube search + first-match click.
- Typing exactly once (dedupe + lock + single insertion method); `type X` types exact text in focused window, never reopens/reuses old text.
- All bracket tags ([hmm] etc) stripped from bubble/TTS/history.

## morning19 / tauri11 — typing crash fix

- All Win32 ctypes calls go through `_win32()` with 64-bit
  restype/argtypes (HANDLE/HWND/WPARAM/LPARAM pointer-sized).
  morning18 truncated clipboard/window handles to 32-bit C int,
  sign-extending them to 0xFFFF... and access-violating in
  GlobalLock/wstring_at when typing. SendInput uses the real
  40-byte INPUT union; Unicode typing sends UTF-16 code units.
- Partial streamed action/expression tags are stripped from the
  chat bubble and TTS; TTS holds while a tag is unclosed.

## morning18 / tauri10 — general PC automation

- **Typing:** "open Notepad and type \"i AM GOOD\"" (case preserved),
  `type "text"` into the focused window. Clipboard paste with restore
  (Unicode-typing fallback if clipboard holds rich content), plain text,
  2000-char cap, refuses terminals/password managers/her own window.
- **Any app:** "open WhatsApp/VLC/..." resolves Start Menu shortcuts /
  App Paths; terminals/shell tools refused.
- **WhatsApp:** "open WhatsApp, open chat with Rohan and type \"hi\""
  types a **draft**; SEND only on explicit "send message to Rohan on
  WhatsApp saying hi" or a later "send it" confirmation. Chat finding is
  best-effort keyboard/mouse navigation — verify the right chat.
- **Spotify:** "open Spotify search lofi and play it" / "play Kesariya
  on Spotify" (Ctrl+K search, top result). **YouTube:** "open YouTube
  history", then "click \"<video title>\" on screen" finds visible text
  via Windows UIAutomation (comtypes, bundled in sidecar) and clicks it.
  No OCR/vision API: if UIA can't see the text (canvas/image-only), she
  says so instead of guessing.
- **General:** scroll, copy/paste/select-all/undo/redo/save and named
  shortcuts, click at x,y%, open files/folders (executables/scripts
  refused), browser search/navigate. No passwords, delete, shutdown,
  payments; messages/emails/posts draft-first + confirmation.

## morning17 / tauri9 — overlay size + position persist

Default overlay is Ravi's small screenshot size, **190×360 logical px**
(Size S; M = 320×500, L = 420×640). The full standing overlay rect
(size + position from presets, gold grip resize, or drag) persists in
`%APPDATA%\Aria\overlay-state.json` and is restored on every
minimize/launch. Peek/perch geometry is separate and never overwrites
the persisted standing rect.

## morning15-16 / tauri7-8 — close app, config carryover, voice + chat fixes

- **Close app:** "close/quit/exit Spotify/Chrome/Edge/Notepad/Calculator/
  VS Code/Paint/Task Manager" works by keyword (client + server, mock mode
  included) and via brain tag `[action:close_app:<app>]`. Graceful WM_CLOSE
  first, then terminate only the exact allowlisted exe. Explorer/Settings
  are refused (closing Explorer kills the taskbar). "Stop Spotify" still
  pauses music; "close Spotify" closes the app. She confirms out loud.
- **Config carryover (mock-mode root cause):** packaged sidecar reads
  `%APPDATA%\Aria\config.json`, which started fresh without keys while the
  dev `config.json` had them. Shell now passes `ARIA_DATA_DIR` explicitly
  plus `ARIA_LEGACY_CONFIG` (dev config beside `server.py` when found);
  server one-time fills only empty packaged fields from the legacy file
  (env → beside exe/`..` → cwd → `D:\anime-avatar\anime-avatar\config.json`
  if it exists), marker `_legacy_config_migrated`, values never logged.
- **Voice:** explicit Fish engine now falls back to local Kokoro on network
  failure; error note says network/quota/key + Kokoro tried, shown once per
  60s instead of per sentence. Mock-mode replies (incl. close confirmations)
  still speak via Fish/Kokoro when available.
- **Compound commands (brain-free):** "open Chrome and search youtube.com"
  opens the site, "search X" Google-searches, "search X on YouTube" /
  "open YouTube and search X" YouTube-searches, "open <site>.com" opens it —
  parsed client+server before the brain, confirmed out loud, no double-fire.
- **Brain Errno 22 fix:** frozen sidecar stdout/stderr could be an invalid
  Windows handle (not None); the first-token latency print raised
  `[Errno 22]` inside the chat handler = "Brain error" every reply. Frozen
  builds now always log to `%APPDATA%\Aria\app.log`, module print is
  fail-safe, API keys are stripped of pasted whitespace/newlines, pooled
  HTTPS retries once on a fresh connection, and brain failures log a
  traceback+stage while the keyword action/confirmation still completes.
- **Overlay chat:** compact panel (max 300px wide, max-height 46vh/380px,
  smaller messages/composer) bottom-right above the bar.

## tauri5 (superseded by tauri12) — quality tiers + Settings restart

Tier lives in `config.json` `"quality_mode"` (page/server own it:
caps, fps, textures). The shell reads it **at launch, before any
WebView2 exists**, because browser args are fixed at WebView2
creation — so a tier change needs an app restart to change the GPU
path (page-side caps apply live). Legacy morning12 `"smooth"` reads
as `balanced`; missing/unknown value defaults to `balanced`
(unknown must not silently mean laggy software rendering).

| Tier | Shell browser args | Trade |
|---|---|---|
| `saver` | `--disable-gpu --use-angle=swiftshader` + no GPU program/shader disk cache | RAM tier: no D3D device/driver surfaces; CPU rendering, can lag |
| `balanced` | `--use-angle=d3d11`, hardware GPU in its **own process** | Smooth tier; GPU process RAM returns (see estimate §6) |
| `ultra` | same shell args as balanced | Page-side caps/fps differ, shell identical |

Deliberately **not** `--in-process-gpu`: every app↔overlay switch
creates a second webview before destroying the first, and an
in-process GPU hang/crash then would take both windows + tray with
it; a separate GPU process just restarts. All tiers keep the memory
caps: JS heap 256 MB, disk cache 32 MB, media cache 8 MB,
BackForwardCache off, no `--renderer-process-limit=1` (tauri3 hang),
no `--disable-gpu-sandbox` (saves no process, weakens isolation).

Config lookup order (first file with a known `quality_mode` wins;
only that key is read, API keys in the file are never logged):
`$ARIA_DATA_DIR\config.json` → `%APPDATA%\Aria\config.json` (the
dir the shell passes to the sidecar, so the config the server
actually reads) → dev `config.json` beside `server.py` (exe/cwd
ancestors). Under `ARIA_TAURI_NO_SIDECAR` (manual `py server.py`,
which reads the project folder) dev is checked before `%APPDATA%`.
Boot log line in `tauri.log` states tier + source file + args
profile — check it first when a tier change "does nothing".

Env overrides keep precedence over the tier (A/B without rebuilding):
`$env:ARIA_BROWSER_ARGS="..."` verbatim (wins over all), else
`$env:ARIA_SAFE_FLAGS=1` = tauri1 minimal hardware args. The tier is
still read and logged under an override, and overrides are inherited
by a restart — unset them before judging a tier change.

**Restart:** Settings calls `window.__ariaRestart()` (bridge.js) →
Tauri command `restart_app`. The shell relaunches its own exe
(`current_exe`, cwd/env preserved), then kills the sidecar
(bounded-wait so :8765 is free), removes the tray and exits. The
successor waits for the old pid to exit before booting, so
single-instance cannot forward-and-die and leave no Aria; if the
relaunch itself fails, the old process stays alive and logs it.
Expect a brief tray gap, then the app window with the new tier.

Page RAM work from tauri4/morning12 carries over (decoded texture
originals released after capping, ETag revalidation instead of
per-switch cache entries, `powerPreference:'low-power'`, bounded
drawing buffers — details in `../static/index.html` comments).

## 1. Architecture

```
Aria.exe (Tauri v2, Rust)
├─ window "app"     900×700 framed/opaque ─┐ only ONE exists at a time;
├─ window "overlay" 190×360 default transparent ──┘ switch = create target
│    hidden → wait first rendered frame → show → destroy outgoing.
│    Tray-hide destroys both (zero webviews).
│    Both load http://127.0.0.1:8765/?app=1 | ?overlay=1
├─ tray (visible from launch): Open App / Show Overlay / Peek / Wake /
│  Size S·M·L / Click-through / Always on top / Hide / Quit Aria
├─ Ctrl+Alt+A global shortcut → overlay click-through toggle
└─ sidecar aria-server.exe (../server.py, PyInstaller --onedir,
   bundles static/ + avatar.vrm) → data in %APPDATA%\Aria
   (shared with Qt app: keys, imported .vrm/.glb, config carry over)
```

- Page unchanged (`../static/index.html`): peek/size sync already runs
  over the sidecar `/api/overlay` endpoints; Rust supervisor polls
  them (250 ms), animates walk/sit/perch + wake/stand/expand by
  **moving only, never resizing mid-transition**, posts phase/confirm
  back exactly like `overlay.py`.
- Perch: full-size transparent window flush bottom-right, page renders
  her in the 180×155 corner; cursor-poll hotspot (50 ms) toggles
  click-through outside her perch; click her head = wake (page tap).
- Drag: left-hold (6 px threshold, tap still clicks her) via injected
  `bridge.js`; gold resize grip bottom-right; ⤢ bar button cycles
  S/M/L via server; right-click = native menu.
- Mic: Rust grants **microphone + autoplay only, only to
  127.0.0.1:8765** (`on_permission_request`); camera denied. Windows
  mic privacy setting still applies. Keys stay in Settings/%APPDATA%,
  never in the package.
- Single instance: second launch brings existing Aria forward.
  Settings restart (`__ariaRestart`) is the one exception: successor
  waits for the old pid, then boots fresh (quality-tier change).
- Close/minimize app → overlay; close overlay → tray; Quit only from
  tray/menu and kills the sidecar. Never runs invisibly.

## 2. Prerequisites (Windows, one-time) — do step 1, report, then next

**Step 1 — Rust + C++ build tools:**
1. Install Rustup from https://rustup.rs (default MSVC toolchain).
2. Install Visual Studio Build Tools 2022 with workload
   **"Desktop development with C++"** (includes MSVC + Windows SDK).
3. New PowerShell, verify: `rustc --version; cargo --version`

**Step 2 — Node.js LTS** from https://nodejs.org, verify `node --version; npm --version`.
(WebView2 runtime is already on Windows 10/11; installer bootstrapper
fetches it if missing. Python 3.12 already installed: `py -3.12 --version`.)

**Step 3 — quit old Aria** (tray Quit; confirm no Aria.exe /
QtWebEngineProcess in Task Manager — old server holding :8765 would
be reused and mask the new build).

## 3. Build

**Extract `tauri-prototype.zip` at `D:\anime-avatar\anime-avatar\`**
(the folder containing `tauri-prototype\`, `static\`, `server.py`) —
the zip also carries the new `static\index.html`, `server.py`,
`overlay.py`, and the sidecar **bundles the page at build time**, so
extracting only inside `tauri-prototype\` would rebuild the old
page. `build-all.ps1`/`build-sidecar.ps1` refuse to build against a
stale page/server (expected `morning42`, derived from `server.py`
and cross-checked against the shell's expected build) instead of
silently shipping it. The zip does **not** contain `avatar.vrm`
(keep the copy already on the PC — the build checks for it and
says so), `src-tauri\gen\` (regenerated; `build-all.ps1` deletes it
to force ACL regen), `node_modules`, `package-lock.json` or
`target\`.

```powershell
cd D:\anime-avatar\anime-avatar\tauri-prototype
.\scripts\build-all.ps1
```
That runs sidecar build (`-WithKokoro` variant:
`.\scripts\build-sidecar.ps1 -WithKokoro` first for local Kokoro
backup; default sidecar = Fish/ElevenLabs voices only), `npm install`,
`npm run tauri build`.
Outputs: installer `src-tauri\target\release\bundle\nsis\Aria_0.2.0_x64-setup.exe`,
dev exe `src-tauri\target\release\aria-tauri.exe`.
Dev loop: `npm run tauri dev` (sidecar must be built once first, or
`$env:ARIA_TAURI_NO_SIDECAR=1` + `py -3.12 ..\server.py` manually).

## 4. First run

Launch Aria → app window (navy, no white flash) → Settings footer
`Build 2026-12-25-morning42 · shell 2026-12-25-tauri34` + `tauri.log`. Keys/config are
shared with the Qt app via `%APPDATA%\Aria`, so no re-entry if already
set there; fresh install = enter Groq/Fish keys once in Settings.

## 5. Target-machine checklist (the only proof)

- [ ] RAM, measured the same way every time: quit old Aria fully
      (no Aria/aria-server/msedgewebview2 left), launch new build,
      **wait 1 full minute** after she appears (parse/GC settle),
      Task Manager → **Details** tab → enable column **Private
      working set** (right-click column header → Select columns) →
      sum Aria.exe + aria-server.exe + every msedgewebview2.exe.
      Record separately: (a) app window idle, (b) overlay idle,
      (c) perched asleep, (d) tray-hidden, (e) after import swap.
      Processes tab group total is the quick cross-check. Screenshot
      each. Budget ≤400 MB — report the number, whatever it is.
      Repeat the app-idle + overlay-idle numbers per tier
      (saver / balanced / ultra), restarting between tiers, and
      note the `quality tier=…` line from `tauri.log` each time.
      If overlay cutout is broken, repeat once with
      `$env:ARIA_SAFE_FLAGS=1` to isolate the browser-args profile.
- [ ] Cutout over light + dark wallpaper: no glass/black rectangle,
      no border/shadow, flush corner, gold grip visible.
- [ ] Mouse move / Settings open / maximize: no flashing.
- [ ] Quality tiers: set saver in Settings → restart → `tauri.log`
      shows `tier=saver … profile=saver-swiftshader`; set balanced
      → restart → `profile=hardware-d3d11`, motion visibly smoother
      than saver, cutout still clean; ultra likewise. After each
      restart exactly one tray icon, one Aria.exe, one aria-server,
      mic still answers (no corpse sidecar reused).
- [ ] Minimize → overlay appears (first frame, no black gap);
      drag her; resize grip + ⤢ + right-click Size S/M/L.
- [ ] Peek 🫣: walk → sit → sleep on taskbar; clicks pass through
      outside perch; click head wakes; auto-peek not before 90 s.
- [ ] Ctrl+Alt+A click-through on/off; tray Open/Peek/Hide/Quit;
      after Quit no Aria/aria-server process remains (also when the
      shell reused an already-running morning42 server).
- [ ] tauri34: drag her, immediately Open App, minimize back — same
      spot/size. Grip-resize, immediately switch — size kept.
      Always-on-top OFF, switch app↔overlay + hide/show — stays off.
      Size M chosen mid-peek-walk applies after she settles.
      Tray Peek then quickly Hide, then Show Overlay — she stands,
      does not walk to the taskbar unasked.
- [ ] Mic: hands-free listening answers; wake word; she does not
      self-talk. Import both .vrm + shiba/cat .glb, back to default.
- Any glitch → `%APPDATA%\Aria\tauri.log` + `app.log` lines.

## 6. Honest risks

- WebView2 transparency/mic are the spike: proven pattern, but only
  Ravi's PC settles glass rectangle / permission behaviour.
- Switch reloads the page (~1 s, VRM re-parse) — hidden behind
  first-frame wait; judge flash on video, not stills.
- RAM estimate only, per tier (Processes-tab style totals, Aria +
  sidecar + WebView2): saver ~350–550 MB (no GPU process, renderer
  carries framebuffers/textures in CPU RAM); balanced ~600–950 MB
  (hardware GPU process returns — tauri1 measured 624–697 MB for
  that process alone, part of it possibly shared VRAM/DWM
  attribution rather than private RAM); ultra balanced + page-side
  caps, so equal or higher. Private-working-set (§5) is the number
  that decides whether balanced truly busts the ≤400 MB budget or
  Task Manager was double-counting shared surfaces. Heavy imported
  models (35 MB VRM) will exceed more in every tier.
- Qt build remains the fallback until this passes §5.
