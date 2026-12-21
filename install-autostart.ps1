#Requires -RunAsAdministrator
# Registers the "Arma Forge" scheduled task: starts at boot, no Windows logon needed,
# runs as your own Windows account (needed for the DPAPI-encrypted Steam password and per-user Python).
# Run once in PowerShell as Administrator:
#   powershell -ExecutionPolicy Bypass -File <this folder>\install-autostart.ps1
# Remove later with:
#   Unregister-ScheduledTask -TaskName "Arma Forge" -Confirm:$false

$ErrorActionPreference = "Stop"
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$taskName = "Arma Forge"
$user = "$env:COMPUTERNAME\$env:USERNAME"
if ($env:USERDOMAIN -and $env:USERDOMAIN -ne $env:COMPUTERNAME) { $user = "$env:USERDOMAIN\$env:USERNAME" }

Write-Host "Windows will ask for the password of $user (needed so the task can run before anyone logs on)."
Write-Host "If you sign in with a Microsoft account, use that account's password (not the PIN)."
$cred = Get-Credential -UserName $user -Message "Password for $user (used only by Task Scheduler)"

$action = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\cmd.exe" `
    -Argument "/c `"$dir\run-service.bat`"" -WorkingDirectory $dir
$trigger = New-ScheduledTaskTrigger -AtStartup
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)

if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
}
Register-ScheduledTask -TaskName $taskName -Description "Arma Forge (Arma 3 server panel) on http://localhost:8090" `
    -Action $action -Trigger $trigger -Settings $settings -RunLevel Limited `
    -User $cred.UserName -Password $cred.GetNetworkCredential().Password | Out-Null
Remove-Variable cred

Start-ScheduledTask -TaskName $taskName
Start-Sleep -Seconds 6
$info = Get-ScheduledTask -TaskName $taskName
Write-Host "Task '$taskName' registered. State: $($info.State)"
try {
    $code = (Invoke-WebRequest http://127.0.0.1:8090/ -UseBasicParsing -TimeoutSec 5).StatusCode
    Write-Host "Arma Forge answers on http://localhost:8090 (HTTP $code)"
} catch {
    Write-Host "Arma Forge is not answering yet - check $dir\data\service.log"
}
