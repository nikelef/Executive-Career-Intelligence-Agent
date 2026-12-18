# User guide

## Collections and evidence

Click **Search now** on Executive Overview or Source Onboarding to run a full-register search. The worker checks its local queue and starts collection after a request. The default reporting day follows Europe/Athens. Each full search reviews every registry entry, checks approved homepages with unresolved careers links and tests approved public feeds. A feed that passes validation joins collection in the same run. Source Coverage shows completed collections against the complete register.

Greek job boards and recruiters are first in the vacancy collection queue, followed by other Greek sources. Jobfind's engineering, maritime, management and IT categories are checked under one registry entry. The execution details record the page count by category. Kariera Recruitment Services Greece is a separate staffing board from the Kariera.gr marketplace.

Executive Overview labels the latest full search and any newer targeted search with their own run numbers. **Current coverage** compares completions against configured sources and against registered vacancy publishers. The totals combine successful collections by their finish time across runs. Open **Show failed or partial sources** for the run's outcomes and retry a source with a temporary failure. Open **Review publisher onboarding gaps** for publishers awaiting a collection route.

Sources listed under `excluded_middle_east_sources` in `config/sources.yaml` are kept in historical records and left out of new searches, onboarding and active coverage totals. The list identifies individual regional sites, so a worldwide publisher can still supply Greece-based jobs.

The vacancy publisher totals cover registry entries classified as employers, recruitment firms, job boards and other vacancy publishers. The denominator includes candidate publishers awaiting review. Counts are by collection route. Entries with a recorded shared route, directories and ATS vendors are listed separately. **Publishers tagged Greece** uses the recorded source market. Individual vacancies still require their own Greece work-location evidence. In **Source Onboarding → Full registry**, select **Greece** under **Source market** to see those entries and their review states.

Use Vacancy Explorer to filter Greece-based roles by sector, title, score and verification. The explorer, exports and executive report show active profile matches with a published date in the past 72 hours and recent direct verification or a current listing. Undated postings and historical records remain in the database. Remote roles qualify when the posting specifies Greece as the work base. The provisional score is the midpoint of the displayed interval. Use Application Tracker for private notes and status history.

Athens consulting coverage includes EY, BCG, Deloitte, PwC, Grant Thornton, Forvis Mazars, Oliver Wyman, PRIORITY, D ONE, PLANET, OCTANE and VK PREMIUM. Search the firm name in Vacancy Explorer or inspect its source in Source Onboarding. The official Athens or Greece careers links for McKinsey, Bain, KPMG and Accenture are available in Source Onboarding for manual review. Consulting profile matches require an Athens-area or Greece-remote position, a senior or experienced role, and relevant professional domain evidence from the candidate's structured profile. Independent AI projects support transferable skill scoring. Specialist enterprise AI and data consulting positions require relevant documented professional experience. The publication-date filter still applies.

After a completed search, ECIA checks recent matches for the exact vacancy and its application mechanism on the employer or recruiter page. **Directly verified in this window** counts those checks that establish both. Indexed results remain indexed. `python -m app.cli verify --force --limit 30` requests a separate direct check.

The HELMEPA source contained only organisation membership records. Its review queue is archived and the source is disabled. Upgrading an existing local database with the installer or the CLI init command applies the revised source policy and reassesses the saved listings.

Vacancy Explorer and reports also apply the profile relevance rules in `config/job_titles.yaml`. The table shows the reason for a match and separate links for the employer's job description and the application page when both are available. Source Coverage lists every registry entry and identifies names that need a verified careers URL or already have a separately configured feed.

In Source Coverage, choose **Website identified** or **Careers page identified** to open the links and their evidence. **Needs website research** shows the seed records still missing a website. The evidence column distinguishes first-party pages, company links from public indexes and directories, and links from configured employer sources. Directory and index links can still need a live check before collection. Source coverage metrics depend on successful vacancy collection runs.

**Source Onboarding** opens on **Pending recruiters**. Filter to **Greece** or **International / untagged**. **Check approved recruiter routes** queues due, individually approved checks for the selected market. For the broader publisher queue, choose **Publishers awaiting a route**. **Matching jobs** shows active Greece-based profile matches posted in the past 72 hours, with job description and application links. **Full registry** includes supporting sources, shared feeds and manual alert decisions. Select a source to see its jobs, next action and previous checks. Use `python -m app.cli onboarding-status` for a summary from the project directory.

The sector intelligence pages offer a **Vacancies** view with 3-, 7- and 30-day windows and a **Recruitment signals** view for organisational developments. The sector vacancy views and **AI Recruitment Agents → Public vacancies** display active Greece-based roles that match the candidate profile. **Platform directory** shows the recorded platform profiles and integration statuses.

Employer Registry includes shipowners, ship managers, marine services and equipment suppliers with evidence of Greek operations. INTERCARGO and INTERTANKO provide Full Member and office evidence. WIMA supplies individually reviewed business profiles. Select an employer to inspect its evidence. Reviewed name variants count once toward the target, while the registry keeps the original records. Companies sharing a website can still be distinct employers.

An employer's careers link may lead to a group board, seafarer recruitment or a general application form. Source Onboarding shows whether ECIA has an approved vacancy feed and a live result. A search can finish without a Greece-based result if the vacancies lack location evidence. ECIA never substitutes the employer’s office address or the search date for a vacancy location or publication date.

When a reviewed site redirects between its bare address and its `www` address, ECIA follows the exact destination and records it in the check history. A redirect to a different domain requires an approved route. Robots restrictions and the response at the final page determine whether the check can complete.

The local installation imports the recorded links from `config/resolved_websites.yaml`. Run `python -m app.cli source-websites` to refresh the named public directories and write `data/exports/source-websites.csv`. The refresh matches exact organisation names and reviewed aliases from `config/website_research.yaml`. The December research audit in `data/exports/source-website-research-audit.csv` records the results for each remaining seed checked in that pass, including ambiguous names, candidates awaiting confirmation and entries that describe a group of sources.

After a local code update, restart the API, Streamlit dashboard and scheduler so they load the same version. Streamlit checks that the API advertises the Greece-only vacancy policy before displaying results.

Settings supports a sector search and Source Coverage supports a single-source search. The worker processes queued requests. Use `collect --full-register` for the same full-register search from the CLI. Cancelling stops the next batch from starting and lets active requests finish. A stopped worker can resume a running collection after its database lease expires. Use `collect --resume-run ID` to resume an interrupted run and `collect --retry-run ID` to retry its incomplete sources.

## Profile and documents

Candidate Profile edits structured YAML and recalculates deterministic scores. Separate candidate-supplied employment, education and independent projects. Record a qualification as confirmed only if you have supporting evidence. The application stores original DOCX, PDF and TXT documents locally with their purpose. Add confirmed evidence to the structured profile manually. CV uploads remain outside all AI requests.

Edit `config/scoring.yaml` for weights and thresholds and restart the API and worker before rescoring. The intervals in `config/schedules.yaml` are used for source due dates and verification cooldowns. When notifications are enabled, a completed search can send the daily report after the configured report time. A local profile file is imported only if the database has no profile when you run `init`. Remove that file separately if you want to prevent reimport after deletion. Scoring uses the profile's `fx_rates` map when supplied, with `eur_per_unit`, ISO date and source. Enter an independently authorised valuation. Hourly, daily and contractor rates remain rates.

## Onboard a source

1. Find the organisation and exact public careers URL or documented feed. In **Source Onboarding**, choose the existing entry and use **Approve a route**. Save the official homepage to discover careers links or a reviewed public Workable, Lever, Greenhouse, Ashby or Recruitee board to test collection.
2. Verify the destination belongs to the organisation, check its published access conditions and save the evidence link. Click **Search now** to process newly approved destinations.
3. Configure other reviewed collection methods in Source Coverage or `config/sources.yaml`. Reuse the seed identifier when a feed replaces a discovery entry. Record its published terms, rate limits and exact approved destination and redirect hosts. Choose the appropriate adapter from the integration guide.

   For a reviewed Workable board, enter the existing seed ID and confirmed tenant under `reviewed_workable_boards` in `config/sources.yaml`. The app uses the board's public published feed with job descriptions.
4. Save the source and run `validate --source SOURCE_ID`. A full successful collection makes it operational. A partial response, inaccessible page or discovery seed is reported separately.
5. For employer discovery, review candidates and their directory evidence before confirming employer identity, country and official website. A reviewed employer still needs a separately configured recruitment source.

## Reports, alerts and exports

Generate a Markdown and HTML report via the dashboard or `app.cli report`. Source Coverage and Vacancy Explorer export CSV and XLSX. The scheduled report runs at the first worker cycle on or after 08:00 Athens time. Set the notification enable flag and a designated SMTP recipient or Telegram chat to deliver it. The application does not send recruiter communications. Shared exports and reports may include candidate-specific scoring and notes about qualification gaps.

## Optional processing

To highlight job evidence with a local Ollama model, set `ECIA_LOCAL_EVIDENCE_MODEL` in the project’s `.env` file to an installed tag such as `qwen3:1.7b` and restart ECIA. The search worker reviews up to 30 current matches after collection. It asks Ollama to compare two excerpts in both orders with thinking disabled for this short choice. The report and **Vacancy Explorer → Vacancy evidence** show the original posting excerpt and how it was selected. If there are insufficient excerpts or the model cannot make a clear choice, ECIA displays a keyword-selected excerpt when available. Run `python -m app.cli review-shortlist` to review the current shortlist immediately.

The excerpt comparison sends public job text to loopback Ollama. Vacancy status, Greece eligibility and numeric matching scores are evaluated by the existing source and profile rules.

### Optional CV review

Set `ECIA_LOCAL_PROFILE_REVIEW=true` alongside the local model tag and restart ECIA. The local worker can now compare short posting extracts with skill labels found in the selected CV. The raw document, contact details, application notes and full profile stay outside the prompt. The model can only select supplied labels, posting lines and assessment categories. Treat a suggested link as a lead to verify. Relevant projects alone cannot establish professional experience.

**Candidate Profile** shows the selected CV document number when one is pinned. A reviewed profile can specify `references.cv_document_id` and `references.cv_sha256` as strings. Prepare its employment and independent project lists from that document only. The reader checks the file hash and each term against the text. Other uploads cannot replace a pinned document. An absent, unreadable or mismatched selection leaves new CV assessments unavailable. Without a pin, the reader uses only general occupational terms found in the newest CV and makes no employment attribution. Uploading a file alone leaves deterministic profile scoring unchanged. Save the corresponding structured profile to rescore.

In **Vacancy Explorer**, choose 3, 7 or 30 days. Filter by CV fit on the current page or select **Vacancy evidence** to see a suggested employment link, any project link, the posting evidence and checks to make. Blank assessments mean the vacancy has yet to be reviewed. A direct fit describes a work skill matching the advertised title. Check specialist requirements and contract terms separately. Truncated listings are marked unclear.

The executive report uses 72 hours. Set `ECIA_LOCAL_REVIEW_DAYS=7` to include older active matches in the worker's local assessments. The most recent 72 hours take precedence within the review limit. Use `python -m app.cli review-shortlist --days 7` or `--days 30` for a one-off review. Changes to the selected profile, posting or installed model invalidate cached work on the next review. To recheck the underlying public postings for the past week, use `python -m app.cli verify --days 7 --limit 30` when collection is idle.

Run `ollama list` to see models already installed. Use a locally installed, locally executed model if you want local inference. Set `ECIA_AI_ROUTES` to JSON keyed by task and configure the provider and model. For example, use the actual locally installed name in `{"career":{"provider":"ollama","model":"INSTALLED_MODEL"}}`. Request an assessment with `python -m app.cli analyse VACANCY_ID --task career`. It is stored as advisory JSON. API billing is separate from signed-in Codex usage. [OpenAI billing documentation](https://help.openai.com/en/articles/9039756-managing-billing-for-chatgpt-and-the-api-platform)

Import a dedicated alert through Settings or `app.cli import-eml PATH`. For an authorised mailbox use `app.cli mail gmail --folder Label_ID`, `app.cli mail graph --folder FOLDER_ID` or `app.cli mail imap --folder JobAlerts`. Start with local EML to verify extraction against its format. A parsed alert is indexed evidence until directly verified.
