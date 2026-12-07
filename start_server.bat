@echo off
REM Start the LLM Web Bridge server.
REM   start_server.bat           -> uses the mode saved in server\config.json (default: manual)
REM   start_server.bat --auto    -> automatic execution
REM   start_server.bat --manual  -> approve each change
cd /d "%~dp0"
where py >nul 2>nul && (py -3 server\bridge_server.py %*) || (python server\bridge_server.py %*)
pause
