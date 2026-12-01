@echo off
rem WebDAQ on Windows: the same commands as scripts\standalone.py.
rem
rem   webdaq setup                        once: environment, modules, pages
rem   webdaq serve C:\experiments\test --test
rem   webdaq serve C:\experiments\demo --demo     try it without hardware (demo mode)
rem   webdaq users add <name>
rem   webdaq check
rem   webdaq stop                         stop the server cleanly (closes the run)
rem   webdaq service install C:\experiments\run1    the service: it starts with Windows and is
rem                                       started again if it fails (as administrator)
rem   webdaq service start                (also: stop, restart, status, logs, uninstall)
rem
rem "serve" keeps the server running for as long as its window is open; the
rem service is how a DAQ computer runs it.
rem
rem Needs Python 3.10 or later (python.org; tick "Add python.exe to PATH").
rem "where python" is not enough to tell: Windows ships a placeholder of that
rem name that only opens the Store. So each candidate is asked to run.
setlocal
set "HERE=%~dp0"
rem A release unpacked from its archive carries its own Python: nothing to install.
if exist "%HERE%python\python.exe" (
    "%HERE%python\python.exe" -X utf8 "%HERE%scripts\standalone.py" %*
    exit /b
)
py -3 -c "import sys" >nul 2>nul
if not errorlevel 1 (
    py -3 "%HERE%scripts\standalone.py" %*
    exit /b
)
python -c "import sys" >nul 2>nul
if not errorlevel 1 (
    python "%HERE%scripts\standalone.py" %*
    exit /b
)
echo Python is not installed, or not on the PATH.
echo Install Python 3.10 or later from https://www.python.org/downloads/
echo and tick "Add python.exe to PATH" in its installer, then run this again.
exit /b 1
