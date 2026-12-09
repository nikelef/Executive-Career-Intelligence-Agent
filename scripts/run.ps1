[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)]
    [ValidateSet('API', 'Dashboard', 'Scheduler', 'Smoke', 'Test')]
    [string]$Mode
)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
$python = '.\.venv\Scripts\python.exe'
$env:PYTHONIOENCODING = 'utf-8'
switch ($Mode) {
    'API' { & $python -m app.server }
    'Dashboard' { & $python -m streamlit run dashboard/streamlit_app.py --server.address 127.0.0.1 --server.port 8501 }
    'Scheduler' { & $python -m app.cli scheduler }
    'Smoke' { & $python scripts/smoke.py --live }
    'Test' {
        $env:PYTEST_ADDOPTS = '--basetemp=data/pytest-tmp'
        & $python -m pytest
    }
}
exit $LASTEXITCODE
