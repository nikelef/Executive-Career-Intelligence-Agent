# Executive Career Intelligence Agent

ECIA monitors recruitment sources, stores vacancy histories and source evidence, ranks executive opportunities based in Greece, and generates a daily report with a source coverage audit. On-site, hybrid and remote roles are eligible when Greece is the advertised work base. SQLite and deterministic matching work with no paid credentials.

## Try ECIA on Windows

1. Install Python 3.12 and [download the ZIP](https://github.com/nikelef/Executive-Career-Intelligence-Agent/archive/refs/heads/main.zip). Extract it into a new folder.
2. Open PowerShell in the folder containing `pyproject.toml`. For a first look with a fictional profile, run the following commands. Skip the first line to start with a blank profile.

   ```powershell
   Copy-Item .\config\candidate_profile.example.yaml .\config\candidate_profile.yaml
   .\scripts\install.ps1
   .\scripts\start.ps1
   ```

3. Open the [local dashboard](http://127.0.0.1:8501) if it does not open automatically. Explore **Recruiters** and **Settings → Profile & documents**. You can try ECIA without a CV, mailbox, AI model or API keys.

Each installation has its own database. **Opportunities** starts empty. **Search now** requests a live search of approved sources. The five-minute dashboard refresh reads saved results only. To reopen ECIA later, run `.\scripts\start.ps1` from the same folder.

## Using ECIA

The launcher starts the API, dashboard and scheduler in the background. It reuses running services and opens the dashboard once it is ready. If dashboard Python files changed after startup, the launcher restarts the dashboard to load the updated views. Service logs are saved under `logs\`.

Use **Overview → Search now** for a full search or **Recruiters → Search this market** to search approved recruiter feeds in Greece, internationally or across both groups. The worker waits for a request. Overview starts with 30 days of strong or priority picks. Use **Past 72h** for recent postings or **Review** for CV evidence and qualification checks. On the local installation, bookmark a match or choose **Pass** to personalise the shortlist. **Opportunities** opens the full list of active Greece-based profile matches, initially covering the past 72 hours. Use **Undated** for postings that lack a publication date. [Reading a match](docs/USER_GUIDE.md#reading-a-match) explains the recommendations and evidence checks.

Full searches start with publishers that first supplied eligible executive matches or senior matches rated Strong or Priority in Greece over the last 30 days. For a shorter search, open **Overview → [Source performance](docs/USER_GUIDE.md#source-performance)**, choose **Show → Executive sources** and click **Search ranked publishers**.

Open **Overview → Daily brief** for changes since your last review, upcoming deadlines and a mobile download. **Opportunities → Watchlist** lets you [follow companies](docs/USER_GUIDE.md#daily-brief-and-company-watchlist) and see their other Greek vacancies alongside your profile matches.

Open **Overview → Hiring radar** to [compare employer activity](docs/USER_GUIDE.md#hiring-radar) and review recent announcements about expansion, investment, contracts and leadership. The radar shows why an employer ranked highly and links to the evidence. A signal suggests where to investigate and does not establish a job opening.

**Publisher coverage and reliability** shows daily reliability, progress toward 60% global and 90% Greek publisher coverage, and who first supplied new matches over seven calendar days. Open [Publisher expansion](docs/USER_GUIDE.md#publisher-expansion) to investigate failures, review websites and check due approved routes. **Source performance** explains the publisher review score. **Employer leads** combines public discovery records with the hiring radar and, locally, saved AI suggestions.

In **Opportunities**, use **Role focus** to switch between **All matches**, **Core roles**, **Related roles** and **Scientific & research**. Scientific roles require a field or method shared with your work history or independent projects. Filter by Priority (80+), Strong (65 to under 80) or Exploratory (50 to under 65). The default view includes lower scores and roles needing review. Select **Vacancy evidence** to compare duties, seniority and qualifications with the selected CV. Salary has no effect on ranking or recommendations.

Use **Opportunities → LinkedIn** for [LinkedIn job alerts](docs/USER_GUIDE.md#linkedin-alerts-for-greece). With [local Yahoo import](docs/USER_GUIDE.md#yahoo-mail) enabled, full searches and recruiter searches read new alerts and compare eligible roles with your profile and selected CV. **Search ranked publishers** skips mail. **All roles** and **LinkedIn** show recent leads for up to 72 hours from the earliest alert or first import. Use **View older alerts instead** for history and **Mark as closed** to hide an unavailable job permanently. Email leads never count as verified vacancies.

The recruiter directory also links to shared boards, manual sources and sites awaiting approval. Go to **Settings → Advanced** for the administrative tools. **Source onboarding** tests approved destinations before collection. **Source coverage** shows completed searches. To retry incomplete sources, select the run in **Collection history** and click **Retry incomplete sources**. After updating, run `.\.venv\Scripts\python.exe -m app.cli init` to refresh the registry and older scores, then restart the local services.

Open **Overview → Source performance** to [compare publishers over 7, 30 or 90 days](docs/USER_GUIDE.md#source-performance). Select **Discover publishers** to explore candidates from stored vacancies and directories. Adding one to review leaves it disabled.

On the local installation, open **Overview → AI discovery** for [second opinions, source leads, hiring outlook and personal feedback](docs/USER_GUIDE.md#ai-discovery). Use **Review next batch** to process saved listings without running collectors. The model can highlight a duty for investigation. It cannot change a vacancy score, approve a source or send an application.

Open **Settings → Advanced → Source onboarding → Advertiser accounts** to [review Greek advertisers](docs/USER_GUIDE.md#advertiser-accounts) by sector, past matches, job board and possible overlap. **Refresh from job boards** checks the existing parent boards. Individual advertiser accounts stay pending until you approve them.

## Run services in separate terminals

For manual startup, run these commands from the project directory in PowerShell.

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
