$ErrorActionPreference = "Stop"

$port = 8765
$pidFile = Join-Path $PSScriptRoot ".aureus.pid"
$processPattern = '(?i)(?:-m\s+uvicorn\s+app\.main:app|uvicorn(?:\.exe)?\s+app\.main:app).*--port\s+8765'
$serverPid = 0

if (Test-Path -LiteralPath $pidFile) {
    $savedValue = (Get-Content -LiteralPath $pidFile -Raw).Trim()
    if (-not [int]::TryParse($savedValue, [ref]$serverPid)) {
        Remove-Item -LiteralPath $pidFile -Force
        throw "The saved AUREUS PID is invalid. The PID file was removed; run Stop AUREUS again to check the listener."
    }
}
else {
    $listeners = @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)
    if ($listeners.Count -eq 0) {
        Write-Output "AUREUS is not running."
        exit 0
    }
    $serverPid = [int]$listeners[0].OwningProcess
}

$server = Get-CimInstance Win32_Process -Filter "ProcessId = $serverPid" -ErrorAction SilentlyContinue
if (-not $server) {
    Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
    Write-Output "AUREUS is not running; removed its stale PID file."
    exit 0
}
if ($server.CommandLine -notmatch $processPattern) {
    throw "PID $serverPid is not the expected AUREUS Uvicorn process. Refusing to stop it."
}

Stop-Process -Id $serverPid
for ($attempt = 0; $attempt -lt 10; $attempt++) {
    if (-not (Get-Process -Id $serverPid -ErrorAction SilentlyContinue)) {
        break
    }
    Start-Sleep -Seconds 1
}
if (Get-Process -Id $serverPid -ErrorAction SilentlyContinue) {
    throw "AUREUS PID $serverPid did not stop."
}

Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
Write-Output "Stopped AUREUS (PID $serverPid)."
