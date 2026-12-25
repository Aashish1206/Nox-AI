$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PythonExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$PythonwExe = Join-Path $RepoRoot ".venv\Scripts\pythonw.exe"
$OutputsDir = Join-Path $RepoRoot "outputs"
$PidsFile = Join-Path $OutputsDir "jarvis.pids"
$Port = 8010
$HealthUrl = "http://127.0.0.1:$Port/health"

if (-not (Test-Path $OutputsDir)) {
    New-Item -ItemType Directory -Path $OutputsDir -Force | Out-Null
}

function Test-PortListening {
    param([int]$TargetPort)
    $client = $null
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $async = $client.BeginConnect("127.0.0.1", $TargetPort, $null, $null)
        $connected = $async.AsyncWaitHandle.WaitOne(250, $false)
        if ($connected -and $client.Connected) {
            $client.EndConnect($async)
            return $true
        }
        return $false
    } catch {
        return $false
    } finally {
        if ($client) { $client.Dispose() }
    }
}

$pids = @{}
if (Test-Path $PidsFile) {
    try {
        $existing = Get-Content -Path $PidsFile -Raw | ConvertFrom-Json
        if ($existing.backend_pid) { $pids.backend_pid = [int]$existing.backend_pid }
        if ($existing.overlay_pid) { $pids.overlay_pid = [int]$existing.overlay_pid }
    } catch {
        $pids = @{}
    }
}

# 1. Start backend silently if :8010 is not already listening
if (-not (Test-PortListening -TargetPort $Port)) {
    $stdoutLog = Join-Path $OutputsDir "backend.out.log"
    $stderrLog = Join-Path $OutputsDir "backend.err.log"
    $backendRunner = if (Test-Path $PythonExe) { $PythonExe } elseif (Test-Path $PythonwExe) { $PythonwExe } else { throw "Missing .venv Python executable. Run scripts\setup.ps1 first." }

    $backendProc = Start-Process `
        -FilePath $backendRunner `
        -ArgumentList @("-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "$Port") `
        -WorkingDirectory $RepoRoot `
        -WindowStyle Hidden `
        -RedirectStandardOutput $stdoutLog `
        -RedirectStandardError $stderrLog `
        -PassThru

    $pids.backend_pid = $backendProc.Id

    # Wait up to 15 seconds for GET /health to return 200 OK
    $healthy = $false
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Milliseconds 500
        try {
            $resp = Invoke-WebRequest -Uri $HealthUrl -UseBasicParsing -TimeoutSec 2
            if ($resp.StatusCode -eq 200) {
                $healthy = $true
                break
            }
        } catch {
            # Still starting
        }
    }
    if (-not $healthy) {
        Write-Warning "Jarvis backend did not respond 200 OK on $HealthUrl within 15s."
    }
}

# 2. Check for an existing overlay process (PID file + command-line scan) to prevent duplicates
$overlayRunning = $false
if ($pids.overlay_pid) {
    $existingOverlay = Get-Process -Id $pids.overlay_pid -ErrorAction SilentlyContinue
    if ($existingOverlay) {
        $overlayRunning = $true
    }
}

if (-not $overlayRunning) {
    try {
        $matchingProcs = Get-CimInstance Win32_Process -Filter "Name = 'python.exe' OR Name = 'pythonw.exe'" -ErrorAction Stop |
            Where-Object { $_.CommandLine -and $_.CommandLine -match "edge_jarvis\.py" }
        $firstMatch = $matchingProcs | Select-Object -First 1
        if ($firstMatch) {
            $pids.overlay_pid = [int]$firstMatch.ProcessId
            $overlayRunning = $true
        }
    } catch {
        # Fallback if CIM query is restricted
    }
}

if (-not $overlayRunning) {
    $overlayScript = Join-Path $RepoRoot "overlay\edge_jarvis.py"
    $overlayRunner = if (Test-Path $PythonwExe) { $PythonwExe } else { $PythonExe }
    $overlayProc = Start-Process `
        -FilePath $overlayRunner `
        -ArgumentList @($overlayScript) `
        -WorkingDirectory $RepoRoot `
        -WindowStyle Hidden `
        -PassThru

    $pids.overlay_pid = $overlayProc.Id
}

$pids | ConvertTo-Json | Set-Content -Path $PidsFile -Encoding UTF8
