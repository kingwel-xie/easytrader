@echo off
rem Start easytrader server with the project's venv.
rem The venv is not tracked by git; create it once with:
rem   python -m venv venv
rem   venv\Scripts\python.exe -m pip install -r requirements.txt
rem   venv\Scripts\python.exe -m pip install -e .
rem Note: numpy must be <2 (pandas 2.0.3 is incompatible with numpy 2.x).
setlocal
cd /d "%~dp0"

if not exist "%~dp0venv\Scripts\python.exe" (
    echo [ERROR] venv not found: %~dp0venv
    echo Please create it first:
    echo     python -m venv venv
    echo     venv\Scripts\python.exe -m pip install -r requirements.txt
    echo     venv\Scripts\python.exe -m pip install -e .
    exit /b 1
)

"%~dp0venv\Scripts\python.exe" "%~dp0server.py"
endlocal
