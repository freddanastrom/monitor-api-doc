# Monitor ERP API – OpenAPI Definition

An OpenAPI 3.0.3 specification for the [Monitor ERP](https://www.monitorerp.com) REST API, generated from the official documentation at [api.monitor.se](https://api.monitor.se).

## Contents

| File / Directory | Description |
|---|---|
| `openapi.yaml` | Full OpenAPI spec covering all endpoints and schemas |
| `api.monitor.se/api/` | Mirror of the API reference HTML pages |
| `api.monitor.se/api/txt/` | Plain-text versions of the above (used for parsing) |
| `api.monitor.se/articles/` | Mirror of the developer guide HTML pages |
| `api.monitor.se/articles/txt/` | Plain-text versions of the developer guide |
| `update.sh` | Downloads fresh documentation and detects changes |
| `compare_update.py` | Compares new HTML against existing plain-text, converts changed files |
| `changes.json` | Tracks which files changed in the last update run |
| `UPDATE-WORKFLOW.md` | Step-by-step instructions for keeping everything in sync |

## Keeping the spec up to date

```bash
./update.sh
```

The script downloads the latest documentation from api.monitor.se, compares it against the local copies, converts any changed pages to plain text, and writes `changes.json` with the delta. If changes are found, open a Claude Code session in this directory — Claude reads `changes.json` and updates `openapi.yaml` accordingly.

See `UPDATE-WORKFLOW.md` for the full workflow.

## API overview

The Monitor ERP API is a CQRS/REST hybrid:

- **Queries** — `GET /{languageCode}/{companyNumber}/api/v1/{module}/{entity}`
- **Commands** — `POST /{languageCode}/{companyNumber}/api/v1/{module}/{namespace}/{command}`
- **Authentication** — custom header `X-Monitor-SessionId` obtained via `POST /login`

The server uses a self-signed SSL certificate; clients must add a certificate exception.
