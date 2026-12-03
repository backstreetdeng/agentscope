@echo off
setlocal
chcp 65001 >nul
rem Manual launcher for the port-7860 web agent (no scheduler, no watchdog).
rem Run this file whenever you need to bring 7860 back up. It is safe to run
rem repeatedly: it exits immediately when 7860 is already listening.
rem The service is started with pythonw.exe (background, no console), so closing
rem the terminal window afterwards does not stop it.

set "ROOT=E:\AI\data\envs\helloagent\myproject"
set "PYW=E:\AI\data\envs\helloagent\Scripts\pythonw.exe"
set "LOG=%ROOT%\logs\agent-7860.out.log"

netstat -ano -p TCP | findstr /C:":7860" | findstr /C:"LISTENING" >nul 2>&1
if not errorlevel 1 (
    echo 7860 is already listening, nothing to do.
    exit /b 0
)

if not exist "%PYW%" (
    echo pythonw.exe not found: %PYW%
    exit /b 2
)
if not exist "%ROOT%\app.py" (
    echo app.py not found: %ROOT%\app.py
    exit /b 3
)

if not exist "%ROOT%\logs" mkdir "%ROOT%\logs"
set "PYTHONUTF8=1"
set "AGENT_SERVER_NAME=0.0.0.0"
cd /d "%ROOT%"
start "" /b "%PYW%" -u app.py >> "%LOG%" 2>&1
echo Starting 7860 agent in background. Log: %LOG%
exit /b 0
