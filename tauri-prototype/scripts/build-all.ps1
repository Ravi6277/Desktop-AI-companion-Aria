# One-command build: sidecar (build derived from server.py) +
# Tauri NSIS installer. Markers are never hardcoded here; they are
# parsed from server.py/main.rs and cross-checked before building.
# Run from tauri-prototype\ AFTER prerequisites (README step 1-3):
#   .\scripts\build-all.ps1
#
# tauri30: $ErrorActionPreference="Stop" does NOT stop on a native
# exe's non-zero exit in Windows PowerShell 5.1, so npm/cargo/tauri
# failures used to fall through to the "Installer:" success lines
# with a stale (or missing) installer. Every native step is now
# $LASTEXITCODE-checked and the outputs are verified fresh.
$ErrorActionPreference = "Stop"
$Proto = Split-Path -Parent $PSScriptRoot
$AppRoot = Split-Path -Parent $Proto
$BuildStart = Get-Date

function Assert-LastExit([string]$What) {
    if ($LASTEXITCODE -ne 0) {
        throw "$What failed with exit code $LASTEXITCODE - build aborted, no installer produced by this run."
    }
}
function Assert-FreshFile([string]$Path, [string]$What) {
    if (-not (Test-Path $Path)) { throw "$What missing after build: $Path" }
    $item = Get-Item $Path
    if ($item.Length -le 0) { throw "$What is empty: $Path" }
    if ($item.LastWriteTime -lt $BuildStart.AddSeconds(-5)) {
        throw "$What is stale (written $($item.LastWriteTime), build started $BuildStart): $Path - refusing to call this run a success."
    }
    return $item
}


# --- morning41/tauri33: locked-file (os error 32) class fix --------
# tauri-build panicked "process cannot access the file because it is
# being used by another process" when old Aria / sidecar / WebView2
# children still held aria-tauri.exe or resources\aria-server.exe.
# Killing by name + fixed 800ms sleep was not enough: children
# (msedgewebview2) survive the parent and handles drain slowly.
# Now: kill the whole tree, WAIT until processes are gone, WAIT
# until the exact files tauri-build overwrites are unlocked, and
# retry the tauri build after re-killing if it still hits a lock.
function Get-AriaProcesses {
    $all = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue)
    if (-not $all) {
        return @(Get-Process -Name "aria-tauri","aria-server","Aria" -ErrorAction SilentlyContinue |
            ForEach-Object { [pscustomobject]@{ ProcessId=$_.Id; Name=$_.ProcessName; ParentProcessId=0; CommandLine=""; ExecutablePath="" } })
    }
    $ariaNames = @("aria-tauri.exe","aria-server.exe","Aria.exe")
    $ids = @{}
    foreach ($proc in $all) {
        $path = [string]$proc.ExecutablePath
        $cmd  = [string]$proc.CommandLine
        $isAria = ($ariaNames -contains $proc.Name) -or
            ($proc.Name -eq "QtWebEngineProcess.exe" -and $path -like "$AppRoot*") -or
            ($proc.Name -eq "msedgewebview2.exe" -and ($cmd -match "\\Aria\\webview2" -or $cmd -match "aria-tauri"))
        if ($isAria) { $ids[[int]$proc.ProcessId] = $proc }
    }
    # Descendants of any Aria process (WebView2 gpu/renderer/utility
    # children, sidecar children) die with the tree too.
    $changed = $true
    while ($changed) {
        $changed = $false
        foreach ($proc in $all) {
            if (-not $ids.ContainsKey([int]$proc.ProcessId) -and $ids.ContainsKey([int]$proc.ParentProcessId)) {
                $ids[[int]$proc.ProcessId] = $proc; $changed = $true
            }
        }
    }
    return @($ids.Values)
}
function Stop-AriaProcesses {
    $procs = @(Get-AriaProcesses)
    foreach ($proc in $procs) {
        Write-Host "Killing old $($proc.Name) pid=$($proc.ProcessId) (tree)"
        & taskkill.exe /PID $proc.ProcessId /T /F 2>$null | Out-Null
        Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
    }
    try {
        Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction Stop |
            Select-Object -ExpandProperty OwningProcess -Unique |
            ForEach-Object {
                if ($_ -gt 0) {
                    Write-Host "Killing stale :8765 listener pid=$_"
                    & taskkill.exe /PID $_ /T /F 2>$null | Out-Null
                    Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue
                }
            }
    } catch { Write-Host "No :8765 listener (or Get-NetTCPConnection unavailable)" }
    # Wait until actually gone (handles drain after process exit).
    $deadline = (Get-Date).AddSeconds(20)
    while ((Get-Date) -lt $deadline) {
        $left = @(Get-AriaProcesses)
        if ($left.Count -eq 0) { Write-Host "All old Aria processes gone."; return }
        foreach ($proc in $left) {
            & taskkill.exe /PID $proc.ProcessId /T /F 2>$null | Out-Null
            Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
        }
        Start-Sleep -Milliseconds 500
    }
    Write-Host "WARNING: Aria processes still present after 20s: $((@(Get-AriaProcesses) | ForEach-Object { "$($_.Name):$($_.ProcessId)" }) -join ', ')"
}
function Test-FileUnlocked([string]$Path) {
    if (-not (Test-Path $Path)) { return $true }
    try {
        $fs = [System.IO.File]::Open($Path, [System.IO.FileMode]::Open,
            [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::None)
        $fs.Close(); $fs.Dispose(); return $true
    } catch { return $false }
}
function Wait-FilesUnlocked([string[]]$Paths, [int]$TimeoutSec = 30) {
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    $rekilled = $false
    while ($true) {
        $locked = @($Paths | Where-Object { -not (Test-FileUnlocked $_) })
        if ($locked.Count -eq 0) { Write-Host "Build files unlocked."; return }
        if ((Get-Date) -ge $deadline) {
            throw "Build files still locked after ${TimeoutSec}s (os error 32 would follow): $($locked -join '; ') - close Aria fully (tray Quit) and re-run."
        }
        if (-not $rekilled -and (Get-Date) -gt $deadline.AddSeconds(-$TimeoutSec/2)) {
            Write-Host "Files still locked, re-killing Aria tree: $($locked -join '; ')"
            Stop-AriaProcesses; $rekilled = $true
        }
        Start-Sleep -Milliseconds 500
    }
}
$script:LockableFiles = @(
    (Join-Path $Proto "src-tauri\target\release\aria-tauri.exe"),
    (Join-Path $Proto "src-tauri\resources\aria-server\aria-server.exe")
)

Push-Location $Proto
try {
# Zip-completeness / marker cross-check FIRST, before killing or
# building anything: extracting the zip inside tauri-prototype\
# (instead of at the anime-avatar root) leaves a stale server.py /
# static\index.html beside a new shell, and avatar.vrm is NOT in
# the zip (17MB; keep the copy already on this PC).
$required = @(
    (Join-Path $AppRoot "server.py"),
    (Join-Path $AppRoot "overlay.py"),
    (Join-Path $AppRoot "static\index.html"),
    (Join-Path $AppRoot "static\vendor\three.module.min.js"),
    (Join-Path $AppRoot "avatar.vrm"),
    (Join-Path $AppRoot "config.example.json"),
    (Join-Path $AppRoot "NOTICE.md"),
    (Join-Path $Proto "src-tauri\src\main.rs"),
    (Join-Path $Proto "src-tauri\capabilities\default.json"),
    (Join-Path $Proto "frontend\index.html")
)
$missing = @($required | Where-Object { -not (Test-Path $_) })
if ($missing.Count -gt 0) {
    throw ("Missing build inputs:`n  " + ($missing -join "`n  ") +
        "`nExtract tauri-prototype.zip at $AppRoot (NOT inside tauri-prototype). avatar.vrm is not in the zip - restore it from the existing install if it is listed.")
}
$serverSrc = Get-Content (Join-Path $AppRoot "server.py") -Raw
if ($serverSrc -notmatch 'BUILD_ID\s*=\s*"(2026-[^"]+)"') { throw "BUILD_ID not found in server.py" }
$ServerBuild = $Matches[1]
$mainSrc = Get-Content (Join-Path $Proto "src-tauri\src\main.rs") -Raw
if ($mainSrc -notmatch 'const BUILD_ID: &str = "(2026-[^"]+)"') { throw "BUILD_ID not found in main.rs" }
$ShellBuild = $Matches[1]
if ($mainSrc -notmatch 'const EXPECTED_SERVER_BUILD: &str = "(2026-[^"]+)"') { throw "EXPECTED_SERVER_BUILD not found in main.rs" }
$ExpectedServer = $Matches[1]
if ($ExpectedServer -ne $ServerBuild) {
    throw "Marker mismatch: shell $ShellBuild expects server $ExpectedServer but server.py is $ServerBuild. Extract the matching zip at $AppRoot, then re-run."
}
if (-not (Select-String -Path (Join-Path $AppRoot "static\index.html") -SimpleMatch $ServerBuild -Quiet)) {
    throw "STALE static\index.html (expected build $ServerBuild). Extract tauri-prototype.zip at $AppRoot, then re-run."
}
Write-Host "Markers OK: server/page $ServerBuild, shell $ShellBuild (expects $ExpectedServer)"

# Kill every old Aria process tree + stale :8765 listener FIRST, then
# wait for processes AND locked build files to actually release.
Stop-AriaProcesses
Wait-FilesUnlocked $script:LockableFiles

    & .\scripts\build-sidecar.ps1 -WithKokoro
    $sidecar = Assert-FreshFile (Join-Path $Proto "src-tauri\resources\aria-server\aria-server.exe") "Sidecar exe"
    Write-Host "Sidecar verified fresh: $($sidecar.FullName) ($($sidecar.Length) bytes)"

    npm install
    Assert-LastExit "npm install"
    # Force ACL regeneration: stale gen/schemas + cached build-script
    # output made Tauri reject allow-restart-app even though build.rs,
    # generate_handler! and capabilities/default.json all list it.
    # Retry loop: a lock can reappear (WebView2 child respawn, AV
    # scan). On failure kill the tree, wait unlock, clean, retry -
    # up to 3 attempts - instead of dying on os error 32.
    $tauriOk = $false
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        Stop-AriaProcesses
        Wait-FilesUnlocked $script:LockableFiles
        Remove-Item -Recurse -Force .\src-tauri\gen -ErrorAction SilentlyContinue
        cargo clean --manifest-path .\src-tauri\Cargo.toml -p aria-tauri
        Assert-LastExit "cargo clean"
        Write-Host "npm run tauri build (attempt $attempt/3)"
        npm run tauri build
        if ($LASTEXITCODE -eq 0) { $tauriOk = $true; break }
        Write-Host "tauri build attempt $attempt failed (exit $LASTEXITCODE) - killing Aria tree, waiting unlock, retrying..."
        Start-Sleep -Seconds 2
    }
    if (-not $tauriOk) { throw "npm run tauri build failed after 3 attempts - build aborted, no installer produced by this run." }

    # Verify outputs of THIS run; never print success for a stale
    # installer left over from a previous build.
    $devExe = Assert-FreshFile (Join-Path $Proto "src-tauri\target\release\aria-tauri.exe") "Dev exe"
    $nsisDir = Join-Path $Proto "src-tauri\target\release\bundle\nsis"
    $installer = Get-ChildItem -Path $nsisDir -Filter "*-setup.exe" -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $installer) { throw "NSIS installer missing after build: $nsisDir\*-setup.exe" }
    $installer = Assert-FreshFile $installer.FullName "NSIS installer"

    Write-Host ""
    Write-Host "Build OK: server/page $ServerBuild, shell $ShellBuild"
    Write-Host "Installer: $($installer.FullName) ($($installer.Length) bytes, $($installer.LastWriteTime))"
    Write-Host "Dev exe:   $($devExe.FullName) ($($devExe.Length) bytes, $($devExe.LastWriteTime))"
    Write-Host "Expect Settings footer: Build $ServerBuild - shell $ShellBuild"
} finally { Pop-Location }
