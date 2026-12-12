@echo off
REM Fortnite Crew local app - double-click to run on Windows.
REM Installs the one dependency (requests), then opens the app.
cd /d %~dp0
py -m pip install --quiet requests
py local_app.py
pause
