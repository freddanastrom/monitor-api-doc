# Monitor API Documentation – Update Workflow

This document describes how to download updated API documentation from Monitor ERP, detect changes, and keep `openapi.yaml` and the `/monitor-api` skill in sync.

---

## Prerequisites

```bash
which wget lynx python3 vacuum
```

- `wget` — downloading HTML documentation
- `lynx` — converting HTML to plain text
- `python3` — comparison and change tracking
- `vacuum` — OpenAPI spec validation (`go install github.com/daveshanley/vacuum@latest` or via package manager)

---

## Directory Layout

```
monitor-api-doc/
  api.monitor.se/
    api/
      Monitor.API.*.html       ← API schema HTML (source, wget mirror)
      toc.html
      txt/
        Monitor.API.*.txt      ← API schema TXT (lynx-converted, for parsing)
        toc.txt
        SystemParameters.txt
    articles/
      authentication/
        index.html             ← Article HTML files
        ...
      v1/
        commands/
          batch.html
        ...
      txt/                     ← Article TXT (lynx-converted, mirrored structure)
        authentication/
          index.txt
        v1/
          commands/
            batch.txt
  openapi.yaml                 ← Generated OpenAPI spec
  openapi.yaml.bak             ← Backup (auto-created before each sync)
  changes.json                 ← Change tracking from last update run
  update.sh                    ← Main update script
  compare_update.py            ← Python helper (comparison + conversion)
  UPDATE-WORKFLOW.md           ← This file
```

---

## Step 1: Download and Detect Changes

```bash
cd ~/dev/monitor-api-doc
./update.sh
```

Use `--dry-run` to see what would change without modifying files:
```bash
./update.sh --dry-run
```

The script:
1. Downloads fresh HTML to a temp directory (no `--page-requisites`, no `--convert-links`)
2. Compares downloaded HTML with existing files using MD5 hashes
3. For changed/added files: copies HTML, runs `lynx -dump -nolist` to update TXT
4. Writes `changes.json` with the full delta

---

## Step 2: Review changes.json

```json
{
  "updated_at": "2026-02-20T14:30:00+01:00",
  "openapi_synced": false,
  "skill_synced": false,
  "api": {
    "changed": ["Monitor.API.Sales.CustomerOrder.txt"],
    "added":   ["Monitor.API.NewModule.Type.txt"],
    "deleted": ["Monitor.API.Old.Type.txt"]
  },
  "articles": {
    "changed": ["v1/types.txt"],
    "added":   [],
    "deleted": []
  }
}
```

- `openapi_synced: false` → `openapi.yaml` needs updating
- `skill_synced: false` → `/monitor-api` skill needs updating (only relevant when `articles` has changes)
- `api.deleted` → endpoints/schemas removed from Monitor ERP; requires manual review in `openapi.yaml`

If no changes: both flags are already `true` and no further action is needed.

---

## Step 3a: Update openapi.yaml (when api changes exist)

**Claude's role — follow these steps in a Claude Code session:**

1. Read `changes.json` to identify which files need processing (`api.changed` + `api.added`)
2. Create backup: `cp openapi.yaml openapi.yaml.bak`
3. For each file in `api.changed` and `api.added` — **treat both the same way**:
   - Read the TXT from `api.monitor.se/api/txt/<filename>`
   - Determine if it defines a schema (type definition) or a path (queryable endpoint / command)
   - **Search `openapi.yaml` for an existing entry first** — by path URL or schema name
   - If found → update the existing entry in place (do not add a duplicate)
   - If not found → add a new entry in the appropriate section
4. For each file in `api.deleted`:
   - Find the corresponding path/schema in `openapi.yaml`
   - Evaluate whether to remove it (check if still referenced elsewhere)
   - Flag for human review if uncertain
5. After processing all files: set `openapi_synced: true` in `changes.json`

> **Note:** It is perfectly normal for a file to appear in `api.changed` or `api.added` with nothing to update in `openapi.yaml`. The source HTML may have changed for trivial reasons (typo fix, reformatting, version bump in metadata) that don't affect any schema or path definition. In that case, conclude the sync and set `openapi_synced: true` as normal — no edit to `openapi.yaml` is required.

**Validation after update (only if openapi.yaml was modified):**
```bash
vacuum lint openapi.yaml
```

Zero errors expected. Fix any reported issues before proceeding.

**Audit after update (always run after any openapi.yaml change):**
```bash
python3 audit_schema.py --out audit_report.json
```

Review the output for newly introduced or pre-existing gaps. Any field that appears in the JSON example of a changed/added entity but is missing from the schema is an actionable bug — add it before committing. Run `--schema <Name>` to focus on a single entity.

---

## Step 3b: Update /monitor-api skill (when articles changes exist)

**Claude's role — follow these steps in a Claude Code session:**

The skill file is at: `~/.claude/commands/monitor-api.md`

1. Read `changes.json` — check `articles.changed` and `articles.added`
2. For each changed article, read the updated TXT from `api.monitor.se/articles/txt/<path>`
3. Update the relevant section in `~/.claude/commands/monitor-api.md`
   - `authentication/` → Authentication sections
   - `v1/types.txt` → Type Serialization table
   - `v1/commands/input-types.txt` → Input Wrapper Types section
   - `v1/commands/batch.txt` → Batch section
   - `v1/commands/simulate-validate.txt` → Command suffixes table
   - `v1/queries/query-options.txt` + `filter-functions.txt` → Query options + filter functions
   - `v1/url.txt` → URL Structure section
   - `v1/troubleshooting.txt` → Standard Error Responses table
4. After updating skill: set `skill_synced: true` in `changes.json`

---

## Notes

- `openapi-progress.json` is **legacy** — it tracked the initial generation of all 1235 files. Do not update it; use `changes.json` for future tracking.
- `openapi.yaml.bak` is overwritten on each sync run — only keeps the last pre-sync backup.
- The articles use lynx output with navigation boilerplate at top/bottom — ignore `(BUTTON) Toggle navigation`, `Search Results for`, `In This Article`, `Back to top` when reading.
