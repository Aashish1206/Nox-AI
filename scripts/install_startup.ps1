$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$TargetBat = Join-Path $RepoRoot "start_jarvis.bat"
$StartupDir = [Environment]::GetFolderPath("Startup")
if (-not $StartupDir) {
    $StartupDir = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Startup"
}
$ShortcutPath = Join-Path $StartupDir "Jarvis.lnk"

if (-not (Test-Path $TargetBat)) {
    throw "start_jarvis.bat not found at $TargetBat"
}

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($ShortcutPath)
$shortcut.TargetPath = $TargetBat
$shortcut.WorkingDirectory = $RepoRoot
$shortcut.WindowStyle = 7
$shortcut.Description = "Launch Jarvis Local Assistant silently at login"
$shortcut.Save()

Write-Output "Installed startup shortcut: $ShortcutPath"
