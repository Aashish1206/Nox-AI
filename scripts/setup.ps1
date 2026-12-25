$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$VenvDir = Join-Path $RepoRoot ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$Requirements = Join-Path $RepoRoot "requirements.txt"
$EnvExample = Join-Path $RepoRoot ".env.example"
$EnvFile = Join-Path $RepoRoot ".env"
$VoiceDir = Join-Path $RepoRoot "outputs\voice"

if (-not (Test-Path $VenvPython)) {
    Write-Output "Creating virtual environment at .venv..."
    python -m venv $VenvDir
} else {
    Write-Output ".venv already exists."
}

Write-Output "Installing dependencies from requirements.txt..."
& $VenvPython -m pip install -r $Requirements

if (-not (Test-Path $EnvFile) -and (Test-Path $EnvExample)) {
    Copy-Item -Path $EnvExample -Destination $EnvFile
    Write-Output "Created .env from .env.example. Add your API key(s) before launching."
} else {
    Write-Output ".env already exists."
}

if (-not (Test-Path $VoiceDir)) {
    New-Item -ItemType Directory -Path $VoiceDir -Force | Out-Null
    Write-Output "Created outputs\voice\ directory."
}

Write-Output "Setup complete. Launch silently with start_jarvis.bat or dev mode with restart_jarvis.bat."
