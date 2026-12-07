@echo off
REM Refresh the read-only backup of this project in workspace\claude-llm-bridge.
REM You only need this when the server is NOT running - the running server keeps the
REM backup in sync by itself, a few seconds after any change.
REM CREDENTIALS, server\config.json (your token), .env and .git are never copied.
cd /d "%~dp0"
set "PY=python"
where py >nul 2>nul && set "PY=py -3"
%PY% server\bridge_server.py --sync-only
pause
