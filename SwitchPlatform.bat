@echo off
rem UE Platform Switcher - Windows launcher. Double-click it, or run it from a terminal.
setlocal
set "SCRIPT=%~dp0SwitchPlatform.py"
set "RC=1"

rem Use an installed Python 3 if there is one.
py -3 -c "" >nul 2>&1
if not errorlevel 1 goto :use_py
python -c "import sys; sys.exit(sys.version_info[0] != 3)" >nul 2>&1
if not errorlevel 1 goto :use_python

rem Otherwise use the Python that ships with Unreal Engine.
set "UEPY="
for /d %%E in ("%ProgramFiles%\Epic Games\UE_*") do if exist "%%E\Engine\Binaries\ThirdParty\Python3\Win64\python.exe" set "UEPY=%%E\Engine\Binaries\ThirdParty\Python3\Win64\python.exe"
if defined UEPY goto :use_uepy

echo Python 3 was not found.
echo Install it from https://www.python.org/downloads/ and run this again.
goto :finish

:use_py
py -3 "%SCRIPT%" %*
set "RC=%errorlevel%"
goto :finish

:use_python
python "%SCRIPT%" %*
set "RC=%errorlevel%"
goto :finish

:use_uepy
"%UEPY%" "%SCRIPT%" %*
set "RC=%errorlevel%"
goto :finish

:finish
rem Keep the window open when started with a double-click (no arguments).
if "%~1"=="" pause
exit /b %RC%
