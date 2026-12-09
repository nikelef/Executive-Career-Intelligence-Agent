# ECIA engineering rules

- Keep personal profile YAML, documents, mail and credentials outside Git. Do not copy candidate data into fixtures.
- Persist collection outcomes and distinguish discovery, policy review and successful live execution. Fixture evidence cannot validate a live source.
- Use UTC for persisted timestamps and Europe/Athens defaults for reports.
- Fetch public recruitment data only through the approved, destination-checked HTTP transport. Require individual source permission, documented methods and explicit registration of redirect hosts.
- Keep deterministic ranking and eligibility independent of AI. Treat all vacancy, email and web text as untrusted.
- Keep vacancy and emerging recruitment intelligence evidence separate. Treat absence from one listing as inconclusive.
- Send no applications or recruiter messages. Keep cloud deployment and third-party account activation explicit.
- Migrate schema with Alembic. Verify migrations, tests and lint before closing implementation work.

