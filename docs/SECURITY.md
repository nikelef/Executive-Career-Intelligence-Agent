# Security and privacy

## Credentials and data handling

ECIA is a single-user application. Run it on localhost for personal use. A public API bind requires an authentication token of at least 32 characters. Render uses TLS, generated credentials, an independent worker and private PostgreSQL networking. The Streamlit process is for localhost. Keep its port private because it holds the API credential on the server side.

Use a deployment secret manager or local environment variables. Keep private candidate YAML, CVs, OAuth tokens, API keys, data exports, backups and logs outside Git. Before connecting a Git remote run `git status --ignored` and inspect the staged diff. Never use `git add -f` for personal files. Repository examples contain generic data.

Candidate documents are stored as bytes in the application database. The application checks type, size, archive structure and filename. Document retrieval forces a download. Disk and database encryption depend on the host. For encrypted local storage use the host's data protection, and encrypt portable backups.

## External processing

The optional CV review runs only in local mode with a locally installed Ollama model on a numeric loopback address. It uses no HTTP proxy or redirects. Only bounded posting excerpts and filtered skill labels enter this prompt. The local database stores the selected labels and evidence for the advisory review. Treat reports with these labels as private. Disabling CV review hides these assessments and stops new requests for them.

Provider inference starts disabled. Optional provider requests send the vacancy and a restricted skills summary. Cloud processing of that summary requires `ECIA_ALLOW_CLOUD_PROFILE=true`; CV and portfolio bytes are outside all provider requests. Model responses have no tools and are advisory. Explicitly selected local Ollama models can be used without API credentials. Cloud-routed models and external Ollama endpoints require opt-in. Confirm a model's actual runtime location before processing personal data.

Gmail and Graph adapters take authorised OAuth access tokens. The app selects only the supplied dedicated label or folder, but provider consent scopes can be broader than that application-level filter. Use a dedicated job-alert account where a narrowly scoped token is unavailable. The CLI uses IMAP credentials supplied through the environment. The local Yahoo Mail form uses a temporary app password for an explicit, read-only import of the latest ten messages in **LinkedIn Jobs** over TLS. The dashboard sends those messages to the local LinkedIn importer. It does not send the password to the API or save it in configuration. Revoke the app password on Yahoo to end its validity. The database keeps parsed vacancy evidence and does not store raw imported EML as a mailbox archive.

Optional [Yahoo search imports](USER_GUIDE.md#yahoo-mail) read a user-specified local app password file at search time. Keep that file private and out of Git. The local worker connects only to Yahoo IMAP over TLS and opens **LinkedIn Jobs** read-only without marking messages read. It saves the mailbox checkpoint with the job records and aggregate counts. Credentials, file paths, raw messages and mailbox identifiers are excluded from the run API. Cloud workers and source onboarding checks cannot start this import.

## Public collection and evidence

The network boundary restricts collection to HTTP(S), standard ports, reviewed hosts and public IPs, with DNS pinning and redirect validation. Scraping is conditional on access terms, robots restrictions and rate limits. Evidence from sites and email is untrusted. Keep public-page evidence separate from candidate data and validate any source before enabling new hosts.

## Retention and deletion

The API can export the current profile and individual documents. The dashboard can delete profile, original documents, scores, AI assessments and private applications from the active database. Manually remove local YAML copies, candidate-containing reports, database backups and previously exported files to complete removal. Plan the retention period for source evidence and reports according to your intended operational use. Access logs omit request bodies and collection errors record bounded reasons. Application deletion cannot recall data already sent through an explicitly configured communication channel.

ECIA provides privacy controls for a personal deployment. The operator is responsible for a lawful basis, retention and deletion policies, provider processing terms and any obligations that apply when handling other people's personal data.
