# 注册两个计划任务：
#   DeskDigest-NotifyWatch  登录时启动通知监听（常驻，3 秒轮询）
#   DeskDigest-Daily        每天 9:00 / 9:30 / 10:00 / 11:00 / 12:00 各试一次
#                           当天发过就跳过；锁屏也跳过，等下一次
#
# 用法：powershell -ExecutionPolicy Bypass -File scripts\install_tasks.ps1
param(
    [string]$Python = "D:\Aeolyn\DiagonAlley\Application\miniconda\python.exe"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$runScript = Join-Path $root "scripts\run_daily.ps1"
$user = "$env:USERDOMAIN\$env:USERNAME"

Write-Host "root:   $root"
Write-Host "python: $Python"
Write-Host "user:   $user"

# ---------- 1. 通知监听 ----------
$watchAction = New-ScheduledTaskAction -Execute $Python -Argument "-m desk_digest.notify --watch" -WorkingDirectory $root
$watchTrigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$watchSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
$watchPrincipal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName "DeskDigest-NotifyWatch" -Action $watchAction -Trigger $watchTrigger -Settings $watchSettings -Principal $watchPrincipal -Force | Out-Null
Write-Host "ok: DeskDigest-NotifyWatch"

# ---------- 2. 每天多次 ----------
$arg = '-NoProfile -ExecutionPolicy Bypass -File "' + $runScript + '" -Python "' + $Python + '" -Send'
$dailyAction = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $arg -WorkingDirectory $root
if (-not $dailyAction) { throw "创建 Action 失败" }

$triggers = @()
foreach ($t in @("09:00", "09:30", "10:00", "11:00", "12:00")) {
    $triggers += New-ScheduledTaskTrigger -Daily -At $t
}

$dailySettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 30) -MultipleInstances IgnoreNew
$dailyPrincipal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName "DeskDigest-Daily" -Action $dailyAction -Trigger $triggers -Settings $dailySettings -Principal $dailyPrincipal -Force | Out-Null
Write-Host "ok: DeskDigest-Daily"

# ---------- 3. 允许唤醒定时器 ----------
try {
    powercfg /setacvalueindex SCHEME_CURRENT 238C9FA8-0AAD-41ED-83F4-97BE242C8F20 BD3B718A-0680-4D9D-8AB2-E1D2B4AC806D 1 | Out-Null
    powercfg /setactive SCHEME_CURRENT | Out-Null
    Write-Host "ok: wake timers enabled (AC)"
} catch {
    Write-Warning "唤醒定时器设置失败：$_"
}

Write-Host ""
Get-ScheduledTask -TaskName "DeskDigest-*" | Select-Object TaskName, State | Format-Table -AutoSize
Get-ScheduledTask -TaskName "DeskDigest-Daily" | ForEach-Object { $_.Triggers } | Select-Object StartBoundary | Format-Table -AutoSize
