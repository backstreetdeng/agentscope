@echo off
rem 每周证据抽查：T1 池为空时脚本输出 [SIGNAL] 无可抽查，日志里必须保留该行。
setlocal
set ROOT=E:\AI\data\envs\helloagent
set ENG=%ROOT%\myproject\forecast-engine
set LOG=%ENG%\temp\evidence_weekly.log
set PYTHONIOENCODING=utf-8
if not exist "%ENG%\temp" mkdir "%ENG%\temp"
echo [%date% %time%] ===== start ===== >> "%LOG%"
"%ROOT%\Scripts\python.exe" "%ENG%\events\verify_evidence.py" >> "%LOG%" 2>&1
echo [%date% %time%] exit=%ERRORLEVEL% >> "%LOG%"
endlocal
