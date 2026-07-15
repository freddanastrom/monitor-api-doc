#!/usr/bin/env python3
"""fix_property_types.py — Correct property type/format/nullable against the docs.

Reads the findings audit_descriptions.py reports and rewrites just the type lines,
leaving the description untouched.

Nullability is only ever taken from a value type: `String` is a .NET reference
type, so the docs never write `String?` even where the field is routinely null,
and comparing those would flag ~200 correct properties. For the value types this
does touch, the docs' `?` marker and the JSON example agree in every case.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml

from audit_commands import build_path_schema_index, extract_post_path
from audit_descriptions import expected_yaml_type
from monitor_txt import parse_properties
from regen_property_descriptions import find_schema_bounds, find_property_block
from verify_spec import build_name_ambiguity, type_schema_name


def main() -> None:
    base = Path(__file__).parent
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--report', type=Path, required=True,
                    help='JSON report from audit_descriptions.py --out')
    ap.add_argument('--yaml', type=Path, default=base / 'openapi.yaml')
    ap.add_argument('--txt-dir', type=Path, default=base / 'api.monitor.se' / 'api' / 'txt')
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()

    src = args.yaml.read_text(encoding='utf-8')
    spec = yaml.safe_load(src)
    schemas = spec['components']['schemas']
    path_index, _ = build_path_schema_index(spec)
    claims = build_name_ambiguity(args.txt_dir, set(schemas))
    lines = src.split('\n')

    wanted = {(f['schema'], f['prop']) for f in json.loads(args.report.read_text())['findings']
              if f['kind'] in ('type', 'format', 'nullable')}

    plan: List[Tuple[Tuple[int, int], List[str], str, str]] = []
    skipped: List[str] = []
    done = set()

    for txt in sorted(args.txt_dir.glob('*.txt')):
        if txt.name == 'toc.txt':
            continue
        content = txt.read_text(encoding='utf-8', errors='replace')
        post = extract_post_path(content)
        name = path_index.get(post) if post else type_schema_name(txt, set(schemas), claims)
        if not name or name not in schemas:
            continue
        props = (schemas[name] or {}).get('properties') or {}
        bounds = find_schema_bounds(lines, name)
        if bounds is None:
            continue

        for prop in parse_properties(content):
            key = (name, prop.name)
            if key not in wanted or key in done:
                continue
            sp = props.get(prop.name)
            if not isinstance(sp, dict) or '$ref' in sp or 'allOf' in sp:
                continue
            expected = expected_yaml_type(prop)
            if expected is None or prop.is_array:
                skipped.append(f'{name}.{prop.name}: not a plain scalar')
                continue

            block = find_property_block(lines, bounds[0], bounds[1], prop.name)
            if block is None:
                skipped.append(f'{name}.{prop.name}: property block not found')
                continue
            first, last = block

            want_type, want_fmt = expected
            nullable = prop.nullable if prop.base_type not in ('String', 'TimeSpan') \
                else bool(sp.get('nullable'))

            indent = ' ' * (len(lines[first]) - len(lines[first].lstrip()) + 2)
            rebuilt = [lines[first], f'{indent}type: {want_type}']
            if want_fmt:
                rebuilt.append(f'{indent}format: {want_fmt}')
            if nullable:
                rebuilt.append(f'{indent}nullable: true')
            # Carry the description over verbatim, including any continuation lines.
            desc_at = [i for i in range(first, last) if lines[i].strip().startswith('description:')]
            if desc_at:
                rebuilt.extend(lines[desc_at[0]:last])

            if rebuilt != lines[first:last]:
                before = ' '.join(l.strip() for l in lines[first + 1:last]
                                  if not l.strip().startswith('description:'))
                after = f'type: {want_type}' + (f' format: {want_fmt}' if want_fmt else '') \
                        + (' nullable: true' if nullable else '')
                plan.append(((first, last), rebuilt, f'{name}.{prop.name}',
                             f'{prop.type_str}: [{before}] -> [{after}]'))
            done.add(key)

    if skipped:
        print('Skipped:')
        for s in skipped:
            print(f'  {s}')
        print()

    print(f'Properties to correct: {len(plan)}')
    for _, _, label, delta in plan:
        print(f'  {label:<56} {delta}')
    print()

    missed = wanted - done
    if missed:
        print(f'Not located in any TXT: {sorted(missed)}')
        print()

    if not plan:
        print('Nothing to correct.')
        return

    for (first, last), rebuilt, _, _ in sorted(plan, key=lambda p: p[0][0], reverse=True):
        if not args.dry_run:
            lines[first:last] = rebuilt

    if args.dry_run:
        print('(dry run — no changes written)')
        return

    out = '\n'.join(lines)
    yaml.safe_load(out)      # fail before writing rather than after
    args.yaml.write_text(out, encoding='utf-8')
    print(f'Corrected {len(plan)} properties in {args.yaml}')


if __name__ == '__main__':
    main()
