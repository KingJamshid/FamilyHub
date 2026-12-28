<#
.SYNOPSIS
    Starts Jarvis automatically when you sign in to Windows (a scheduled task).

.DESCRIPTION
    Registers the task "Jarvis" for the current user: at logon it runs serve.ps1 in a
    hidden window and restarts it if it stops. It runs as you (not as a system service),
    because Jarvis reads the family file share (e.g. \\synology\...) with your Windows
    sign-in. The Cloudflare tunnel is a separate Windows service and starts by itself.

    -Remove deletes the task. To start or stop it now:
        Start-ScheduledTask -TaskName Jarvis
        Stop-ScheduledTask -TaskName Jarvis
#>
param([switch]$Remove)

. "$PSScriptRoot\common.ps1"

$name = 'Jarvis'
if ($Remove) {
    Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
    Write-Ok "Removed the $name task"
    exit 0
}

$serve = Join-Path $PSScriptRoot 'serve.ps1'
$action = New-ScheduledTaskAction -Execute 'powershell.exe' `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$serve`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero)
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive

Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Description 'Jarvis family assistant (scripts\serve.ps1)' -Force | Out-Null
Write-Ok "Jarvis will start when $env:USERNAME signs in. Start it now: Start-ScheduledTask -TaskName $name"
