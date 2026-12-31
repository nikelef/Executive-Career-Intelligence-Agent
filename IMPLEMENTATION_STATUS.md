# ECIA implementation status

## Personal shortlist and Overview performance on 31 December 2026

Overview now shows 30 days of dated public matches in Greece. With the saved results from search 233 there were 112 matches, nine eligible Strong or Priority picks and five picks directly verified in the previous seven days. The recent view showed 15 roles. The daily report and direct entry to Opportunities still use 72 hours.

The local shortlist uses reversible Interested and Pass feedback. A difference of two votes within a recognised technical field can change reading order within the same verification group and tier. Similar titles appear later in an otherwise comparable group. All records remain available. Eligibility, qualification checks, scores and application history are independent. No new model or external service is involved.

On the same SQLite snapshot at 21:30 UTC, warm Overview execution fell from 6.40 to 1.66 seconds. The 30-day vacancy list went from 6.47 to 1.14 seconds. These are individual local handler measurements. The original Overview fields and vacancy records matched the baseline digests. The live compact run summary was 714 bytes compared with 37,597 bytes for the 80-run history. Paging and filtering use a separate read-only endpoint.

Alembic revision 0005 adds indexes for dated matches, observations and publisher executions. Upgrade, downgrade and re-upgrade passed on disposable databases. The live SQLite database passed the schema, integrity and foreign-key checks. A pre-upgrade backup is stored outside Git. The process retains a digest and match flags for the last CV skill comparison, rechecking the document pin on every call.

## Greek leadership scoring review on 31 December 2026

The comparison used the 384 active Greek profile matches stored after search 232. Of 29 executive records, 14 had no professional experience points. Eight of those had fewer than 160 characters of description. Eleven other executive records matched one professional skill.

Marine CareerNet cards could replace full job descriptions after the seven-day detail window. ECIA now distinguishes the two kinds of observation. The local repair restored 115 descriptions, including 35 existing matches. Repeating the repair changed zero records. Restoring text alone changed 12 scores in a separate rehearsal.

ECIA now recognises additional Greek and English skill wording and matches four kinds of leadership responsibility to employment history. The dashboard shows supporting phrases. The local update re-evaluated 168 records, changed 69 profile match scores and moved 49 to higher tiers. It preserved the eligibility decisions, application status, discovery dates and publication dates. Weights and thresholds are unchanged.

Before checking availability, Strong or Priority scores increased from 15 to 35 across the same records, including an increase from two to 11 among executive roles. ECIA checked 42 individual pages. Six ads were explicitly expired, four checks were inconclusive and 16 pages had a verified application route. One additional higher-tier record remained manual. The 30-day view showed **10 Strong or Priority matches, up from five**, with five verified application links. The 72-hour view had no Strong or Priority matches.

All 633 offline tests passed with one Starlette test client deprecation warning. The migration cycle, SQLite integrity and foreign keys, Ruff, mypy, API totals and dashboard evidence check passed. The local report is `data/exports/greek-leadership-score-review-2026-12-31.xlsx`.

## Greek leadership roles on 31 December 2026

Review 231 recorded site checks and a targeted review of existing Greek roles. The local ledger covers 57 homepages and three existing feeds. Of the homepages, 48 were readable, seven were blocked by access or destination policy and two were temporarily unavailable. Tototheo stays under manual review because four openings suggest a choice of worksite but all four detailed records identify Cyprus.

Search 232 finished at 01:29 Athens time. All five employers supplied listings. ELLAKTOR contributed three first discoveries, Olympia Odos Operation eight and Lavinia Corporation one. Lavinia also listed a known Laskaridis Shipping vacancy. AKTOR and AVAX supplied full descriptions for 28 and 57 existing jobs respectively. Comparing all 98 listings with the backup confirmed that existing first-seen and publication dates were preserved.

One of the 12 discoveries matched the profile at the Lower tier. The refined title and responsibility checks separately identified 14 matches already on file, four executive and ten senior. Two scored Exploratory and 12 scored Lower. Of the 15 direct employer matches checked individually, seven had a confirmed application route, seven were employer-listed and one was inconclusive. The latter still appeared in DEMO's public feed. Five additional recruiter listings retained their prior verification status.

Greek publisher coverage increased from 652 of 722 to **655 of 725 (90.34%)**. Global coverage reached **796 of 1,492 (53.35%)**. Of the 696 without operational coverage, 690 are outside daily search. The number of operational direct employers tagged GR in maritime, energy and industrial rose from 107 to 110.

All 617 tests passed with one Starlette test client deprecation warning. The migration cycle, schema, SQLite integrity and foreign key checks, Ruff, mypy, API totals and dashboard direct employer filter passed. The local report is `data/exports/leadership-employers-2026-12-31-run-232.xlsx`.

## Direct employers in Greece on 31 December 2026

After full search 228 finished, review 229 recorded the checks for registered sources. The local review ledger covers 36 employer websites and the existing GEK TERNA board. Of the 36 homepages, 26 were readable, six blocked access and four were temporarily unavailable. The ISOMAT SAP account stays manual because its robots policy disallows the route. The site previously attributed to Avin International disclaims affiliation. ECIA retained the original evidence and removed that website from the pending source.

Search 230 finished at 01:05 Athens time. All five collections succeeded. GEK TERNA supplied 107 Greek listings across all departments, up from 11 in search 228. iGLASS supplied 12 and ENERCON supplied three. Eurobulk and Poseidon Marine Supplies showed explicit evidence of no current openings on their monitored pages. Both monitors require review when the page changes before importing new vacancies.

Of the 122 Greek listings, 111 were first discoveries. The five new eligible profile matches comprised one Exploratory executive role and four Lower matches. Separate checks confirmed active application routes for two. The other three remained employer-listed. The broader GEK TERNA feed qualified for the 30-day executive search, which now includes 24 publishers.

Greek coverage rose from 648 of 718 to **652 of 722 (90.30%)** and global coverage rose from 789 of 1,488 to **793 of 1,491 (53.19%)**. ENERCON reused its existing registration. Across maritime, energy and industrial sources, the number of operational direct employers tagged Greece rose from 103 to 107. Use **Source performance → Direct employers only** to inspect the feeds by sector.

All 592 tests passed with one Starlette test client deprecation warning. The migration cycle, SQLite integrity and foreign key checks, Ruff, mypy, the local API and the dashboard filter passed. The local workbook is `data/exports/direct-employers-2026-12-31-run-230.xlsx`.

## Executive publisher prioritisation on 30 December 2026

Full searches rank operational publishers by first discoveries of eligible Greece-based executive and high-scoring senior matches over 30 calendar days. A simulated full search retained all 1,715 registry entries. **Overview → Source performance → Search ranked publishers** runs just the filtered ranked publishers for the selected 7, 30 or 90 days. The worker rechecks each approved route before collection.

Search 227 ran from 23:51 to 23:55 Athens time. All 23 publishers completed, including two explicit zero results. The 2,031 Greek listings included no first discoveries. The search saw 26 of the 33 historical qualifying records again. The other seven remain inconclusive. The dashboard and database agreed on 648 of 718 Greek publishers (90.25%) and 789 of 1,488 overall (53.02%).

All 587 tests passed with one Starlette test client deprecation warning. The migration cycle, SQLite integrity checks, Ruff, mypy and the local dashboard check passed. The local workbook is `data/exports/executive-publishers-2026-12-30-run-227.xlsx`.

## Greek coverage after resuming on 30 December 2026

At 23:22 Athens time, the dashboard and database agreed on **648 of 718 Greek publishers (90.25%)**. The target was 647. The original 615 publishers accounted for 545 successes. The 103 newly approved advertiser accounts all passed validation and live collection, including all 64 seen in earlier directory snapshots. Global coverage reached 789 of 1,488 (53.02%).

Search 207 retried only Randstad Greece and returned 189 previously known vacancies. Searches 209–216 produced 217 Greek listings, including 190 first discoveries and no new profile matches. Of the 103 accounts, 102 supplied Greek vacancies and one had only an overseas listing.

Runs 223–225 confirmed Clyo Mykonos on the Jobfind profile, in all 36 filtered ads and in the subsequent collection. All 36 ads matched earlier ORA listings by identifier, URL, publication date, title, description and location. The existing account now uses Clyo. The older versions remain linked as superseded, preserving the original first-seen dates, employers and observations. The unmatched ORA entry remains unchanged. Run 226 recorded an ISD connection failure and a TITAN DNS failure.

All 584 offline tests passed with one Starlette test client deprecation warning. The migration cycle, schema, Ruff, mypy and SQLite checks passed. The local workbook is `data/exports/greek-coverage-resumed-2026-12-30-2322.xlsx`.

## Greek publisher follow-up on 30 December 2026

The original target of nine additional successful publishers assumed a fixed register of 615. Search 207 found an identity mismatch on a Jobfind account previously used by ORA Hospitality. The directory now shows Clyo Mykonos. The account needs independent profile and advertisement evidence before any change. Historical vacancies retain their original attribution.

The operator approved 103 named advertiser accounts, 39 from the current directories and 64 from earlier observations. The approvals and exact listing methods are recorded locally. Searches 209–216 cover the 103 accounts once each. At 18:53 Athens time the register held 718 Greek publishers, of which 544 were operational. The 90% target requires 647 successes. Run 222 validated the listings of Atlas Maritime and Hellas Confidence Shipmanagement. Their collections remain in search 209. Validation alone adds no coverage.

Reviews 208 and 217–221 found no additional complete, permitted feed. The new TITAN hostname did not resolve. PPC Renewables stays under manual review because the site limits storage and blocks access to job documents. The local review history records these findings separately from vacancy collections.

**Overview → Resume paused searches** requeues only the listed operator-paused searches. The existing worker skips finished source executions and recorded onboarding checks. Interrupted collections are retried from the start of that source. The local checkpoint and permission roster are under `data/exports/` outside Git.

## Publisher coverage, phases 9–12 on 30 December 2026

**Phase 9.** Live runs 201, 205 and 206 restored three of nine previously enabled publishers with issues. RSK and ΒΙΚΡΕ returned successful empty results for Greece. Randstad Greece on Jobfind supplied 189 Greek vacancies, seven of them new. Jobfind now discards a listing if its result count changes during pagination and allows one complete retry. Older CareerNet accounts can use the explicit empty notice on the exact approved first page when the account selectors match.

ISD and TITAN Greece had connection problems. Archirodon and Boston Dynamics need listing review. iSea lacked a specific advertisement or explicit zero result. WTS disallowed access. The expansion queue also includes 19 feeds needing a supported route and 436 website records classified using stored evidence.

One-time checks in runs 202–204 covered five of those websites. Stealth Maritime's new homepage identified the company and linked to Careers. The link was recorded without opening it. Allseas Marine returned a default server page. OTE yielded no readable homepage. Samos Steamship could not be reached. INTRAKAT's robots policy could not be read and the company may overlap the existing AKTOR publisher. No ongoing access was granted and no new feed was activated.

**Phase 10.** Source performance ranks publishers over 7, 30 and 90 calendar days using profile matches, Strong and Priority results, exclusive listings, direct verification, collection reliability and focus sector. The score only orders reviews. From 24 to 30 December in Athens, 21 publishers supplied 40 profile matches among 2,963 newly discovered Greek vacancies. CareerNet.gr supplied two Strong matches and Randstad Greece public jobs supplied one. None reached Priority. The counts include subsequently closed roles.

**Phase 11.** Coverage counts publishers whose latest live collection succeeded. Only 692 of 1,385 registered publishers were enabled. Recovering all six remaining issues would raise global coverage to 49.96%. At the current registry size, both goals require additional publishers to complete approved live collections.

| Market | Operational | Registered | Coverage | Goal | Additional successes | Minimum from disabled publishers |
|---|---:|---:|---:|---:|---:|---:|
| Global | 686 | 1,385 | 49.53% | 60% | 145 | 139 |
| Greece | 545 | 615 | 88.62% | 90% | 9 | 5 |

**Phase 12.** Publisher discovery ranks 1,329 leads, with 122 held for identity review. The hiring radar shows recent postings for 63 leads. No lead had corroborating growth or an attributed announcement. A local Qwen3 4B batch produced eight additional advisory suggestions. Ten leads have saved AI evidence. Neither AI suggestions nor announcements change vacancy scores, eligibility or source permissions.

Alembic revision 0004 passed an isolated upgrade, downgrade, re-upgrade and schema comparison. The live schema, SQLite integrity and foreign keys passed inspection. All 573 offline tests passed with one Starlette test client deprecation warning. Ruff and mypy passed. After an unused import was removed, 39 focused tests passed. The local dashboard rendered the five website checks, one careers link, weekly performance and ten leads with AI evidence. The dated exports are in `data/exports/` outside Git.

## Local discovery, phases 5–8 on 28–29 December 2026

**Phase 5.** The installed local model is Qwen3 4B. No larger model was tested or downloaded. The first CV prompt exceeded the old 65-second deadline. Compact prompts and sequential requests completed four saved CV comparisons in 13–35 seconds each and a two-order excerpt comparison in 34 seconds total. In a separate synthetic bilingual exercise, 4B distinguished six of six technical disciplines and three of six source types. This small exercise informs the design. It does not estimate accuracy on real listings. Source identity and policy stay under registry controls.

**Phase 6.** The new local discovery pass links a supplied duty to work or project evidence and stores only advisory results. Two final batches evaluated 16 candidates outside the ordinary matches. Each had a selected excerpt. This demonstrates coverage of a prefiltered sample. It cannot establish suitability, professional experience or seniority. The rolling seven-day view showed 15 after midnight in Athens.

**Phase 7.** The source view combines recent AI evidence with existing employer discovery and publisher history. No additional collection runs or source activations were made. Comparison against the backup found identical match criteria, scores, gates and eligibility for 10,559 stored vacancies, with unchanged settings and permissions across 1,677 source records.

**Phase 8.** The hiring outlook requires relevant evidence alongside comparable posting growth or an attributed event. Separate, reversible feedback suggests fields to explore or narrow. The dashboard and local API were exercised with saved data. Alembic revision 0004 passed an isolated upgrade, downgrade and re-upgrade and the live schema check. The offline suite passed 561 tests. After adding a regression for growth in unrelated occupations, 61 focused tests passed, including that new case.

## Scientific and research matching on 28 December 2026

The new **Scientific & research** filter groups scientific and research engineering roles by evidence in the vacancy and profile. It distinguishes work history from independent projects. The same scoring weights, qualification checks and visibility windows apply to all role groups.

The local rescore checked 10,559 saved vacancies and rescored all 9,370 Greece-based records. Six additional records matched and four existing matches moved into the new group. Active Greece-based matches rose from 344 to 350. Among the 14 active records with “scientist” in the title, matches increased from three to six. Comparison against the backup found no lost matches or changes to scores, eligibility, gates, verification, status or posting dates.

The API returned two scientific matches over three days and three over 30 days. Seven other records fell outside the current views. These counts describe stored listings. The rescore did not contact publishers or confirm that any opening remained available.

## Hiring radar on 28 December 2026

The [hiring radar](docs/USER_GUIDE.md#hiring-radar) is available under Overview and Opportunities. ECIA compares dated Greek postings over consecutive 7, 14 or 30 day periods. Growth needs corroboration from publishers present in both periods. The ranking lists its inputs and suggested follow-up. Job scores, eligibility, verification and applications remain separate.

The operator authorised a live review of the exact Athens Exchange issuer RSS route. Checks 192–194 recorded unsuccessful URL comparisons while inspecting the feed's date parameter. Check 195 confirmed the same HTTPS host and path, the issuer feed title and 20 dated links on that host. ECIA then enabled this source locally. Other retired corporate sources stayed disabled.

Search 196 completed four announcement collections. It read 20 entries from Athens Exchange, 50 from Energia.gr, 10 from Hellenic Space Center and 10 from Naval News. Two new international items were classified. Review of the saved evidence distinguished a partnership intention and an existing contract amendment from new awards. Neither qualified for the Greece radar. All four executions recorded zero vacancies. No article links were fetched.

The 30-day announcement list contained eight dated developments with Greek context. Seven remained unassigned and one had a possible registry name match. The operator can review and clear company links locally. Press releases, business articles, procurement and funding notices can also be saved as manual public citations. These entries grant no collection permission.

| Days per period | Employers | In default focus | Rising in focus | Clusters in focus | Dated roles across both periods |
|---|---:|---:|---:|---:|---:|
| 7 | 52 | 18 | 5 | 12 | 418 |
| 14 | 82 | 25 | 6 | 18 | 730 |
| 30 | 212 | 86 | 22 | 63 | 2,475 |

These are snapshots through 28 December in Europe/Athens. Each focus list also includes one company based on an announcement alone. The local CSV snapshots under `data/exports/` include `radar-7d-2026-12-28.csv`, the equivalent 14 and 30 day comparisons, `radar-announcements-2026-12-28.csv` and `radar-feeds-2026-12-28.csv`. The company tables cover all qualifying employers before display filters.

The live Streamlit server rendered Overview, Hiring radar, Companies, Announcements, Add citation and Daily brief. Database checks reconciled the dated roles, source IDs, employer IDs, score components and time windows. Vacancy, observation, history, profile match, watch and briefing checkpoint counts were unchanged. SQLite integrity and foreign key checks passed. The radar reuses the existing intelligence and execution tables. Alembic reported no pending schema changes at revision `0003`.

All 521 offline tests passed, with one upstream Starlette test client deprecation warning. Ruff and mypy passed. Live results above come from persisted feed executions and local dashboard checks.

## Daily brief, company watches and approved accounts on 28 December 2026

**Overview → Daily brief** displays local changes since the last explicit review, today or the past seven Athens calendar days. Deadline reminders within 72 hours remain visible after review. The mobile HTML download includes links to the original listings. **Opportunities → Watchlist** lets the operator select employers or review up to 30 suggestions based on recent matches. Watches can surface additional Greek vacancies and leave the underlying eligibility and ranking unchanged.

Likely copies appear together for reading. Conflicting identities, multiple competing matches and generic application forms do not justify grouping. Source links, vacancy IDs, verification and applications remain separate. A LinkedIn alert can appear as a possible copy and cannot verify a vacancy. The [user guide](docs/USER_GUIDE.md#daily-brief-and-company-watchlist) covers the reading position, filters and watches.

The operator approved the 190 pending catalogue accounts and 159 additional accounts identified in the board review. ECIA recorded the exact account URL, directory evidence and approval time separately for each. The 349 accounts comprise 290 Jobfind, 28 CareerNet and 31 Marine CareerNet accounts. The authorisation covers these observed accounts only. Directory names, website leads and future discoveries still require review.

Searches 177–185 checked all 349 accounts. The first pass established 314 operational publishers. Search 186 rechecked three CareerNet accounts after support for the Greek empty notice and longer result sets. Searches 187–190 rechecked Jobfind accounts after handling line breaks in structured ads and checking paginated account results. **Settings → Advanced → Source onboarding → Advertiser accounts** now shows approved accounts and can filter to those awaiting a successful collection.

| Board | Approved | Successful live collections | Of which empty | New Greek vacancies | New profile matches |
|---|---:|---:|---:|---:|---:|
| Jobfind | 290 | 289 | 9 | 1,993 | 8 |
| CareerNet | 28 | 28 | 8 | 542 | 10 |
| Marine CareerNet | 31 | 31 | 14 | 0 | 0 |
| **Total** | **349** | **348** | **31** | **2,535** | **18** |

The 348 successful accounts returned 2,929 Greece-based listings. First-discovery attribution counted 2,535 new Greek vacancies. None of the 18 new matches reached Strong or Priority. ManpowerGroup Greece on Jobfind had no individually attributable advertisements and remains approved but disabled. Its next eligible check is 29 December at 15:24:45 Athens time.

At 16:04 Athens time, 690 of 692 enabled vacancy publishers were operational across 1,385 registered publishers. The total includes 365 indexed publishers. Separate accounts may cover the same employer or advertisement. The Greek market tag covers 547 operational publishers among 549 enabled and 615 registered. The earlier discovery figures below describe the state before approval.

Local exports in `data/exports/` include `advertiser-activation-2026-12-28.csv`, the refreshed publisher discovery list with 1,273 leads and the 7, 30 and 90 day source performance tables. The advertiser review CSV is the earlier catalogue snapshot. The activation CSV records all 349 decisions, validation attempts, live outcomes and counts. An independent database query reconciled each account with its approval, allowed hosts, collection outcome and first discoveries.

Alembic revision `0003` stores company watches and the daily reading position. A fresh SQLite database passed upgrade, downgrade to `0002` and upgrade to head. The local database passed schema comparison, integrity and foreign key checks. All 498 offline tests, Ruff and mypy passed. Streamlit checks against the local API confirmed 349 approved accounts and one awaiting a successful collection. The daily brief and watchlist checks preserved the operator's reading position and selection.

## Publisher performance and discovery before account approval on 28 December 2026

Search 176 retried TITAN Greece after its cooldown. At 14:50 Athens time the registered iCIMS hostname again failed DNS resolution. The result is recorded as temporarily unavailable. The next eligible retry is at 16:50 Athens time. iSea is awaiting advertisements, Bosch is manual and Green Recruitment Company remains operational. There are 342 operational vacancy publishers out of 344 enabled and 1,226 registered. The target of 500 requires another 158 operational publishers.

The local dashboard now compares publisher performance over 7, 30 and 90 Athens calendar days. In the seven days starting 22 December, 2,451 of 2,492 attempts succeeded (98.35%). There were 392 first discoveries of Greek vacancies, 19 profile matches, three Strong matches and no Priority matches. CareerNet.gr first supplied eight of the matches, Jobfind three and Randstad Greece two. Of 65 publisher and vacancy pairs checked, 41 had a latest result of verified active. The 30-day and 90-day totals are identical because the available vacancy observations start on 9 December. Both windows contain 6,708 first discoveries, 313 profile matches, 13 Strong and three Priority, with 10,599 of 10,875 attempts successful (97.46%). Independent database queries verified the totals within the monitoring scope.

Search 175 completed all three approved parent boards, returning 201 Greece-based listings and no new vacancies. Jobfind reused one successful detail for an identical preview. ECIA retained the normalized directory identities separately. Ten further Jobfind accounts joined the original 180. Across these 190 pending accounts, 151 appeared in the latest directories and 39 retained earlier evidence. All 190 were disabled with pending policies, no approved hosts and no individual feed approvals, validation attempts or collections.

The local discovery snapshot contains 1,622 candidates. These include 574 existing registry leads and 190 pending advertiser accounts, plus 159 unregistered board accounts, 286 directory employers and 413 vacancy-derived employer names. The automated screen found 1,033 with a recorded website or account link and no flagged overlap or identity conflict. Of these, 594 have a Greek market tag. These counts describe leads for review. They do not establish unique employers, working feeds or access permissions.

The local exports under `data/exports/` include `specialist-review-2026-12-28.csv` with six candidates apiece for shipping, energy and infrastructure, aerospace and defence, industrial and technology, and recruitment. The full lists are in `publisher-discovery-2026-12-28.csv` and `advertiser-review-2026-12-28.csv`. The three source performance CSV files cover 7, 30 and 90 days. The [user guide](docs/USER_GUIDE.md#source-performance) explains the metrics and approval flow.

## Advertiser review and source repairs on 28 December 2026

The 174 proposals from 22 December matched the saved directory names and account IDs. Seven reused employer records. The review added six maritime candidates from the approved directories, bringing the queue to 180 accounts. All remained pending with no individual feed approval, validation or collection. ELVAL, GEP and KSM have potential overlaps for review.

Search 174 checked the existing parent boards. All three live collections completed. The directory check found 138 of the earlier accounts and all six new candidates. The remaining 36 retained their earlier evidence.

| Parent board | Accounts seen | Earlier evidence only | Greece-based postings returned | New vacancies |
|---|---:|---:|---:|---:|
| Jobfind | 104 | 26 | 93 | 3 |
| Marine CareerNet | 23 | 8 | 90 | 0 |
| CareerNet | 17 | 2 | 18 | 0 |

Search 172 restored Green Recruitment Company with HTTP 200 and zero eligible vacancies. Search 173 found only iSea's general invitation and recorded an inconclusive result. Bosch's SmartRecruiters path remained disallowed by robots policy and was moved to manual review. TITAN Greece's registered iCIMS hostname last failed DNS resolution in search 171. The retry cooldown was respected. An unrelated offshore-energy website was removed from its current source evidence.

After these checks, 342 of 344 enabled vacancy publishers were operational. The 180 pending accounts contributed no live coverage. The subsequent discovery review expanded the same local export.

## LinkedIn alerts on 23 December 2026

Opportunities includes nine manual Greece searches and a local importer for LinkedIn job alerts. Synthetic tests exercise English and Greek cards, location and role filtering, duplicate IDs, unsafe URLs and comparison with independently verified postings. The website integration remains disabled. No live LinkedIn vacancies or mailbox connections were used to validate the importer.

## CV and vacancy review on 23 December 2026

The five non-pay factors now share 100 points in their original proportions. Rescoring 6,468 Greece-based records left the eligibility gates and profile relevance decisions unchanged. Scores and recommendations ignore both missing and published pay.

All 33 active weekly roles had a local CV comparison and a separate advisory review. The comparison found 24 with work skills in common, three with related work, one with independent project evidence only and five with no matching skill phrases. These labels do not establish years of experience or credentials. Twenty-one of the listings were directly verified. The 174 proposed advertiser accounts remained pending.

## Wider role search on 23 December 2026

At 00:16 Athens time, the seven-day shortlist contained 24 core and nine additional related roles. Seven of the nine had direct verification and two were recruiter-listed. Of the 33 total, 21 had direct verification. Two of the added roles scored in the Exploratory band and seven below it. The 72-hour view contained 20 matches, ten directly verified. Six postings had aged out between the previous snapshot and this comparison.

The expanded rules retained existing matches, numeric scores, score bands and eligibility gates across 6,468 rescored Greece-based records. The salary target stayed unchanged. Thirty weekly matches had unconfirmed pay and three published base pay ceilings below target. The app preserves both groups for review.

Four additional roles had no publication date. Separate live checks confirmed the Franman and Olympic Brewery SmartCV titles and the matching employer and vacancy IDs on their English and Greek action links. The DICE Maritime Technical Director page confirmed its title only. These listings remain outside dated totals. The 174 proposed advertiser accounts remained pending. Search 163 retried the one due publisher, TITAN Greece, and recorded a hostname resolution failure.

## Publisher coverage and opportunity levels on 22 December 2026

At 14:51 UTC, 342 of 345 enabled publishers had completed at least one collection during the Athens reporting day (99.1%). The latest live outcomes put 342 of 1,043 registered publishers in operation (32.8%), including 17 indexed routes. The Greek market accounted for 199 operational publishers out of 267. The initial goal of 500 requires 158 additional operational publishers. Six of the nine issues in full search 154 recovered in subsequent runs. Bosch prohibited access, TITAN failed hostname resolution and iSea's career page returned only a heading.

The 698 entries outside automatic search comprise 443 websites awaiting review, 113 manual or alert sources, 96 websites to identify, 23 discovery checks without an approved feed, 19 feeds for review and four individual exceptions. A separate local review list covers 129 Jobfind and 45 CareerNet advertiser accounts. All 174 remain pending, with no advertiser-specific validation or activation.

The new scoring bands start at 80, 65 and 50. Rescoring 6,468 Greece-based records left all stored eligibility and qualification gates unchanged. Twelve due verification checks confirmed three additional direct listings. The seven-day view grew from 21 to 30 matches, with 20 directly verified. Two were Strong, 14 were Exploratory and 14 were below 50. None reached Priority. Twenty-seven lacked confirmed annual base pay. The 72-hour view contained 13 matches, five directly verified. A separate view contained 48 undated matches. These are rolling counts.

## Vacancy detection and decision support on 22 December 2026

Before this review there were 16 seven-day matches with 13 directly verified. After targeted collections, rescoring and direct checks at 13:59 UTC, the same rolling view held 21 matches with 17 directly verified. The three-day view held five matches, three directly verified. A separate 43 undated matches had current listing evidence. These counts change as the windows advance.

| Live check | Outcome |
|---|---|
| 157, Outer Space Jobs | Read 20 cards, skipped a general application and checked 19 details. Seventeen were in scope and already known. |
| 157–158, Ergazomenos | Matched both job URL formats. The retry excluded an explicitly closed listing and returned 69 in-scope records. |
| 159, Plastika Kritis | Read all four position panels. None passed the existing workplace test. |
| 157 and 160, Infinite Orbits | Used the title link without the badge, then matched six Greek positions to the publisher’s structured descriptions. Three shortlisted positions passed direct verification. |
| 161–162, METLEN | The Greek detail template used a two-digit year. After the parser correction, all 153 details were readable, 70 were in scope and one new record was added. |

Across all searches that day, 349 of 352 configured sources completed successfully by 14:13 UTC. TITAN failed hostname resolution on retry. Bosch disallowed the requested path. iSea displayed neither a current ad nor an explicit empty notice. The three remain unresolved.

CareerNet verification recognises the Greek external application action only when the ad number agrees across the listing, detail page and local action. The checks never follow that action. ECIA continues to distinguish directly verified roles, current listings and indexed leads.

The local rescore covered 6,467 Greece-based records without changing geography or eligibility gates. Equivalent fleet management titles now receive the same seniority treatment, while job-specific evidence can still change their scores. The shortlist and report use deterministic recommendations. The user guide describes the criteria under [Reading a match](docs/USER_GUIDE.md#reading-a-match).

## International review, matching and navigation on 22 December 2026

The follow-up review covered all 32 international or untagged boards previously awaiting review. Search 156 validated and collected the [MRG Global jobs feed](https://jobs.mrgglobal.com/jobs/feed/) on its published host. It returned ten dated postings with no confirmed Greek workplace. The live result applies to that rolling feed only.

Twenty-six boards now have documented manual routes. Navis Consulting and Kuiper Group advertised news feeds. Taylor Hopkinson returned HTTP 403 on its RSS link. Brunel offers filtered alerts. OJ Crew provides an [opt-in newsletter](https://ojcrew.com/newsletter/). The [Robert Half terms](https://www.roberthalf.com/us/en/terms) restrict automated retrieval. ECIA created no accounts or subscriptions.

| Market | Operational | Shared | Manual | Needs permission | Total |
|---|---:|---:|---:|---:|---:|
| Greece | 28 | 4 | 7 | 0 | 39 |
| International or untagged | 29 | 4 | 80 | 5 | 118 |
| Total | 57 | 8 | 87 | 5 | 157 |

Acre, Actalent, Halian, HAPEKO and Russell Reynolds still need approved methods. Their discovery links remain available. The local exports are `data/exports/international-review-2026-12-22.csv` and `data/exports/recruiter-directory-2026-12-22.csv`.

The dashboard has five main sections. **Opportunities → Vacancy evidence** explains provisional scores with saved component weights. The local rescore processed 6,461 Greece-based vacancies. Scores changed for 117 records. All geographic classifications and eligibility gates were unchanged. The priority threshold remains 85.

## Recruiter directory and live collections on 22 December 2026

The local directory contains 157 entries after excluding the historical alias. Each has a recorded page. Market labels describe the source. Vacancy eligibility still depends on the advertised work location.

| Market | Operational | Shared | Manual | Awaiting review | Total |
|---|---:|---:|---:|---:|---:|
| Greece | 28 | 4 | 7 | 0 | 39 |
| International or untagged | 28 | 4 | 54 | 32 | 118 |
| Total | 56 | 8 | 61 | 32 | 157 |

Local search 152 validated and collected 11 new sources. Five Workable boards added 450 distinct Greece-based vacancies before date and profile filtering. They came from speakit (197), Cross Border Talents (132), Next Job Abroad (87), LMW (23) and Hatzi Filax Group (11).

Six rolling recruitment feeds completed without confirmed Greece-based listings. Flagship Management, Harnham, Storm2, White Recruitment and WTS Energy each returned ten recent postings through [WP Job Manager feeds](https://wpjobmanager.com/document/advanced-usage/rss-feed-for-jobs/). FERCHAU supplied 1,000 postings without a structured work location. These feeds give partial market coverage. Absence from a feed cannot establish that a vacancy closed.

Search 153 completed all 56 active recruiter sources. Thirty returned vacancies and 26 returned no eligible records. The run added 30 distinct vacancies. Shared entries were counted separately and the 32 international or untagged boards awaiting review remain outside collection. Their links and outstanding checks are recorded in `config/onboarding.yaml`.

The subsequent full search 154 completed 54 of the 56 recruiter sources. Faststream and Green Recruitment Company were temporarily unavailable. Targeted retry 155 completed both checks with HTTP 200 and no eligible vacancies. The local export `data/exports/recruiter-coverage-2026-12-22.csv` records the latest check for each active source alongside the earlier results.

## Vacancy-publisher coverage and Greek source expansion on 10 December 2026

The dashboard and executive report now show vacancy-publisher coverage alongside the complete registry. The publisher denominator includes entries registered as employers, recruitment firms, job boards and other vacancy publishers, including candidates pending review. Directories, ATS vendors and entries with a recorded shared route have separate counts. ECIA tagged 75 additional records for the Greek market so approved Greek routes can be prioritised during both onboarding and collection. Source Onboarding has a Greece market filter.

Search 39 completed all 12 new collections. Search 40 completed two additional collections and rechecked the existing Angelicoussis onshore feed after correcting Recruitee UTC timestamps. The two runs added 289 distinct Greece-based vacancy records.

| Newly collected publisher | Greece-based observations | Distinct vacancies added |
|---|---:|---:|
| MECCANICA | 118 | 118 |
| Ergazomenos.gr | 65 | 65 |
| Samaras & Associates | 43 | 34 |
| Hellas Gold | 27 | 27 |
| Grecruitment | 13 | 13 |
| Epignosis | 10 | 10 |
| Delta Engineering | 7 | 7 |
| JUWI | 5 | 5 |
| HEDNO executive and permanent categories | 5 | 5 |
| Laskaridis Shipping | 2 | 2 |
| Lloyd’s Register Greece search | 2 | 2 |
| tgndata | 1 | 1 |
| Attica Group | 0 | 0 |
| Environmental Protection Engineering | 0 | 0 |

Attica Group's board showed an explicit empty vacancy list. Blue Star Ferries links to the same group board and is recorded as a shared route. Environmental Protection Engineering returned five ads with unconfirmed work locations. The Lloyd's Register search returned eight ads and ECIA retained the two with Greece-only location evidence. HEDNO collection covers its executive and permanent recruitment categories. V Group's public board and widget returned inconsistent vacancy counts, so the feed remains pending.

Today 101 of 107 configured sources completed. That is 7.93% of all 1,273 registry entries and 9.93% of the 1,017 vacancy publishers. The registry tracks 87 directories, 65 ATS vendors and 26 shared-route entries. Among the 106 vacancy publishers tagged Greece, 50 are configured, 46 completed and 56 are outside daily search. The database holds 67 validated employers and seven operational adapter types. The shortlist held 25 active Greece-based profile matches posted in the past 72 hours, including ten directly verified. The dashboard, Greece onboarding filter and both report formats were exercised live. All 165 tests passed, with Ruff, mypy and the Alembic schema check.

## Coverage dashboard and Greek employer follow-up on 10 December 2026

Executive Overview labels the latest full search and any newer targeted run separately. The current coverage cards aggregate completed sources across the local reporting day. Onboarding reports approved homepage checks and feed validations only when those checks occurred. Targeted collection now refreshes the selected sources' onboarding status.

Search 37 checked five additional employers. Space Hellas, OHB Hellas, FORTH and Star Bulk completed. ISD returned partial results because of an incomplete listing card and two unreadable detail pages. The run added 32 distinct Greece-based vacancy records. FORTH and Star Bulk returned public advertisements without confirmed Greek work locations. Undated Space Hellas and ISD ads remain outside the rolling 72-hour shortlist. HTML collector deadlines use the employer's published local closing date through the end of that day. A repeated advert with an elapsed closing date is stored as expired.

The local dashboard showed 87 completed sources out of 93 configured and 6.88% coverage of the 1,265 registered entries. The remaining 1,172 entries were outside daily collection. The 72-hour shortlist held 25 Greece-based matches, including ten directly verified. Search 38 rechecked OHB and recorded two vacancies as expired from their published dates. Archirodon's publicly linked platform remains pending because its automated routes were restricted by robots policy. All 163 tests passed along with Ruff, mypy and the Alembic schema check.

## Greek job boards and recruiters on 10 December 2026

Manual and scheduled full searches now put Greek career sites and recruiters first in the vacancy queue. Jobfind checked 15 pages across engineering, maritime, management and IT under one registry entry. It collected 261 Greece-based observations and added 61 distinct vacancies. Seven unavailable detail pages made the source partial. Two new Thessaloniki roles passed the profile and 72-hour filters. The dashboard links to their public descriptions.

| Newly searched public route | Greece-based observations | Live outcome |
|---|---:|---|
| Kariera Recruitment Services Greece | 111 | Partial. All seven listing pages returned 127 ads. Seven job details could not be read. |
| WhereWeWork Greece | 288 | Partial. The relevance-sorted listing reached the limit of 40 pages. |
| Trenkwalder Greece | 14 | Complete |
| Tetrus Recruiting | 10 | Complete. Individual descriptions are on one page with separate application links and no visible publication dates. |
| G4S Greece | 28 | Complete |
| Antal International Athens public mandates | 8 | Complete for the office's public Live Jobs section. The listing dates lack a year. |
| Consortio Greek ship management | 8 | Complete. Dates remain unknown. |
| GRS shipping recruitment | 1 | Complete |
| DICE Maritime shore careers | 6 | Complete. Dates remain unknown. |
| Ergasia.gr public feed | 20 | Complete for the published rolling feed of 20 ads. |

Search 35 covered 1,264 registry entries. It completed 78 sources, logged three partial and two inaccessible collections, and checked 31 approved homepages separately. Search 36 completed the five additional Greek routes. Together the runs added 554 distinct Greece-based vacancy records. The registry now contains 1,265 entries, of which 88 are configured, 83 completed today and 1,177 remain outside daily vacancy collection. Full-register completion today is 6.56%. The database holds 51 validated employer records and seven operational adapter types.

Streamlit showed 25 active Greece-based profile matches posted in the past 72 hours, including ten directly verified. The API checked the same Greece-only result set, both report formats were generated, and recorded AI cost was €0. The suite passed 160 tests along with Ruff, mypy and the Alembic schema check.

Kariera.gr and Skywalker still need permitted routes. Adecco Greece's published search page is recorded for feed review. Its public HTML response does not carry vacancy results. The site uses a separate interactive search interface.

## Greece-based employer coverage expansion on 10 December 2026

Fourteen additional employers completed live vacancy collection. Ten published feeds offered dated Greece-based posts. They were AGT Group, ALUMIL, GEP, LAS Solutions, Lavipharm, OB Streem, PRIORITY Quality Consultants, PwC Greece, STARK and Volton. Four official SmartCV boards supplied job titles, locations and vacancy links for AKTOR, AVAX, Kafkas and THEON. Their publication dates remain unknown. Generic CV submissions are excluded and the location is read separately from the department.

The new sources added 322 distinct Greece-based vacancy records. Of those, 190 had no publication date and 18 had a publisher date in the past 72 hours. None of those 18 passed the profile filter. All 154 automated tests passed, including Greece filtering for mixed-location SmartCV pages and validation of the European Greenhouse route. Ruff, mypy and the Alembic schema check passed.

Full search 34 completed 75 of 78 configured sources, including the first successful scheduled check of Thessaloniki Port Authority's empty vacancy page. Full registry coverage was 5.94% of 1,262 entries. Of the 23 active Greece-based profile matches, ten had direct verification. Kariera and Skywalker returned HTTP 403 during separate public access checks.

## Canonical website redirects on 10 December 2026

ECIA now follows the exact `www` or bare hostname advertised by an approved source. The transport registers that hostname for the source within the collection and records the redirect in the audit. Public DNS, HTTPS, robots and rate limits still apply. The scheduler retries eligible homepage records blocked by the old hostname rule.

Full search 31 reviewed 1,256 entries and attempted 36 homepages. Thirty-five responded with readable pages. Eleven of the twelve homepages previously blocked by the exact-host check were reached. Careers links were recorded for HERON, Miltech, Piraeus Container Terminal and Thessaloniki Port Authority. HERON was linked to the operational GEK TERNA feed after confirming two published HERON roles on that feed. Thessaloniki Port Authority publicly displayed an explicit empty vacancy list. Its vacancy route is configured and awaiting a repeatable successful worker run. The two worker attempts recorded a parser failure and a connection failure.

Protergia's bare address redirected to the recorded `www` address. The destination rejected a direct robots request with HTTP 503. Protergia's registry entry now records the official METLEN portal as its careers lead, supported by a published Protergia advertisement there. The portal presents its job grid through JavaScript and remains pending automated collection. Streamlit displayed the saved Protergia redirect and careers lead. All 153 tests passed, with Ruff, mypy and the Alembic schema check.

## Direct vacancy verification and public feed expansion on 10 December 2026

The verifier now retains verified status when a recruiter page confirms the vacancy identity and a job-specific application mechanism. Recruiter pages with vacancy evidence alone remain recruiter-listed, and indexed sources remain indexed. Collection triggers verification of recent matches that are new, changed or due for another check. A forced live pass checked 21 shortlist entries and directly verified ten. The public Workable pages that returned a JavaScript shell and vacancy metadata remained listed unless the application mechanism could be established.

Four public boards passed live validation and completed daily collection. Enerwave returned 25 Greece-based vacancies, Gelasakis Group 16, RAFARM 12 and Castor Ships three. Fraport Greece was already covered by its existing feed. Delian's Ashby API could not be collected because the robots policy request returned HTTP 401. The onboarding queue records that outcome. All 142 tests passed, along with Ruff, mypy and the Alembic schema check.

Full search 29 completed 60 of 63 configured sources. Jobfind was partial, and two sources remained access-restricted. Coverage was 4.78% of 1,256 registered entries. The run added 61 distinct Greece-based vacancy records, including 56 from the four new feeds. The dashboard showed 23 active matches in the rolling 72-hour window, including ten directly verified. The recorded AI cost was zero.

## Maritime safety and compliance matching on 10 December 2026

CareerNet and Marine CareerNet had both collected advertisement 76957 for Deputy DPA / CSO in Athens. The title filter missed the abbreviations. The matching rules now recognise the paired DPA and CSO title and Company Security Officer when the advert supplies maritime evidence. Designated Person Ashore also matches by its full title. Published date and Greece eligibility rules still apply. The live dashboard showed the rescored listing once. All 139 tests passed, along with lint, type, and schema checks.

## Matching jobs in Source Onboarding on 10 December 2026

Source Onboarding opens with unique active Greece-based profile matches posted in the past 72 hours. The table shows the exact vacancy title and separate description and application links. Full registry retains source review and shows related matches for the selected source or its shared feed. The live Streamlit check confirmed 20 current matches and all 1,254 registry entries in the alternate view. All 132 tests passed, along with lint, type, and schema checks.

## Persistent full-register onboarding on 10 December 2026

Every manual or scheduled full search now reviews all 1,254 registered entries. The database persists each entry's next action, scope, approved destinations, retries and evidence. Source Onboarding shows all entries and records review decisions. The worker inspects approved websites awaiting a careers link, validates reviewed public feeds and collects newly enabled sources in the same run. The report counts website checks and feed validations separately from completed vacancy collections.

Live full search 21 attempted 49 approved homepages. Thirty could be read, five yielded careers links, and 19 encountered access restrictions, rate limits or temporary failures. The run validated and searched HumanI, Viva.com and Workable. It attempted vacancy collection on 58 configured sources and completed 55. Jobfind returned partial data from one unavailable detail page. Bosch and OpenAI remained access-restricted. The run recorded 1,831 Greece-based observations, added 41 distinct vacancy records and logged a reason for each of the 1,196 entries outside vacancy collection. It completed 4.39% of the full registry.

A separate live check validated DeepSea's Recruitee feed and found zero published vacancies. ECIA now has 59 configured entries, including 56 with successful collections, one partial and two access-restricted. Across today's runs, 4.47% of the registry completed vacancy collection. The database holds 30 validated employers. The rolling 72-hour report contains 18 active Greece-based profile matches. Its freshness check uses published dates and current listing evidence.

The queue has 1,195 entries outside daily collection. This includes 660 with a website awaiting review, 129 that need website research, 114 with a careers route awaiting review and 24 covered by a shared feed. Other entries include directories, mixed-use platforms, restricted or unresolved websites, manual alerts and exclusions. A reviewed destination still needs a permitted, reliable vacancy route. The separate Archirodon API review encountered a robots restriction. Local public collection and the installed Ollama model use zero paid API credentials. This update includes no external deployment.

Live Windows verification covered the SQLite upgrade, Streamlit onboarding table, manual full search and one new source with an empty feed. The test suite, Ruff, mypy and Alembic schema check passed. A concurrent phased CLI request hit SQLite's writer timeout during bulk collection and succeeded on retry.

## Local SmolLM evidence review on 10 December 2026

ECIA uses the locally installed `smollm:135m` model through Ollama on loopback. A direct classification trial confused information security with engineering, so the model selects between excerpts already tied to the job description. Dates, availability, Greece eligibility and numeric matching scores still come from the deterministic workflow. A specialist cybersecurity leadership title now requires relevant candidate profile evidence to enter the shortlist. Rescoring 1,835 vacancy records removed the unrelated CISO listing and left 18 current profile matches.

The worker's live TERNA Energy source run completed and automatically reviewed four shortlisted roles with two usable excerpts each. The model selected source excerpts for three roles and abstained on one. Other roles use keyword-selected excerpts when available. The executive report and Vacancy Explorer show the excerpt and the selection method. A repeat review reused all four cached decisions.

The local database recorded 18 SmolLM inference requests across initial integration checks and the live worker review. All requests went to loopback Ollama with zero recorded fees. The evidence prompt includes public job excerpts and a generic technical topic. Candidate profiles, documents and application records are outside the prompt.

The test suite passed 130 tests. Ruff and mypy passed.

## Daily public board expansion on 10 December 2026

The registry still contains 1,254 entries. This release configured 22 previously unsearched entries, bringing the daily search list from 33 to 55. The 20 new Workable boards include Minerva Marine, Signal Group, TERNA Energy, Qualco, Uni Systems, Actionline and ICAP Outsourcing Solutions. Jobfind covers its national engineering category. IRIDA Labs publishes job-specific dates and work locations on its own careers pages.

Workable's public feeds now request the publisher's job descriptions. Earlier runs had used the shorter payload. ECIA matches using the expanded text and preserves the published job and application links. Vacancy pages from Workable are identified against the exact requisition and published metadata. The rolling shortlist still requires recent publication and active listing evidence.

Source Coverage and Executive Overview show daily success against the configured list alongside completion against the full register. The independent careers discovery pass now checks up to 30 reviewed websites every 24 hours, with 72 listed in its queue. Its latest batch found 13 candidate careers links across 30 attempts. The registry held 22 candidates with links after the first two batches, with 21 remaining for review after AgroApps was enabled. Source workers fill available slots as sources finish, with existing HTTP pacing and collection locks.

Full dashboard search 19 attempted 55 configured sources. It completed 52 sources, including six with no Greece-based listings. Jobfind was partial because one detail page could not be read. Two sources remained access-restricted. The run logged 1,800 Greece-based observations, inserted 532 distinct vacancy records and skipped 1,199 registered rows. Successful coverage was 94.55% of the enabled sources and 4.15% of the full registry. The 72-hour report contained 19 active Greece-based profile matches. The SQLite database held 650 current Greece-based Workable records, and 649 had descriptions longer than 150 characters.

The live Windows setup used the public sources without paid credentials. There were zero AI API calls. The locally running Ollama service listed a cloud model only, so matching ran deterministically.

The test suite passed 125 tests. Ruff and mypy passed. Live checks verified both dashboard coverage denominators, the careers leads filter, the full-search button and the report.

## Careers source onboarding and weekly discovery on 10 December 2026

The first onboarding pass reviewed 30 existing careers links. Four feeds passed live validation and were enabled on their existing registry records. The registry stayed at 1,254 entries. The other reviewed pages include undated listings, general forms, links to external networks, and sources whose access restrictions prevented automated collection.

| Enabled source | Greece-based postings on live validation | Public evidence |
|---|---:|---|
| CareerNet Greece | 102 | Ten chronological listing pages and direct job description links. Relative publication dates use the publisher's response date. |
| Motor Oil | 73 | Six pages of SAP job tiles with published dates, public job descriptions and application links. |
| Hellenic Cables | 11 | Public SAP listing rows and individual descriptions. Location checks excluded four overseas postings. |
| Hellenic Energy Exchange | 0 | Employer-published Teamtailor RSS feed responded successfully with no vacancies. |

CareerNet validation covered the recent listing pages. The Motor Oil and Hellenic Cables totals include older postings. The shortlist still requires recent publication evidence, current active evidence and candidate relevance. The ICEYE Ashby endpoint returned an authentication restriction for robots.txt. The METLEN RSS and Archirodon API endpoints were disallowed by robots.txt.

Full dashboard search 18 completed 31 of 33 configured sources. Two remained access-restricted, and 1,221 registry entries were skipped. The new sources initially inserted 186 Greece-based records. A shared CareerNet publisher job ID identified 46 duplicates across the Greek and maritime boards. ECIA consolidated those records and retained both source observations. The rebuilt report contained 11 active Greece-based profile matches in the rolling 72-hour window.

Weekly careers discovery has its own checkpoint and a queue of 46 reviewed homepage URLs. The first batch attempted 20 homepages. Nine produced candidate careers links, ten produced no link and one was inaccessible. Candidate links are visible in **Source Coverage → Weekly careers leads**. They do not count as vacancy collections and remain pending review. The scheduler checks up to 20 eligible homepages every seven days, using the oldest check date first and a 42-day recheck interval. The next batch will prioritise the remaining unchecked reviewed websites.

The test suite passed 120 tests. Ruff and mypy passed. Windows startup, the Streamlit search button and the weekly careers leads filter were checked against the local live database.

## Daily search and three-day reporting on 10 December 2026

The Windows scheduler starts one full-register search every 24 hours while ECIA is running. Executive Overview has a **Search now** button and displays the most recent full search. The explorer, exports and executive report show Greece-based profile matches with a publisher date in the preceding 72 hours and recent active listing evidence. Older, undated and closed postings remain in the database.

| Live run | Registered | Attempted | Completed | Partial | Access restricted | Skipped |
|---|---:|---:|---:|---:|---:|---:|
| Automatic, run 14 | 1,254 | 29 | 24 | 3 | 2 | 1,225 |
| Manual, run 15 | 1,254 | 29 | 27 | 0 | 2 | 1,225 |

Nine sources were enabled and checked live, including Marine CareerNet, Randstad Greece, HRPartners and the public Workable listings for JUST ONE, Navarino, European Dynamics, Sunlight Group, Fraport Greece and Heraklion International Airport. The automatic run added 912 distinct records. The manual run logged 1,086 Greece-based observations and added zero new vacancy records. It completed 25 sources with listings and two with no eligible listings. The OpenAI board returned an authentication restriction for robots.txt and the Bosch board disallowed the configured path.

The local database contained 1,110 Greece-based vacancy records, 23 validated employer records and 27 operational source records after the runs. The rolling shortlist and generated report contained nine Greece-based profile matches with recent recruiter evidence. All nine vacancy pages were checked individually and retained recruiter-listed status. Source Coverage records why each of the 1,225 skipped entries remains outside live collection. Many have a researched website and still need a reviewed jobs page or collection method.

Local SQLite and deterministic matching ran with zero AI calls or stored AI analyses. No paid provider was enabled. The installed Ollama model uses a cloud route, and ECIA left it unused. The AI Recruitment Agents page contains 16 external platform records. It has no activated external integration.

The regression suite passed 113 tests. Ruff and mypy passed. The test runner reported a Starlette TestClient deprecation warning. The Windows dashboard and search worker were checked with the live SQLite database.

## Current search scope

ECIA now collects and shows vacancies with Greece as the advertised work base. Greece-based on-site, hybrid and remote work qualify. The vacancy explorer, application views, alerts, direct verification, exports and executive reports apply the same scope. The historical database retains previously observed international listings for provenance.

The HELMEPA corporate member directory yielded zero vacancies. Its 45 membership entries are archived from the review queue, and future collection from that directory is disabled. The initial Greece-only run found 21 maritime postings across AEGIR-Marine, Kpler and Technomar, with 20 visible under the default title filter.

## Profile relevance and source audit

### Expanded website research on 9 December 2026

The follow-up checked all 1,087 outstanding seed names against the public Wrenfield Entity Index compiled from Wikidata, public association directories, and targeted searches. The reviewed website registry gained 921 links and now covers 1,057 of 1,223 seed records. It includes 116 published careers pages. Website evidence comprises 666 first-party entries, 265 public-index entries, 115 directory entries and 11 entries from configured employer sources. These counts describe seed records and include organisations whose branches share a site.

The research audit tracks the 166 remaining records by outcome. 105 have unconfirmed candidates, 41 lack a reliable match, 16 have ambiguous identities and four describe groups of sources. The public link research is separate from automated job collection. The database continues to show 20 enabled and 18 operational collection sources. The **Needs website research** filter in Source Coverage shows the open records. The full source register and research audit are in `data/exports/source-websites.csv` and `data/exports/source-website-research-audit.csv`.

The regression suite passed 109 tests. Ruff and mypy passed. The test runner reported a Starlette TestClient deprecation warning.

Research sources include [Wrenfield Entity Index](https://wrenfielddata.com/company-data/), [Hellenic Defence Industries Catalogue](https://www.gdaee.mil.gr/wp-content/uploads/HELDIC.pdf), [AmCham Greece members](https://www.amcham.gr/members/), and [SEKPY member companies](https://sekpy.gr/en/member-companies/).

### Website research and live checks on 9 December 2026

The register now has website links for 136 of the 1,223 imported seed records. The remaining 1,087 seeds still require website research. Of the 136 links, 51 have first-party evidence, 74 are published by directories, and 11 come from already configured employer sources. The research identified 44 published careers pages. Website links, evidence links and collection statuses are available in Source Coverage and `data/exports/source-websites.csv`. The reviewed snapshot is part of the repository and imports on a fresh setup. Directory names are matched to existing seeds using exact normalised names and reviewed aliases.

| Newly enabled source | Greece-based postings on live check | Result |
|---|---:|---|
| Angelicoussis Group onshore board | 5 | Successful, Recruitee |
| Asso.subsea | 29 | Successful, public Workable widget |
| EFA Group | 39 | Successful across three public HTML pages |

These boards brought the enabled registry to 20 sources, with 18 operational. Five open listings from the three new boards passed the current profile filter. Repeat collection of the EFA board added zero records after reconciling duplicate observations created when the employer labels were corrected. The application preserves the observations and history. General expressions of interest are excluded from vacancy results. The latest full regression suite passed 108 tests. Ruff and mypy passed. The test runner reported a Starlette TestClient deprecation warning.

Useful first-party links. [Angelicoussis onshore jobs](https://onshore-jobs.angelicoussisgroup.com/), [EFA Group careers](https://career.efagroup.eu/), [Asso.subsea listings](https://apply.workable.com/assogroup/?lng=en), [SCYTALYS careers](https://scytalys.com/career/). Directory sources include [INTERCARGO](https://www.intercargo.org/membership/member-directory/), [AESC](https://www.aesc.org/membership/aesc-member-firms/), [Hellenic Wind Energy Association](https://eletaen.gr/en/corporate-members/) and [HASDIG](https://www.hasdig.com.gr/short-profile-description-logos-websites/).

### Earlier register audits

The original 1,238 records were audited from the registry and execution history. 11 were operational, two had access restrictions, 10 seed records had separately configured feeds, 1,213 required verified careers URLs, one was a manual alert source, and one was an ignored membership directory. The original audit CSV is in `data/exports/source-audit-original-1238.csv`.

The next live run covered all 17 configured sources and succeeded for 15. Newly monitored sources include Thenamaris shore careers, Danaos Shipping, Planetek Hellas and XT Group. The remaining seed records are an onboarding backlog. The registry audit records their readiness independently of live network collection.

The default vacancy explorer, exports, ranking alerts and executive reports use the same profile relevance filter. The rule set accounts for senior technical and operations roles, maritime and environmental specialisms, and aligned aerospace and AI work. Candidate-facing records include a profile match reason and labelled job description and application URLs. Conflicting overseas site assignments require Greece-based work-location evidence before entering the shortlist.

## Expanded Greek sector coverage

Live runs completed for the Intracom Defense, Principia Energy, GEK TERNA energy departments, iKnowHow and Orfium public Workable widgets and the Energean careers page. These six sources added 63 advertised Greece-based vacancies. The Explorer displays 31 aerospace and defence, 17 energy and environment, 12 technology and 20 maritime vacancies after the default title filters. Listings from the new feeds were employer-listed at collection. Open Cosmos automated collection is pending a permitted source because the inspected job list and feed were disallowed by robots.txt.

The local suite passed 92 tests. The live Streamlit sector views, API counts and Greece-only exports were checked after the update.

## Local release

ECIA is a working Windows and SQLite MVP. It was implemented in a local Git repository with an isolated Python 3.12.7 environment. The default database contains public recruitment evidence and a private structured candidate profile. The private YAML, database, backups and generated reports are Git-ignored.

| Phase | Implemented and checked |
|---|---|
| 1. Foundation | Relational models, Alembic migration, candidate YAML, source import and aliases. The migration and repeat import passed on SQLite. |
| 2. Collection | Asynchronous collection, destination policy, public DNS pinning, robots rules, throttling, conditional revalidation, retries, pagination and execution auditing. Five employer boards and one directory completed live collection. |
| 3. Matching and verification | Source-specific identities, observation histories, eligibility gates, six weighted criteria, EUR valuation evidence, conservative closure rules and direct page verification. Live verification recorded 14 active vacancies. |
| 4. Optional AI | Task routing, structured assessments, privacy filtering, content/profile/route caching and token counts. Five provider request and response shapes passed mocked tests. The local Ollama installation listed a cloud-routed model. Inference remained disabled. Budget work was deferred as requested. |
| 5. Discovery and intelligence | Directory extraction, employer validation queue, parent relationships, event classification and private platform tracking. HELMEPA produced 45 pending discovery records. Corporate event classification was tested with fixtures. |
| 6. Operations | FastAPI, 12-page local Streamlit interface, manual and scheduled queues, cancellation and resumption, daily reports, CSV/XLSX exports, private application history, EML import and notification configuration. Both processes started and all dashboard pages rendered in a Windows smoke check. |
| 7. Deployment preparation | Docker, Compose, Render Blueprint, Windows scripts, CI, backup and deployment documentation. Render's published JSON schema accepted the Blueprint. SQLite backup passed an integrity check. Container build and PostgreSQL runtime verification remain pending. |

## Initial live baseline before the Greece-only scope

| Live source | Adapter | Vacancy records stored | Outcome |
|---|---|---:|---|
| Anthropic careers | Greenhouse | 681 | Complete |
| Palantir careers | Lever | 308 | Complete |
| Kpler careers | Lever | 98 | Complete |
| AEGIR-Marine careers | Recruitee | 38 | Complete |
| Technomar Shipping careers | Recruitee | 5 | Complete |
| HELMEPA corporate member directory | Directory HTML | 0 | Complete, 45 discovery records |
| OpenAI careers | Ashby | 0 | robots.txt returned HTTP 401, so collection stopped |
| Bosch careers | SmartRecruiters | 0 | robots.txt disallowed the configured path |
| **Total** | **4 live adapter types** | **1,130** | **6 operational source records** |

- Registry size is **1,232**. **8** sources were enabled and attempted. **1,224** registry records were unattempted and **1,226** lacked successful live source validation.
- Due-source coverage was **75%** across eight selected due sources, and enabled-register coverage was **75%** across eight enabled sources. The directory contributed successful source coverage and zero vacancies.
- **1,130** distinct vacancies were stored and scored. **14** were verified active in a targeted pass. The report found **0** opportunities meeting the configured eligible priority threshold and **0** with an annual EUR minimum classified as published base salary.
- **5** employer identities were validated by successful employer-feed evidence, including **1** confirmed Greek maritime employer. **45** HELMEPA discovery records remain in the review queue. A HELMEPA record does not establish company domicile or shipping-operator status.
- The smoke database and its original outputs are under `data/smoke/1f52d41a87f0/`. The current default SQLite database and executive reports are under `data/`. The `data/exports/` directory contains CSV and XLSX snapshots of all 1,232 sources and the 1,083 vacancies visible with the explorer’s default title exclusions.

## Verification

- **77 automated tests passed** on Windows. The six deterministic business modules measured **92% statement coverage** together. The full application, collectors and AI adapters measured **73%**. The suite exercised SQLite migrations, ATS parsing and pagination, robots and retry behavior, missing fields, eligibility, compensation, exchange rates, duplicate and requisition handling, verification, AI schema and prompt isolation, coverage, locks, reports and email parsing.
- Ruff, mypy, pip dependency checks and the Alembic schema check passed. The PowerShell installer also completed through its requirements-file mode. The FastAPI/Starlette test client emitted an upstream deprecation warning about its httpx test transport.
- Live checks covered distinct reachable sources, persistence, scoring, individual vacancy verification, report generation and SQLite backup. Technomar was collected twice, and the second pass added zero duplicate records. The isolated scheduler check created an Athens-dated report and a verification checkpoint. The ATS parser tests and mocked provider requests do not establish production access for further sources or production AI accounts.
- Git history preserves the foundation, application implementation, and validation milestones.

## Known limitations and remaining work

- The discovery register still needs individual canonical URL, terms and feed validation for 1,226 entries. This release has one reviewed Greek shipping directory and one validated Greek maritime employer. The 700-employer target is open.
- Several ATS and generic adapters have fixture evidence only. Workable workspace credential routing, Workday and SuccessFactors, reviewed browser automation and web-search connectors remain pending. No live LinkedIn or Indeed feed was enabled.
- Mailbox retrieval requires externally obtained OAuth tokens or IMAP credentials. Interactive OAuth consent and refresh grant handling, provider-specific HTML alert coverage and live mailbox validation remain pending.
- AI operates through an explicit advisory CLI request. Automatic AI shortlisting, embeddings, public AI-recruiter monitoring, corporate-signal AI assessment and salary benchmarking remain pending. Cloud AI responses require credentials and explicit data consent.
- FX conversion takes an operator-supplied rate and source. An automatic exchange-rate feed is pending.
- The worker schedules a bounded daily verification pass and prioritises previously reported, high-scoring records. A wider reconciliation policy and additional direct collection sources are the next options for increasing verified coverage.
- Production Docker/PostgreSQL runtime, mailbox connections, notification delivery and cloud deployment remain unverified. Render schema validation checked configuration structure. The hosted web dashboard gives read-only views. The local Streamlit dashboard supports the editing workflows and can connect to an authenticated hosted API.
- No blocking local bug remained in the tested workflow. Scoring and verification rules are conservative heuristics and still need validation on a broader set of real posts and salary formats.

## External configuration

- Local deterministic mode requires no external credentials.
- OpenAI, Anthropic, Gemini and compatible providers require their respective API keys and configured model. Run an already installed local Ollama model for keyless inference.
- Gmail and Graph require authorised access tokens and dedicated mailbox labels or folders. IMAP requires a permitted account and TLS credential. Notifications require explicitly configured recipient and SMTP or Telegram credentials.
- Render requires authorising a Git connection, an authentication token, a PostgreSQL connection and approval to provision the paid resources.

The next development milestone is validation of additional Greek maritime, aerospace and energy sources. In parallel, exercise PostgreSQL in CI and obtain a dedicated job-alert mailbox for real alert-format validation.
