#!/usr/bin/env python3
"""regen_property_descriptions.py — Re-render specific properties from the TXT docs.

fix_missing_fields.py writes only a property's first summary line, dropping the
enum values, max length, References and "Introduced in" facts that
monitor_txt.compose_description assembles. This re-renders the named properties
in place, replacing the whole property block.

Targets default to the fields listed in audit_report.json (i.e. exactly the
fields fix_missing_fields.py inserted).
"""

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml

from monitor_txt import parse_properties, property_yaml


def find_schema_bounds(lines: List[str], name: str) -> Optional[Tuple[int, int]]:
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


def find_property_block(lines: List[str], start: int, end: int, prop: str) -> Optional[Tuple[int, int]]:
    """Return (first, last_exclusive) line indices of a property block."""
    try:
        pi = next(i for i in range(start, end) if lines[i] == f'        {prop}:')
    except StopIteration:
        return None
    j = pi + 1
    while j < end and (lines[j].startswith('          ') or not lines[j].strip()):
        if not lines[j].strip():
            break
        j += 1
    return pi, j


def main() -> None:
    base = Path(__file__).parent
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--yaml', type=Path, default=base / 'openapi.yaml')
    ap.add_argument('--txt-dir', type=Path, default=base / 'api.monitor.se' / 'api' / 'txt')
    ap.add_argument('--report', type=Path, default=base / 'audit_report.json')
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()

    text = args.yaml.read_text(encoding='utf-8')
    spec = yaml.safe_load(text)
    components = set(spec['components']['schemas'])
    lines = text.split('\n')

    report = json.loads(args.report.read_text())
    targets = [(e['schema_name'], e['txt_file'], e['missing_scalar'])
               for e in report['results'] if e['missing_scalar']]

    plan: List[Tuple[int, int, List[str], str]] = []
    skipped: List[str] = []

    for schema_name, txt_file, fields in targets:
        bounds = find_schema_bounds(lines, schema_name)
        if bounds is None:
            skipped.append(f'{schema_name}: schema not found')
            continue
        start, end = bounds
        txt_props = {p.name: p for p in parse_properties(
            (args.txt_dir / txt_file).read_text(encoding='utf-8', errors='replace'))}

        for fname in fields:
            prop = txt_props.get(fname)
            if prop is None:
                skipped.append(f'{schema_name}.{fname}: not in TXT')
                continue
            block = find_property_block(lines, start, end, fname)
            if block is None:
                skipped.append(f'{schema_name}.{fname}: property block not found')
                continue
            rendered = property_yaml(prop, components)
            if not rendered:
                continue
            first, last = block
            if lines[first:last] == rendered:
                continue
            plan.append((first, last, rendered, f'{schema_name}.{fname}'))

    if skipped:
        print('Skipped:')
        for s in skipped:
            print(f'  {s}')
        print()

    if not plan:
        print('Nothing to re-render.')
        return

    for first, last, rendered, label in sorted(plan, key=lambda p: p[0], reverse=True):
        print(f'  {label}')
        if not args.dry_run:
            lines[first:last] = rendered

    print(f'\n{len(plan)} properties re-rendered')
    if args.dry_run:
        print('(dry run — no changes written)')
        return

    out = '\n'.join(lines)
    yaml.safe_load(out)          # fail before writing rather than after
    args.yaml.write_text(out, encoding='utf-8')
    print(f'Wrote {args.yaml}')


if __name__ == '__main__':
    main()
