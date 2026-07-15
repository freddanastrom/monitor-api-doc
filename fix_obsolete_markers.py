#!/usr/bin/env python3
"""fix_obsolete_markers.py — Record TXT obsolete markers in openapi.yaml descriptions.

The docs mark superseded properties with

      * Obsolete since version 26.3 (Use the Printers collection instead)

which consumers need in order to know what not to build on. This appends any such
marker that the matching description does not already state.

Unlike fix_new_enums.py this walks the whole corpus rather than a diff: obsolete
markers accumulated over many releases and most predate any single update.
"""

import argparse
import re
from pathlib import Path
from typing import List, Optional, Tuple

import yaml

from audit_commands import build_path_schema_index, extract_post_path
from fix_new_enums import description_span
from monitor_txt import parse_properties, compose_description, property_yaml, yaml_quote
from regen_property_descriptions import find_schema_bounds, find_property_block


def resolve_schema(txt: Path, content: str, schemas: dict, path_index: dict) -> Optional[str]:
    """Commands resolve via POST path; entities by name. `Commands.*` helper types
    are refused — they can share a name with an unrelated entity."""
    post_path = extract_post_path(content)
    if post_path:
        return path_index.get(post_path)
    if '.Commands.' in txt.stem:
        return None
    stem = txt.stem.split('.')[-1]
    if stem in schemas:
        return stem
    return next((stem + s for s in ('s', 'es') if stem + s in schemas), None)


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
    components = set(schemas)
    path_index, _ = build_path_schema_index(spec)
    lines = src.split('\n')

    plan: List[Tuple[Tuple[int, int], List[str], str]] = []
    skipped: List[str] = []

    for txt in sorted(args.txt_dir.glob('*.txt')):
        content = txt.read_text(encoding='utf-8', errors='replace')
        if 'Obsolete since version' not in content:
            continue
        schema_name = resolve_schema(txt, content, schemas, path_index)
        if not schema_name or schema_name not in schemas:
            continue
        props = (schemas[schema_name] or {}).get('properties') or {}
        bounds = find_schema_bounds(lines, schema_name)
        if bounds is None:
            continue

        for prop in parse_properties(content):
            if not prop.obsolete:
                continue
            sp = props.get(prop.name)
            if not isinstance(sp, dict) or '$ref' in sp or 'allOf' in sp:
                continue
            desc = sp.get('description')
            if desc and 'bsolete' in desc:
                continue

            block = find_property_block(lines, bounds[0], bounds[1], prop.name)
            if block is None:
                skipped.append(f'{schema_name}.{prop.name}: property block not found')
                continue
            first, last = block

            if desc:
                # Keep the curated prose; append only the marker.
                new = desc.rstrip()
                if not new.endswith('.'):
                    new += '.'
                new += ' ' + prop.obsolete + '.'
                idx = [i for i in range(first, last) if lines[i].strip().startswith('description:')]
                if len(idx) != 1:
                    skipped.append(f'{schema_name}.{prop.name}: {len(idx)} description lines')
                    continue
                span = description_span(lines, idx[0], last)
                repl = ['          description: ' + yaml_quote(new)]
            else:
                # No description at all — render the whole property from the TXT.
                span = (first, last)
                repl = property_yaml(prop, components)
                if not repl:
                    continue
            plan.append((span, repl, f'{schema_name}.{prop.name}'))

    if skipped:
        print('Skipped:')
        for s in skipped:
            print(f'  {s}')
        print()

    if not plan:
        print('Nothing to mark — all obsolete markers already recorded.')
        return

    for (start, end), repl, label in sorted(plan, key=lambda p: p[0][0], reverse=True):
        print(f'  {label}')
        if not args.dry_run:
            lines[start:end] = repl

    print(f'\n{len(plan)} obsolete markers applied')
    if args.dry_run:
        print('(dry run — no changes written)')
        return
    out = '\n'.join(lines)
    yaml.safe_load(out)      # fail before writing rather than after
    args.yaml.write_text(out, encoding='utf-8')
    print(f'Wrote {args.yaml}')


if __name__ == '__main__':
    main()
