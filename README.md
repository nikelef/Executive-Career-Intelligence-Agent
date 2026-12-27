# Executive Career Intelligence Agent

ECIA monitors recruitment sources, stores vacancy histories and source evidence, ranks executive opportunities based in Greece, and generates a daily report with a source coverage audit. On-site, hybrid and remote roles are eligible when Greece is the advertised work base. SQLite and deterministic matching work with no paid credentials.

## Start on Windows

Double-click **ECIA** on the Desktop to start the API, dashboard and scheduler in the background. The launcher reuses running services and opens the dashboard once it is ready. To launch from the project folder, run `.\scripts\start.ps1`. Service logs are saved under `logs\`.

Use **Overview → Search now** for a full search or **Recruiters → Search this market** to search approved recruiter feeds in Greece, internationally or across both groups. The worker waits for a request. Overview previews three recent matches and their recommended next steps. **Opportunities** opens the full list of active Greece-based profile matches, initially covering the past 72 hours. Use **Undated** for postings that lack a publication date. [Reading a match](docs/USER_GUIDE.md#reading-a-match) explains the recommendations and evidence checks.

**Publisher coverage and reliability** shows how many enabled publishers completed a search today, how many registered publishers are operational and how close the registry is to 500 operational publishers. Open **Search history and coverage details** for the reasons publishers are outside automatic search.

In **Opportunities**, use **Role focus** to switch between all matches, the original core roles and additional related roles. Filter by Priority (80+), Strong (65 to under 80) or Exploratory (50 to under 65). The default view includes lower scores and roles needing review. Select **Vacancy evidence** to compare duties, seniority and qualifications with the selected CV. Salary has no effect on ranking or recommendations.

Use **Opportunities → LinkedIn** for [LinkedIn job alerts](docs/USER_GUIDE.md#linkedin-alerts-for-greece). With [local Yahoo import](docs/USER_GUIDE.md#yahoo-mail) enabled, each vacancy search reads new alerts and compares eligible roles with your profile and selected CV. **All roles** and **LinkedIn** show recent leads for up to 72 hours from the earliest alert or first import. Use **View older alerts instead** for history and **Mark as closed** to hide an unavailable job permanently. Email leads never count as verified vacancies.

The recruiter directory also links to shared boards, manual sources and sites awaiting approval. Go to **Settings → Advanced** for the administrative tools. **Source onboarding** tests approved destinations before collection. **Source coverage** shows completed searches. To retry incomplete sources, select the run in **Collection history** and click **Retry incomplete sources**. After updating, run `.\.venv\Scripts\python.exe -m app.cli init` to refresh the registry and older scores, then restart the local services.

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

The installer uses a project-local virtual environment and may download packages from PyPI. It imports the private local profile when present. For a fresh clone, copy `config/candidate_profile.example.yaml` to `config/candidate_profile.yaml` and edit it before initialisation, or use Settings → Profile & documents after startup.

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
