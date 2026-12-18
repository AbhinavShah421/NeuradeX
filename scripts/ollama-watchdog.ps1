# Keeps the host (GPU) Ollama serving on OLLAMA_HOST, default port 11435.
#
# The backend, session-runner and news-service all reach it at
# host.docker.internal:11435. On 2026-12-17 Ollama's auto-updater force-closed
# it at 08:34 and nothing started it again, so every LLM call failed until it
# was relaunched by hand at 12:57.
#
# Run every 2 minutes by the NeuradeX-OllamaWatchdog scheduled task
# (scripts/install-ollama-watchdog.ps1). It restarts Ollama only after two
# failed checks in a row, never while an Ollama installer is running, and logs
# every action to %LOCALAPPDATA%\NeuradeX\ollama-watchdog.log.

$ErrorActionPreference = 'SilentlyContinue'

$hostPort = [Environment]::GetEnvironmentVariable('OLLAMA_HOST', 'User')
if (-not $hostPort) { $hostPort = '0.0.0.0:11435' }
$port = ($hostPort -split ':')[-1]
$url = "http://127.0.0.1:$port/api/version"
$app = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama app.exe'
$stateDir = Join-Path $env:LOCALAPPDATA 'NeuradeX'
$log = Join-Path $stateDir 'ollama-watchdog.log'
$strikeFile = Join-Path $stateDir 'ollama-watchdog.strikes'
New-Item -ItemType Directory -Force -Path $stateDir | Out-Null

function Write-Log([string]$msg) {
    $line = '{0}  {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $msg
    Add-Content -Path $log -Value $line
    # Keep the log small: last 500 lines.
    $all = Get-Content $log
    if ($all.Count -gt 600) { $all | Select-Object -Last 500 | Set-Content $log }
}

try {
    Invoke-RestMethod $url -TimeoutSec 10 -ErrorAction Stop | Out-Null
    if (Test-Path $strikeFile) { Remove-Item $strikeFile; Write-Log "Ollama answering on :$port again" }
    exit 0
} catch {}

# An update is being installed: let it finish, it restarts the app itself.
if (Get-Process | Where-Object { $_.Name -like 'OllamaSetup*' }) {
    Write-Log "Ollama not answering on :$port, but an installer is running; waiting"
    exit 0
}

$strikes = 0
if (Test-Path $strikeFile) { $strikes = [int](Get-Content $strikeFile) }
$strikes++
Set-Content $strikeFile $strikes
if ($strikes -lt 2) {
    Write-Log "Ollama not answering on :$port (check $strikes of 2)"
    exit 0
}

if (-not (Test-Path $app)) { Write-Log "Ollama app not found at $app"; exit 1 }

$procs = Get-Process | Where-Object { $_.Name -in @('ollama', 'ollama app') }
if ($procs) {
    Write-Log ("Ollama not answering on :$port with process(es) alive: " +
               (($procs | ForEach-Object { "$($_.Name)#$($_.Id)" }) -join ', ') + '; stopping them')
    $procs | Stop-Process -Force
    Start-Sleep -Seconds 3
}
Write-Log "Starting $app"
Start-Process -FilePath $app -WindowStyle Hidden
Remove-Item $strikeFile
