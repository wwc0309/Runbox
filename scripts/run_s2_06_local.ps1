<#
.SYNOPSIS
用户本机使用的参数化S2-06协议验收入口。
.DESCRIPTION
定位当前仓库解释器与src目录，关闭Tracing并调用runbox.cli live-check。
Python入口负责先检查非高峰门禁，再按用户显式位置加载秘密。
本脚本会触发真实付费API；R008注释整改仅编辑/离线测试，严禁运行本脚本。
.PARAMETER SecretsFile
String。用户在本机提供的秘密文件位置；默认取进程环境，缺失时取同名用户环境变量。
不硬编码、不打印或回传具体私有位置及密钥值。
.PARAMETER ModelId
String。显式已验证模型ID；参数优先，其次进程和用户级RUNBOX_MODEL_ID。
.PARAMETER ThinkingMode
String。disabled/enabled；默认disabled为阶段二基线，正式默认模式按阶段七比较。
.PARAMETER BaseUrl
String。可选官方端点覆盖；空值时不向Python入口传该覆盖项。
.OUTPUTS
结构化脱敏验收摘要及进程退出码；本脚本不负责解释模型响应或保存密钥。
.NOTES
参数、默认值、环境设置、命令与退出码均保留原样。
仅由用户在允许时段本机授权执行；注释/日志不得记录真实密钥或具体秘密位置。
#>
param(
    [string]$SecretsFile = $env:RUNBOX_SECRETS_FILE,
    [string]$ModelId = $env:RUNBOX_MODEL_ID,
    [ValidateSet("disabled", "enabled")]
    [string]$ThinkingMode = "disabled",
    [string]$BaseUrl = ""
)

$ErrorActionPreference = "Stop"
if (-not $SecretsFile) {
    $SecretsFile = [Environment]::GetEnvironmentVariable("RUNBOX_SECRETS_FILE", "User")
}
if (-not $ModelId) {
    $ModelId = [Environment]::GetEnvironmentVariable("RUNBOX_MODEL_ID", "User")
}
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PythonExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"

if (-not $SecretsFile) {
    Write-Error "Provide -SecretsFile or set RUNBOX_SECRETS_FILE in your local environment."
    exit 2
}
if (-not $ModelId) {
    Write-Error "Provide -ModelId (e.g. verified DeepSeek model ID) or set RUNBOX_MODEL_ID."
    exit 2
}

$env:PYTHONPATH = (Join-Path $RepoRoot "src")
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:LANGSMITH_TRACING = "false"
$env:LANGCHAIN_TRACING_V2 = "false"

$cliArgs = @(
    "-X", "utf8", "-m", "runbox.cli", "live-check",
    "--secrets-file", $SecretsFile,
    "--model-id", $ModelId,
    "--thinking-mode", $ThinkingMode
)
if ($BaseUrl) {
    $cliArgs += @("--base-url", $BaseUrl)
}

& $PythonExe @cliArgs
exit $LASTEXITCODE
