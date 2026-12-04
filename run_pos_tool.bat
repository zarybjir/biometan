@echo off
rem Starts the PoS tool. The first run creates a virtual environment (.venv) and installs packages.
setlocal
cd /d "%~dp0"
set "VENV=.venv"
set "PY=%VENV%\Scripts\python.exe"
set "MARKER=%VENV%\installed.ok"

if not exist "%PY%" (
    echo Creating virtual environment...
    py -3 -m venv "%VENV%" 2>nul
    if not exist "%PY%" python -m venv "%VENV%"
    if not exist "%PY%" goto :no_python
)

"%PY%" -c "import sys, struct; ok = sys.version_info >= (3, 9) and struct.calcsize('P') == 8; print('Python', sys.version.split()[0], struct.calcsize('P') * 8, 'bit'); sys.exit(0 if ok else 1)"
if errorlevel 1 goto :bad_python

if not exist "%MARKER%" (
    echo Installing packages, this takes a few minutes...
    "%PY%" -m pip install --upgrade pip
    "%PY%" -m pip install -r requirements.txt
    if errorlevel 1 goto :pip_failed
    echo ok> "%MARKER%"
)

"%PY%" -m pos_tool %*
if errorlevel 1 (
    echo.
    echo The application ended with an error. Details are above and in pos_tool_error.log.
    pause
)
exit /b

:no_python
echo.
echo Python 3 was not found. Install 64-bit Python 3.10 or newer from python.org
echo (tick "Add python.exe to PATH") and run this file again.
pause
exit /b 1

:bad_python
echo.
echo PoS tool needs 64-bit Python 3.9 or newer (PySide6 has no 32-bit packages).
echo Install 64-bit Python, delete the .venv folder and run this file again.
pause
exit /b 1

:pip_failed
echo.
echo Package installation failed - see the messages above.
echo In a company network pip may need a proxy, e.g.:
echo     .venv\Scripts\python -m pip install --proxy http://proxy:port -r requirements.txt
echo After a successful installation run this file again.
pause
exit /b 1
