@echo off
cd /d "%~dp0"
".venv\Scripts\python.exe" -m manny_studio.launcher stop
if errorlevel 1 pause
