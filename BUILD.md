# Building Aria as a Windows desktop app

Aria is packaged with **PyInstaller** (current code route): one window that
switches between a framed **app window** (900×700, chat + settings) and the
transparent **desktop overlay**, with a system-tray icon. One webview only —
that is what keeps RAM low.

> The `.exe` must be built **on Windows**. PyInstaller cannot cross-compile
> a Windows app from Linux/macOS.

## Quick build (Ravi's PC)

1. Open PowerShell in this folder (`D:\anime-avatar\anime-avatar`).
2. Run:

   ```powershell
   .\build-windows.bat
   ```

   It installs PySide6 + PySide6-WebEngine + PyInstaller (Python 3.12),
   optionally kokoro-onnx/soundfile, then builds.
3. Run the result:

   ```powershell
   .\dist\Aria\Aria.exe
   ```

Manual equivalent:

```powershell
py -3.12 -m pip install PySide6 PySide6-WebEngine pyinstaller kokoro-onnx soundfile
py -3.12 -m PyInstaller Aria.spec --noconfirm
```

Ship the **whole `dist\Aria` folder** (zip it). `Aria.exe` alone will not run —
Qt WebEngine and the avatar assets live beside it in `_internal\`.

Expected size: roughly 200–350 MB folder (Qt WebEngine is the bulk),
17 MB of that is the default `avatar.vrm`.

## How the app behaves

| Action | Result |
| --- | --- |
| Launch `Aria.exe` | App window opens (default Aria model) |
| Minimize app window | She comes out as the desktop overlay |
| Close (X) app window | Overlay appears, app goes to tray |
| Close (X) / right-click → Hide overlay | System tray only (voice/server keep running) |
| Click tray icon | App window opens |
| Tray right-click | Open App / Show Overlay / Peek / click-through / Quit |
| Launch Aria again | Existing instance comes forward (single instance) |
| Quit (tray/menu only) | Everything stops |

Dev runs without packaging still work:

```powershell
py -3.12 overlay.py            # app window first
py -3.12 overlay.py --overlay  # straight to desktop overlay (old way)
py -3.12 server.py             # browser only, http://localhost:8765
```

## Import your own avatar

Settings → **Avatar model (.vrm)** → **Import .vrm…** → pick any VRoid
Studio `.vrm` export. It is validated (binary glTF 2.0 + VRM extension,
max 100 MB), saved per-user, and swapped live — no restart.
**Use default Aria** reverts. Set **Her name** and **Wake word** in the
same Settings screen; both apply to the persona, title, status and
wake-word listening.

## Where user data lives

Packaged app (never write beside the exe — Program Files is read-only):

```text
%APPDATA%\Aria\
  config.json          API keys + settings (never bundled/shipped)
  avatar_custom.vrm    imported avatar, if any
  actions.log          PC-control log
  app.log              boot/server/page-load log (send this if blank)
  models\              optional Kokoro models (see below)
  .webcache\           legacy pre-morning9 cache folder (unused, safe to delete)
```

Dev runs keep `config.json` etc. in the project folder, as before.
Override with the `ARIA_DATA_DIR` environment variable if needed.

## Kokoro local voice (optional)

Model files (~340 MB) are **not** bundled, to keep the app small.
Fish Audio / ElevenLabs voices work without them. For Kokoro, download
`kokoro-v1.0.onnx` + `voices-v1.0.bin` and put them in:

```text
%APPDATA%\Aria\models\
```

Kokoro auto-unloads from RAM after 3 minutes idle.

## Low-resource notes

- One window, one webview: app ⇄ overlay is a mode switch, not a second
  Chromium. Server runs in a thread inside `Aria.exe`.
- Adaptive FPS stays: FPS cap in Settings (default 60), 30 fps perched
  awake, 12 fps asleep, 30 Hz spring-bone physics, render scale 1.0.
- **morning9 radical RAM cut** (morning8 measured 1035 MB on Windows,
  budget 400 MB): Chromium now defaults to `--single-process
  --in-process-gpu --disable-gpu-sandbox` +
  `NetworkServiceInProcess`, collapsing the renderer/GPU/network
  `QtWebEngineProcess` children into `Aria.exe`; HTTP cache is fully
  off (`NoCache`, off-the-record profile, spellcheck/PDF viewer/plugins
  off; localStorage stays on for chat history within a run — it does
  not survive quitting, same as before). Transparency flags are
  unchanged (ANGLE/D3D11, GPU compositing/rasterization, Vulkan and
  native occlusion disabled).
  - **Risk**: single-process is a Chromium debug/embedded mode. A
    renderer/GPU crash now kills the whole app, and GPU presentation
    moving into the window-owning process could regress the
    transparent cutout (glass/black rectangle, black flash). Verify
    on Windows before trusting it; the chosen flag set is logged in
    `app.log` (`chromium flags source=...`).
  - **Revert** (multi-process, morning8 process model) without a
    rebuild, then relaunch:

    ```powershell
    $env:ARIA_SAFE_FLAGS="1"; .\dist\Aria\Aria.exe
    ```

  - **Full override** (replaces all flags, including transparency
    ones — only if you know what you are doing):
    `$env:ARIA_CHROMIUM_FLAGS="--use-angle=gl ..."` before launch.
- RAM expectation: process collapse + cache removal should save
  roughly 150–350 MB of the 1035 MB; 400 MB total is not guaranteed
  (Qt + Python server + VRM/textures remain). Measure private bytes,
  not just summed Task Manager working sets (shared pages double-count).

## Troubleshooting

- **SmartScreen warning**: unsigned exe — "More info → Run anyway".
  Code-signing is a later step if Aria is distributed publicly.
- **She does not appear**: check the tray (near the clock) — closing the
  overlay hides her there by design. Click the tray icon.
- **White/blank window**: rebuild with the latest code (dark
  "Loading Aria…" splash + retries). If it still happens, send
  `%APPDATA%\Aria\app.log` — it records boot stages, server errors,
  page load success/failure and JS console errors.
- **Port already in use**: if 8765 is held by the Aria dev server it is
  reused; if held by something else the app picks a free port itself
  (see app.log). Override with `AVATAR_PORT` if needed.
- **Avatar import rejected**: export from VRoid Studio as `.vrm`
  (VRM 0.x or 1.0), under 100 MB. Plain `.glb` without the VRM
  extension is rejected on purpose.
- **No voice**: add Groq + Fish keys in Settings. Keys are stored only
  in `%APPDATA%\Aria\config.json`.
