@echo off
rem Starts the PoS tool with the installed Python (no virtual environment:
rem company policies often block python.exe copied into user folders).
rem Missing packages are installed into the user profile (pip --user).
setlocal
cd /d "%~dp0"

rem One quick check (no package is loaded, only looked up): Python version, packages, pythonw.
set "CHECK=import sys, struct, os, importlib.util as u; ok = sys.version_info >= (3, 9) and struct.calcsize('P') == 8; miss = [m for m in ('PySide6', 'openpyxl', 'pyxlsb', 'lxml', 'pandas', 'python_calamine') if u.find_spec(m) is None]; w = os.path.join(os.path.dirname(sys.executable), 'pythonw.exe'); print('OK' if ok else 'BADPY', 'MISSING' if miss else 'READY', w if os.path.exists(w) else '-')"
set "PY="
set "STATE="
for /f "tokens=1,2,* delims= " %%a in ('py -3 -c "%CHECK%" 2^>nul') do (set "PY=py -3" & set "STATE=%%a %%b" & set "PYW=%%c")
if not defined PY for /f "tokens=1,2,* delims= " %%a in ('python -c "%CHECK%" 2^>nul') do (set "PY=python" & set "STATE=%%a %%b" & set "PYW=%%c")
if not defined PY goto :no_python
if "%STATE:~0,5%"=="BADPY" (
    %PY% -c "import sys, struct; print('Python', sys.version.split()[0], struct.calcsize('P') * 8, 'bit:', sys.executable)"
    goto :bad_python
)
if "%PYW%"=="-" set "PYW="

if "%STATE%"=="OK MISSING" (
    echo Installing packages into the user profile, this takes a few minutes...
    %PY% -m pip install --user -r requirements.txt
    if errorlevel 1 goto :pip_failed
    %PY% -c "import PySide6, openpyxl, pyxlsb, lxml, pandas, python_calamine"
    if errorlevel 1 goto :import_failed
)

rem Without a console window: pythonw next to python.exe; the console closes right away.
rem "run_pos_tool.bat console" keeps the console (start-up messages, for troubleshooting).
if /i "%~1"=="console" goto :console
if defined PYW (
    start "" "%PYW%" -m pos_tool %*
    exit /b 0
)

:console
if /i "%~1"=="console" (%PY% -m pos_tool) else (%PY% -m pos_tool %*)
if errorlevel 1 (
    echo.
    echo The application ended with an error. Details are above and in pos_tool_error.log.
    pause
)
exit /b

:no_python
echo.
echo Python could not be started. Either it is not installed or it is blocked by a company policy.
echo Install 64-bit Python 3.10 or newer (python.org, or ask IT to install it into Program Files)
echo and run this file again.
pause
exit /b 1

:bad_python
echo.
echo PoS tool needs 64-bit Python 3.9 or newer - the Python found is shown above.
pause
exit /b 1

:pip_failed
echo.
echo Package installation failed - see the messages above.
echo In a company network pip may need a proxy, e.g.:
echo     py -3 -m pip install --user --proxy http://proxy:port -r requirements.txt
pause
exit /b 1

:import_failed
echo.
echo The packages were installed but cannot be loaded - see the error above.
echo A company policy may block libraries in the user profile; ask IT to allow Python packages.
pause
exit /b 1
