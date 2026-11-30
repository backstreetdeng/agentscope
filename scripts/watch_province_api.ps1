# 主服务（7860）退出后回收由 restart_7860.ps1 拉起的 8808 分省预测 API。
# 只回收「端口仍由记录的 ApiPid 持有、且进程启动时间一致」的实例：
# 重启时新实例可能复用同一 PID，用启动时间兜底，避免两个入口互相抢同一个端口。
param(
    [Parameter(Mandatory = $true)][int]$MainPid,
    [Parameter(Mandatory = $true)][int]$ApiPid,
    [int]$ApiPort = 8808,
    [long]$ApiStartTicks = 0
)

$ErrorActionPreference = 'SilentlyContinue'

# 给主服务一个启动宽限期，避免启动探测瞬间的竞态。
Start-Sleep -Seconds 10

while (Get-Process -Id $MainPid -ErrorAction SilentlyContinue) {
    Start-Sleep -Seconds 5
}

$line = netstat -ano -p TCP | Select-String (":$ApiPort\s+.*LISTENING\s+(\d+)$") | Select-Object -First 1
if (-not $line) { exit 0 }
if ([int]$line.Matches[0].Groups[1].Value -ne $ApiPid) { exit 0 }

# PID 可能被系统复用：传了启动时间就必须一致才回收。
if ($ApiStartTicks -gt 0) {
    $apiProc = Get-Process -Id $ApiPid -ErrorAction SilentlyContinue
    if (-not $apiProc -or $apiProc.StartTime.Ticks -ne $ApiStartTicks) { exit 0 }
}

Stop-Process -Id $ApiPid -Force
