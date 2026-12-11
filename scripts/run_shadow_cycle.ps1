# Run the forecast shadow comparison for the fixed delivery month/horizon.
# Used by Windows Scheduled Task FORECAST_ShadowCycle; appends to logs\shadow_cycle.log.
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$python = Join-Path (Split-Path $projectRoot -Parent) 'Scripts\python.exe'
$script = Join-Path $projectRoot 'forecast-engine\experiments\2026-12-national-multifactor\backtests\stage6b_shadow_cycle.py'
$logDir = Join-Path $projectRoot 'forecast-engine\logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$log = Join-Path $logDir 'shadow_cycle.log'
& $python -B $script --month 2026-12 --horizon 1 *>> $log
exit $LASTEXITCODE
