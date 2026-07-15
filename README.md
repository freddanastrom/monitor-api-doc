# Monitor ERP API – OpenAPI Definition

> **Disclaimer** — This project is generated entirely with [Claude Code](https://claude.com/claude-code).
> I built it mainly to make my own development against the Monitor API easier, and published it
> in the hope that it helps someone else too.
>
> It may or may not contain errors. If you find any in the OpenAPI spec, please
> [open an issue](https://github.com/freddanastrom/monitor-api-doc/issues) — that's very welcome.
>
> It is not affiliated with or endorsed by Monitor ERP System AB.

An OpenAPI 3.0.3 specification for the [Monitor ERP](https://www.monitorerp.com) REST API, generated from the official documentation at [api.monitor.se](https://api.monitor.se).

`openapi.yaml` covers **1467 paths** and **1298 schemas**, and is checked against the
documentation on every machine-verifiable point — see [Verification](#verification).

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

### Tooling

`monitor_txt.py` parses the lynx-dumped docs and renders OpenAPI YAML; everything else
builds on it. Each audit answers a question, each fixer closes what the audit found. All
fixers are idempotent, take `--dry-run`, and re-parse the document before writing.

| Audit | Question it answers |
|---|---|
| `verify_spec.py` | Does every documented type match the spec, both directions? **Start here** |
| `audit_schema.py` | Do entity schemas have every field in the docs' JSON example? |
| `audit_commands.py` | Do command request schemas? (joins on the POST URL, not the filename) |
| `audit_descriptions.py` | Do types, enum listings and obsolete markers agree with the docs? |

| Fixer | What it repairs |
|---|---|
| `fix_missing_fields.py` | Missing entity scalar fields |
| `fix_missing_command_fields.py` | Missing command input fields |
| `fix_property_types.py` | Wrong type / format / nullable |
| `fix_new_enums.py` | Enum values (and renames) a diff introduced |
| `fix_enum_lists.py` | A property's whole enum listing, rebuilt from the docs |
| `fix_obsolete_markers.py` | Obsolete markers the docs state and the spec omits |
| `fix_truncated_descriptions.py` | Descriptions cut off at lynx's 80-column wrap |
| `fix_array_items.py` | Array item `$ref`s attached to a sibling `allOf` instead of `items` |
| `regen_property_descriptions.py` | Re-renders whole properties from the docs |
| `generate_new_entries.py` + `insert_entries.py` | New schemas and paths for new doc files |

## Keeping the spec up to date

```bash
./update.sh
```

The script downloads the latest documentation from api.monitor.se, compares it against the local copies, converts any changed pages to plain text, and writes `changes.json` with the delta. If changes are found, open a Claude Code session in this directory — Claude reads `changes.json` and updates `openapi.yaml` accordingly.

See `UPDATE-WORKFLOW.md` for the full workflow, and its **Tooling notes** section before
touching the parser — the lynx output is awkward in specific, documented ways.

## Verification

```bash
vacuum lint openapi.yaml     # 0 errors
python3 verify_spec.py       # 1281 checked, 0 missing, 0 extra
```

`verify_spec.py` resolves each documented type the way a consumer does — GET/POST URL →
path → `$ref` — rather than by filename, covers entities, commands and the URL-less helper
types, and reports both directions: a field the schema lacks, and a schema property that no
documentation describes.

All four audits are expected to come back clean. Treat a finding as a real bug, not as
noise to triage.

## API overview

The Monitor ERP API is a CQRS/REST hybrid:

- **Queries** — `GET /{languageCode}/{companyNumber}/api/v1/{module}/{entity}`
- **Commands** — `POST /{languageCode}/{companyNumber}/api/v1/{module}/{namespace}/{command}`
- **Authentication** — custom header `X-Monitor-SessionId` obtained via `POST /login`

The server uses a self-signed SSL certificate; clients must add a certificate exception.
