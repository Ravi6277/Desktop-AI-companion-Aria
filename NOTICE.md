# Aria — notices & provenance

Aria's code was written for this project.No code, assets,
names or branding were copied from anywhere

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
