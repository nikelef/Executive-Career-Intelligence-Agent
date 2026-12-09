[CmdletBinding()]
param([string]$Python = "python", [switch]$UseRequirements)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
$projectTemp = (New-Item -ItemType Directory -Force -Path 'data\tmp').FullName
$previousTemp, $previousTmp = $env:TEMP, $env:TMP
try {
    $env:TEMP = $projectTemp
    $env:TMP = $projectTemp
    & $Python -m venv .venv
    if ($LASTEXITCODE) { throw 'Virtual environment creation failed.' }
    $venv = '.\.venv\Scripts\python.exe'
    if ($UseRequirements) {
        & $venv -m pip install -r requirements.txt
    } else {
        & $venv -m pip install -e '.[dev]'
    }
    if ($LASTEXITCODE) { throw 'Dependency installation failed.' }
    & $venv -m app.cli init
    if ($LASTEXITCODE) { throw 'Database initialisation failed.' }
}
finally {
    $env:TEMP = $previousTemp
    $env:TMP = $previousTmp
}
