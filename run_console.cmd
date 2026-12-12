@echo off
setlocal
cd /d "%~dp0"
title WinPulse
echo ============================================================
echo  WinPulse - console launcher
echo  Project: %CD%
echo ============================================================
echo.

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] .venv\Scripts\python.exe not found.
    echo Create the environment first:
    echo   python -m venv .venv
    echo   .venv\Scripts\python.exe -m pip install -r requirements.txt
    echo.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" "launch_winpulse.pyw"
set "EXITCODE=%ERRORLEVEL%"
echo.
if not "%EXITCODE%"=="0" (
    echo [ERROR] WinPulse exited with code %EXITCODE%.
    echo Check the traceback above.
    echo Logs: %LOCALAPPDATA%\WinPulse\startup-error.log
    echo.
    pause
) else (
    echo WinPulse closed normally.
    ping -n 3 127.0.0.1 >nul
)
exit /b %EXITCODE%
