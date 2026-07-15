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

  monitor_txt.py               ← Shared TXT parser + OpenAPI YAML renderer
  audit_schema.py              ← Entity schemas vs TXT JSON examples
  audit_commands.py            ← Command request schemas vs TXT (joins on POST URL)
  audit_descriptions.py        ← Types / enums / obsolete markers vs TXT
  verify_spec.py               ← Whole-spec check: entities + commands + types
  fix_missing_fields.py        ← Insert missing entity scalar fields
  fix_missing_command_fields.py ← Insert missing command input fields
  fix_new_enums.py             ← Append/rename enum values a diff introduced
  fix_obsolete_markers.py      ← Record TXT obsolete markers in descriptions
  fix_enum_lists.py            ← Rebuild a property's enum listing from the docs
  fix_property_types.py        ← Correct property type/format/nullable from the docs
  fix_truncated_descriptions.py ← Repair descriptions cut at lynx's line wrap
  fix_array_items.py           ← Move array item $refs from a sibling allOf into items
  regen_property_descriptions.py ← Re-render properties from TXT
  generate_new_entries.py      ← Render schema/path fragments for new TXT files
  insert_entries.py            ← Splice fragments into openapi.yaml
```

### Tooling notes

All parsing goes through `monitor_txt.py`. The TXT files are `lynx -dump` output, which
makes them awkward in ways worth knowing before touching the parser:

- **Column widths vary.** A property row may start at any indent from 0 to 4 — the table
  is sized to its content. Indent alone separates properties (≤4) from bullets (5+).
- **80-column wrapping.** Only URLs wrap mid-token; prose breaks at spaces. `unwrap()` is
  therefore safe for URLs only — an exactly-80-char prose line (the table header is one)
  has no continuation, and joining it swallows the next line.
- **`Name`, `References` and `Command` are real field names.** Excluding them as keywords
  silently drops fields *and* misattributes their bullets to the preceding property.
- **Int64 renders as `type: string`**; `*Input` wrapper types render as `$ref` (inside
  `allOf` when a description is present, since `$ref` siblings are ignored in OAS 3.0).
- **Expandable navigation properties are omitted from schemas** by convention.
- **`String` is never marked `String?`** — it is a .NET reference type, so the TXT carries
  no nullability signal for strings. Only value types can be checked.

And when writing back into `openapi.yaml`:

- **A TXT name does not identify a schema.** Commands must resolve through their POST URL;
  command schema names do not follow their filenames. A `Commands.*` helper type may share
  its name with an unrelated entity (`Purchase.BlanketOrderPurchaseRow` is a 38-field
  queryable entity, `Commands.BlanketOrderPurchases.BlanketOrderPurchaseRow` a 12-field
  input type with different nullability) — resolve those by name and you write one type's
  facts onto the other. The fixers refuse rather than guess.
- **Descriptions are not unique.** Every `RecipientOf` shares one string; edit inside the
  target schema's block, never by whole-file string replace.
- **Colliding helper types are qualified with their parent segment.** Where a helper
  shares a name with an unrelated entity the spec names it `<parent><Type>` —
  `Reporting.AddMaterialRow` is `ReportingAddMaterialRow`, `MonitorConfigurationInfo
  .Company` is `MonitorConfigurationInfoCompany`. Resolve that before the bare stem;
  `verify_spec.NAME_OVERRIDES` carries the one exception that follows neither rule.
- **`yaml.safe_load` does not catch duplicate keys** — it silently keeps the last, so a
  schema appended twice parses clean and only fails in vacuum. `verify_spec.py` checks
  for duplicate schema/path keys and dangling `$ref`s.
- **A bare `References` with no target** appears in 33 docs (the cross-reference is empty
  in Monitor's HTML too) — drop it rather than letting it trail into the summary.
- **Descriptions may be folded blocks** (`description: >` plus indented prose, 35 of them).
  Rewriting only the first line orphans the rest and corrupts the YAML.
- **Enums appear in three styles**: `Name(0)`, `Name: 0` and `0=Name`. An unquoted YAML
  description can only carry `Name:0` (no space), and a leading label like `Bitmask: 0=X`
  is not an enum value. Match the style already in the description. A tool that reads only
  two of the three styles reports every property using the third as undocumented — that
  alone inflated the enum gap from 149 to ~300.
- **Never emit a value containing a newline.** A description read back from a folded block
  carries one; quoting it verbatim puts the closing `"` on its own line. That still parses,
  so nothing catches it until the next line-based edit of that property fails.
  `monitor_txt.yaml_quote` collapses whitespace — go through it.
- **A removed + re-added value under the same number is a rename**, not an addition
  (26.x renamed `PriceDefinition` 0 from `No` to `AccordingToInvoicingInterval`).
- Every fixer re-parses the whole document and only then writes, so a malformed edit
  fails loudly instead of landing on disk. Keep that ordering.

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

Prefer the tooling over hand-editing. Every fixer below is idempotent, re-parses the
whole document before writing, and takes `--dry-run`; read the dry run, then apply.

1. Read `changes.json` to identify which files need processing (`api.changed` + `api.added`)
2. Create backup: `cp openapi.yaml openapi.yaml.bak`
3. Find the gaps, then close them:

```bash
python3 audit_schema.py --out audit_report.json          # entity fields
python3 fix_missing_fields.py                            # ...insert them
python3 regen_property_descriptions.py                   # ...then fill in what it left out

python3 audit_commands.py --only-changed --out cmd.json  # command input fields + new commands
python3 fix_missing_command_fields.py --report cmd.json

python3 audit_descriptions.py --only-changed --out desc.json   # types, enums, obsolete
python3 fix_new_enums.py            # enum values (and renames) the diff introduced
python3 fix_obsolete_markers.py     # obsolete markers
python3 fix_property_types.py --report desc.json               # type/format/nullable
```

4. For anything `audit_commands.py` reports as a **new command**, or `audit_schema.py` as
   **no schema match**, generate the entry rather than writing it by hand:

```bash
python3 generate_new_entries.py <TXT files...> \
    --out-schemas /tmp/s.yaml --out-paths /tmp/p.yaml   # review the fragments
python3 insert_entries.py --schemas /tmp/s.yaml --paths /tmp/p.yaml --dry-run
```

5. For each file in `api.deleted`:
   - Find the corresponding path/schema in `openapi.yaml`
   - Evaluate whether to remove it (check if still referenced elsewhere)
   - Flag for human review if uncertain
6. After processing all files: set `openapi_synced: true` in `changes.json`

> **Note:** It is perfectly normal for a file to appear in `api.changed` or `api.added` with nothing to update in `openapi.yaml`. The source HTML may have changed for trivial reasons (typo fix, reformatting, version bump in metadata) that don't affect any schema or path definition. In that case, conclude the sync and set `openapi_synced: true` as normal — no edit to `openapi.yaml` is required.

**Validation after update (only if openapi.yaml was modified):**
```bash
vacuum lint openapi.yaml
```

Zero errors expected. Fix any reported issues before proceeding.

**Audit after update (always run after any openapi.yaml change):**
```bash
python3 audit_schema.py --out audit_report.json        # entity fields
python3 audit_commands.py --only-changed               # command input fields + new commands
python3 audit_descriptions.py --only-changed           # types, enums, obsolete markers
python3 verify_spec.py                                 # everything, both directions
```

`verify_spec.py` is the strongest check and the one to trust: it resolves each doc the
way a consumer does (GET/POST URL -> path -> `$ref`) instead of by filename, covers all
three kinds — entities, commands **and** the URL-less helper types the other audits skip
entirely — and reports both directions (a field the schema lacks, and a schema property
documented nowhere). Name-based resolution has blind spots that hide real bugs:
`PurchaseOrderDelivery` -> `PurchaseOrderDeliveries` is an irregular plural
`audit_schema.py` cannot form, and it masked two missing fields.

**All four are expected to come back clean**, and did as of the 26.6 sync:

```
vacuum              Passed, 0 errors
audit_schema        348 entities, 0 missing
audit_commands      120 commands, 0 missing, 0 new
audit_descriptions  no findings
verify_spec         1281 checked, 0 missing, 0 extra
```

So treat any finding as an actionable bug from the update you are syncing, not as
pre-existing noise to be triaged. That was not true before 26.6 — the spec then carried
~150 wrong or absent enum listings, 383 truncated descriptions, 138 untyped arrays and a
handful of invented fields. Those are fixed; the baseline is clean, keep it that way.

Notes on individual tools:

- `audit_schema.py --schema <Name>` focuses on a single entity.
- `fix_missing_fields.py` predates `monitor_txt.py` and still carries **its own parser** —
  the last copy of the one with the `Name`/`References` exclusion bug. It therefore writes
  only a property's first summary line, and skips (with a warning) any field its parser
  cannot see. Always run `regen_property_descriptions.py` after it: that re-renders the
  same fields through `monitor_txt`, filling in enums, max length, References and
  "Introduced in". Migrating the tool would make it a duplicate of
  `regen_property_descriptions.py`, so the pair is kept as-is — just never run the first
  without the second.
- `fix_new_enums.py` and `fix_obsolete_markers.py` read the **git diff**, so run them
  before committing the TXT changes, while the diff still exists.
- `fix_enum_lists.py`, `fix_truncated_descriptions.py` and `fix_array_items.py` sweep the
  **whole corpus** rather than a diff. They are no-ops now; they exist for the case where
  a future Monitor release reintroduces one of those shapes.

`verify_spec.py --kind entity|command|type` narrows the sweep. Its `unresolved`,
`ambiguous name` and `no example` counts are expected to be small and non-zero — as of
26.6: 2 unresolved (`UploadFileStream` is multipart, `SystemParameters.txt` is a prose
page, neither is a JSON type), 3 ambiguous (the three `AddCodingEntryElement` docs, whose
one union schema satisfies all four of its consumers), 2 with no example.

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
