# Technical architecture

```mermaid
flowchart TD
    Registry[Source registry and collection policies] --> Worker[Collection worker and database leases]
    Worker --> Transport[Bounded HTTP transport]
    Transport --> Adapters[ATS, RSS, HTML and directory adapters]
    Adapters --> Normalise[Validated postings and source evidence]
    Normalise --> DB[(SQLite or PostgreSQL)]
    DB --> Verification[Evidence-based verification]
    DB --> Matching[Deterministic matching and eligibility]
    DB --> Discovery[Employer review and recruitment signals]
    DB --> AI[Optional advisory AI assessments]
    DB --> API[FastAPI and Streamlit]
    DB --> Reports[Executive reports and exports]
```

- `app/models.py` and versioned Alembic migrations define the persistence model. Foreign keys preserve source provenance; unique constraints prevent repeated evidence and notification records. Employer aliases and parent IDs represent organisational identity and relationships.
- `collectors/http.py` resolves and pins public addresses, validates every redirect and requires a reviewed source policy. When an approved host redirects to its exact `www` or bare variant, the worker registers that host for the source within the collection and records the redirect in its evidence. Other hosts require explicit approval. The transport follows permitted robots redirects, applies the target's robots rules to page requests and shares throttling between the two hostname variants.
- `collectors/ats.py` and `collectors/web.py` distinguish collection completion from partial page retrieval or invalid rows. The engine persists execution outcomes separately from deduplicated vacancies.
- `app/vacancies.py` evaluates employer identity, scoped ATS requisitions, tracking-free URLs and conservative title and description similarity. Multiple source observations follow one canonical record. Distinct known requisitions from the same ATS remain separate. Higher-authority employer observations take precedence over recruiter and indexed records.
- `app/ranking.py` applies geography and mandatory-qualification gates separately from the five weighted criteria. Salary is excluded. Both legacy score bounds store the same score. Professional experience and independent project evidence remain separate. `agents/local_fit.py` checks skills against the selected local CV independently of the optional model review.
- `app/verification.py` tests identity and application mechanism at the job page. Obvious closed signals and closing dates can change vacancy lifecycle. Transient errors record a failed verification without closing the vacancy.
- `app/intelligence.py` stores sector recruitment signals and directory records separately. It extracts candidates from reviewed directory selectors. Organisational details and entity jurisdiction require confirmation. Sector RSS classification records an event signal and a source excerpt.
- `app/onboarding.py` assigns every registry entry a durable state and next action. Before each full collection it uses `app/career_discovery.py` to check approved homepages whose careers links are unresolved. It tests reviewed public ATS feeds and enables a feed after successful parsing and a check for date, location and job URL evidence. Check outcomes are recorded separately and can be resumed by run ID. A discovered link awaits review before the worker requests it.
- `agents/` implements configurable provider routing. Assessment prompts separate instructions from untrusted source data, and validated outputs are advisory. Cache identity combines vacancy content, candidate version, task and model route.
- `agents/local_evidence.py` optionally lets a locally installed Ollama model compare two excerpts from a shortlisted vacancy. The worker tests both orders to reduce position bias. Only the original source excerpt is retained. The selection is cached against the job content and installed model digest. The review uses public text and has no access to the profile, application records or source scheduling.
- `agents/local_fit.py` adds a separate opt-in CV assessment. It checks locally extracted terms against a selected document, restricts the model to supplied evidence and records advisory results in AI analyses. It cannot change a vacancy, match, application or verification result. A review is displayed only for the current model tag, profile, document selection and vacancy fingerprint.
- `app/orchestration.py` and `app/operations.py` persist queues, cancellation flags, completed source runs and renewable leases. Source HTTP is asynchronous. Synchronous database writes are short transactions per source, with one collection run writing at a time.
- `app/reporting.py` computes coverage from execution outcomes and source selection snapshots. Weekly and monthly views query rolling 7-day and 30-day windows. The dashboard compares successful searches with the full register and the enabled inventory. The report and vacancy views share a rolling 72-hour filter for published, active Greece-based vacancies. Reports store an Athens date and label UTC evidence times.

## Coverage definitions

The worker processes explicit search requests and checks only the local queue while idle. Each full run takes a registry snapshot and records its outcome for every source. Disabled rows receive a collection audit entry with their onboarding reason. Their homepage and feed validation attempts have separate timestamps and history. Coverage counts successful collections by finish time in the selected window. The enabled denominator uses the current enabled inventory. Partial results, failures and skipped sources remain visible in the run history and an operator can request a retry.

## Design limits

The initial source registry holds names as discovery seeds. A separately registered ATS board is an alternate access method. Public-source validation progressively enriches that register. Reconciliation refreshes all enabled sources and records observations. Observed absence alone does not close vacancies, since publication can be tenant-specific and a collection may be partial.

SQLite is intended for a single-machine deployment. Synchronisation between the public collection and manual mail import uses a database lease. Reports, data exports and verification share the same application database.
