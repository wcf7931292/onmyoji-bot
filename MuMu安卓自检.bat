@echo off
setlocal
set "ONMYOJI_CLIENT=mumu"
cd /d "%~dp0"
call "%~dp0find_python.bat"
if not defined PY (
    echo No Python 3.10+ with Tk, numpy and Pillow 9.1+ found.
    echo Check requirements.txt
    pause
    exit /b 1
)

"%PY%" -B "%~dp0tools\check_client.py"
pause
