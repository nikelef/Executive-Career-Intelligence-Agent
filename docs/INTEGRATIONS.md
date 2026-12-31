# External interfaces

Live operation requires a successful application collection against the configured source. A valid parser or an available upstream endpoint alone is insufficient.

| Adapter | Supported interface | Operation |
|---|---|---|
| Greenhouse | Public Job Board API, jobs JSON | Anthropic board collected live |
| Lever | Public Postings API, paginated with limit and skip | Palantir and Kpler boards collected live |
| Ashby | Public Job Posting API, listed jobs JSON | Configured OpenAI board blocked by its robots.txt HTTP 401 during the live run |
| SmartRecruiters | Posting API, offset and limit | Bosch API path disallowed by robots.txt |
| Recruitee | Published careers site JSON offers and XML exports | Technomar Shipping, AEGIR-Marine and Angelicoussis onshore boards use JSON. ATG Europe uses the XML export on its approved careers host |
| Workable | Token-authorised jobs response shape or reviewed careers-page extraction | Fixture-tested mapping. Workspace credential routing still pending |
| Workable public widget | Published employer widget JSON, with explicit public posting locations | Live source for selected Greek employers, including Asso.subsea. The widget can provide vacancy metadata without full descriptions |
| Personio | XML export, with reviewed job URL template | Fixture-tested parser |
| Teamtailor | Public careers RSS, with offset and per_page | Implemented, awaiting a configured live board |
| HTML | JobPosting JSON-LD or reviewed CSS selectors | EFA Group public listings collected live across three pages. Supply an explicit empty-state selector if available |
| SAP careers sitemap | Employer-published job XML index and public HTML details | METLEN uses the full job index. BIC covers Anixi, Vestas covers Karystos and Bureau Veritas covers the Greece branch. |
| RSS | Feed entries for vacancies or sector recruitment signals | Supports next links. Supply the employer name for job feeds |
| Directory | Reviewed entry, name, link and optional next-page selectors | HELMEPA member collection is disabled. The website research command reads reviewed member directories as website evidence |

API and feed documentation. [Greenhouse](https://developers.greenhouse.io/job-board.html), [Lever](https://github.com/lever/postings-api), [Ashby](https://developers.ashbyhq.com/docs/public-job-posting-api), [SmartRecruiters](https://developers.smartrecruiters.com/reference/posting-api), [Recruitee](https://support.recruitee.com/en/articles/8213076-faq-api), [Workable](https://help.workable.com/hc/en-us/articles/115012944968-Comparing-careers-page-options), [Teamtailor](https://support.teamtailor.com/en/articles/11171756-rss-feed-how-to-guide)

## Direct employer checks for Greece

The local GEK TERNA integration keeps its original source ID and verifies the Workable account name before reading all departments. ECIA applies the usual worksite and eligibility checks to each posting. A registry refresh preserves separately configured local department restrictions.

The ELLAKTOR group links its REDS vacancies to the ELLAKTOR Workable account. ECIA checks the account name and evaluates each worksite separately. Lavinia Corporation publishes shore vacancies for multiple companies. Each card must name the hiring company, title and location and have a unique job link. This lets ECIA recognise an existing Laskaridis Shipping vacancy when it appears on both boards.

AKTOR, AVAX and Olympia Odos Operation use separate SmartCV accounts. ECIA checks that every vacancy link belongs to the reviewed account and corresponds to one card, then reads the matching job descriptions. A missing card, a second account or unexpected pagination makes the index incomplete. The optional `smartcv_name` checks the board name, such as AVAX S.A., while retaining the existing employer name in the database. General CV invitations are excluded and missing publication dates stay blank.

The ENERCON SAP index must have consistent page ranges, distinct rows and a stable total. The collector reads Greek detail pages, including rows identified by the country code GR. The listing title must match the page heading outside the description. The iGLASS board accepts only its own SmartCV account and matching job pages. It skips general CV invitations and leaves missing dates blank.

Eurobulk and Poseidon Marine Supplies are local monitors for changes in availability. A successful empty check requires the explicit shore notice at Eurobulk or a closed status on every reviewed Poseidon vacancy card. A changed layout, a new role or a missing closure marker requires review. The dashboard shows an incomplete collection until the changed listing can be handled safely.

## International publishers with Greek vacancies

The HTML adapter uses `options.public_index` for individual boards in `config/sources.yaml`. Each source needs its own approved URL, host list and collection method. Approving one employer does not authorise another account on the same platform. The Greek location and profile filters still run after collection.

* Ashby boards expose JSON in the public page. ECIA reads the data without evaluating scripts and checks the account, employer and visibility. BambooHR supplies a total and a separate opening record. Pinpoint links must point to the reviewed account. These collectors read Greek job details before saving a vacancy.
* AFRY lists countries and deadlines. Google Careers, Eightfold and SAP location searches must supply a consistent result count or a recognised empty result. An unsupported extra page or unrecognised search response leaves the search incomplete.
* Reed and Outer Space Jobs are indexes. ECIA checks the listing against the individual posting. An employer link can help identify duplicates. Direct employer verification requires a separate check against the employer source.
* Boston Dynamics uses the public careers page and a fixed, read-only pagination POST. The only variable is a page number from 2 through 20. Both requests require a permitted destination and robots policy. The collector does not follow POST redirects or submit applications.
* Page Executive covers the reviewed engineering, technology, operations and industrial searches. RSK and Salt follow the published next-page links. Their results describe the reviewed listings and may include no Greek positions.

## Athens consulting employers

The [BCG Greece careers board](https://careers.bcg.com/global/en/locations/greece), [PwC Greece careers search](https://jobs.gr.pwc.com/gr/en/search-results) and [Oliver Wyman Athens search](https://careers.marsh.com/global/en/oliver-wyman-search?keywords=Athens) publish vacancy data in their careers HTML. ECIA reads the embedded Phenom records, follows public offset pages and checks that every page agrees on the advertised total and that requisitions are unique. Each posting keeps its advertised location and publication date. BCG and Oliver Wyman are limited to local use. The main PwC board supplements its existing Workable board.

D ONE, PLANET, OCTANE and VK PREMIUM have individually registered public Workable boards. Existing EY, Deloitte, Grant Thornton, Forvis Mazars and PRIORITY sources remain part of the Greece search. The Greece market tag identifies publishers with Greek operations. Individual vacancy eligibility and profile relevance still use the deterministic rules.

[McKinsey Athens](https://www.mckinsey.com/careers/search-jobs?cities=Athens) and [Bain Athens](https://www.bain.com/careers/find-a-role/?filters=offices%281552714%29) are recorded for manual review because their terms restrict automated access. [KPMG Greece](https://kpmg.com/gr/en/careers/search-and-apply/experienced-professionals.html) links to a SmartRecruiters board whose public posting API is blocked by its robots policy. [Accenture Greece](https://www.accenture.com/gr-en/careers/jobsearch) has a public search interface with dynamically loaded positions. Both retain manual review links. Exact advertiser names are registered for discovery through independently approved Greek job boards.

## Hiring radar

The protected `GET /api/radar?days=7` endpoint also accepts 14 and 30. It reads stored Greek postings and 30 days of dated company developments. The dashboard starts with seven days. The result separates the publication evidence, signals, score components and suggested actions. The [hiring radar guide](USER_GUIDE.md#hiring-radar) explains the thresholds and scope.

`POST /api/radar/refresh` queues eligible RSS sources through the collection worker. A queued or running search covering every eligible feed is reused. The response includes the search ID. Each execution records the number of feed entries read and new signals saved. Search history retains the standard collection outcome. Zero vacancies is expected for an announcement feed.

The local Athens Exchange route uses the [issuer announcements feed](https://athens.euronext.com/en/rss/issuer-announcements). The registry entry defaults to disabled and pending on a new installation. The local operator authorised this exact feed. The collector accepts the publisher's date parameter on the same HTTPS path and checks the title, publication dates and issuer link host. It never follows article links. Energia.gr is restricted to local use. Hellenic Space Center and Naval News retain their separate source policies.

Manual citations use `POST /api/radar/announcements` and `DELETE /api/radar/announcements/{id}` locally. The disabled manual source has no permitted hosts. `PUT /api/radar/announcements/{id}/company` stores a reviewed employer ID or clears it with a null ID. The original source facts remain unchanged. No announcement or manual citation enters vacancy ingestion, verification, ranking or application history.

## Daily brief and company watchlist

The protected `GET /api/brief` endpoint accepts `window=unread`, `today` or `week`. It reads stored evidence, with no external requests. `PUT /api/brief/reviewed` takes the displayed `as_of_utc` timestamp as `through_utc`. The reading position can only move forward. `GET /api/watchlist` lists registry employers, recent match counts and suggested employer IDs. `POST /api/watchlist` accepts an `employer_ids` list and `DELETE /api/watchlist/{employer_id}` removes a watch. Profile deletion clears both the watchlist and the reading position.

Display grouping compares employer, normalised title and listing URLs. Distinct public links need a matching location, dates within 14 days and substantial matching descriptions. An eligible LinkedIn alert can appear as a possible copy. Ambiguous groups stay separate. Grouping and watch preferences leave verification, ranking, application history and collection policy unchanged.

## Greek employer indexes

The public advertiser catalogue in `config/advertisers.csv` records the originating board, account ID, published label, sector, existing seed when applicable, possible overlap and original observation date in UTC. ECIA constructs the account and search URLs from fixed HTTPS paths, accepting only numeric CareerNet identifiers or Jobfind profile UUIDs. The catalogue grants no host permissions. Importing the registry retains existing routes, decisions and observations.

The advertiser refresh selects the three enabled parent boards by ID. Directory observations are recorded separately from vacancy executions. The account ID and normalised advertiser name must agree on the same board. A conflict blocks account approval. An absent account retains its last observation. Each change of evidence state appears in onboarding history. Each account requires a separate operator approval, adapter validation and collection. Repeated ads remain subject to normal vacancy deduplication.

The protected `GET /api/publishers/discovery` endpoint reads public Greek vacancy history, reviewed employer directories, registry entries and the latest readable `directory_accounts` observation from each board. It excludes local alert imports. Sector, platform and overlap hints do not change eligibility, ranking or access policy. `POST /api/publishers/discovery/{key}/stage` rechecks the supplied name against stored evidence and creates a disabled source with an empty host list. The request cannot supply a destination.

The protected `POST /api/onboarding/advertisers/approve` endpoint accepts individual source IDs, account URLs, evidence URLs and confirmations. Any invalid selection cancels the entire submission. `POST /api/onboarding/advertisers/validate` queues only confirmed accounts due for review. Approval is checked again when preparing the feed checks. A parent board search, an account validation and a vacancy collection have separate persisted outcomes.

`GET /api/publishers/performance?days=7` also supports 30 and 90 calendar days. See [Source performance](USER_GUIDE.md#source-performance) for attribution and rate definitions. Direct checks record the source ID. Older checks without that ID count only when the current vacancy URL still matches exactly. For publishers with several listing categories, identical previews can reuse a successful detail during one collection. The execution records the number of reused details. Failures, changed previews, other publishers and later searches cannot reuse those results.

CareerNet account searches check the selected employer on every page, the advertiser on every card and the total across pages. The general board permits up to 75 pages and Marine CareerNet up to 30. A zero result requires a matching selected employer, an explicit empty notice and no conflicting cards, positive count or next page.

Jobfind validation and collection each fetch the employer listing. For up to 15 minutes within that run, collection can reuse a successfully parsed detail once for the identical account, search URL and advertisement URL. It rechecks the account label, listing count and advertiser, and fetches any new details. A `no-store` response cannot supply a reusable detail. Execution statistics record reuse.

The [Marine CareerNet list](https://marine.careernet.gr/jobs) includes abbreviated descriptions. ECIA reads individual ads from the previous seven days and checks site management, supervision and engineering ads even when older. The destination path and title must match the listing and the ad body must be present. A mismatch leaves the check incomplete. If a site role explicitly assigns work at an overseas shipyard, ECIA holds it for location review even when the listing names a Greek office. Previous work abroad alone does not trigger the hold.

Outside the detail window, ECIA stores the abbreviated card as an observation. A matching dated card marked `listing_only` retains the full description when the employer, title, URL, location and opening text agree. An edit on the actual job page takes precedence.

For older installations, `python -m app.cli restore-marine-details` recovers eligible active descriptions from matching observations already stored locally. The command stops at conflicting evidence for each ad and records the originating observation in vacancy history. It rescores recovered descriptions without changing discovery, publication or verification dates. It performs no network reads. Use `python -m app.cli rescore` to recalculate scores across the rest of the database after updating matching rules.

The two general CareerNet searches and the [Jobfind employer directory](https://www.jobfind.gr/Companies/List/all/GR/Etaireies) look for names in `greek_advertisers`. A full search records the directory check separately from Jobfind vacancy collection. A unique matching account is saved as a lead. Source Onboarding requires approval of that exact account before a live validation. An ambiguous name, a link to another domain or a generic job search cannot activate a source.

Jobfind company profiles may omit the vacancy table. ECIA derives the individual search from the approved profile. Static approvals in `config/onboarding.yaml` also specify the reviewed search URL. The employer identifier must match the profile. ECIA follows only the next consecutive page on the same account search, with a limit of 28 pages. Every page must name the same employer and show the same advertised total. The distinct ad links across all pages must reconcile to that total. The collector folds literal line breaks into spaces before parsing structured ad data and checks the detail URL and hiring organisation for each job.

The [MILTECH](https://www.jobfind.gr/JobAds/all/all/GR/Theseis_Ergasias?bg=17826e92-60f7-460e-a49f-7bf2601dd4ca/) and [ENVIROPLAN](https://www.jobfind.gr/JobAds/all/all/GR/Theseis_Ergasias?bg=e89a6050-32e0-4419-9bc3-9fe45caf71c8/) searches can return an explicit zero for their named account. This says nothing about other boards. The [ICAP account](https://www.jobfind.gr/JobAds/all/all/GR/Theseis_Ergasias?bg=cac2b178-7f90-4581-a49e-11d0ed15e108/) carries the Outsourcing Solutions label. The Executive Search collector accepts only individual ads whose structured advertiser identifies that division. A group search without an attributed ad remains inconclusive.

The local Archirodon and Piraeus Port Authority searches read the employer-specific public listing on Evolc. They check the company label and total, keep job links and listing metadata only, and leave relative posting dates unknown. The search fails if the index requires another page. These indexed accounts cover advertisements on the named service. Only direct employer evidence can establish employer verification.

Scytalys uses its own SmartCV board. Maran Dry and Maran Tankers have separate SAP search tables. ECIA skips ongoing officer and candidate intake links on those boards.

[Cenergy Holdings](https://cenergyholdings.com/careers/) directs applicants to Hellenic Cables and Corinth Pipeworks. ECIA checks both published SAP lists, validates the subsidiary on each job link and keeps the hiring company shown on the card. The group search requires both lists to succeed. Its observations can overlap with the subsidiary searches. The underlying vacancies remain deduplicated.

WhereWeWork Greece is paused under [section 4.8 of its terms](https://www.wherewework.gr/el/oroi-kai-proypotheseis). The register retains its history and excludes the restricted route from automatic collection and reverification.

## Greek shipping companies

[INTERTANKO](https://intertanko.com/about-us/membership/member-search) publishes a country filter. ECIA reads its public form over HTTPS and sends only the Greece selection, empty search keyword, current form token and page number. It refuses POST redirects and never caches this search. Each page must keep Greece selected, identify the requested page and agree on the number of pages. Only Full Members with a published Greek office address can be validated. A country alone or a combined company label stays pending. The collector skips associates.

The [WIMA directory](https://wima.gr/en/members/) lists equipment suppliers and marine service companies. Only individually approved company profiles are read. The profile name must match and its address must identify Greece or a Piraeus postal address. New or renamed profiles require review. The [GSSCA](https://www.gssca.gr/) and [HEMEXPO](https://hemexpo.gr/members/) entries use individual reviews of member links and company office pages. None of these reviews grant permission to collect vacancies from a member website.

The [Hellenic Shipbrokers Association](https://www.hsa.gr/members/) publishes separate lists for individual brokers and companies. ECIA reads only the Companies panel. It checks each reviewed company name against its business address and records the listed website when provided. A missing entry or an uncertain address leaves the run incomplete and preserves prior evidence. New names require review. Directory results do not count as vacancy searches.

For HTML boards, `listing_scope` restricts both vacancies and empty notices to one reviewed section. Missing, duplicate or contradictory sections fail the check. A sea-going department cannot establish that the shore department has no vacancies. A Workable account configured with `widget_name` must return the expected employer label even when the vacancy list is empty.

[Pantheon Tankers](https://pantheontankers.com/careers) and [Alpha Gas](https://alphagas-sa.com/careers) publish separate shore and crew sections. ECIA checks only the onshore section. [Centrofin](https://www.centrofin.gr/careers-ashore/) spreads numbered shore vacancies across nested columns. Each heading must have its own duties and qualifications. A numbering gap or missing list requires review. The office address and the time of collection supply neither the job location nor its posting date.

The [MARPRO feed](https://careers.marpro-group.com/jobs.rss) and [RightShip board](https://job-boards.eu.greenhouse.io/rightship) have international coverage. [ShipNet](https://www.shipnet.no/company/careers) publishes a separate open vacancies section. Each posting needs its own location evidence to enter the Greece results.

The [Faststream Greece search](https://www.faststream.com/jobs/greece-1) is a regional listing. Its index can label an ad Greece while the detailed address identifies a different country. ECIA uses the individual job data for eligibility. Missing details result in an incomplete check.

[Fleet Management Limited](https://www.fleetship.com/careers) links to a division of the Caravel careers site. ECIA checks the advertised result range and pagination against the number of unique job links. It reads the location from the facility column and requests descriptions of recent postings.

[Minerva Gas](https://www.minervagas.com/join-our-offices/) directs office applicants to the [Minerva Marine board](https://apply.workable.com/minerva-marine-official/). The shared route counts once. An individual ad requires separate evidence before it can be attributed to a subsidiary.

## ISG Greece

The [Greek office](https://www.isg.com/en/office/greece/) links to the [public job portal](https://www.isg.com/jobs/search/index.jsf). Section II of the [imprint](https://www.isg.com/jobs/templates/includes/footer/imprint.jsf) permits private, non-commercial use. This collector runs locally only.

ECIA opens the search over HTTPS. If the portal supplies its numeric window identifier on the same path with an HTTP scheme, ECIA uses only the identifier on the original HTTPS address. It never requests the unencrypted URL. The only approved POST selects the Greece location on that public search form. Requests use the same host checks, robots rules, pacing and size limits as other collectors. The response is never redirected or cached. Application, profile, contact and saved search actions are unavailable to the collector.

The returned count must equal the number of unique job cards and every location must include Greece. A zero requires an explicit empty table message. A truncated page fails validation. Multi-country advertisements remain subject to the Greece-only eligibility check. The stored links exclude temporary window identifiers.

## SAP careers sitemaps

The HTML adapter accepts `sap_job_sitemap` for individually reviewed sites. Each XML entry selected for collection must point to a job on the same HTTPS host. The collector reads at most 5,000 index entries and 500 distinct detail URLs. When `sitemap_path_prefixes` is set, coverage applies only to those routes. A missing matching route requires review. Collection uses the normal host checks, robots rules and pacing throughout.

Dates come from the job page. Sitemap modification dates do not indicate when a vacancy was posted. The Greek office tag alone cannot establish job location. Labeled pages supply their own locations. For METLEN, the configured site prefix must occur on both the original and final employer job URLs to assign a location from the URL. General submissions, posts without usable locations and positions abroad stay outside the Greek vacancy results.

## AI providers

ECIA uses documented HTTP APIs via httpx so the adapter boundary stays provider-independent. The model identifier is operator-supplied. OpenAI uses Responses, Anthropic uses Messages, Gemini uses generateContent, Ollama uses Chat and custom compatible HTTPS hosts use Chat Completions. This delivery exercised those shapes with mocked HTTP. Provider activation depends on credentials, consent and installed or available models.

Provider references. [OpenAI Responses](https://developers.openai.com/api/reference/resources/responses/methods/create), [Anthropic Messages](https://platform.claude.com/docs/en/api/messages/create), [Gemini API](https://ai.google.dev/api/generate-content), [Ollama Chat](https://docs.ollama.com/api/chat)

## Source policy and credentials

LinkedIn, Indeed and restricted sources remain discovery seeds. LinkedIn website collection stays disabled. [LinkedIn alerts for Greece](USER_GUIDE.md#linkedin-alerts-for-greece) are processed from supplied files, pasted text or explicitly authorised Gmail, Graph or TLS IMAP alert imports. Use `--linkedin-only` for a dedicated mailbox import. ECIA retains accepted cards as indexed evidence under `local-job-alerts` and deduplicates by LinkedIn job ID. It strips tracking fields and excludes manual imports from automatic vacancy verification. An import does not count as a live publisher search.
