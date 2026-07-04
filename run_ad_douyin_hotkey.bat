@echo off
setlocal
cd /d "%~dp0"

where py >nul 2>nul
if %errorlevel%==0 (
  py -3 ad_douyin_hotkey.py %*
  goto done
)

where python >nul 2>nul
if %errorlevel%==0 (
  python ad_douyin_hotkey.py %*
  goto done
)

where python3 >nul 2>nul
if %errorlevel%==0 (
  python3 ad_douyin_hotkey.py %*
  goto done
)

echo Python 3 was not found. Install it from https://www.python.org/downloads/windows/

:done
pause
