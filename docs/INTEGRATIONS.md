# External interfaces

Live operation requires a successful application collection against the configured source. A valid parser or an available upstream endpoint alone is insufficient.

| Adapter | Supported interface | Operation |
|---|---|---|
| Greenhouse | Public Job Board API, jobs JSON | Anthropic board collected live |
| Lever | Public Postings API, paginated with limit and skip | Palantir and Kpler boards collected live |
| Ashby | Public Job Posting API, listed jobs JSON | Configured OpenAI board blocked by its robots.txt HTTP 401 during the live run |
| SmartRecruiters | Posting API, offset and limit | Bosch API path disallowed by robots.txt |
| Recruitee | Published careers site JSON offers feed | Technomar Shipping, AEGIR-Marine and Angelicoussis onshore boards collected live |
| Workable | Token-authorised jobs response shape or reviewed careers-page extraction | Fixture-tested mapping. Workspace credential routing still pending |
| Workable public widget | Published employer widget JSON, with explicit public posting locations | Live source for selected Greek employers, including Asso.subsea. The widget can provide vacancy metadata without full descriptions |
| Personio | XML export, with reviewed job URL template | Fixture-tested parser |
| Teamtailor | Public careers RSS, with offset and per_page | Implemented, awaiting a configured live board |
| HTML | JobPosting JSON-LD or reviewed CSS selectors | EFA Group public listings collected live across three pages. Supply an explicit empty-state selector if available |
| RSS | Feed entries for vacancies or corporate signals | Supports next links. Supply the employer name for job feeds |
| Directory | Reviewed entry, name, link and optional next-page selectors | HELMEPA member collection is disabled. The website research command reads reviewed member directories as website evidence |

API and feed documentation. [Greenhouse](https://developers.greenhouse.io/job-board.html), [Lever](https://github.com/lever/postings-api), [Ashby](https://developers.ashbyhq.com/docs/public-job-posting-api), [SmartRecruiters](https://developers.smartrecruiters.com/reference/posting-api), [Recruitee](https://support.recruitee.com/en/articles/8213076-faq-api), [Workable](https://help.workable.com/hc/en-us/articles/115012944968-Comparing-careers-page-options), [Teamtailor](https://support.teamtailor.com/en/articles/11171756-rss-feed-how-to-guide)

## AI providers

ECIA uses documented HTTP APIs via httpx so the adapter boundary stays provider-independent. The model identifier is operator-supplied. OpenAI uses Responses, Anthropic uses Messages, Gemini uses generateContent, Ollama uses Chat and custom compatible HTTPS hosts use Chat Completions. This delivery exercised those shapes with mocked HTTP. Provider activation depends on credentials, consent and installed or available models.

Provider references. [OpenAI Responses](https://developers.openai.com/api/reference/resources/responses/methods/create), [Anthropic Messages](https://platform.claude.com/docs/en/api/messages/create), [Gemini API](https://ai.google.dev/api/generate-content), [Ollama Chat](https://docs.ollama.com/api/chat)

## Source policy and credentials

LinkedIn, Indeed and restricted sources remain discovery seeds. Local EML, Gmail API, Graph and TLS IMAP are the currently supported alert inputs. The app does not fetch search-engine snippets or count them as employer inspections. Browser automation, web-search subscriptions and production APIs for AI recruiter platforms require further integration. The platform dashboard tracks registration, approved integration availability, Greece eligibility, compensation and private follow-up manually.
