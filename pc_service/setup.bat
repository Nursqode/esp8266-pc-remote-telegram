@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"

echo ========================================================
echo   ESP8266 / ESP32 PC Remote Control - Windows Setup
echo ========================================================
echo.

:: 1. Find pythonw.exe
set "PYTHONW_EXE="
for /f "delims=" %%i in ('where pythonw 2^>nul') do (
    if not defined PYTHONW_EXE set "PYTHONW_EXE=%%i"
)
if not defined PYTHONW_EXE (
    echo [ERROR] Python is not found in PATH!
    echo Please install Python 3.10+ from python.org with "Add Python to PATH" checked.
    pause
    exit /b 1
)
echo [OK] Found Python: %PYTHONW_EXE%

:: 2. Create config.json if missing
if not exist "%~dp0config.json" (
    echo.
    echo config.json not found. Let's set up your Telegram Bot:
    set /p "BOT_TOKEN=Enter your Telegram BOT_TOKEN (from @BotFather): "
    set /p "CHAT_ID=Enter your Telegram CHAT_ID (from @userinfobot): "

    python -c "import json, sys; d=json.load(open(r'%~dp0config.example.json', encoding='utf-8')); d['bot_token']=sys.argv[1].strip(); d['chat_id']=sys.argv[2].strip(); json.dump(d, open(r'%~dp0config.json', 'w', encoding='utf-8'), indent=2, ensure_ascii=False)" "!BOT_TOKEN!" "!CHAT_ID!"
    echo [OK] Created config.json
) else (
    echo [OK] Existing config.json found.
)

:: 3. Add to Windows Startup via VBS (runs silently without console window)
set "STARTUP_VBS=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\pc_remote_listener.vbs"
(
    echo Set WshShell = CreateObject^("WScript.Shell"^)
    echo WshShell.Run """%PYTHONW_EXE%"" ""%~dp0shutdown_listener.py""", 0, False
) > "%STARTUP_VBS%"
echo [OK] Added to Windows Startup: %STARTUP_VBS%

:: 4. Stop previous instance of shutdown_listener.py (if running) and start fresh
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name = 'pythonw.exe'\" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -like '*shutdown_listener.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>&1
timeout /t 1 /nobreak >nul
wscript.exe "%STARTUP_VBS%"

echo.
echo ========================================================
echo   Service started successfully in background!
echo   Check your Telegram bot in 3-5 seconds.
echo ========================================================
pause
