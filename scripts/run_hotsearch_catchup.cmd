@echo off
setlocal
rem MKT-004 hot-search catch-up. Runs at logon and from start_agent: if today already has a
rem successful snapshot, do nothing; otherwise collect once (zero-cost crawler first).
rem Only if that catch-up fetch returns empty/failed does it spend one Qovia call per TASK 9.4
rem (max 1 per platform/day, 2 total/day), recorded as run_kind=qovia_fallback.
rem ASCII-only comments: cmd parses this file in ANSI codepage.
set "PY=%~dp0..\..\Scripts\python.exe"
set "PROJ=%~dp0.."
if not exist "%PROJ%\logs" mkdir "%PROJ%\logs"
"%PY%" -B "%~dp0collect_auto_hotsearch.py" --ensure-today --run-kind catch_up %* >> "%PROJ%\logs\hotsearch_catchup.log" 2>&1
endlocal
