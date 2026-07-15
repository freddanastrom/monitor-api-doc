#!/usr/bin/env python3
"""fix_array_items.py — Attach array item types to `items` instead of a sibling `allOf`.

The original generation emitted array properties like this:

    ManufacturingOrderMaterialReportings:
      type: array
      items:
        nullable: true                                  # no type at all
      allOf:
        - $ref: '#/components/schemas/ReportManufacturingOrderMaterialCommand'

The item type is defined and the $ref resolves — it is simply attached to the
array rather than to its elements, so `items` stays untyped and a generator
produces List<object>. Strictly it is worse than untyped: `allOf` demands the
value also satisfy an object schema, which an array never can, so nothing
validates. vacuum does not flag it.

The repair moves the $ref into `items` and hoists the description and nullable
to the property:

    ManufacturingOrderMaterialReportings:
      type: array
      nullable: true
      items:
        $ref: '#/components/schemas/ReportManufacturingOrderMaterialCommand'

`items: {nullable: true}` is hoisted rather than kept: every affected property is
null (not an array containing nulls) in the docs' example, so the nullability
belongs to the array.

Only the exact shape above is touched — `type: array` with a single-`$ref` allOf.
"""

import argparse
import re
from pathlib import Path
from typing import List, Tuple

import yaml

from monitor_txt import yaml_quote
from regen_property_descriptions import find_schema_bounds, find_property_block


def build(prop: str, ref: str, description, nullable: bool, indent: int) -> List[str]:
    pad = ' ' * indent
    inner = ' ' * (indent + 2)
    out = [f'{pad}{prop}:', f'{inner}type: array']
    if nullable:
        out.append(f'{inner}nullable: true')
    if description:
        out.append(f'{inner}description: {yaml_quote(re.sub(r"\s+", " ", description).strip())}')
    out.append(f'{inner}items:')
    out.append(f"{inner}  $ref: '#/components/schemas/{ref}'")
    return out


def main() -> None:
    base = Path(__file__).parent
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--yaml', type=Path, default=base / 'openapi.yaml')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--show', action='store_true')
    args = ap.parse_args()

    src = args.yaml.read_text(encoding='utf-8')
    spec = yaml.safe_load(src)
    schemas = spec['components']['schemas']
    lines = src.split('\n')

    plan: List[Tuple[Tuple[int, int], List[str], str]] = []
    skipped: List[str] = []

    for name, sc in schemas.items():
        props = (sc or {}).get('properties') or {}
        targets = {
            p: v for p, v in props.items()
            if isinstance(v, dict) and v.get('type') == 'array' and 'allOf' in v
        }
        if not targets:
            continue
        bounds = find_schema_bounds(lines, name)
        if bounds is None:
            skipped.append(f'{name}: schema block not found')
            continue

        for p, v in targets.items():
            allof = v['allOf']
            if len(allof) != 1 or set(allof[0]) != {'$ref'}:
                skipped.append(f'{name}.{p}: allOf is not a single $ref')
                continue
            ref = allof[0]['$ref'].split('/')[-1]
            if ref not in schemas:
                skipped.append(f'{name}.{p}: $ref {ref} does not resolve')
                continue

            items = v.get('items') or {}
            nullable = bool(v.get('nullable') or items.get('nullable'))
            description = v.get('description') or items.get('description')

            block = find_property_block(lines, bounds[0], bounds[1], p)
            if block is None:
                skipped.append(f'{name}.{p}: property block not found')
                continue
            first, last = block
            indent = len(lines[first]) - len(lines[first].lstrip())
            plan.append(((first, last), build(p, ref, description, nullable, indent),
                         f'{name}.{p} -> items.$ref {ref}'))

    if skipped:
        print('Skipped:')
        for s in skipped:
            print(f'  {s}')
        print()

    print(f'Array properties to repair: {len(plan)}')
    if args.show:
        for (first, last), block, label in plan:
            print(f'\n--- {label}')
            for l in lines[first:last]:
                print(f'  - {l}')
            for l in block:
                print(f'  + {l}')
    print()

    if not plan:
        print('Nothing to repair.')
        return

    for (first, last), block, _ in sorted(plan, key=lambda x: x[0][0], reverse=True):
        if not args.dry_run:
            lines[first:last] = block

    if args.dry_run:
        print('(dry run — no changes written)')
        return

    out = '\n'.join(lines)
    yaml.safe_load(out)      # fail before writing rather than after
    args.yaml.write_text(out, encoding='utf-8')
    print(f'Repaired {len(plan)} array properties in {args.yaml}')


if __name__ == '__main__':
    main()
