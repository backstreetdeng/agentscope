# 确保社媒数据底座（MCP HTTP，端口 8765）处于运行状态。
#
# 本文件必须保存为 UTF-8 with BOM（Windows PowerShell 5.1 读无 BOM 的 .ps1 会按 GBK 解析，中文会崩语法）。
#
# 定位：桌面启动器 AI智能体.cmd 与 scripts/start_agent.ps1 共用这一个入口，
#       避免把 media-comment-monitor 的路径散落多处。
#
# 设计约束：
#   - 幂等：已在运行则立刻返回，不重复启动（可安全重复调用）。
#   - 不阻断主流程：默认启动失败只告警、返回 0，7860 仍应正常启动。
#     传 -Strict 才把失败退出码透出去。
#   - 真正的启动逻辑在 media-comment-monitor/scripts/start_mcp_http.ps1，本文件只做转发。

param(
    [int]$TimeoutSeconds = 60,
    [switch]$Quiet,
    [switch]$Strict
)

$ErrorActionPreference = 'Continue'

$SocialScript = 'D:\work\workspace\workbuddy\media\media-comment-monitor\scripts\start_mcp_http.ps1'

function Write-Note {
    param([string]$Message)
    if (-not $Quiet) { Write-Host $Message }
}

if (-not (Test-Path -LiteralPath $SocialScript)) {
    Write-Host ('警告：找不到社媒 MCP 启动脚本，8765 本次未启动：' + $SocialScript)
    if ($Strict) { exit 3 }
    exit 0
}

$forward = @(
    '-NoProfile',
    '-ExecutionPolicy', 'Bypass',
    '-File', $SocialScript,
    '-TimeoutSeconds', $TimeoutSeconds
)
if ($Quiet) { $forward += '-Quiet' }

& powershell.exe @forward
$code = $LASTEXITCODE

if ($code -ne 0) {
    Write-Host ('警告：社媒 MCP（8765）未就绪，退出码 ' + $code + '。')
    Write-Host '      影响范围：插件页「社媒口碑数据底座」显示不可用、技能页第 6 张卡生成时提示连接失败。'
    Write-Host '      其余数据底座与技能不受影响；7860 会照常启动。'
    if ($Strict) { exit $code }
    exit 0
}

Write-Note '社媒 MCP（8765）已就绪。'
exit 0
