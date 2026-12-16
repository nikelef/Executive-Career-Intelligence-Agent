# Executive Career Intelligence Agent

ECIA monitors recruitment sources, stores vacancy histories and source evidence, ranks executive opportunities based in Greece, and generates a daily report with a source coverage audit. On-site, hybrid and remote roles are eligible when Greece is the advertised work base. SQLite and deterministic matching work with no paid credentials.

## Start on Windows

Double-click **ECIA** on the Desktop to start the API, dashboard and scheduler in the background. The launcher reuses running services and opens the dashboard once it is ready. To launch from the project folder, run `.\scripts\start.ps1`. Service logs are saved under `logs\`.

Click **Search now** in Executive Overview to start a full search. The worker waits for a request. To retry incomplete sources, select the run in Settings and click **Retry incomplete sources**. Source Onboarding tracks every entry and tests approved destinations before collection. Source Coverage shows completed searches. Vacancy Explorer and the executive report show active Greece-based profile matches posted in the past 72 hours.

Run these commands from the project directory in PowerShell.

```powershell
.\scripts\install.ps1
.\scripts\run.ps1 API
```

Open a second PowerShell window in the same directory.

```powershell
.\scripts\run.ps1 Dashboard
```

Visit the local dashboard. The API also serves a read-only overview with authentication support. Run the scheduler in a third terminal to process search requests. [Local dashboard](http://127.0.0.1:8501) · [API overview](http://127.0.0.1:8000)

```powershell
.\scripts\run.ps1 Scheduler
```

The installer uses a project-local virtual environment and may download packages from PyPI. It imports the private local profile when present. For a fresh clone, copy `config/candidate_profile.example.yaml` to `config/candidate_profile.yaml` and edit it before initialisation, or use Candidate Profile after startup.

## Command line

```powershell
$python = '.\.venv\Scripts\python.exe'
& $python -m app.cli init
& $python -m app.cli import-sources
& $python -m app.cli source-websites
& $python -m app.cli validate --source anthropic-board
& $python -m app.cli collect --full-register
& $python -m app.cli collect --sector maritime
& $python -m app.cli verify --limit 20
& $python -m app.cli status
& $python -m app.cli report
& $python -m app.cli backup data\ecia-backup.db
.\scripts\run.ps1 Test
.\scripts\run.ps1 Smoke
```

Smoke uses a separate database under `data/smoke/` and contacts approved public sources. The regular tests use local fixtures and mocked HTTP. See [the implementation report](IMPLEMENTATION_STATUS.md) for measured coverage and live results.

## Guides

- [Operation and source onboarding](docs/USER_GUIDE.md)
- [Technical architecture and data model](docs/ARCHITECTURE.md)
- [Security and privacy](docs/SECURITY.md)
- [Windows and Render deployment](docs/DEPLOYMENT.md)
- [Upstream interfaces and validation status](docs/INTEGRATIONS.md)
