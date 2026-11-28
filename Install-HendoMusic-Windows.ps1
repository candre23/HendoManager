$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Push-Location $root
try {
    $venv = Join-Path $root '.venv'
    $python = Join-Path $venv 'Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $python)) {
        if (Get-Command py -ErrorAction SilentlyContinue) {
            & py -3 -c 'import sys; assert sys.version_info >= (3,11), "Python 3.11+ required"'
            if ($LASTEXITCODE -ne 0) { throw 'Install Python 3.11 or later.' }
            & py -3 -m venv $venv
        } elseif (Get-Command python -ErrorAction SilentlyContinue) {
            & python -c 'import sys; assert sys.version_info >= (3,11), "Python 3.11+ required"'
            if ($LASTEXITCODE -ne 0) { throw 'Install Python 3.11 or later.' }
            & python -m venv $venv
        } else { throw 'Install Python 3.11 or later from python.org and rerun the installer.' }
        if ($LASTEXITCODE -ne 0) { throw 'Unable to create the Python virtual environment.' }
    }
    if (-not (Test-Path -LiteralPath $python)) { throw 'Virtual environment Python executable not found.' }
    & $python -m pip install --disable-pip-version-check -r (Join-Path $root 'requirements.txt')
    if ($LASTEXITCODE -ne 0) { throw 'Unable to install Python dependencies. Check your internet connection.' }
    & $python -m manager init-install --project-root $root
    if ($LASTEXITCODE -ne 0) { throw 'Database initialization failed. See the error above.' }
    & $python -m manager setup-plugin --project-root $root --plugin facebook-text
    if ($LASTEXITCODE -ne 0) { throw 'Could not set up the bundled pasted-text parser.' }
    Write-Host ''
    Write-Host 'Installation complete. Run Start-HendoMusic-Manager.cmd to open the local WebUI.'
    Write-Host 'The Agent API is disabled until you launch Start-HendoMusic-Agent-API.cmd.'
} catch {
    Write-Error $_
    exit 1
} finally {
    Pop-Location
}
