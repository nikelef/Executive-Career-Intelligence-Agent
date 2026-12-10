# User guide

## Collections and evidence

Click **Search now** on Executive Overview or Source Onboarding to run a full-register search. The scheduler also starts one every 24 hours while ECIA is running. Each run reviews every registry entry, checks approved homepages with unresolved careers links and tests approved public feeds. A feed that passes validation joins daily vacancy collection in the same run. Source Coverage shows completed collections against the complete register.

Greek job boards and recruiters are first in the vacancy collection queue, followed by other Greek sources. Jobfind's engineering, maritime, management and IT categories are checked under one registry entry. The execution details record the page count by category. Kariera Recruitment Services Greece is a separate staffing board from the Kariera.gr marketplace.

Executive Overview labels the latest full search and any newer targeted search with their own run numbers. **Current coverage** combines today's completed collections across runs. **Entries outside daily search** counts registry entries without an enabled vacancy collection configuration.

The vacancy publisher totals cover registry entries classified as employers, recruitment firms, job boards and other vacancy publishers. The denominator includes candidate publishers awaiting review. Counts are by collection route. Entries with a recorded shared route, directories and ATS vendors are listed separately. **Publishers tagged Greece** uses the recorded source market. Individual vacancies still require their own Greece work-location evidence. In **Source Onboarding → Full registry**, select **Greece** under **Source market** to see those entries and their review states.

Use Vacancy Explorer to filter Greece-based roles by sector, title, score and verification. The explorer, exports and executive report show active profile matches with a published date in the past 72 hours and recent direct verification or a current listing. Undated postings and historical records remain in the database. Remote roles qualify when the posting specifies Greece as the work base. The provisional score is the midpoint of the displayed interval. Use Application Tracker for private notes and status history.

After collection, ECIA checks recent matches for the exact vacancy and its application mechanism on the employer or recruiter page. **Directly verified in this window** counts those checks that establish both. Indexed results remain indexed. `python -m app.cli verify --force --limit 30` repeats the direct checks ahead of schedule.

The HELMEPA source contained only organisation membership records. Its review queue is archived and the source is disabled. Upgrading an existing local database with the installer or the CLI init command applies the revised source policy and reassesses the saved listings.

Vacancy Explorer and reports also apply the profile relevance rules in `config/job_titles.yaml`. The table shows the reason for a match and separate links for the employer's job description and the application page when both are available. Source Coverage lists every registry entry and identifies names that need a verified careers URL or already have a separately configured feed.

In Source Coverage, choose **Website identified** or **Careers page identified** to open the links and their evidence. **Needs website research** shows the seed records still missing a website. The evidence column distinguishes first-party pages, company links from public indexes and directories, and links from configured employer sources. Directory and index links can still need a live check before collection. Source coverage metrics depend on successful vacancy collection runs.

**Source Onboarding** opens on **Matching jobs**, with the exact title, job description link and separate application link for each active Greece-based profile match posted in the past 72 hours. Choose **Full registry** to review sources by organisation or status. Select a source to see its matching jobs, next action and previous checks. A website inspection records careers links for review. A transient failure gets a retry time. The queue retains access restrictions, shared feeds and manual alert decisions. Use `python -m app.cli onboarding-status` for a summary from the project directory.

When a reviewed site redirects between its bare address and its `www` address, ECIA follows the exact destination and records it in the check history. A redirect to a different domain requires an approved route. Robots restrictions and the response at the final page determine whether the check can complete.

The local installation imports the recorded links from `config/resolved_websites.yaml`. Run `python -m app.cli source-websites` to refresh the named public directories and write `data/exports/source-websites.csv`. The refresh matches exact organisation names and reviewed aliases from `config/website_research.yaml`. The December research audit in `data/exports/source-website-research-audit.csv` records the results for each remaining seed checked in that pass, including ambiguous names, candidates awaiting confirmation and entries that describe a group of sources.

After a local code update, restart the API, Streamlit dashboard and scheduler so they load the same version. Streamlit checks that the API advertises the Greece-only vacancy policy before displaying results.

Settings supports a sector search and Source Coverage supports a single-source search. The worker processes queued requests. Use `collect --full-register` for the same full-register search from the CLI. Cancelling stops the next batch from starting and lets active requests finish. A stopped worker can resume a running collection after its database lease expires. Use `collect --resume-run ID` to resume an interrupted run and `collect --retry-run ID` to retry its incomplete sources.

## Profile and documents

Candidate Profile edits structured YAML and recalculates deterministic scores. Separate candidate-supplied employment, education and independent projects. Record a qualification as confirmed only if you have supporting evidence. The application stores original DOCX, PDF and TXT documents locally with their purpose. Add confirmed evidence to the structured profile manually. CV uploads remain outside all AI requests.

Edit `config/scoring.yaml` for weights and thresholds and restart the API and worker before rescoring. Edit `config/schedules.yaml` for collection intervals and report time. A local profile file is imported only if the database has no profile when you run `init`. Remove that file separately if you want to prevent reimport after deletion. Scoring uses the profile's `fx_rates` map when supplied, with `eur_per_unit`, ISO date and source. Enter an independently authorised valuation. Hourly, daily and contractor rates remain rates.

## Onboard a source

1. Find the organisation and exact public careers URL or documented feed. In **Source Onboarding**, choose the existing entry and use **Approve a route**. Save the official homepage to discover careers links or a reviewed public Workable, Lever, Greenhouse, Ashby or Recruitee board to test collection.
2. Verify the destination belongs to the organisation, check its published access conditions and save the evidence link. Run **Search now** to process newly approved destinations, or let the daily search process them.
3. Configure other reviewed collection methods in Source Coverage or `config/sources.yaml`. Reuse the seed identifier when a feed replaces a discovery entry. Record its published terms, rate limits and exact approved destination and redirect hosts. Choose the appropriate adapter from the integration guide.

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
