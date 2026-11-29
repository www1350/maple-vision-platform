@echo off
setlocal
py -3.12 "%~dp0install.py"
set "MAPLE_PREVIEW_EXIT=%ERRORLEVEL%"
if not "%MAPLE_PREVIEW_EXIT%"=="0" pause
exit /b %MAPLE_PREVIEW_EXIT%
