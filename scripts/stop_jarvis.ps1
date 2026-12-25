$ErrorActionPreference = "SilentlyContinue"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PidsFile = Join-Path $RepoRoot "outputs\jarvis.pids"

if (-not (Test-Path $PidsFile)) {
    Write-Output "No outputs/jarvis.pids file found. Nothing to stop."
    exit 0
}

try {
    $data = Get-Content -Path $PidsFile -Raw | ConvertFrom-Json
} catch {
    Write-Output "Could not parse outputs/jarvis.pids."
    Remove-Item -Path $PidsFile -Force
    exit 1
}

foreach ($key in @("overlay_pid", "backend_pid")) {
    $procId = $data.$key
    if ($procId) {
        $proc = Get-Process -Id ([int]$procId) -ErrorAction SilentlyContinue
        if ($proc) {
            taskkill /PID ([int]$procId) /T /F | Out-Null
            Write-Output "Stopped $key (PID $procId)."
        } else {
            Write-Output "$key (PID $procId) is not running."
        }
    }
}

Remove-Item -Path $PidsFile -Force
Write-Output "Cleaned up outputs/jarvis.pids."
