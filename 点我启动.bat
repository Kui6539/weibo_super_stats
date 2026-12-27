@echo off
setlocal
cd /d "%~dp0"

if not exist "app.py" (
  echo [ERROR] app.py was not found. Please put this script in the project root.
  goto :error
)

if not exist "requirements.txt" (
  echo [ERROR] requirements.txt was not found. Please check the project files.
  goto :error
)

if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -c "import sys, pip; sys.exit(sys.version_info < (3,10))" >nul 2>nul
  if not errorlevel 1 goto :ready
)

set "PYEXE="

where py >nul 2>nul
if not errorlevel 1 (
  py -3 -c "import sys; sys.exit(sys.version_info < (3,10))" >nul 2>nul
  if not errorlevel 1 set "PYEXE=py -3"
)

if not defined PYEXE (
  where python >nul 2>nul
  if not errorlevel 1 (
    python -c "import sys; sys.exit(sys.version_info < (3,10))" >nul 2>nul
    if not errorlevel 1 set "PYEXE=python"
  )
)

if not defined PYEXE (
  echo [ERROR] Python 3.10+ was not found.
  echo Please install Python 3.10+ first, and tick "Add python.exe to PATH" during installation.
  echo Download: https://www.python.org/downloads/
  goto :error
)

echo Preparing Python environment...
%PYEXE% -m venv .venv
if errorlevel 1 goto :error

:ready
echo Checking dependencies...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --quiet -r requirements.txt
if errorlevel 1 goto :error

echo Starting Weibo Super Topic Reports...
echo.
echo Backend logs will appear in this window. Press Ctrl+C to stop.
echo.
".venv\Scripts\python.exe" app.py %*
if errorlevel 1 goto :error

goto :end

:error
echo.
echo Run failed. Please keep this window and send the error text above to the maintainer.
pause
exit /b 1

:end
echo.
echo App exited.
pause
exit /b 0
