@echo off
rem Start easytrader server with the project's venv.
rem venv 不进版本库，首次使用需先创建并安装依赖：
rem   python -m venv venv
rem   venv\Scripts\python.exe -m pip install -r requirements.txt
rem   venv\Scripts\python.exe -m pip install -e .
rem 注意 numpy 必须 <2（pandas 2.0.3 与 numpy 2.x 不兼容）。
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
