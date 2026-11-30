@echo off
setlocal
cd /d "%~dp0"

rem Prefer an existing project environment, then Python on PATH or its launcher.
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" "start_simulation.py" %*
) else (
    where python >nul 2>&1
    if errorlevel 1 (
        py -3 "start_simulation.py" %*
    ) else (
        python "start_simulation.py" %*
    )
)

set "simulation_exit=%errorlevel%"
if not "%simulation_exit%"=="0" pause
exit /b %simulation_exit%
