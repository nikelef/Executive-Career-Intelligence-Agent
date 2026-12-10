# User guide

## Collections and evidence

Click **Search now** on Executive Overview to run a full-register search. The scheduler also starts a full-register search every 24 hours while ECIA is running. Each run searches configured sources and logs why other registered entries were skipped. Source Coverage reports completed searches against the entire register.

Use Vacancy Explorer to filter Greece-based roles by sector, title, score and verification. The explorer, exports and executive report show active profile matches with a published date in the past 72 hours and recent direct verification or a current listing. Undated postings and historical records remain in the database. Remote roles qualify when the posting specifies Greece as the work base. The provisional score is the midpoint of the displayed interval. Use Application Tracker for private notes and status history.

The HELMEPA source contained only organisation membership records. Its review queue is archived and the source is disabled. Upgrading an existing local database with the installer or the CLI init command applies the revised source policy and reassesses the saved listings.

Vacancy Explorer and reports also apply the profile relevance rules in `config/job_titles.yaml`. The table shows the reason for a match and separate links for the employer's job description and the application page when both are available. Source Coverage lists every registry entry and identifies names that need a verified careers URL or already have a separately configured feed.

In Source Coverage, choose **Website identified** or **Careers page identified** to open the links and their evidence. **Needs website research** shows the seed records still missing a website. The evidence column distinguishes first-party pages, company links from public indexes and directories, and links from configured employer sources. Directory and index links can still need a live check before collection. Source coverage metrics depend on successful vacancy collection runs.

Every 24 hours the worker checks up to 30 reviewed employer websites for careers links. It looks at the oldest eligible entries in `config/career_discovery.yaml`, with priority set by file order for first checks. In **Source Coverage → Careers leads**, open a candidate link and review the recorded homepage and check date in the source settings. A vacancy collection happens after the source is reviewed, configured and enabled. Use `python -m app.cli discover-careers` to run the next batch from the project directory.

The local installation imports the recorded links from `config/resolved_websites.yaml`. Run `python -m app.cli source-websites` to refresh the named public directories and write `data/exports/source-websites.csv`. The refresh matches exact organisation names and reviewed aliases from `config/website_research.yaml`. The December research audit in `data/exports/source-website-research-audit.csv` records the results for each remaining seed checked in that pass, including ambiguous names, candidates awaiting confirmation and entries that describe a group of sources.

After a local code update, restart the API, Streamlit dashboard and scheduler so they load the same version. Streamlit checks that the API advertises the Greece-only vacancy policy before displaying results.

Settings supports a sector search and Source Coverage supports a single-source search. The worker processes queued requests. Use `collect --full-register` for the same full-register search from the CLI. Cancelling stops the next batch from starting and lets active requests finish. A stopped worker can resume a running collection after its database lease expires. Use `collect --resume-run ID` to resume an interrupted run and `collect --retry-run ID` to retry its incomplete sources.

## Profile and documents

Candidate Profile edits structured YAML and recalculates deterministic scores. Separate candidate-supplied employment, education and independent projects. Record a qualification as confirmed only if you have supporting evidence. The application stores original DOCX, PDF and TXT documents locally with their purpose. Add confirmed evidence to the structured profile manually. CV uploads remain outside all AI requests.

Edit `config/scoring.yaml` for weights and thresholds and restart the API and worker before rescoring. Edit `config/schedules.yaml` for collection intervals and report time. A local profile file is imported only if the database has no profile when you run `init`. Remove that file separately if you want to prevent reimport after deletion. Scoring uses the profile's `fx_rates` map when supplied, with `eur_per_unit`, ISO date and source. Enter an independently authorised valuation. Hourly, daily and contractor rates remain rates.

## Onboard a source

1. Find the organisation and exact public careers URL or documented feed. For an ATS, confirm the board identifier from the employer's website.
2. Check terms, robots.txt and rate limits. Record the evidence in source notes and set exact allowed hosts. Confirm any redirect destination separately.
3. Edit the existing source in Source Coverage or add a curated entry to `config/sources.yaml`. Reuse the seed identifier when the feed replaces the source's discovery entry. Set `access_policy: approved_public` only after review. Distinguish employer, recruiter, directory, intelligence and indexed sources. Choose an adapter and its configuration from the integration guide.

   For a reviewed Workable board, enter the existing seed ID and confirmed tenant under `reviewed_workable_boards` in `config/sources.yaml`. The app uses the board's public published feed with job descriptions.
4. Save the source and run `validate --source SOURCE_ID`. A full successful collection makes it operational. A partial response, inaccessible page or discovery seed is reported separately.
5. For employer discovery, review candidates and their directory evidence before confirming employer identity, country and official website. A reviewed employer still needs a separately configured recruitment source.

## Reports, alerts and exports

Generate a Markdown and HTML report via the dashboard or `app.cli report`. Source Coverage and Vacancy Explorer export CSV and XLSX. The scheduled report runs at the first worker cycle on or after 08:00 Athens time. Set the notification enable flag and a designated SMTP recipient or Telegram chat to deliver it. The application does not send recruiter communications. Shared exports and reports may include candidate-specific scoring and notes about qualification gaps.

## Optional processing

To highlight job evidence with a local Ollama model, set `ECIA_LOCAL_EVIDENCE_MODEL` to an installed tag such as `smollm:135m` and restart ECIA. The search worker reviews up to 30 current matches after collection. The report and **Vacancy Explorer → Vacancy evidence** show the original posting excerpt and how it was selected. If there are insufficient excerpts or the model cannot make a clear choice, ECIA displays a keyword-selected excerpt when available. Run `python -m app.cli review-shortlist` to review the current shortlist immediately.

This mode sends public job excerpts to loopback Ollama. Stored CVs, private candidate records and job applications stay outside the prompt. Vacancy status, Greece eligibility and numeric matching scores are evaluated by the existing source and profile rules.

Run `ollama list` to see models already installed. Use a locally installed, locally executed model if you want local inference. Set `ECIA_AI_ROUTES` to JSON keyed by task and configure the provider and model. For example, use the actual locally installed name in `{"career":{"provider":"ollama","model":"INSTALLED_MODEL"}}`. Request an assessment with `python -m app.cli analyse VACANCY_ID --task career`. It is stored as advisory JSON. API billing is separate from signed-in Codex usage. [OpenAI billing documentation](https://help.openai.com/en/articles/9039756-managing-billing-for-chatgpt-and-the-api-platform)

Import a dedicated alert through Settings or `app.cli import-eml PATH`. For an authorised mailbox use `app.cli mail gmail --folder Label_ID`, `app.cli mail graph --folder FOLDER_ID` or `app.cli mail imap --folder JobAlerts`. Start with local EML to verify extraction against its format. A parsed alert is indexed evidence until directly verified.
