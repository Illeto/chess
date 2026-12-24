@echo off
rem Double-click me on Windows. Gets uv (which brings its own Python) if needed,
rem then opens Blunder Lab in your browser.
setlocal
title Blunder Lab
cd /d "%~dp0"
if not exist pyproject.toml goto missing

set "PATH=%USERPROFILE%\.local\bin;%PATH%"
where uv >nul 2>nul
if not errorlevel 1 goto run

echo First start: installing uv, a free tool from astral.sh that fetches Python and the few parts Blunder Lab needs.
set "UV_INSTALL_DIR=%USERPROFILE%\.local\bin"
set "UV_NO_MODIFY_PATH=1"
powershell -NoProfile -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
where uv >nul 2>nul
if errorlevel 1 goto nouv

:run
echo Starting Blunder Lab. Your browser will open. Keep this window open while you use it; close it to stop.
uv run --frozen --no-dev --extra puzzles --python 3.13 python -m blunder_lab gui %*
if errorlevel 1 goto failed
exit /b 0

:missing
echo Some files are missing here. Right-click the downloaded ZIP, choose Extract All, then start Blunder Lab from the new folder.
goto stop

:nouv
echo Could not install uv. Check your internet connection, then start Blunder Lab again.
goto stop

:failed
echo.
echo Blunder Lab stopped because of a problem (see the message above).
echo If this is the first start, check your internet connection and try again.

:stop
echo.
pause
exit /b 1
