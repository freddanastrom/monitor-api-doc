#!/usr/bin/env python3
"""fix_missing_command_fields.py — Add missing command input fields to openapi.yaml.

Reads a report produced by `audit_commands.py --out <file>` and appends each
missing property to the end of its request schema's `properties:` block, parsing
the field's type and description out of the TXT docs via monitor_txt.

Insertion targets the properties block rather than the end of the schema block,
so schemas that declare `required:` after `properties:` stay intact.
"""

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional

import yaml

from monitor_txt import parse_properties, property_yaml


def find_schema_bounds(lines: List[str], name: str) -> Optional[tuple]:
    """Return (start, end) line indices of a schema block under components.schemas."""
    try:
        start = next(i for i, l in enumerate(lines) if l == f'    {name}:')
    except StopIteration:
        return None
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if re.match(r'^    [A-Za-z]', lines[i]) or re.match(r'^  [a-zA-Z]', lines[i]):
            end = i
            break
    return start, end


def find_properties_end(lines: List[str], start: int, end: int) -> Optional[int]:
    """Return the index just past the last property line of this schema."""
    try:
        pi = next(i for i in range(start, end) if lines[i].strip() == 'properties:')
    except StopIteration:
        return None
    last = pi
    for i in range(pi + 1, end):
        line = lines[i]
        if not line.strip():
            continue
        if line.startswith('        '):     # 8+ spaces — still inside properties
            last = i
        elif re.match(r'^      \S', line):  # 6 spaces — sibling key (e.g. required:)
            break
    return last + 1


def main() -> None:
    base = Path(__file__).parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, required=True,
                        help='JSON report from audit_commands.py --out')
    parser.add_argument('--yaml', type=Path, default=base / 'openapi.yaml')
    parser.add_argument('--txt-dir', type=Path, default=base / 'api.monitor.se' / 'api' / 'txt')
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()

    report = json.loads(args.report.read_text())
    spec = yaml.safe_load(args.yaml.read_text(encoding='utf-8'))
    components = set(spec['components']['schemas'].keys())

    lines = args.yaml.read_text(encoding='utf-8').split('\n')

    # Resolve every insertion first, then apply bottom-up so line numbers hold.
    plan: List[tuple] = []
    skipped: List[str] = []

    for entry in report['with_missing']:
        schema_name = entry['schema_name']
        bounds = find_schema_bounds(lines, schema_name)
        if bounds is None:
            skipped.append(f'{schema_name}: schema not found in YAML')
            continue
        start, end = bounds
        insert_at = find_properties_end(lines, start, end)
        if insert_at is None:
            skipped.append(f'{schema_name}: no properties block')
            continue

        txt_props = {p.name: p for p in parse_properties(
            (args.txt_dir / entry['txt_file']).read_text(encoding='utf-8', errors='replace')
        )}

        new_lines: List[str] = []
        for fname in entry['missing']:
            prop = txt_props.get(fname)
            if prop is None:
                skipped.append(f'{schema_name}.{fname}: not found in TXT properties')
                continue
            rendered = property_yaml(prop, components)
            if not rendered:
                skipped.append(f'{schema_name}.{fname}: navigation property — omitted')
                continue
            new_lines.extend(rendered)

        if new_lines:
            plan.append((insert_at, schema_name, new_lines))

    if skipped:
        print('Skipped:')
        for s in skipped:
            print(f'  {s}')
        print()

    if not plan:
        print('Nothing to insert.')
        return

    for insert_at, schema_name, new_lines in sorted(plan, key=lambda p: p[0], reverse=True):
        count = sum(1 for l in new_lines if re.match(r'^        \S', l))
        print(f'  {schema_name}: +{count} fields at line {insert_at}')
        if not args.dry_run:
            lines[insert_at:insert_at] = new_lines

    if args.dry_run:
        print('\n(dry run — no changes written)')
        return

    args.yaml.write_text('\n'.join(lines), encoding='utf-8')
    total = sum(sum(1 for l in nl if re.match(r'^        \S', l)) for _, _, nl in plan)
    print(f'\nWrote {args.yaml} — {total} fields across {len(plan)} schemas.')


if __name__ == '__main__':
    main()
