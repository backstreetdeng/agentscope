@echo off
setlocal
chcp 65001 >nul
rem INTEL-001 daily workflow, called by Windows scheduled task WEKNORA_IntelDaily at 08:30.
rem Runs all enabled+due sources (recall / intel / policy / export) through collect -> clean -> ingest,
rem writes state.json + ledger.jsonl so the monitor reflects the real result.
rem PYTHONIOENCODING/PYTHONUTF8 are required: the old direct collect script crashed on GBK
rem (UnicodeEncodeError) when stdout was redirected to a log file.
set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"
set "PY=%~dp0..\..\Scripts\python.exe"
set "PROJ=%~dp0.."
set "LOG=%PROJ%\forecast-engine\temp\weknora-intel\logs\intel_workflow_daily.log"
if not exist "%PROJ%\forecast-engine\temp\weknora-intel\logs" mkdir "%PROJ%\forecast-engine\temp\weknora-intel\logs"
echo [%date% %time%] START due >> "%LOG%"
"%PY%" -B "%~dp0intel_workflow.py" due >> "%LOG%" 2>&1
set "RC=%ERRORLEVEL%"
echo [%date% %time%] END rc=%RC% >> "%LOG%"
endlocal & exit /b %RC%
