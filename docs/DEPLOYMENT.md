# Installation, deployment and recovery

## Local Windows

Use Python 3.12 and run `scripts/install.ps1`. Its `-UseRequirements` switch installs from `requirements.txt`. A runnable alternative is:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e '.[dev]'
.\.venv\Scripts\python.exe -m app.cli init
```

If the terminal restricts the system temp directory, use the installer, which chooses its temporary directory inside the project. See the [README](../README.md) for service commands.

## Containers and Render

The Compose setup requires Docker and a private `POSTGRES_PASSWORD` and `ECIA_AUTH_TOKEN`. Use a URL-safe database password in the Compose connection string. It starts PostgreSQL, runs initialisation, then starts the API and a separate worker. The API port is published on loopback.

For Render, review the paid resources in the Blueprint before creating them. The file groups a Docker web service, background worker and PostgreSQL instance in Frankfurt. Connect a private repository only after approving deployment. Render generates the web API token. Use username `ecia` and that token to sign in to the HTTPS overview. The public web service serves a lightweight read-only dashboard. Use the private local Streamlit interface with `ECIA_DASHBOARD_API_URL` set to the HTTPS service URL and the matching API token for full management.

The web service pre-deploy runs `python -m app.cli init`. The worker should start after the initial migration and import. Manually deploy the web service before starting the worker if a new environment starts the services concurrently. Health endpoints are `/health` for process status and `/ready` for migrated database access. The worker handles scheduling and queues. The API process does not start a scheduler.

Use environment variables from `.env.example`. Set provider keys only for explicitly enabled services and keep candidate transfers off unless approved. Set notification credentials and recipient settings only when delivery is intended. If using a split database credential setup, run migrations with a schema-owner credential and grant runtime roles the required table and sequence privileges. The default Blueprint uses the database's application role for both steps.

References for configuration and lifecycle. [Render Blueprint specification](https://render.com/docs/blueprint-spec), [Render Docker deployment](https://render.com/docs/docker)

## Backup and recovery

Use `app.cli backup data\restore-point.db` to create a checked SQLite backup while the application is open. To restore, stop API and worker, preserve the current files, configure the backup as a new SQLite location and run `app.cli migrate`. Run `app.cli status` before restarting collection.

Use a managed PostgreSQL backup or `pg_dump -Fc` with an authorised database role. Restore using `pg_restore` into a separate database, validate schema and row counts, then switch the connection. Keep backups encrypted with documented expiry. Source records, candidate documents and application notes share the same database.
