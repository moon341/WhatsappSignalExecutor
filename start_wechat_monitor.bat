@echo off
REM ============================================================
REM WeChat Signal Bridge - Start Desktop Monitor
REM ============================================================

cd /d C:\WhatsAppSignalBot
echo Starting WeChat Desktop Signal Monitor...
echo Open WeChat, log in, and keep the app open.
echo Press Ctrl+C to stop.
echo.
python wechat_monitor.py
pause
