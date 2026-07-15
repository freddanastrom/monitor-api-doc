#!/usr/bin/env python3
"""fix_new_enums.py — Append enum values added by an update into openapi.yaml descriptions.

Reads the git diff of the TXT docs to find enum values *this update introduced*
(rather than every value the spec never listed), maps each back to its property,
and appends it to that property's description in whichever style the description
already uses:

    "... Values: None(0), Quote(1)."   ->  "... Values: None(0), Quote(1), New(2)."
    "... NotInitialized: 0, Sales: 1." ->  "... NotInitialized: 0, Sales: 1, New: 2."

Descriptions that list no enum values at all are left alone and reported: those
are a pre-existing documentation gap, not something this update changed.
"""

import argparse
import json
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml

from audit_commands import build_path_schema_index, extract_post_path
from monitor_txt import parse_properties, yaml_quote
from regen_property_descriptions import find_schema_bounds, find_property_block

_DIFF_ENUM_RE = re.compile(r'^\+\s+\*\s+([A-Za-z][A-Za-z0-9_]*)\s*:\s*(-?\d+)')
_DIFF_DEL_RE = re.compile(r'^-\s+\*\s+([A-Za-z][A-Za-z0-9_]*)\s*:\s*(-?\d+)')

# Descriptions spell enums three ways across the spec:
#   "Name(0), Other(1)"   "Name: 0, Other: 1"   "0=Name,1=Other"
_PAREN_RE = re.compile(r'([A-Za-z][A-Za-z0-9_]*)\((-?\d+)\)')
# Capture the gap after the colon: an unquoted YAML description may only use
# "Name:0" (a colon+space would start a mapping), so appended values must copy
# whichever spacing the description already uses. A leading label such as
# "Bitmask: 0=Internal" must not match — hence the (?<![:.]\s) style guard via
# requiring the value not to be immediately followed by '='.
_COLON_RE = re.compile(r'([A-Za-z][A-Za-z0-9_]*):(\s*)(-?\d+)(?![\d=])')
_EQUALS_RE = re.compile(r'(-?\d+)=([A-Za-z][A-Za-z0-9_]*)')


def enum_changes_from_diff(txt_dir: Path) -> Dict[str, Dict[str, list]]:
    """Return {txt_filename: {'added': [(name, value)], 'renamed': [(old, new, value)]}}.

    A value that is both removed and added under the same number is a rename, not
    an addition — 26.x renamed PriceDefinition's 0 from No to
    AccordingToInvoicingInterval. Appending those produces two names for one value.
    """
    diff = subprocess.run(
        ['git', 'diff', '-U3', '--', str(txt_dir)],
        capture_output=True, text=True, check=True,
    ).stdout
    adds: Dict[str, List[Tuple[str, int]]] = defaultdict(list)
    dels: Dict[str, List[Tuple[str, int]]] = defaultdict(list)
    current: Optional[str] = None
    for line in diff.split('\n'):
        if line.startswith('diff --git'):
            current = line.split('/')[-1]
            continue
        if not current:
            continue
        m = _DIFF_ENUM_RE.match(line)
        if m:
            adds[current].append((m.group(1), int(m.group(2))))
            continue
        m = _DIFF_DEL_RE.match(line)
        if m:
            dels[current].append((m.group(1), int(m.group(2))))

    out: Dict[str, Dict[str, list]] = {}
    for f in set(adds) | set(dels):
        removed = {v: n for n, v in dels.get(f, [])}
        added = adds.get(f, [])
        renamed = [(removed[v], n, v) for n, v in added if v in removed and removed[v] != n]
        renamed_values = {v for _, _, v in renamed}
        out[f] = {
            'added': [(n, v) for n, v in added if v not in renamed_values],
            'renamed': renamed,
        }
    return out


def resolve_schema(txt: Path, content: str, schemas: dict, path_index: dict) -> Optional[str]:
    """Map a TXT file to its schema, or None when it cannot be resolved safely.

    Commands resolve via their POST path. Everything else resolves by name — but
    only for entity docs: a `Commands.*` helper type may share its name with an
    unrelated queryable entity (Monitor.API.Purchase.BlanketOrderPurchaseRow is a
    38-field entity; Commands.BlanketOrderPurchases.BlanketOrderPurchaseRow is a
    12-field command input with different nullability). Resolving those by name
    writes one type's facts onto the other, so refuse instead of guessing.
    """
    post_path = extract_post_path(content)
    if post_path:
        return path_index.get(post_path)
    if '.Commands.' in txt.stem:
        return None
    stem = txt.stem.split('.')[-1]
    if stem in schemas:
        return stem
    return next((stem + s for s in ('s', 'es') if stem + s in schemas), None)


def description_span(lines: List[str], di: int, limit: int) -> Tuple[int, int]:
    """Return (start, end) covering a description and any continuation lines.

    A description may be a folded block (`description: >` followed by deeper-indented
    prose). Rewriting only the first line of one of those orphans the rest and
    corrupts the YAML, so the whole span is replaced.
    """
    indent = len(lines[di]) - len(lines[di].lstrip())
    j = di + 1
    while j < limit and lines[j].strip() and (len(lines[j]) - len(lines[j].lstrip())) > indent:
        j += 1
    return di, j


def enum_names_in(desc: str) -> Dict[int, str]:
    """Return {value: name} for every enum value the description already lists."""
    out: Dict[int, str] = {}
    for n, v in _PAREN_RE.findall(desc):
        out[int(v)] = n
    for n, _gap, v in _COLON_RE.findall(desc):
        out.setdefault(int(v), n)
    for v, n in _EQUALS_RE.findall(desc):
        out.setdefault(int(v), n)
    return out


def rename_enum(desc: str, old_name: str, new_name: str, value: int) -> str:
    """Rewrite a renamed value in whichever style(s) the description uses."""
    for pat, repl in (
        (rf'\b{re.escape(old_name)}\({value}\)', f'{new_name}({value})'),
        (rf'\b{re.escape(old_name)}:(\s*){value}\b', lambda m: f'{new_name}:{m.group(1)}{value}'),
        (rf'\b{value}={re.escape(old_name)}\b', f'{value}={new_name}'),
    ):
        desc = re.sub(pat, repl, desc)
    return desc


def append_enum(desc: str, additions: List[Tuple[str, int]]) -> Optional[str]:
    """Append values in the description's existing enum style, or None if it has none.

    Appends after the last value of the *first* run of enum values, so a trailing
    clause such as "... Annual(8). No(0) by default." does not receive them.
    """
    styles = [
        (list(_PAREN_RE.finditer(desc)), lambda n, v, m: f'{n}({v})'),
        (list(_COLON_RE.finditer(desc)), lambda n, v, m: f'{n}:{m.group(2)}{v}'),
        (list(_EQUALS_RE.finditer(desc)), lambda n, v, m: f'{v}={n}'),
    ]
    matches, fmt = max(styles, key=lambda s: len(s[0]))
    if not matches:
        return None

    # Walk to the end of the first contiguous run: consecutive matches separated
    # only by ", ". Anything after that is prose, not part of the value list.
    end = 0
    for i, m in enumerate(matches):
        if i and not re.fullmatch(r',\s*', desc[matches[i - 1].end():m.start()]):
            break
        end = i
    anchor = matches[end]
    text = ', '.join(fmt(n, v, anchor) for n, v in additions)
    return desc[:anchor.end()] + ', ' + text + desc[anchor.end():]


def main() -> None:
    base = Path(__file__).parent
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--yaml', type=Path, default=base / 'openapi.yaml')
    ap.add_argument('--txt-dir', type=Path, default=base / 'api.monitor.se' / 'api' / 'txt')
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()

    src = args.yaml.read_text(encoding='utf-8')
    spec = yaml.safe_load(src)
    schemas = spec['components']['schemas']
    path_index, _ = build_path_schema_index(spec)

    changes = enum_changes_from_diff(args.txt_dir)
    edits: List[Tuple[str, str, str, str]] = []   # schema, prop, old_desc, new_desc
    no_enum_listed: List[str] = []
    unresolved: List[str] = []

    for fname, delta in sorted(changes.items()):
        txt = args.txt_dir / fname
        if not txt.exists():
            continue
        content = txt.read_text(encoding='utf-8', errors='replace')
        schema_name = resolve_schema(txt, content, schemas, path_index)
        if not schema_name:
            unresolved.append(fname)
            continue

        props = (schemas[schema_name] or {}).get('properties') or {}
        wanted = set(delta['added'])
        renames = {v: (old, new) for old, new, v in delta['renamed']}

        for prop in parse_properties(content):
            hits = [(n, v) for n, v in prop.enum_values if (n, v) in wanted]
            prop_renames = [(v, *renames[v]) for _, v in prop.enum_values if v in renames]
            if not hits and not prop_renames:
                continue
            sp = props.get(prop.name)
            if not isinstance(sp, dict):
                continue
            desc = sp.get('description')
            if not desc:
                no_enum_listed.append(f'{schema_name}.{prop.name}')
                continue

            new_desc = desc
            for value, old_name, new_name in prop_renames:
                new_desc = rename_enum(new_desc, old_name, new_name, value)

            present = enum_names_in(new_desc)
            missing = [(n, v) for n, v in hits if present.get(v) != n]
            if missing:
                appended = append_enum(new_desc, missing)
                if appended is None:
                    no_enum_listed.append(f'{schema_name}.{prop.name} ({len(missing)} value(s))')
                    if new_desc == desc:
                        continue
                else:
                    new_desc = appended

            if new_desc != desc:
                edits.append((schema_name, prop.name, desc, new_desc))

    n_add = sum(len(d['added']) for d in changes.values())
    n_ren = sum(len(d['renamed']) for d in changes.values())
    print(f'Enum changes in diff: {n_add} added, {n_ren} renamed across {len(changes)} files')
    print(f'Descriptions to extend: {len(edits)}')
    if unresolved:
        print(f'Unresolved files (no schema): {len(unresolved)} -> {", ".join(unresolved)}')
    if no_enum_listed:
        print(f'Skipped — description lists no enum values (pre-existing gap): '
              f'{len(no_enum_listed)}')
        for s in no_enum_listed:
            print(f'    {s}')
    print()

    # Rewrite the description line inside its own schema block: identical
    # descriptions recur across schemas (every RecipientOf shares one), so a
    # whole-file string replace is not unique and would silently skip them.
    lines = src.split('\n')
    plan = []
    for schema_name, prop, old, new in edits:
        bounds = find_schema_bounds(lines, schema_name)
        if bounds is None:
            print(f'  SKIP {schema_name}.{prop}: schema not found')
            continue
        block = find_property_block(lines, bounds[0], bounds[1], prop)
        if block is None:
            print(f'  SKIP {schema_name}.{prop}: property not found')
            continue
        first, last = block
        idx = [i for i in range(first, last) if lines[i].strip().startswith('description:')]
        if len(idx) != 1:
            print(f'  SKIP {schema_name}.{prop}: {len(idx)} description lines')
            continue
        span = description_span(lines, idx[0], last)
        plan.append((span, ['          description: ' + yaml_quote(new)], f'{schema_name}.{prop}'))

    for (start, end), block, label in sorted(plan, key=lambda p: p[0][0], reverse=True):
        print(f'  {label}')
        if not args.dry_run:
            lines[start:end] = block

    print(f'\n{len(plan)}/{len(edits)} descriptions updated')
    if args.dry_run:
        print('(dry run — no changes written)')
        return
    out = '\n'.join(lines)
    yaml.safe_load(out)      # fail before writing rather than after
    args.yaml.write_text(out, encoding='utf-8')
    print(f'Wrote {args.yaml}')


if __name__ == '__main__':
    main()
