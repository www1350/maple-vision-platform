@echo off
setlocal
py -3.12 "%~dp0manage.py"
set "MAPLE_MANAGER_EXIT=%ERRORLEVEL%"
if not "%MAPLE_MANAGER_EXIT%"=="0" pause
exit /b %MAPLE_MANAGER_EXIT%
