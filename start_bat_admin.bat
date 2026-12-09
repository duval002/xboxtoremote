@echo off
setlocal
cd /d "%~dp0"

if not exist "%~dp0start_bat.bat" (
    echo [ERROR] start_bat.bat not found in "%~dp0".
    pause
    exit /b 1
)

net session >nul 2>&1
if "%ERRORLEVEL%"=="0" (
    call "%~dp0start_bat.bat"
    exit /b %ERRORLEVEL%
)

set "TARGET_BAT=%~dp0start_bat.bat"
set "TARGET_DIR=%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath 'cmd.exe' -ArgumentList '/c', ('call ' + [char]34 + $env:TARGET_BAT + [char]34) -WorkingDirectory $env:TARGET_DIR -Verb RunAs"
set "ELEVATE_ERR=%ERRORLEVEL%"

if not "%ELEVATE_ERR%"=="0" (
    echo.
    echo [ERROR] Failed to launch start_bat.bat as Administrator ^(UAC cancelled or denied^).
    pause
    exit /b %ELEVATE_ERR%
)

exit /b 0
