@echo off
setlocal
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo Run Install-Maple.cmd first. Python 3.12 with Tcl/Tk is required.
  pause
  exit /b 1
)
"%~dp0.venv\Scripts\python.exe" "%~dp0start.py" workbench
set "MAPLE_PREVIEW_EXIT=%ERRORLEVEL%"
if not "%MAPLE_PREVIEW_EXIT%"=="0" pause
exit /b %MAPLE_PREVIEW_EXIT%
