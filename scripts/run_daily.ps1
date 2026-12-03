# 每天跑一次：采集 -> 日报 -> 管家 -> （可选）分别发到文件传输助手
# 用法：powershell -ExecutionPolicy Bypass -File scripts\run_daily.ps1 -Python <python.exe> [-Send]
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
    $ErrorActionPreference = "Continue"
    if ($Send) {
        $out = & $Python -m desk_digest.cli run --send 2>&1
    } else {
        $out = & $Python -m desk_digest.cli run 2>&1
    }
    $code = $LASTEXITCODE
    Log ($out | Out-String).Trim()
    if ($code -ne 0) { throw "run failed (exit $code)" }
    Log "done"
}
catch {
    Log "ERROR: $_"
    exit 1
}
