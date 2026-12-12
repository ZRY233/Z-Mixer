@echo off
setlocal
pushd "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv || goto failed
)
".venv\Scripts\python.exe" -c "import numpy, sounddevice, soundfile, soxr, comtypes" >nul 2>&1
if errorlevel 1 (
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto failed
)
start "" ".venv\Scripts\pythonw.exe" "%~dp0app.py"
popd
exit /b 0

:failed
echo Could not prepare the Python environment. See the error above.
pause
popd
exit /b 1
