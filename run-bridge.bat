@echo off
cd /d "%~dp0"
:loop
py -3 -u bridge.py >> bridge.log 2>&1
echo [%date% %time%] bridge exited rc=%errorlevel%, restart in 5s >> bridge.log
timeout /t 5 /nobreak >nul
goto loop
