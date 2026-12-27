# Aria — third-party notices & provenance

Aria's code was written for this project. The architecture was informed
by studying four open-source assistants (2026-12-25). No code, assets,
names or branding were copied from Mark-LVIII.

## Reference projects studied (approach only, clean-room implementation)

- **ITACHI** by techgptoffical — https://github.com/techgptoffical/ITACHI
  Licence: MIT. Ideas studied: instant local intent router also exposed
  as a Live tool, pre-wake audio buffer, numbered screen elements with
  press-by-number, claim-vs-action detector, approvals only from the
  owner's transcript, latency instrumentation. The name "Itachi" and
  Sharingan/Mangekyo designs are NOT used (excluded from its MIT grant).
- **OpenUltron** by codeWithNitish01 —
  https://github.com/codeWithNitish01/OpenUltron
  Licence: Apache License 2.0. Ideas studied: local speaker
  verification with 3-line enrollment, short-"yes" cannot approve a
  pending action, fail-open voice gate, instant local command path,
  pre-warming. Apache-2.0 licence text:
  https://www.apache.org/licenses/LICENSE-2.0
- **Mark-LVIII** by FatihMakes — https://github.com/FatihMakes/Mark-LVIII
  Licence: CC BY-NC 4.0 (personal/non-commercial). **Clean-room only:
  no code or assets copied.** Only the general concept (Gemini Live
  native-audio streaming + tool calling) was studied.

- **Freefall** by walidboulanouar —
  https://github.com/walidboulanouar/freefall
  Licence: MIT (Copyright (c) 2026 Freefall contributors).
  Ideas studied (morning37): numbered accessibility element
  tables with refs re-read before acting and stale_target
  refusal when role/name/frame changed, background element
  addressing before pixel clicks, act-or-wait settle instead of
  fixed sleeps, decider verify checks, unknown outcome never
  reported as done or failed, batch-stop on unknown clicks,
  repeat guards, per-stage latency clocks. Implementation here
  is Aria's own (Windows UIA), no Freefall code/assets copied.

## Models & libraries used at runtime

- **WeSpeaker ResNet34 (VoxCeleb)** speaker-embedding model,
  `Wespeaker/wespeaker-voxceleb-resnet34-LM`, downloaded at first
  enrollment (sha256-pinned, never bundled or uploaded).
  Licence: CC BY 4.0 — https://creativecommons.org/licenses/by/4.0/
  Changes: none to the model; Aria computes Kaldi-style log-mel
  features itself and averages 3 enrollment embeddings into a local
  voiceprint.
- **three.js** and **@pixiv/three-vrm** (vendored in `static/vendor/`,
  MIT licence banners retained in-file).
- **Kokoro TTS** (optional local voice backup) — Apache-2.0.
- **onnxruntime, numpy, comtypes** (sidecar runtime) — MIT / BSD-3 /
  MIT respectively; licence texts ship with those packages.
- **Tauri / WebView2** shell — MIT/Apache-2.0 (Tauri), Microsoft
  WebView2 runtime terms.
- The bundled default avatar model (`avatar.vrm`) is the project
  owner's own VRoid character; imported models keep their own licences
  (personal use unless the model licence says otherwise).

## Services (user's own API keys, never bundled)

Gemini Live (Google), Groq, Fish Audio, ElevenLabs — each under its
own terms; free-tier content may be used by the provider to improve
its products where its terms say so. Screen element text is sent to
the configured brain provider only when PC-agent/Live paths run
(disclosed in Settings).
