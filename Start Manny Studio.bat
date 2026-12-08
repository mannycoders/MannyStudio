@echo off
cd /d "%~dp0"
".venv\Scripts\python.exe" -m manny_studio.launcher stop >nul 2>&1
for /L %%i in (1,1,15) do (
    netstat -ano | findstr /R /C:"127\.0\.0\.1:8000 .*LISTENING" >nul 2>&1
    if errorlevel 1 goto :start
    timeout /t 1 /nobreak >nul
)
:start
".venv\Scripts\python.exe" -m manny_studio.launcher start
if errorlevel 1 pause
