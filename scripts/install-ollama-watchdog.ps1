# Registers NeuradeX-OllamaWatchdog: runs scripts/ollama-watchdog.ps1 at logon
# and every 2 minutes after, as the current user (Ollama is a per-user tray app).
# Re-running replaces the task. Remove with:
#   Unregister-ScheduledTask -TaskName NeuradeX-OllamaWatchdog -Confirm:$false

$script = Join-Path $PSScriptRoot 'ollama-watchdog.ps1'
$action = New-ScheduledTaskAction -Execute 'powershell.exe' `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`""
$atLogon = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$atLogon.Delay = 'PT3M'          # give Ollama's own startup shortcut time first
$every = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes 2)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 2)
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName 'NeuradeX-OllamaWatchdog' -Action $action `
    -Trigger @($atLogon, $every) -Settings $settings -Principal $principal `
    -Description 'Restarts the host GPU Ollama (port 11435) if it stops answering.' -Force |
    Out-Null
Get-ScheduledTask -TaskName 'NeuradeX-OllamaWatchdog' | Select-Object TaskName, State
