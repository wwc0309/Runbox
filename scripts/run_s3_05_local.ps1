<#
.SYNOPSIS
由用户在非高峰时段于本机授权运行 S3-05 真实主任务一。
.DESCRIPTION
CLI 先检查 PaidCallGate，再解析用户已在本机配置的秘密文件参数。
不硬编码、不打印秘密值或私有位置；执行时禁止开启 PowerShell 跟踪。
.PARAMETER Workspace
新的任务输出目录；本次任务的私有运行状态也保存在该目录内。
.PARAMETER ModelId
阶段二已通过真实协议验收的显式模型标识。
#>
param([Parameter(Mandatory=$true)][string]$Workspace,
      [string]$ModelId = "deepseek-flash")
$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$pythonExe = Join-Path $projectRoot ".venv/Scripts/python.exe"
$env:PYTHONPATH = Join-Path $projectRoot "src"
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:LANGSMITH_TRACING = "false"
$env:LANGCHAIN_TRACING_V2 = "false"
Push-Location -LiteralPath $projectRoot
try {
    & $pythonExe -B -X utf8 -m runbox.cli analyze-live --workspace $Workspace --model-id $ModelId
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
