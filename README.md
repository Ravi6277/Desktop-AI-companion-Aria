<div align="center">

> [!IMPORTANT]
> **ADD YOUR OWN VRM** — Aria does not include a character model. Import your own `.vrm` (or `.glb`) in Settings → Avatar model before first use.

# ✨ Desktop AI Companion — Aria

### She lives on your desktop, listens, talks, dances — and helps control your PC.

<img src="docs/media/desktop-overlay.jpg" alt="Aria standing on the Windows desktop" width="100%">

<br>

![Platform](https://img.shields.io/badge/platform-Windows-0078D6?style=for-the-badge&logo=windows)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?style=for-the-badge&logo=python&logoColor=white)
![Tauri](https://img.shields.io/badge/Tauri-WebView2-24C8DB?style=for-the-badge&logo=tauri&logoColor=white)
![Three.js](https://img.shields.io/badge/three.js-VRM-black?style=for-the-badge&logo=threedotjs)
![Free first](https://img.shields.io/badge/free--first-no%20subscription-2ea44f?style=for-the-badge)
![License](https://img.shields.io/badge/license-MIT-blue?style=for-the-badge)

**A free-first anime desktop companion for Windows — voice, overlay, dances, and PC control in one app.**

[▶ Watch the demo video](docs/media/aria-demo.mp4) · [Features](#-features) · [Install](#-install) · [How she works](#-how-she-works) · [Honest limits](#-honest-limits)

<img src="docs/media/aria-demo.gif" alt="Aria demo preview" width="640">

</div>

---

## 🌸 What is Aria?

Aria is a 3D anime companion who lives on your Windows desktop as a transparent overlay. Talk to her hands-free, ask her to open apps, search and play music, navigate YouTube, draft WhatsApp messages, type for you — or just ask her to dance.

She was built **free-first**: free API tiers where possible, a local voice that works offline, and no subscription required. Bring your own API keys; nothing is bundled and no key ever ships with the app.

> **Bring your own character:** import any `.vrm` humanoid model (expressions + lip-sync) or `.glb` pet/object in Settings, rename her, and set your own wake word. The original character model is not redistributed in this repo — drop your model in as `avatar.vrm` next to `server.py`, or import it from Settings.

## 📸 Screenshots

| App window | Desktop overlay |
|---|---|
| <img src="docs/media/app-window.jpg" width="420"> | <img src="docs/media/desktop-overlay.jpg" width="420"> |

| Taskbar perch | Sleeping on the taskbar |
|---|---|
| <img src="docs/media/taskbar-perch.jpg" width="420"> | <img src="docs/media/sleeping-perch.jpg" width="420"> |

## ✨ Features

### 🗣️ Voice & conversation
- **Hands-free listening** — just talk; voice-activity detection knows when you start and stop
- **Gemini Live** streaming ears + brain (free tier) with tool calling
- **Groq fallback** — Whisper transcription + streaming LLM replies
- **Fish Audio voice** (expressive, anime-style) with **local Kokoro voice** backup that works offline
- Optional ElevenLabs voice engine
- Understands Hindi/Hinglish, replies in English
- **Voice recognition** — enroll your voice in Settings (3 lines, local voiceprint, never uploaded); she can ignore other voices
- Wake word, always-listening, or off — your choice in Settings

### 🖥️ Desktop overlay
- Transparent, always-on-top cutout — she stands on your wallpaper, no square window
- Drag her anywhere, resize S/M/L, click-through mode (`Ctrl+Alt+A`)
- **Taskbar perch:** she walks to the taskbar, sits down, and falls asleep with floating “Z z z” — click her head to wake her
- Hover-only controls, system tray, minimize/close to overlay
- Quality tiers (Saver / Balanced / Ultra) and FPS cap for low-RAM machines

### 💃 Alive, not a statue
- 26 procedural gestures: wave, bow, clap, stretch, yawn, curtsy, hair-flip…
- **60-move dance engine** across idol, hip-hop, latin, belly, ballet, disco, robot and freestyle — shuffle-bag so routines don't repeat
- Expressions with smooth blending, blinking, eye/head cursor tracking, idle routines
- Lip-sync while speaking, listening lean-in, click her and she hops and waves

### 🎛️ PC control
- Open/close apps, new/close/switch browser tabs, same-tab navigation
- YouTube: homepage, history, search, play a video — with context (“go to history”, “play the last video”)
- Spotify: search and play a song, pause/resume/next/previous — verified playback, not fake “Playing”
- WhatsApp: open a chat, draft a message — **send only when you explicitly confirm**
- Type exact text into apps, click visible on-screen text, scroll, volume/media keys, screenshot, lock PC
- Numbered screen elements with stale-click refusal, verify-after-action, honest “Couldn't do that” instead of fake success
- Safety: no terminal/delete/payment actions, confirmations for send/delete/pay, typed text redacted in logs

## 🧠 How she works

```text
You speak
   │
   ├─ Instant local router ── known commands (volume, open app, dance…) run immediately, no network
   │
   ├─ Gemini Live ─────────── streaming audio in, tool calls out, transcript spoken in her voice
   │
   └─ Groq fallback ───────── Whisper → LLM planner → observe screen → act → verify → retry
                                    │
                          Windows UI Automation + OCR screen reading
```

- **Shell:** Tauri + WebView2 (lightweight) with a Python sidecar; a Qt/PySide6 build is also included
- **Renderer:** three.js + `@pixiv/three-vrm`, vendored locally — no CDN needed
- **Data:** keys/settings stay on your PC in `%APPDATA%\Aria`; never in this repo

## 💸 Free stack

| Part | Free option |
|---|---|
| Brain + ears | Gemini Live free tier / Groq free tier |
| Voice | Fish Audio `s3-pro-free` + local Kokoro (offline, free forever) |
| Character | VRoid Studio (free) — make your own |
| App | This repo, MIT |

Free tiers have daily limits; when one rests, Aria falls back automatically. Paid upgrades are optional, later.

## 🚀 Install

### Option A — Tauri desktop app (recommended)

Requirements: Windows 10/11, Rust + Visual Studio Build Tools (build-time only), Python 3.12.

```powershell
cd tauri-prototype
Set-ExecutionPolicy -Scope Process Bypass -Force
.\scripts\build-all.ps1
.\src-tauri\target\release\aria-tauri.exe
```

### Option B — Browser / Qt overlay (dev)

```powershell
py -3.12 -m pip install kokoro-onnx soundfile requests
py -3.12 server.py        # then open http://localhost:8765
py -3.12 overlay.py       # desktop overlay (needs PySide6)
```

Then open **Settings** and paste your own keys (Gemini / Groq / Fish — all have free tiers). Without keys she still loads in mock mode so you can test the UI. Add your character as `avatar.vrm` beside `server.py` or import a `.vrm`/`.glb` in Settings.

See [BUILD.md](BUILD.md) for packaging details.

## ⚠️ Honest limits

- Windows-first; PC control uses Windows UI Automation + OCR, so unusual app layouts can confuse clicks — she verifies and reports failure honestly instead of pretending
- Free API tiers cap daily use (e.g. Groq Whisper free requests/day); fallbacks cover most of it
- Voice recognition is a convenience lock, not security
- Screen element text is sent to your configured brain provider when PC-agent/Live paths run (disclosed in Settings)
- Balanced/Ultra quality can exceed a strict 400MB RAM budget on some machines; Saver mode is the low-RAM path

## 🗺️ Roadmap

- [ ] One-click installer
- [ ] Lip-sync from caption stream in overlay
- [ ] Long-term memory
- [ ] Music-synced dancing
- [ ] Paid-tier upgrades when the project earns

## 🙏 Credits & licences

Architecture was informed by studying ITACHI (MIT), OpenUltron (Apache-2.0), Freefall (MIT), and Mark-LVIII (CC BY-NC — clean-room ideas only, no code/assets copied). WeSpeaker voice model CC BY 4.0, Kokoro Apache-2.0, three.js / three-vrm MIT. Full details in [NOTICE.md](NOTICE.md).

Imported character models keep their own licences — check before redistributing any model.

## 📄 License

Code: [MIT](LICENSE). Character models and third-party assets are not covered by the MIT grant.

---

<div align="center">

**Made with 💙 by Ravi Ranjan** · Aria — your desktop companion

</div>
