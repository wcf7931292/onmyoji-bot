@echo off
set "PY="
set "PYW="
if exist "%~dp0.venv\Scripts\python.exe" call :probe "%~dp0.venv\Scripts\python.exe"
if not defined PY call :probe "python.exe"
if not defined PY call :probe "py.exe" -3
if not defined PY for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do if not defined PY if exist "%%~fD\python.exe" call :probe "%%~fD\python.exe"
if not defined PY exit /b 1
for %%D in ("%PY%") do set "PYW=%%~dpDpythonw.exe"
if not exist "%PYW%" set "PYW=%PY%"
exit /b 0

:probe
for /f "delims=" %%P in ('""%~1" %~2 "%~dp0tools\python_check.py" 2>nul"') do if exist "%%P" set "PY=%%P"
exit /b
