@echo off
cd /d "%~dp0"
setlocal
set "PYEXE=python"
if exist ".venv\Scripts\python.exe" set "PYEXE=.venv\Scripts\python.exe"
"%PYEXE%" -c "import sys,numpy; assert sys.version_info >= (3,10), 'Python 3.10+ required'"
if errorlevel 1 (
  echo Need existing Python 3.10+ with NumPy available. No software was installed.
  pause
  exit /b 1
)
set "PYTHONUTF8=1"
if not defined VAIDH_PROVIDER set "VAIDH_PROVIDER=offline"
echo Open http://127.0.0.1:8000 in your browser. Use Ctrl+C to stop.
"%PYEXE%" app.py
pause
