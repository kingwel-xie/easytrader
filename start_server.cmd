@echo off
rem Start easytrader server with the project's venv.
rem The global Python has numpy 2.x, which is binary-incompatible with pandas 1.2.4.
setlocal
cd /d "%~dp0"
"%~dp0venv\Scripts\python.exe" "%~dp0server.py"
endlocal
