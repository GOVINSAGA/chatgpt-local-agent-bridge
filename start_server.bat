@echo off
REM Start the LLM Web Bridge server.
REM   start_server.bat           -> uses the mode saved in server\config.json (default: manual)
REM   start_server.bat --auto    -> automatic execution
REM   start_server.bat --manual  -> approve each change
REM When server\bridge_server.py changes, the server exits with code 3 and this script starts
REM it again automatically.
cd /d "%~dp0"
set "PY=python"
where py >nul 2>nul && set "PY=py -3"
:run
%PY% server\bridge_server.py %*
if "%ERRORLEVEL%"=="3" (
  echo Restarting after a code change...
  goto run
)
pause
