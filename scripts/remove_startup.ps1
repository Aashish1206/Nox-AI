$ErrorActionPreference = "Stop"

$StartupDir = [Environment]::GetFolderPath("Startup")
if (-not $StartupDir) {
    $StartupDir = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Startup"
}
$ShortcutPath = Join-Path $StartupDir "Jarvis.lnk"

if (Test-Path $ShortcutPath) {
    Remove-Item -Path $ShortcutPath -Force
    Write-Output "Removed startup shortcut: $ShortcutPath"
} else {
    Write-Output "Startup shortcut not found: $ShortcutPath"
}
