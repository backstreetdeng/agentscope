@echo off
setlocal
rem Daily competitor-intel collection for the WeKnora inbox.
rem Called by Windows scheduled task WEKNORA_IntelDaily at 07:30 (after MKT-004 09:30 is unaffected).
rem 7-day overlap is intentional: dedup (URL + body hash) prevents repeats and covers a missed day.
set "PY=%~dp0..\..\Scripts\python.exe"
set "PROJ=%~dp0.."
if not exist "%PROJ%\forecast-engine\temp\weknora-intel\logs" mkdir "%PROJ%\forecast-engine\temp\weknora-intel\logs"
"%PY%" -B "%~dp0collect_weknora_intel.py" --days 7 --max-fetch 80 --run-kind scheduled >> "%PROJ%\forecast-engine\temp\weknora-intel\logs\intel_daily.log" 2>&1
endlocal
