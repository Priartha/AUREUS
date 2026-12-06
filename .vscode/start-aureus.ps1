$ErrorActionPreference = "Stop"

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$port = 8765
$pidFile = Join-Path $PSScriptRoot ".aureus.pid"
$processPattern = '(?i)(?:-m\s+uvicorn\s+app\.main:app|uvicorn(?:\.exe)?\s+app\.main:app).*--port\s+8765'

function Get-AureusProcess {
    param([int]$ProcessId)

    $candidate = Get-CimInstance Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction SilentlyContinue
    if ($candidate -and $candidate.CommandLine -match $processPattern) {
        return $candidate
    }
    return $null
}

if (Test-Path -LiteralPath $pidFile) {
    $savedPid = 0
    $savedValue = (Get-Content -LiteralPath $pidFile -Raw).Trim()
    if ([int]::TryParse($savedValue, [ref]$savedPid) -and (Get-AureusProcess -ProcessId $savedPid)) {
        Write-Output "AUREUS is already running at http://127.0.0.1:$port (PID $savedPid)."
        exit 0
    }
    Remove-Item -LiteralPath $pidFile -Force
}

$listeners = @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)
if ($listeners.Count -gt 0) {
    $listenerPid = [int]$listeners[0].OwningProcess
    if (Get-AureusProcess -ProcessId $listenerPid) {
        Set-Content -LiteralPath $pidFile -Value $listenerPid
        Write-Output "AUREUS is already running at http://127.0.0.1:$port (PID $listenerPid)."
        exit 0
    }
    throw "Port $port is already in use by PID $listenerPid. No process was stopped."
}

$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) {
    throw "Python was not found. Install Python, then run the Install AUREUS dependencies task."
}

$dataDirectory = Join-Path $projectRoot "data"
New-Item -ItemType Directory -Path $dataDirectory -Force | Out-Null
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$stdoutLog = Join-Path $dataDirectory "uvicorn-$stamp.log"
$stderrLog = Join-Path $dataDirectory "uvicorn-$stamp.err.log"
$server = Start-Process `
    -FilePath $python.Source `
    -ArgumentList @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "$port") `
    -WorkingDirectory $projectRoot `
    -WindowStyle Hidden `
    -RedirectStandardOutput $stdoutLog `
    -RedirectStandardError $stderrLog `
    -PassThru

Set-Content -LiteralPath $pidFile -Value $server.Id
$ready = $false
for ($attempt = 0; $attempt -lt 45; $attempt++) {
    if (-not (Get-Process -Id $server.Id -ErrorAction SilentlyContinue)) {
        break
    }
    $boundListeners = @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue |
        Where-Object { $_.OwningProcess -eq $server.Id })
    if ($boundListeners.Count -gt 0) {
        $ready = $true
        break
    }
    Start-Sleep -Seconds 1
}

if (-not $ready) {
    if (Get-Process -Id $server.Id -ErrorAction SilentlyContinue) {
        Stop-Process -Id $server.Id -Force
    }
    Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
    throw "AUREUS did not listen on port $port. Check $stderrLog for startup errors."
}

try {
    $health = Invoke-RestMethod -Uri "http://127.0.0.1:$port/api/health" -TimeoutSec 10
    if (-not $health.ok) {
        throw "The health endpoint returned ok=false."
    }
}
catch {
    $healthError = $_.Exception.Message
    if (Get-Process -Id $server.Id -ErrorAction SilentlyContinue) {
        Stop-Process -Id $server.Id -Force
    }
    Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
    throw "AUREUS failed its health check: $healthError. Check $stderrLog for details."
}

Write-Output "AUREUS is running at http://127.0.0.1:$port (PID $($server.Id))."
Write-Output "Logs: $stdoutLog and $stderrLog"
