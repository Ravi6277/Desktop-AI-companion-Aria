# PyInstaller spec for Aria — one-folder Windows desktop app.
# Build on Windows (see BUILD.md):  py -3.12 -m PyInstaller Aria.spec --noconfirm
# Output: dist/Aria/Aria.exe  (ship the whole dist/Aria folder, or zip it)
#
# One-folder (not one-file) on purpose: faster startup, lower RAM (no
# temp extraction of Qt WebEngine on every launch), easier debugging.
import importlib.util
import os

ROOT = os.path.abspath(os.getcwd())

for _required in ("static/index.html", "static/vendor/three.module.min.js",
                  "static/vendor/three.core.min.js", "avatar.vrm",
                  "aria.ico", "aria.png"):
    if not os.path.exists(os.path.join(ROOT, _required)):
        raise SystemExit(f"Aria.spec: missing required file {_required}")

datas = [
    (os.path.join(ROOT, "static"), "static"),          # page + vendor JS
    (os.path.join(ROOT, "avatar.vrm"), "."),           # default Aria model
    (os.path.join(ROOT, "aria.ico"), "."),
    (os.path.join(ROOT, "aria.png"), "."),
    (os.path.join(ROOT, "config.example.json"), "."),
    (os.path.join(ROOT, "README.md"), "."),
]

# Kokoro local voice is OPTIONAL: bundle its Python package only if it is
# installed in the build environment. The ~340MB model files are NOT
# bundled (keeps the app small); users who want Kokoro drop them into
# %APPDATA%\Aria\models\ — see BUILD.md. Fish/ElevenLabs need no models.
hiddenimports = ["server", "PySide6.QtNetwork", "PySide6.QtWebChannel",
                 "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets"]
binaries = []
if importlib.util.find_spec("kokoro_onnx") is not None:
    hiddenimports += ["kokoro_onnx", "soundfile", "onnxruntime"]
    try:
        from PyInstaller.utils.hooks import collect_dynamic_libs
        binaries += collect_dynamic_libs("onnxruntime")
        binaries += collect_dynamic_libs("soundfile")
    except Exception:
        pass

a = Analysis(
    ["overlay.py"],
    pathex=[ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter", "matplotlib", "scipy", "pandas", "IPython",
        "PySide6.Qt3DCore", "PySide6.QtCharts", "PySide6.QtDataVisualization",
        "PySide6.QtMultimedia", "PySide6.QtPdf", "PySide6.QtQuick",
        "PySide6.QtQml", "PySide6.QtSql", "PySide6.QtTest",
    ],
    noarchive=False,
    optimize=1,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Aria",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,              # UPX + Qt WebEngine = slow/broken launches
    console=False,          # no console; stdio redirected to %APPDATA%\\Aria\\app.log
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=os.path.join(ROOT, "aria.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Aria",
)
