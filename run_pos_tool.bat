@echo off
rem Starts the PoS tool with the installed Python (no virtual environment:
rem company policies often block python.exe copied into user folders).
rem Missing packages are installed into the user profile (pip --user).
setlocal
cd /d "%~dp0"

set "PY="
py -3 -c "import sys" >nul 2>&1
if not errorlevel 1 set "PY=py -3"
if not defined PY (
    python -c "import sys" >nul 2>&1
    if not errorlevel 1 set "PY=python"
)
if not defined PY goto :no_python

%PY% -c "import sys, struct; print('Python', sys.version.split()[0], struct.calcsize('P') * 8, 'bit:', sys.executable); sys.exit(0 if sys.version_info >= (3, 9) and struct.calcsize('P') == 8 else 1)"
if errorlevel 1 goto :bad_python

%PY% -c "import PySide6, openpyxl, pyxlsb, lxml, pandas, python_calamine" >nul 2>&1
if errorlevel 1 (
    echo Installing packages into the user profile, this takes a few minutes...
    %PY% -m pip install --user -r requirements.txt
    if errorlevel 1 goto :pip_failed
    %PY% -c "import PySide6, openpyxl, pyxlsb, lxml, pandas, python_calamine"
    if errorlevel 1 goto :import_failed
)

%PY% -m pos_tool %*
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
