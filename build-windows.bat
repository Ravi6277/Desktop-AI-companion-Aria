@echo off
REM ============================================================
REM  Build Aria.exe (one-folder desktop app) on Windows.
REM  Run from this folder:  build-windows.bat
REM  Output: dist\Aria\Aria.exe
REM ============================================================
setlocal
cd /d "%~dp0"

echo [1/4] Installing build dependencies (Python 3.12)...
py -3.12 -m pip install --upgrade pip
py -3.12 -m pip install PySide6 PySide6-WebEngine pyinstaller
REM Optional local Kokoro voice (skip if this fails - Fish still works):
py -3.12 -m pip install kokoro-onnx soundfile

echo [2/4] Cleaning previous build...
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist

echo [3/4] Building Aria.exe with PyInstaller (takes a few minutes)...
py -3.12 -m PyInstaller Aria.spec --noconfirm
if errorlevel 1 (
  echo BUILD FAILED - see messages above.
  pause
  exit /b 1
)

echo [4/4] Done!
echo   App:  dist\Aria\Aria.exe
echo   Ship the WHOLE dist\Aria folder (zip it) - Aria.exe needs its files.
echo   User data (keys, imported .vrm) goes to %%APPDATA%%\Aria automatically.
pause
