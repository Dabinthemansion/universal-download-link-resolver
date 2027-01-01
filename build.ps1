# Builds the one-folder app in "dist\Universal Download Link Resolver\" from source.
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

Write-Host "Building the Windows application ..."
& $VenvPython -m PyInstaller --noconfirm --clean (Join-Path $ProjectRoot "Universal Download Link Resolver.spec")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed. The executable was not built." }

$BuildFolder = Join-Path $ProjectRoot "dist\Universal Download Link Resolver"
$ExePath = Join-Path $BuildFolder "Universal Download Link Resolver.exe"
$InternalFolder = Join-Path $BuildFolder "_internal"
if (-not (Test-Path -LiteralPath $ExePath) -or -not (Test-Path -LiteralPath $InternalFolder)) {
    throw "The build finished without creating the application folder."
}

# The app folder includes a double-click launcher for the installer option.
$InstallerLauncher = Join-Path $ProjectRoot "Install Universal Download Link Resolver.cmd"
if (-not (Test-Path -LiteralPath $InstallerLauncher)) {
    throw "The installer launcher Install Universal Download Link Resolver.cmd is missing."
}
Copy-Item -LiteralPath $InstallerLauncher -Destination (Join-Path $BuildFolder "Install Universal Download Link Resolver.cmd") -Force

# The old one-file build wrote an executable directly into dist\. Remove it so
# dist\ holds only the current one-folder app.
$OldExePath = Join-Path $ProjectRoot "dist\Universal Download Link Resolver.exe"
if (Test-Path -LiteralPath $OldExePath) {
    try {
        Remove-Item -LiteralPath $OldExePath -Force -ErrorAction Stop
    }
    catch {
        Write-Warning ("Could not remove the old single-file build {0}. Close the running app and delete it yourself." -f $OldExePath)
    }
}

$SizeBytes = (Get-ChildItem -LiteralPath $BuildFolder -Recurse -File | Measure-Object -Property Length -Sum).Sum
$SizeMb = $SizeBytes / 1MB
Write-Host ""
Write-Host (("Built: {0}" -f $ExePath))
Write-Host (("Size:  {0:N1} MB in the folder" -f $SizeMb))
