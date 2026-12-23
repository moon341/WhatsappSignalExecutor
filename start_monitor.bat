@echo off
REM ============================================================
REM WhatsApp / WeChat Signal Bridge - Start Monitor
REM ============================================================
REM Starts the enabled message monitor.
REM ============================================================

cd /d C:\WhatsAppSignalBot
echo Starting the configured signal monitor...
echo WhatsApp is disabled; WeChat will start if enabled in config.json.
echo.
python monitor.py
pause
