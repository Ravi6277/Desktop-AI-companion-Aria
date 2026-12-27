# Build the Python sidecar: ..\server.py (+ static\ + avatar.vrm)
#   -> src-tauri\resources\aria-server\aria-server.exe  (PyInstaller --onedir)
# Onedir, not onefile: no per-launch temp extraction, no duplicate
# bootloader process - both matter for the <=400MB RAM budget.
# Tauri bundles resources\aria-server\ and main.rs spawns the exe.
#
# Run from tauri-prototype\ in PowerShell:
#   .\scripts\build-sidecar.ps1              # Fish/ElevenLabs voices
#   .\scripts\build-sidecar.ps1 -WithKokoro  # + local Kokoro backup
# -WithKokoro adds kokoro-onnx+soundfile (onnxruntime: bigger install,
# RAM only while speaking; models still live in %APPDATA%\Aria\models).
param([switch]$WithKokoro)
$ErrorActionPreference = "Stop"
$SidecarStart = Get-Date

$Proto = Split-Path -Parent $PSScriptRoot
$AppRoot = Split-Path -Parent $Proto
$ResDir = Join-Path $Proto "src-tauri\resources"
New-Item -ItemType Directory -Force $ResDir | Out-Null

# The sidecar BUNDLES ..\static\index.html + ..\server.py at build
# time — rebuilding only the Rust shell silently keeps the OLD page.
# Quality tiers (saver/balanced/ultra) + Settings restart live in
# the morning13 page/server, so refuse to build against a
# stale one: extract tauri-prototype.zip at the anime-avatar\ root
# (parent of tauri-prototype\) so static\index.html, server.py and
# overlay.py are overwritten too, then re-run.
# Derive expected build from server.py itself: a hardcoded marker
# went stale every version and broke the one-command build (P0).
$serverSrc = Get-Content (Join-Path $AppRoot "server.py") -Raw
if ($serverSrc -notmatch 'BUILD_ID\s*=\s*"(2026-[^"]+)"') { throw "BUILD_ID not found in server.py" }
$ExpectedBuild = $Matches[1]
foreach ($f in @("static\index.html", "server.py")) {
    $path = Join-Path $AppRoot $f
    if (-not (Select-String -Path $path -SimpleMatch $ExpectedBuild -Quiet)) {
        throw "STALE $f (expected build $ExpectedBuild). Extract tauri-prototype.zip at $AppRoot (NOT inside tauri-prototype) so the new page/server land beside it, then re-run."
    }
}
Write-Host "Page/server build $ExpectedBuild confirmed - sidecar will bundle the new index.html."

# Sidecar exe may be locked by a running old sidecar (os error 32):
# kill the tree and WAIT until gone + exe unlocked, not fixed sleep.
foreach ($n in @("aria-server","aria-tauri","Aria")) {
    Get-Process -Name $n -ErrorAction SilentlyContinue | ForEach-Object {
        & taskkill.exe /PID $_.Id /T /F 2>$null | Out-Null
        Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue
    }
}
$sidecarExePath = Join-Path $ResDir "aria-server\aria-server.exe"
$deadline = (Get-Date).AddSeconds(30)
while ($true) {
    $left = @(Get-Process -Name "aria-server","aria-tauri","Aria" -ErrorAction SilentlyContinue)
    $locked = $false
    if (Test-Path $sidecarExePath) {
        try { $fs=[System.IO.File]::Open($sidecarExePath,"Open","ReadWrite","None"); $fs.Close(); $fs.Dispose() }
        catch { $locked = $true }
    }
    if ($left.Count -eq 0 -and -not $locked) { break }
    if ((Get-Date) -ge $deadline) { throw "aria-server.exe still locked after 30s - close Aria fully (tray Quit) and re-run." }
    foreach ($proc in $left) { & taskkill.exe /PID $proc.Id /T /F 2>$null | Out-Null }
    Start-Sleep -Milliseconds 500
}
py -3.12 -m pip install pyinstaller comtypes onnxruntime numpy
if ($LASTEXITCODE -ne 0) { throw "pip install failed with exit code $LASTEXITCODE" }
if ($WithKokoro) {
    py -3.12 -m pip install kokoro-onnx soundfile
    if ($LASTEXITCODE -ne 0) { throw "pip install (Kokoro) failed with exit code $LASTEXITCODE" }
}

# PyInstaller resolves relative --add-data paths against --specpath
# (tauri-prototype\build\), NOT the cwd — that made it look for
# tauri-prototype\build\static and fail (morning34). Absolute paths only.
$StaticDir = Join-Path $AppRoot "static"
foreach ($f in @($StaticDir, (Join-Path $StaticDir "index.html"),
                 (Join-Path $StaticDir "vendor\three.module.min.js"),
                 (Join-Path $AppRoot "avatar.vrm"),
                 (Join-Path $AppRoot "config.example.json"),
                 (Join-Path $AppRoot "NOTICE.md"),
                 (Join-Path $AppRoot "server.py"))) {
    if (-not (Test-Path $f)) { throw "Missing build input: $f" }
}
Push-Location $AppRoot
try {
    py -3.12 -m PyInstaller --noconfirm --clean --onedir --noconsole `
        --name "aria-server" `
        --collect-all comtypes `
        --collect-all onnxruntime `
        --add-data "$StaticDir;static" `
        --add-data "$(Join-Path $AppRoot 'avatar.vrm');." `
        --add-data "$(Join-Path $AppRoot 'config.example.json');." `
        --add-data "$(Join-Path $AppRoot 'NOTICE.md');." `
        --distpath $ResDir `
        --workpath (Join-Path $Proto "build\pyinstaller") `
        --specpath (Join-Path $Proto "build") `
        (Join-Path $AppRoot "server.py")
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE" }
} finally {
    Pop-Location
}

# Verify BEFORE claiming success (tauri30): exe must exist, be
# non-empty and written by this run, not left over from a prior one.
$sidecarExe = "$ResDir\aria-server\aria-server.exe"
if (-not (Test-Path $sidecarExe)) { throw "Sidecar build failed: aria-server.exe missing" }
$sidecarItem = Get-Item $sidecarExe
if ($sidecarItem.Length -le 0) { throw "Sidecar build failed: aria-server.exe is empty" }
if ($sidecarItem.LastWriteTime -lt $SidecarStart.AddSeconds(-5)) {
    throw "Sidecar build failed: aria-server.exe is stale (written $($sidecarItem.LastWriteTime), build started $SidecarStart)"
}
Write-Host ""
Write-Host "Sidecar built: $sidecarExe ($($sidecarItem.Length) bytes, $($sidecarItem.LastWriteTime))"
Write-Host "Next: npm install; npm run tauri dev   (or: npm run tauri build)"
