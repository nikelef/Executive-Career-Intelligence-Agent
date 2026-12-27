# User guide

## Where to go

| Section | Main task |
|---|---|
| Overview | Start a search, scan the top three roles or generate a report. |
| Opportunities | Browse matches, inspect a score or switch to a sector or AI platform. |
| Recruiters | Search a market, filter by collection status or open an individual board. |
| Applications | Check private tracking notes and status changes. Save a status under Vacancy evidence in Opportunities. |
| Settings | Manage your profile, documents and job alerts. Open Advanced for coverage, onboarding, employer records, collection history and configuration. |

### Reading a match

**Today’s shortlist** shows the next step, score, CV evidence and posting status. Open **Opportunities → All roles** to filter by next step. Select **Vacancy evidence** to compare professional experience, qualification checks, work location, arrangement, seniority and potential responsibilities. The same recommendations appear in the daily report.

For a weekly shortlist, set **Posted in the past** to **7 days** and **Verification** to **Verified active**. Turn on **Work skills found in CV only** to keep roles that share employment skills with the selected CV. If local reviews are enabled, select **Direct or transferable** under **CV fit on this page**. This optional filter leaves scores and eligibility unchanged. Download the displayed results as CSV below the table.

| Recommendation | How to use it |
|---|---|
| Apply | A strong or priority match has recent direct verification, professional overlap and no outstanding checks detected. Review the original terms yourself. ECIA never submits an application. |
| Investigate | Check the listed requirements, missing evidence, application route or job scope before deciding. A quoted requirement does not establish a gap in your CV. |
| Skip | Check Applications for a previous action. Other reasons include closed or out-of-scope roles and lower-scoring roles with enough text to review but no matching experience. |

**Opportunities → Undated** shows an opening for up to 72 hours from **First seen**, while it has a current listing or direct verification. Repeated searches, edits and verification checks never restart that window. ECIA keeps the record so it can recognise the same opening later. If the publisher supplies a posting date, the usual dated filters apply.

**Overview → Related roles** opens the last three days of additional matches. In **Opportunities**, the **Role focus** selector lets you return to **All matches** or isolate **Core roles**. Each role appears in just one group. Core roles retain the existing selection criteria. Related roles include positions such as a repairs coordinator handling dry-docking or an operations supervisor managing fuel transfers. Broad titles require evidence in the duties. Several engineering and specialist roles also require a match to professional experience. Both groups use the same score, location rules and qualification checks. Select **Vacancy evidence** to see why a role appeared.

**CV evidence** compares the advertised title and duties with terms in the selected document. Employment, related work, independent projects and other mentions are distinct. Use the work skills toggle to narrow the current page to roles with employment evidence. A missing phrase can reflect different wording. The comparison cannot confirm licences, years in a sector or specific duties. When the selected CV is unavailable, the app leaves the role available for investigation.

Use **Opportunities → All roles → Level, score and verification** to filter by opportunity level. The score bands and recommended next steps answer different questions. A Strong match can still require investigation if a qualification needs checking.

| Default level | Match score |
|---|---|
| Priority | 80 or higher, with profile relevance and eligibility confirmed |
| Strong | 65 to under 80 |
| Exploratory | 50 to under 65 |

The default view also keeps matches below 50 and high scores awaiting review. Open **Vacancy evidence → How this score was calculated** for weighted points and the maximum for each factor. The default score assigns 31.25 points to experience, 25 to seniority, 18.75 to technical skills, 12.5 to geography and 12.5 to strategic fit. Salary disclosures and personal pay targets have no effect on scores or recommendations. The three thresholds are saved with the score.

The matching rules recognise senior engineering specialists, maintenance managers, technical advisers and department heads in relevant fields. Generic department titles need evidence of technical or operational work. Consulting firms still require relevant professional experience and an eligible location.

The app separates professional skills, related experience and independent projects. Relevant superintendent roles count as senior. A specific bulk carrier class can support general fleet experience without proving a different vessel class or a professional licence. Equivalent acceptance test phrases count once. The app highlights minimum experience wording for manual checks. A score or a verified link cannot establish that the candidate meets every requirement.

## Collections and evidence

Click **Search now** on Overview or Source onboarding to run a full-register search. The worker checks its local queue and starts collection after a request. The default reporting day follows Europe/Athens. Each full search reviews every registry entry, checks approved homepages with unresolved careers links and tests approved public feeds. A feed that passes validation joins collection in the same run. Source coverage shows completed collections against the complete register.

Greek job boards and recruiters are first in the vacancy collection queue, followed by other Greek sources. Jobfind's engineering, maritime, management and IT categories are checked under one registry entry. The execution details record the page count by category. Kariera Recruitment Services Greece is a separate staffing board from the Kariera.gr marketplace.

**Overview** shows the last 72 hours of matches, direct verifications and combined Strong and Priority roles alongside the seven-day match count. It previews up to three top matches from those 72 hours. **All opportunities** opens the same three-day period, even when the shortlist is empty.

**Publisher coverage and reliability** separates three measures.

| Measure | How ECIA counts it |
|---|---|
| Search reliability today | Enabled publishers that completed at least one successful collection today divided by all enabled publishers. A successful search can return zero vacancies. Repeated searches count once. |
| Publisher coverage | Enabled publishers with a successful latest live collection divided by all registered publishers. A later failure or partial result removes a publisher from the operational count until a successful collection restores it. |
| Expansion goal | Operational publishers against the initial goal of 500. Individual advertiser feeds on a shared platform count as indexed routes. Discovery or approval alone adds nothing to the operational count. |

Expand **Search history and coverage details** for the latest full and targeted searches, the reasons entries are outside automatic search and the link to **Review publisher onboarding gaps**. If a search has failed or partial sources, open its toggle to see details and retry temporary failures.

### Recruiters

1. Choose **Recruiters** and select **Greece**, **International / untagged** or **All markets**. This filter uses the recruiter's recorded market. Every job still needs evidence of a work base in Greece.
2. Filter the list by name or status. **Open ↗** visits the recorded page. Select a row to see its recent matches, collection limits, previous checks and next action. Shared entries point to the source that collects their vacancies. Manual entries require a human check or an authorised alert.
3. Use **Search this market** to check all approved, active recruiter feeds in that market, regardless of the list filters. Repeating the same request while it runs shows the existing search. Follow progress on the page. A successful check can return zero eligible jobs, and a rolling feed may only include the latest listings.
4. For sources marked **Needs review** or **Needs permission**, use **Settings → Advanced → Source onboarding → Pending recruiters**. **Check approved recruiter routes** only tests individually approved destinations when due. A recorded job-search link alone does not authorise collection.

### Vacancy and publisher coverage

Sources listed under `excluded_middle_east_sources` in `config/sources.yaml` are kept in historical records and left out of new searches, onboarding and active coverage totals. The list identifies individual regional sites, so a worldwide publisher can still supply Greece-based jobs.

The vacancy publisher totals cover registry entries classified as employers, recruitment firms, job boards and other vacancy publishers. The denominator includes candidate publishers awaiting review. Counts are by collection route. Entries with a recorded shared route, directories and ATS vendors are listed separately. **Greek market publishers** uses the recorded source market. Individual vacancies still require their own Greece work-location evidence. In **Source onboarding → Full registry**, select **Greece** under **Source market** to see those entries and their review states.

Use Opportunities to filter Greece-based roles by sector, title, score and verification. The default list, exports and executive report show active profile matches with a published date in the past 72 hours and recent direct verification or a current listing. Undated postings and historical records remain in the database. Remote roles qualify when the posting specifies Greece as the work base. Use Applications for private notes and status history.

Athens consulting coverage includes EY, BCG, Deloitte, PwC, Grant Thornton, Forvis Mazars, Oliver Wyman, PRIORITY, D ONE, PLANET, OCTANE and VK PREMIUM. Search the firm name in Opportunities or inspect its source in Source onboarding. The official Athens or Greece careers links for McKinsey, Bain, KPMG and Accenture are available in Source onboarding for manual review. Consulting profile matches require an Athens-area or Greece-remote position, a senior or experienced role, and relevant professional domain evidence from the candidate's structured profile. Independent AI projects support transferable skill scoring. Specialist enterprise AI and data consulting positions require relevant documented professional experience. The publication-date filter still applies.

After a completed search, ECIA checks recent matches for the exact vacancy and its application mechanism on the employer or recruiter page. **Verified · 72 hours** counts recent matches where those checks establish both. Indexed results remain indexed. `python -m app.cli verify --force --limit 30` requests a separate direct check.

The HELMEPA source contained only organisation membership records. Its review queue is archived and the source is disabled. Upgrading an existing local database with the installer or the CLI init command applies the revised source policy and reassesses the saved listings.

Opportunities and reports also apply the profile relevance rules in `config/job_titles.yaml`. Select **Vacancy evidence** to see why a role matched. The table shows separate links for the employer's job description and the application page when both are available. Source coverage lists every registry entry and identifies names that need a verified careers URL or already have a separately configured feed.

In Source coverage, choose **Website identified** or **Careers page identified** to open the links and their evidence. **Needs website research** shows the seed records still missing a website. The evidence column distinguishes first-party pages, company links from public indexes and directories, and links from configured employer sources. Directory and index links can still need a live check before collection. Source coverage metrics depend on successful vacancy collection runs.

**Source onboarding** opens on **Pending recruiters**. Filter to **Greece** or **International / untagged**. **Check approved recruiter routes** queues due, individually approved checks for the selected market. For the broader publisher queue, choose **Publishers awaiting a route**. **Matching jobs** shows active Greece-based profile matches posted in the past 72 hours, with job description and application links. **Full registry** includes supporting sources, shared feeds and manual alert decisions. Select a source to see its jobs, next action and previous checks. Use `python -m app.cli onboarding-status` for a summary from the project directory.

Under **Opportunities**, **All roles**, each sector's **Vacancies** view and **AI platforms → Public vacancies** start with **3 days** selected. Choose **7 days** or **30 days** under **Posted in the past** to widen the current view. Each sector also has a **Recruitment signals** view for organisational developments. **Platform directory** shows the recorded platform profiles and integration statuses.

Employer registry includes shipowners, ship managers, marine services and equipment suppliers with evidence of Greek operations. INTERCARGO and INTERTANKO provide Full Member and office evidence. WIMA supplies individually reviewed business profiles. Select an employer to inspect its evidence. Reviewed name variants count once toward the target, while the registry keeps the original records. Companies sharing a website can still be distinct employers.

An employer's careers link may lead to a group board, seafarer recruitment or a general application form. Source onboarding shows whether ECIA has an approved vacancy feed and a live result. A search can finish without a Greece-based result if the vacancies lack location evidence. ECIA never substitutes the employer’s office address or the search date for a vacancy location or publication date.

When a reviewed site redirects between its bare address and its `www` address, ECIA follows the exact destination and records it in the check history. A redirect to a different domain requires an approved route. Robots restrictions and the response at the final page determine whether the check can complete.

The local installation imports the recorded links from `config/resolved_websites.yaml`. Run `python -m app.cli source-websites` to refresh the named public directories and write `data/exports/source-websites.csv`. The refresh matches exact organisation names and reviewed aliases from `config/website_research.yaml`. The December research audit in `data/exports/source-website-research-audit.csv` records the results for each remaining seed checked in that pass, including ambiguous names, candidates awaiting confirmation and entries that describe a group of sources.

After a local code update, restart the API, Streamlit dashboard and scheduler so they load the same version. Streamlit checks that the API advertises the Greece-only vacancy policy before displaying results.

**Settings → Advanced → Collection history** supports a sector search and Source coverage supports a single-source search. The worker processes queued requests. Use `collect --full-register` for the same full-register search from the CLI. Cancelling stops the next batch from starting and lets active requests finish. A stopped worker can resume a running collection after its database lease expires. Use `collect --resume-run ID` to resume an interrupted run and `collect --retry-run ID` to retry its incomplete sources.

## Profile and documents

Settings → Profile & documents edits structured YAML and recalculates deterministic scores. Separate candidate-supplied employment, education and independent projects. Record a qualification as confirmed only if you have supporting evidence. The application stores original DOCX, PDF and TXT documents locally with their purpose. Add confirmed evidence to the structured profile manually. CV uploads remain outside all AI requests.

Edit `config/scoring.yaml` for weights and thresholds and restart the API and worker before rescoring. The intervals in `config/schedules.yaml` are used for source due dates and verification cooldowns. When notifications are enabled, a completed search can send the daily report after the configured report time. A local profile file is imported only if the database has no profile when you run `init`. Remove that file separately if you want to prevent reimport after deletion. The profile's `fx_rates` settings only affect how posted pay is recorded. You can leave them empty.

## Onboard a source

1. Find the organisation and exact public careers URL or documented feed. In **Source onboarding**, choose the existing entry and use **Approve a route**. Save the official homepage to discover careers links or a reviewed public Workable, Lever, Greenhouse, Ashby or Recruitee board to test collection.
2. Verify the destination belongs to the organisation, check its published access conditions and save the evidence link. Click **Search now** to process newly approved destinations.
3. Configure other reviewed collection methods in Source coverage or `config/sources.yaml`. Reuse the seed identifier when a feed replaces a discovery entry. Record its published terms, rate limits and exact approved destination and redirect hosts. Choose the appropriate adapter from the integration guide.

   For a reviewed Workable board, enter the existing seed ID and confirmed tenant under `reviewed_workable_boards` in `config/sources.yaml`. The app uses the board's public published feed with job descriptions.
4. Save the source and run `validate --source SOURCE_ID`. A full successful collection makes it operational. A partial response, inaccessible page or discovery seed is reported separately.
5. For employer discovery, review candidates and their directory evidence before confirming employer identity, country and official website. A reviewed employer still needs a separately configured recruitment source.

## Reports, alerts and exports

Generate a Markdown and HTML report via the dashboard or `app.cli report`. Source coverage and Opportunities export CSV and XLSX. The scheduled report runs at the first worker cycle on or after 08:00 Athens time. Set the notification enable flag and a designated SMTP recipient or Telegram chat to deliver it. The application does not send recruiter communications. Shared exports and reports may include candidate-specific scoring and notes about qualification gaps.

## Optional processing

To highlight job evidence with a local Ollama model, set `ECIA_LOCAL_EVIDENCE_MODEL` in the project’s `.env` file to an installed tag such as `qwen3:1.7b` and restart ECIA. The search worker reviews up to 30 current matches after collection. It asks Ollama to compare two excerpts in both orders with thinking disabled for this short choice. The report and **Opportunities → Vacancy evidence** show the original posting excerpt and how it was selected. If there are insufficient excerpts or the model cannot make a clear choice, ECIA displays a keyword-selected excerpt when available. Run `python -m app.cli review-shortlist` to review the current shortlist immediately.

The excerpt comparison sends public job text to loopback Ollama. Vacancy status, Greece eligibility and numeric matching scores are evaluated by the existing source and profile rules.

### Optional local advisory review

The CV evidence comparison runs locally without a model. Set `ECIA_LOCAL_PROFILE_REVIEW=true` alongside the local model tag and restart ECIA for an additional advisory assessment. The local worker compares short posting extracts with skill labels found in the selected CV. The raw document, contact details, application notes and full profile stay outside the prompt. The model can only select supplied labels, posting lines and assessment categories. Previously reviewed roles do not use up the budget for new CV reviews. Treat a suggested link as a lead to verify. Relevant projects alone cannot establish professional experience.

**Settings → Profile & documents** shows the selected CV document number when one is pinned. A reviewed profile can specify `references.cv_document_id` and `references.cv_sha256` as strings. Prepare its employment and independent project lists from that document only. The reader checks the file hash and each term against the text. Other uploads cannot replace a pinned document. An absent, unreadable or mismatched selection leaves new CV assessments unavailable. Without a pin, the reader uses only general occupational terms found in the newest CV and makes no employment attribution. Uploading a file alone leaves deterministic profile scoring unchanged. Save the corresponding structured profile to rescore.

In **Opportunities**, choose 3, 7 or 30 days. Filter by CV fit on the current page or select **Vacancy evidence** to see a suggested employment link, any project link, the posting evidence and checks to make. Blank assessments mean the vacancy has yet to be reviewed. A direct fit describes a work skill matching the advertised title. Check specialist requirements and contract terms separately. Truncated listings are marked unclear.

The executive report uses 72 hours. Set `ECIA_LOCAL_REVIEW_DAYS=7` to include older active matches in the worker's local assessments. The most recent 72 hours take precedence within the review limit. Use `python -m app.cli review-shortlist --days 7` or `--days 30` for a one-off review. Changes to the selected profile, posting or installed model invalidate cached work on the next review. To recheck the underlying public postings for the past week, use `python -m app.cli verify --days 7 --limit 30` when collection is idle.

Run `ollama list` to see models already installed. Use a locally installed, locally executed model if you want local inference. Set `ECIA_AI_ROUTES` to JSON keyed by task and configure the provider and model. For example, use the actual locally installed name in `{"career":{"provider":"ollama","model":"INSTALLED_MODEL"}}`. Request an assessment with `python -m app.cli analyse VACANCY_ID --task career`. It is stored as advisory JSON. API billing is separate from signed-in Codex usage. [OpenAI billing documentation](https://help.openai.com/en/articles/9039756-managing-billing-for-chatgpt-and-the-api-platform)

Import a dedicated alert through **Settings → Job alerts** or `app.cli import-eml PATH`. For an authorised mailbox use `app.cli mail gmail --folder Label_ID`, `app.cli mail graph --folder FOLDER_ID` or `app.cli mail imap --folder JobAlerts`. Start with local EML to verify extraction against its format. Imported alerts remain separate from directly verified listings.

### LinkedIn alerts for Greece

1. Open **Opportunities → LinkedIn**. Choose a **Search focus** and select **View jobs on LinkedIn**. Check the keywords and country, then enable [daily email alerts](https://www.linkedin.com/help/linkedin/answer/a511279). Use [Yahoo Mail](#yahoo-mail) to import automatically during searches, or continue with the manual steps below.
2. Save an alert as an original EML. Import up to ten EML or UTF-8 TXT files at once, each up to 3 MiB. Alternatively choose **Paste text** and enter one line each for the job title, company, location and direct LinkedIn job link. Repeat those four lines for each job. Avoid submitting personal details or unrelated messages.
3. Choose **Import and match**. ECIA checks the advertised Greek location and role criteria. A Greece search heading alone cannot establish the work location. Jobs whose titles need more context can be missed. If a mail system rewrites links, use the direct HTTPS link containing the numeric LinkedIn job ID in **Paste text**.
4. Review the matching leads. **Alert sent** shows the earliest known email date and **Imported** shows when ECIA first saw the job. Neither confirms the original posting date or whether applications remain open. Title overlap with CV work skills is preliminary. If another source has a matching employer and title verified within seven days, compare its location and duties. The two records may refer to different openings.
5. If LinkedIn says applications have closed, select the job under **Review lead** and choose **Mark as closed**. You can also select it under **Vacancy evidence** in **All roles**. This hides the job from both lists and older alerts. ECIA keeps the LinkedIn job ID to prevent repeat emails from restoring it. The action stays local.

For an already authorised dedicated alert folder, append `--linkedin-only` to a mail import command. For example, `python -m app.cli mail graph --folder FOLDER_ID --limit 25 --linkedin-only` imports a batch from a dedicated Microsoft Graph folder. Each run is explicit. ECIA does not sign in to LinkedIn, schedule mailbox access, follow tracking redirects or use the email date as a posting date.

### Yahoo Mail

Create a top-level **LinkedIn Jobs** folder in Yahoo Mail. Move existing alerts into it and use a [Yahoo filter](https://help.yahoo.com/kb/SLN36699.html) for future alerts. Generate a dedicated [Yahoo app password](https://help.yahoo.com/kb/account/sln15241.html) if your account supports it.

For automatic imports, put the app password alone on one line in a private UTF-8 file outside version control. In the local ignored `.env`, set `ECIA_LINKEDIN_YAHOO_ADDRESS` to your yahoo.com address and `ECIA_LINKEDIN_YAHOO_PASSWORD_FILE` to the absolute file path. Restart the API, scheduler and dashboard. The worker reads the file again for each search. Remove these settings and restart to disable automation.

**Search now**, recruiter searches, targeted collections and retries check Yahoo once per search. **Opportunities → LinkedIn → Check Yahoo now** runs only the mailbox check. No mailbox polling occurs while idle. The first import checks up to 100 recent messages. Later checks read up to 100 new messages at a time, oldest first. Any backlog carries over to the next search. Overview shows email and match counts or a retry notice. A failed mailbox check leaves the previous checkpoint intact and other sources continue.

**Opportunities → All roles** shows eligible Greek leads as **LinkedIn lead**. Use **Verification → LinkedIn leads** to isolate them. Both **All roles** and **LinkedIn** show a lead for up to 72 hours from the earlier of the first known alert and first import, even when a longer posting window is selected. Pasted leads without an email date use first import. An explicit posting age on a job card can shorten the window. Repeat messages never restart it. Use **LinkedIn → View older alerts instead** to review earlier leads. Cards with recognised closure notices and vacancies with past deadlines are excluded from both views.

The **Imported** date is separate from **Posted**. CV evidence for these cards is based on the job title. Open the listing to check the full duties and availability. A recently delivered alert can still point to an older or closed listing.

Without automatic imports, **Opportunities → LinkedIn → Yahoo Mail** offers a one-time read-only import of the latest ten emails. The form clears after submission. Use **Paste text** or **Email files** to avoid granting mailbox access.
