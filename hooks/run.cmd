@echo off
rem Usage: run.cmd prompt ^| stop ^| tool. Windows counterpart of run.sh, for Codex.
rem
rem Codex runs a hook command through PowerShell on Windows (pwsh 7, else Windows PowerShell
rem 5.1), so the POSIX command line failed every time: no sh on PATH, ${CLAUDE_PLUGIN_ROOT}
rem read as an empty PowerShell variable, python3/python being Microsoft Store stubs, and ||
rem a syntax error in 5.1. Its commandWindows runs this file instead.
rem
rem Runs run.py with the first working Python 3.8+ and remembers it in the plugin's data
rem folder (python-path-win: run.sh keeps POSIX paths in python-path). The hook never fails
rem the host: run.py always exits 0, and without Python this exits 0 too.
setlocal EnableExtensions DisableDelayedExpansion
set "here=%~dp0"
set "event=%~1"
set "dir=%CLAUDE_PLUGIN_DATA%"
if not defined dir set "dir=%PLUGIN_DATA%"
if not defined dir set "dir=%USERPROFILE%\.pure-language"
set "cache=%dir%\python-path-win"
set "exe="
set "arg="
set "found="

if exist "%cache%" for /f "usebackq tokens=1,* delims=|" %%A in ("%cache%") do (
  set "exe=%%A"
  set "arg=%%B"
)
if defined exe if exist "%exe%" goto run

for /f "delims=" %%P in ('where python3 2^>nul') do call :try "%%P"
for /f "delims=" %%P in ('where python 2^>nul') do call :try "%%P"
for /f "delims=" %%P in ('where py 2^>nul') do call :try "%%P" -3
rem installs that are not on PATH (python.org, uv), newest name last in each folder
for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do call :try "%%D\python.exe"
for %%F in ("%USERPROFILE%\.local\bin\python3.*.exe" "%USERPROFILE%\.local\bin\python3.exe") do call :try "%%~F"
for /d %%D in ("C:\Python3*" "%ProgramFiles%\Python3*") do call :try "%%D\python.exe"
if not defined found goto none

if not exist "%dir%" mkdir "%dir%" >nul 2>&1
>"%cache%" echo(%exe%^|%arg%

:run
if defined arg goto run_arg
"%exe%" "%here%run.py" %event%
exit /b 0
:run_arg
"%exe%" %arg% "%here%run.py" %event%
exit /b 0

:none
rem Codex reads Stop's output as JSON
if /i "%event%"=="stop" echo {}
exit /b 0

:try
if defined found exit /b 0
if not exist "%~1" exit /b 0
"%~1" %2 -c "import sys; sys.exit(sys.version_info < (3, 8))" <nul >nul 2>&1
if errorlevel 1 exit /b 0
set "found=1"
set "exe=%~1"
set "arg=%~2"
exit /b 0
