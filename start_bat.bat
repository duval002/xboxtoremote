@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\activate.bat" (
    echo [ERROR] Virtual environment not found at "%~dp0.venv".
    echo Run setup first to create .venv and install vgamepad and pynput.
    pause
    exit /b 1
)

call ".venv\Scripts\activate.bat"
python -u "cricket26_bat.py"
set "EXIT_CODE=%ERRORLEVEL%"

if not "%EXIT_CODE%"=="0" (
    echo.
    echo [ERROR] cricket26_bat.py exited with code %EXIT_CODE%.
    pause
)

exit /b %EXIT_CODE%
