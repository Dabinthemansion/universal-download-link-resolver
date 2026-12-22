# Builds "dist\Universal Download Link Resolver.exe" from source.
# Run from any folder:
#   powershell.exe -NoProfile -ExecutionPolicy Bypass -File build.ps1

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $ProjectRoot

$VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"

if (-not (Test-Path -LiteralPath $VenvPython)) {
    Write-Host "Creating virtual environment in .venv ..."
    $PyLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($PyLauncher) {
        & py -3 -m venv .venv
    }
    else {
        & python -m venv .venv
    }
    if ($LASTEXITCODE -ne 0) {
        throw "Could not create .venv. Install Python 3.11 or newer and try again."
    }
}

Write-Host "Installing build requirements ..."
& $VenvPython -m pip install --disable-pip-version-check -r (Join-Path $ProjectRoot "requirements-dev.txt")
if ($LASTEXITCODE -ne 0) { throw "Installing build requirements failed." }

Write-Host "Running unit tests ..."
& $VenvPython -m unittest discover -s tests
if ($LASTEXITCODE -ne 0) { throw "Tests failed. The executable was not built." }

Write-Host "Building the Windows executable ..."
& $VenvPython -m PyInstaller --noconfirm --clean (Join-Path $ProjectRoot "Universal Download Link Resolver.spec")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed. The executable was not built." }

$ExePath = Join-Path $ProjectRoot "dist\Universal Download Link Resolver.exe"
if (-not (Test-Path -LiteralPath $ExePath)) {
    throw "The build finished without creating the executable."
}

$SizeMb = (Get-Item -LiteralPath $ExePath).Length / 1MB
Write-Host ""
Write-Host ("Built: {0}" -f $ExePath)
Write-Host ("Size:  {0:N1} MB" -f $SizeMb)
