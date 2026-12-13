@echo off
setlocal EnableExtensions DisableDelayedExpansion
title Maple Vision
set "PYTHONHOME="
set "PYTHONPATH="
set "__PYVENV_LAUNCHER__="
set "PYLAUNCHER_ALLOW_INSTALL="
set "ENTRY=%~dp0scripts\start_source.py"
if exist "%~dp0.venv\Scripts\python.exe" goto existing
python -I -c "import sys; sys.exit(sys.version_info[:2] not in ((3,12),(3,13)) or sys.maxsize < 2**32)" >nul 2>&1
if not errorlevel 1 goto host
py -3.12 -I -V >nul 2>&1
if not errorlevel 1 goto host312
py -3.13 -I -V >nul 2>&1
if not errorlevel 1 goto host313
chcp 65001 >nul
echo 请安装 64 位 Python 3.12 或 3.13，包含 py 启动器与 Tcl/Tk，然后重新双击本文件。
echo https://www.python.org/downloads/windows/
goto failed
:existing
"%~dp0.venv\Scripts\python.exe" -I -X utf8 "%ENTRY%"
goto done
:host312
py -3.12 -I -X utf8 "%ENTRY%"
goto done
:host313
py -3.13 -I -X utf8 "%ENTRY%"
goto done
:host
python -I -X utf8 "%ENTRY%"
:done
if "%ERRORLEVEL%"=="0" exit /b 0
:failed
if not "%MAPLE_SOURCE_NO_BROWSER%"=="1" pause
exit /b 1
