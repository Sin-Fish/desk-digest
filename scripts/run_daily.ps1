# 每天跑一次：读屏 -> 落盘 -> 生成日报 -> 发到文件传输助手
# 用法：powershell -ExecutionPolicy Bypass -File scripts\run_daily.ps1
param(
    [string]$Python = "python",
    [switch]$Send
)

$ErrorActionPreference = "Stop"
$OutputEncoding = [Text.Encoding]::UTF8
[Console]::OutputEncoding = [Text.Encoding]::UTF8

$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $root
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONPATH = Join-Path $root "src"

$log = Join-Path $root "daily\run.log"
New-Item -ItemType Directory -Path (Join-Path $root "daily") -Force | Out-Null

function Log($msg) {
    $line = "[{0}] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $msg
    Add-Content -Path $log -Value $line -Encoding UTF8
    Write-Host $line
}

try {
    Log "start"

    $raw = & $Python -m desk_digest.cli json 2>&1
    if ($LASTEXITCODE -ne 0) { throw "collect failed: $raw" }
    Log "raw: $raw"

    $md = & $Python -m desk_digest.cli markdown 2>&1
    if ($LASTEXITCODE -ne 0) { throw "markdown failed: $md" }
    Log "md: $md"

    if ($Send) {
        $sent = & $Python -m desk_digest.cli send $md 2>&1
        Log "send: $sent"
    }
    else {
        Log "send: skipped (加 -Send 才会发到文件传输助手)"
    }

    Log "done"
}
catch {
    Log "ERROR: $_"
    exit 1
}
