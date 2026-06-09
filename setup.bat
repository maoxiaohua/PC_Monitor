@echo off
setlocal enabledelayedexpansion
title PC Health Monitor - Setup

echo ============================================
echo   PC Health Monitor - Setup
echo ============================================
echo.

:: ── 1. Detect Python ──
echo [1/4] Checking Python...
set PYTHON=

python --version >nul 2>&1
if !errorlevel! equ 0 (
    set PYTHON=python
    echo [OK] Found: python
    goto :step2
)

py --version >nul 2>&1
if !errorlevel! equ 0 (
    set PYTHON=py
    echo [OK] Found: py launcher
    goto :step2
)

:: Try winget
echo [WARN] Python not found. Trying winget...
winget install Python.Python.3.12 --accept-source-agreements --accept-package-agreements
if !errorlevel! neq 0 (
    echo [ERROR] Cannot install Python automatically.
    echo   Please install manually:
    echo   1. Visit https://www.python.org/downloads/
    echo   2. Download Python 3.12
    echo   3. Check "Add Python to PATH" during install
    echo   4. Run this script again
    pause
    exit /b 1
)
echo [OK] Python installed via winget.
echo   Please reopen your terminal and run this script again.
pause
exit /b 0

:step2
echo   !PYTHON! --version:
!PYTHON! --version
echo.

:: ── 2. Upgrade pip ──
echo [2/4] Upgrading pip...
!PYTHON! -m pip install --upgrade pip --quiet
echo [OK] Done
echo.

:: ── 3. Install dependencies ──
echo [3/4] Installing Python packages...
echo   - psutil
echo   - wmi
echo   - pywin32
echo   - pystray, Pillow
echo.
!PYTHON! -m pip install -r "%~dp0requirements.txt"
if !errorlevel! neq 0 (
    echo [ERROR] Package install failed. Check network and retry.
    pause
    exit /b 1
)
echo [OK] Dependencies installed
echo.

:: ── 4. Setup auto-start ──
echo [4/4] Configuring auto-start...
set "STARTUP_DIR=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
set "SCRIPT_DIR=%~dp0"
set "VBS_FILE=%STARTUP_DIR%\pc_monitor.vbs"
set "MONITOR_PY=%SCRIPT_DIR%pc_monitor.py"

(
echo Dim WshShell, monitorScript
echo Set WshShell = CreateObject^("WScript.Shell"^)
echo monitorScript = "%MONITOR_PY%"
echo WshShell.Run "pythonw """" ^& monitorScript ^& """"", 0, False
echo Set WshShell = Nothing
) > "%VBS_FILE%"

if exist "%VBS_FILE%" (
    echo [OK] Auto-start configured
    echo   VBS file: %VBS_FILE%
) else (
    echo [ERROR] Failed to write startup file. Check permissions.
)
echo.

:: ── Done ──
echo ============================================
echo   Setup complete!
echo.
echo   To start monitoring:
echo     - Double-click start_monitor.vbs
echo     - Or reboot to auto-start
echo   Right-click the monitor window for settings
echo ============================================
echo.
echo Press any key to exit...
pause >nul
endlocal
