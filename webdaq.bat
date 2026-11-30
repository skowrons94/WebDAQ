@echo off
rem WebDAQ on Windows: the same commands as scripts\standalone.py.
rem
rem   webdaq setup                        once: environment, modules, pages
rem   webdaq serve C:\experiments\test --test
rem   webdaq users add <name>
rem   webdaq check
rem
rem Needs Python 3.10 or later (python.org; tick "Add python.exe to PATH").
setlocal
set "HERE=%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
    py -3 "%HERE%scripts\standalone.py" %*
) else (
    where python >nul 2>nul
    if errorlevel 1 (
        echo Python is not installed, or not on the PATH. Install it from https://www.python.org/downloads/
        echo and tick "Add python.exe to PATH" in its installer.
        exit /b 1
    )
    python "%HERE%scripts\standalone.py" %*
)
exit /b %errorlevel%
