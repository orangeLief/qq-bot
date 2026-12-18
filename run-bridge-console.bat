@echo off
chcp 65001 >nul
title QQ bot
cd /d "%~dp0"
:loop
echo.
echo ==== QQ bot bridge %DATE% %TIME% ====
py -3 -u bridge.py
echo.
echo [bridge exited, restart in 5s]
timeout /t 5 /nobreak >nul
goto loop
