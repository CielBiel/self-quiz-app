@echo off
rem Quiz app launcher: listen on LAN so a phone on the same Wi-Fi can reach it.
rem Double-click to start; stop by closing this window or pressing Ctrl+C.
cd /d %~dp0
echo Starting quiz app on 0.0.0.0:8000 (LAN accessible)...
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
pause
