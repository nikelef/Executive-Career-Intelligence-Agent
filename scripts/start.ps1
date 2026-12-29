[CmdletBinding()]
param([switch]$NoBrowser)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
$runner = Join-Path $PSScriptRoot 'run.ps1'
$shell = (Get-Process -Id $PID).Path
$logDirectory = Join-Path $root 'logs'
$dashboard = 'http://127.0.0.1:8501'
$patterns = [ordered]@{
    API = ' -m app\.server(?:\s|$)'
    Dashboard = ' -m streamlit run dashboard[/\\]streamlit_app\.py(?:\s|$)'
    Scheduler = ' -m app\.cli scheduler\s*$'
}

function Get-RunningServices {
    $instances = Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
        Where-Object { $_.ExecutablePath -eq $python }
    foreach ($mode in $patterns.Keys) {
        if ($instances | Where-Object { $_.CommandLine -match $patterns[$mode] }) {
            $mode
        }
    }
}

function Stop-OutdatedDashboard {
    # Streamlit can answer health checks while an imported view is still cached
    # from before an update. Only recycle this project's dashboard after edits.
    $latest = Get-ChildItem -LiteralPath (Join-Path $root 'dashboard') -File -Filter '*.py' |
        Sort-Object LastWriteTimeUtc -Descending | Select-Object -First 1
    if (!$latest) { return }
    $processes = @(Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
        Where-Object { $_.CommandLine -match $patterns.Dashboard })
    foreach ($instance in $processes) {
        if ($instance.ExecutablePath -ne $python -or !$instance.CreationDate -or
            $instance.CreationDate.ToUniversalTime() -ge $latest.LastWriteTimeUtc) {
            continue
        }
        # Windows venv launchers wait on a child running the base interpreter.
        $worker = @($processes | Where-Object { $_.ParentProcessId -eq $instance.ProcessId })
        if ($worker.Count -gt 1) { throw 'Multiple workers found for one ECIA dashboard.' }
        $target = if ($worker.Count) { $worker[0] } else { $instance }
        Write-Verbose "Reloading the dashboard after changes to $($latest.Name)."
        Stop-Process -Id $target.ProcessId -ErrorAction Stop
        $wrapper = Get-Process -Id $instance.ProcessId -ErrorAction SilentlyContinue
        if ($wrapper -and !$wrapper.WaitForExit(10000)) {
            throw 'The old dashboard has not exited. Please retry startup.'
        }
    }
}

function Test-Endpoint([string]$Url, [string]$Expected) {
    try {
        $response = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 2
        return $response.StatusCode -eq 200 -and $response.Content.Trim() -match $Expected
    } catch {
        return $false
    }
}

$mutex = [System.Threading.Mutex]::new($false, 'Local\ECIA-Startup')
$locked = $false
try {
    try {
        $locked = $mutex.WaitOne([TimeSpan]::FromSeconds(60))
    } catch [System.Threading.AbandonedMutexException] {
        $locked = $true
    }
    if (!$locked) { throw 'Another ECIA startup is still in progress.' }
    if (!(Test-Path -LiteralPath $python -PathType Leaf)) {
        throw 'ECIA needs its local environment. Run scripts\install.ps1 from the project folder.'
    }

    $null = New-Item -ItemType Directory -Force -Path $logDirectory
    $stamp = '{0}-{1}' -f (Get-Date -Format 'yyyyMMdd-HHmmss'), $PID
    Stop-OutdatedDashboard
    $running = @(Get-RunningServices)
    if ('API' -notin $running) {
        & $python -m app.cli migrate
        if ($LASTEXITCODE -ne 0) { throw 'The local database migration failed.' }
    }
    $started = @{}
    foreach ($mode in $patterns.Keys) {
        if ($mode -in $running) {
            Write-Verbose "$mode is already running."
            continue
        }
        $prefix = Join-Path $logDirectory "launcher-$stamp-$mode"
        $startArgs = @{
            FilePath = $shell
            ArgumentList = '-NoProfile -File "{0}" {1}' -f $runner, $mode
            WorkingDirectory = $root
            WindowStyle = 'Hidden'
            PassThru = $true
            RedirectStandardOutput = "$prefix.out.log"
            RedirectStandardError = "$prefix.err.log"
        }
        $started[$mode] = Start-Process @startArgs
    }

    $deadline = (Get-Date).AddSeconds(45)
    do {
        foreach ($mode in $started.Keys) {
            if ($started[$mode].HasExited) {
                throw "$mode exited during startup. Check launcher-$stamp-$mode.err.log."
            }
        }
        $apiReady = Test-Endpoint 'http://127.0.0.1:8000/health' '"status"\s*:\s*"ok"'
        $dashboardReady = Test-Endpoint "$dashboard/_stcore/health" '^ok$'
        if ($apiReady -and $dashboardReady -and ('Scheduler' -in @(Get-RunningServices))) {
            if (!$NoBrowser) { Start-Process $dashboard }
            return
        }
        Start-Sleep -Milliseconds 500
    } while ((Get-Date) -lt $deadline)
    throw 'ECIA did not become ready. Check that ports 8000 and 8501 are available and review the service logs.'
} catch {
    $message = "ECIA startup failed. $($_.Exception.Message) Service logs are in $logDirectory."
    if (!$NoBrowser) {
        Add-Type -AssemblyName System.Windows.Forms
        $null = [System.Windows.Forms.MessageBox]::Show($message, 'ECIA')
    }
    Write-Error $message
} finally {
    if ($locked) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
