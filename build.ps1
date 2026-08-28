$ErrorActionPreference = "Stop"
$projectDirectory = Split-Path -Parent $MyInvocation.MyCommand.Path
$environmentDirectory = Join-Path $projectDirectory ".build-venv"

if (-not (Test-Path -LiteralPath $environmentDirectory)) {
    py -3 -m venv $environmentDirectory
}

$python = Join-Path $environmentDirectory "Scripts\python.exe"
& $python -m pip install --upgrade pip
& $python -m pip install -r (Join-Path $projectDirectory "requirements.txt") pyinstaller==6.15.0

Push-Location $projectDirectory
try {
    & $python -m PyInstaller `
        --noconfirm `
        --clean `
        --onefile `
        --windowed `
        --name "AppleMusicPresence" `
        --icon "AppleMusicPresence.ico" `
        "apple_music_presence.py"
} finally {
    Pop-Location
}

Write-Host "Built: $projectDirectory\dist\AppleMusicPresence.exe"
