# 注意：本文件必须保存为「UTF-8 with BOM」。
# Windows PowerShell 5.1 在没有 BOM 时会按 GBK 解析，中文注释和字符串会变成乱码，
# 直接把引号配对搞坏，报「字符串缺少终止符 / 缺少右 }」。改动后请勿用无 BOM 的 UTF-8 覆盖。
param([switch]$SkipSocial)

$ErrorActionPreference = 'Continue'

$socialPort = 8765
$webPort = 7860
$provinceApiPort = 8808
$mcpRoot = 'D:\work\workspace\workbuddy\media\media-comment-monitor'
$webRoot = 'E:\AI\data\envs\helloagent\myproject'
$webPython = 'E:\AI\data\envs\helloagent\Scripts\python.exe'
$provinceApiScript = Join-Path $webRoot 'forecast-engine\api\province_forecast.py'
$provinceApiLog = Join-Path $webRoot 'logs\province-api-8808.log'
$provinceApiErr = Join-Path $webRoot 'logs\province-api-8808.err.log'
$provinceApiWatcher = Join-Path $PSScriptRoot 'watch_province_api.ps1'

function Get-Listener([int]$Port) {
    $list = Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |
            Where-Object { $_.LocalPort -eq $Port }
    if ($list) { return @($list)[0] }
    return $null
}

function Wait-Listener([int]$Port, [int]$Seconds) {
    $loops = $Seconds * 2
    for ($i = 0; $i -lt $loops; $i++) {
        $hit = Get-Listener $Port
        if ($hit) { return $hit }
        Start-Sleep -Milliseconds 500
    }
    return $null
}

function Test-Health([int]$Port) {
    try {
        $probe = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/health" -UseBasicParsing -TimeoutSec 2
        return ($probe.StatusCode -eq 200)
    }
    catch {
        return $false
    }
}

# 回收端口上的旧实例：只对 Python 进程下手；非 Python 占用则跳过，避免误杀。
function Stop-Listener([int]$Port, [string]$Label) {
    $hit = Get-Listener $Port
    if (-not $hit) { return $true }
    $proc = Get-Process -Id $hit.OwningProcess -ErrorAction SilentlyContinue
    if (-not $proc -or $proc.ProcessName -notmatch '^python') {
        Write-Host ("{0} 端口被非 Python 进程占用（PID={1}），跳过重启" -f $Label, $hit.OwningProcess)
        return $false
    }
    Write-Host ("{0} 停止旧实例 PID={1}" -f $Label, $hit.OwningProcess)
    Stop-Process -Id $hit.OwningProcess -Force -ErrorAction SilentlyContinue
    for ($i = 0; $i -lt 25; $i++) {
        Start-Sleep -Milliseconds 200
        if (-not (Get-Listener $Port)) { return $true }
    }
    return $false
}

# ── 1. 先确保「社媒口碑数据底座」的 MCP 服务在线（端口 8765）───────────────
# 统一走 scripts\start_social_mcp.ps1（与桌面启动器同一入口，幂等、无 cmd 依赖）。
if (-not $SkipSocial) {
    $starter = Join-Path $PSScriptRoot 'start_social_mcp.ps1'
    if (Test-Path -LiteralPath $starter) {
        Write-Host '[1/3] 重启社媒 MCP（端口 8765）...'
        # 必须先停旧进程：start_mcp_http.ps1 是幂等启动器（端口已监听直接 exit 0），
        # 不先杀的话 8765 永远不会加载新代码（2026-11-19 实测踩坑）。
        $oldMcp = Get-Listener $socialPort
        if ($oldMcp) {
            Write-Host ("[1/3] 停止旧的社媒 MCP PID=" + $oldMcp.OwningProcess)
            Stop-Process -Id $oldMcp.OwningProcess -Force -ErrorAction SilentlyContinue
            Start-Sleep -Milliseconds 1500
        }
        & $starter -TimeoutSeconds 60
        if ($LASTEXITCODE -ne 0) {
            Write-Host '[1/3] 社媒 MCP 未就绪（不影响 7860 启动），日志：'
            Write-Host "      $mcpRoot\logs\mcp-http.err.log"
        }
    } else {
        Write-Host '[1/3] 未找到 scripts\start_social_mcp.ps1，跳过（不影响主服务）'
    }
} else {
    Write-Host "[1/3] 已按 -SkipSocial 跳过社媒 MCP"
}

# ── 2. 重启 7860 Web 服务 ────────────────────────────────────────────────
$old = Get-Listener $webPort
if ($old) {
    Write-Host ("[2/3] 停止旧的 Web 服务 PID=" + $old.OwningProcess)
    Stop-Process -Id $old.OwningProcess -Force -ErrorAction SilentlyContinue
    Start-Sleep -Milliseconds 1500
}

if (-not (Test-Path -LiteralPath $webPython)) {
    Write-Host "[2/3] 失败：找不到 Python $webPython"
    exit 1
}

$env:PYTHONUTF8 = '1'
$env:AGENT_SERVER_NAME = '0.0.0.0'
Start-Process -FilePath $webPython -ArgumentList @('-u', (Join-Path $webRoot 'app.py')) `
              -WorkingDirectory $webRoot -WindowStyle Hidden | Out-Null
Write-Host "[2/3] Web 服务已拉起，等待端口就绪（首次导入约需 30-60 秒）..."

$ready = Wait-Listener $webPort 120
if (-not $ready) {
    Write-Host "[2/3] 失败：120 秒内 $webPort 未监听，请手动运行 $webPython -u $webRoot\app.py 查看报错"
    exit 1
}
Write-Host ("[2/3] Web 服务已就绪，PID=" + $ready.OwningProcess + "  http://127.0.0.1:$webPort/")

# ── 3. 分省预测 API（8808）──────────────────────────────────────────────
# 桌面「AI智能体重启.cmd」只调用本脚本，所以 8808 必须在这里拉起。
# 顺序：先回收旧实例（避免旧进程占端口用旧代码），再拉起，再轮询 /health。
# 任何失败只告警，不阻断 7860 / 8765。
$provincePid = 0
if (-not (Stop-Listener $provinceApiPort '分省预测 API 8808：')) {
    Write-Host '[3/3] 8808 端口仍被占用，跳过拉起（不影响 7860/8765）'
} elseif (-not (Test-Path -LiteralPath $provinceApiScript)) {
    Write-Host "[3/3] 未找到分省预测入口 $provinceApiScript，跳过"
} else {
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $provinceApiLog) | Out-Null
    Start-Process -FilePath $webPython `
        -ArgumentList @('-u', $provinceApiScript, '--port', "$provinceApiPort") `
        -WorkingDirectory $webRoot -WindowStyle Hidden `
        -RedirectStandardOutput $provinceApiLog -RedirectStandardError $provinceApiErr | Out-Null
    Write-Host '[3/3] 分省预测 API 已拉起，等待 /health（最多 30 秒）...'

    $apiReady = $false
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep -Milliseconds 500
        if (Test-Health $provinceApiPort) { $apiReady = $true; break }
    }

    if ($apiReady) {
        $apiListener = Get-Listener $provinceApiPort
        if ($apiListener) { $provincePid = [int]$apiListener.OwningProcess }
        Write-Host ("[3/3] 分省预测 API 已就绪，PID=" + $provincePid + "  http://127.0.0.1:$provinceApiPort/health")
        # 主服务退出后由 watcher 回收本脚本拉起的 8808；带上启动时间，避免 PID 复用误杀。
        if ($provincePid -gt 0 -and $ready -and (Test-Path -LiteralPath $provinceApiWatcher)) {
            $apiStartTicks = 0
            $apiProc = Get-Process -Id $provincePid -ErrorAction SilentlyContinue
            if ($apiProc) { $apiStartTicks = $apiProc.StartTime.Ticks }
            Start-Process -FilePath 'powershell.exe' `
                -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $provinceApiWatcher,
                    '-MainPid', "$($ready.OwningProcess)", '-ApiPid', "$provincePid",
                    '-ApiPort', "$provinceApiPort", '-ApiStartTicks', "$apiStartTicks") `
                -WindowStyle Hidden | Out-Null
        }
    } else {
        Write-Host "[3/3] 警告：30 秒内 /health 未就绪，不阻断 7860/8765；错误日志：$provinceApiErr"
        # 拉起来但不健康的实例直接回收，避免占着端口却不可用。
        $apiListener = Get-Listener $provinceApiPort
        if ($apiListener) {
            Stop-Process -Id $apiListener.OwningProcess -Force -ErrorAction SilentlyContinue
        }
    }
}

# ── 4. 收尾状态 ──────────────────────────────────────────────────────────
$s = Get-Listener $socialPort
$w = Get-Listener $webPort
$a = Get-Listener $provinceApiPort
Write-Host ""
if ($s) { Write-Host ("  社媒数据底座 8765: UP  (PID=" + $s.OwningProcess + ")") } else { Write-Host "  社媒数据底座 8765: DOWN" }
if ($w) { Write-Host ("  网页智能体   7860: UP  (PID=" + $w.OwningProcess + ")") } else { Write-Host "  网页智能体   7860: DOWN" }
if ($a) {
    $healthText = 'health FAIL'
    if (Test-Health $provinceApiPort) { $healthText = 'health OK' }
    Write-Host ("  分省预测API  8808: UP  (PID=" + $a.OwningProcess + ", " + $healthText + ")")
} else {
    Write-Host "  分省预测API  8808: DOWN"
}
Write-Host "  刷新 http://127.0.0.1:$webPort/#plugins 查看第 5 张数据底座卡片"
