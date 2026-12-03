@echo off
setlocal
rem MKT-004 daily hot-search collection (weibo AJAX JSON + douyin public JSON, zero-cost crawler).
rem Called by Windows scheduled task MKT004_HotSearchDaily at 09:30 daily.
rem Log appends to logs\hotsearch_daily.log. ASCII-only comments: cmd parses this file in ANSI codepage.
rem Fallback rule: see MKT-004 TASK.md 9.4 - paid Qovia fallback is manual-only, never called here.
set "PY=%~dp0..\..\Scripts\python.exe"
set "PROJ=%~dp0.."
if not exist "%PROJ%\logs" mkdir "%PROJ%\logs"
"%PY%" -B "%~dp0collect_auto_hotsearch.py" --run-kind scheduled %* >> "%PROJ%\logs\hotsearch_daily.log" 2>&1
endlocal
