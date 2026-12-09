# 启动 DeepSeek Search / Fetch 内网 FastAPI 服务（uvicorn）。
#
# 用法：
#   powershell -ExecutionPolicy Bypass -File scripts/start_deepseek_search.ps1
#   powershell -ExecutionPolicy Bypass -File scripts/start_deepseek_search.ps1 -Foreground
#
# 环境变量：
#   DEEPSEEK_API_KEY   必填；未设置时回退读取 .env 的 DASHSCOPE_API_KEY
#                      （项目约定该变量存放 DeepSeek 凭证，只发往 api.deepseek.com）。
#   INTERNAL_TOKEN     必填；未设置时回退读取 .env 的 DEEPSEEK_SEARCH_TOKEN。
#   DEEPSEEK_SEARCH_PORT  可选，默认 8000。
#
# 说明：服务代码按 temp/deepseek-fastapi_search.py 原样部署；本脚本只负责注入
# 环境变量、检查端口和拉起 uvicorn，不改接口。

param(
    [switch]$Foreground,
    [int]$Port = 0
)

$ErrorActionPreference = 'Stop'
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Root = Split-Path -Parent $ScriptDir
$ServiceDir = Join-Path $Root 'scripts\deepseek_search_service'
$LogDir = Join-Path $Root 'logs'

if (-not (Test-Path -LiteralPath $ServiceDir)) {
    throw "未找到服务目录：$ServiceDir"
}
if (-not (Test-Path -LiteralPath $LogDir)) {
    New-Item -ItemType Directory -Path $LogDir | Out-Null
}

# 读取 .env（只补充尚未设置的变量，不覆盖外部显式传入的值；不打印值）。
$envFile = Join-Path $Root '.env'
if (Test-Path -LiteralPath $envFile) {
    Get-Content -LiteralPath $envFile -Encoding UTF8 | ForEach-Object {
        $line = $_.Trim()
        if (-not $line -or $line.StartsWith('#') -or $line -notmatch '=') { return }
        $key, $value = $line.Split('=', 2)
        $key = $key.Trim()
        $value = $value.Trim().Trim('"').Trim("'")
        if ($key -and -not (Test-Path "Env:\$key")) {
            Set-Item -Path "Env:\$key" -Value $value
        }
    }
}

if (-not $env:DEEPSEEK_API_KEY -and $env:DASHSCOPE_API_KEY) {
    $env:DEEPSEEK_API_KEY = $env:DASHSCOPE_API_KEY
}
if (-not $env:INTERNAL_TOKEN -and $env:DEEPSEEK_SEARCH_TOKEN) {
    $env:INTERNAL_TOKEN = $env:DEEPSEEK_SEARCH_TOKEN
}
if (-not $env:DEEPSEEK_API_KEY) {
    throw '缺少 DEEPSEEK_API_KEY（或 .env 的 DASHSCOPE_API_KEY）。'
}
if (-not $env:INTERNAL_TOKEN) {
    throw '缺少 INTERNAL_TOKEN（或 .env 的 DEEPSEEK_SEARCH_TOKEN）。'
}

if ($Port -le 0) {
    if ($env:DEEPSEEK_SEARCH_PORT) { $Port = [int]$env:DEEPSEEK_SEARCH_PORT } else { $Port = 8000 }
}

$python = Join-Path (Split-Path -Parent $Root) 'Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    $python = (Get-Command python -ErrorAction Stop).Source
}

# 端口已健康则直接复用，避免重复拉起。
try {
    $health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 3
    if ($health.status -eq 'ok') {
        Write-Output "DeepSeek Search 已在 127.0.0.1:$Port 运行。"
        exit 0
    }
} catch {
    # 未运行，继续启动。
}

$outLog = Join-Path $LogDir 'deepseek_search.out.log'
$errLog = Join-Path $LogDir 'deepseek_search.err.log'
$launcher = Join-Path $ServiceDir 'run_service.py'

if ($Foreground) {
    Set-Location -LiteralPath $LogDir
    & $python $launcher
    exit $LASTEXITCODE
}

# 后台启动：走 WMI 独立进程，避免启动它的 shell/沙箱回收子进程。
# run_service.py 自己读取 .env 并注入 DEEPSEEK_API_KEY / INTERNAL_TOKEN。
$commandLine = '"' + $python + '" -u "' + $launcher + '"'
$result = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
    CommandLine = $commandLine
    CurrentDirectory = $LogDir
}
if ($result.ReturnValue -ne 0) {
    throw "WMI 启动失败：ReturnValue=$($result.ReturnValue)"
}
Write-Output "已启动 DeepSeek Search：pid=$($result.ProcessId) port=$Port"
Write-Output "日志：$outLog / $errLog"


