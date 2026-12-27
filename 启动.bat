@echo off
setlocal
cd /d "%~dp0"
call "%~dp0find_python.bat"
if not defined PY (
    echo No Python 3.10+ with Tk, numpy and Pillow 9.1+ found.
    echo Check requirements.txt
    if /i not "%~1"=="launcher" pause
    exit /b 1
)

if /i "%~2"=="check" (
    "%PY%" -B "%~dp0tools\check_switch.py"
    exit /b
)
start "" "%PYW%" "%~dp0gui.py"
exit /b %errorlevel%
