#!/usr/bin/env python3
"""audit_descriptions.py — Detect semantic drift between TXT docs and openapi.yaml.

The presence audits (audit_schema.py / audit_commands.py) only compare which
fields exist. This compares what they *say*:

  type      — TXT type vs the property's YAML type/format/nullable
  enums     — enum values named in the TXT vs those listed in the description
  obsolete  — TXT obsolete markers absent from the description

Descriptions in openapi.yaml are hand-curated and worded freely, so prose is
deliberately not diffed — only these three machine-checkable facts are.
"""

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set

import yaml

from audit_commands import build_path_schema_index, extract_post_path
from fix_new_enums import enum_names_in
from verify_spec import build_name_ambiguity, type_schema_name
from monitor_txt import parse_properties, Property

def _enum_names_in(desc: str) -> Set[str]:
    """Names of every enum value the description lists, in any of the three styles.

    fix_new_enums owns the parsing: descriptions spell enums as `Name(0)`,
    `Name: 0` *and* `0=Name`, and missing the last style reports every
    equals-style property as undocumented.
    """
    return set(enum_names_in(desc).values())


@dataclass
class Finding:
    schema: str
    prop: str
    kind: str
    detail: str


def expected_yaml_type(prop: Property) -> Optional[tuple]:
    """Return (type, format_or_None) the property should have, or None to skip."""
    base = prop.base_type
    if base == 'Int64':
        return ('string', None)
    if base in ('Int32', 'Int16', 'Byte', 'Char'):
        return ('integer', 'int32')
    if base in ('Decimal', 'Double', 'Float'):
        return ('number', None)
    if base == 'Boolean':
        return ('boolean', None)
    if base in ('DateTimeOffset', 'DateTime'):
        return ('string', 'date-time')
    if base == 'Guid':
        return ('string', 'uuid')
    if base in ('String', 'TimeSpan'):
        return ('string', None)
    return None


def check_property(schema_name: str, prop: Property, spec_prop: dict) -> List[Finding]:
    out: List[Finding] = []

    # A $ref/allOf property carries no inline type — nothing to compare.
    if '$ref' in spec_prop or 'allOf' in spec_prop:
        return out

    desc = spec_prop.get('description') or ''

    expected = expected_yaml_type(prop)
    if expected and not prop.is_array:
        want_type, want_fmt = expected
        got_type = spec_prop.get('type')
        got_fmt = spec_prop.get('format')
        if got_type and got_type != want_type:
            out.append(Finding(schema_name, prop.name, 'type',
                               f'TXT {prop.type_str} -> expected type {want_type}, spec has {got_type}'))
        elif want_fmt and got_fmt != want_fmt:
            out.append(Finding(schema_name, prop.name, 'format',
                               f'TXT {prop.type_str} -> expected format {want_fmt}, spec has {got_fmt!r}'))

        # Only value types carry nullability information: `String` is a .NET
        # reference type, so the docs never mark it `String?` even though it is
        # routinely null. Comparing those would flag ~200 correct properties.
        if prop.base_type not in ('String', 'TimeSpan'):
            want_nullable = prop.nullable
            got_nullable = bool(spec_prop.get('nullable'))
            if want_nullable != got_nullable:
                out.append(Finding(schema_name, prop.name, 'nullable',
                                   f'TXT {prop.type_str} -> nullable={want_nullable}, '
                                   f'spec has {got_nullable}'))

    if prop.enum_values:
        in_yaml = _enum_names_in(desc)
        missing = [f'{n}({v})' for n, v in prop.enum_values if n not in in_yaml]
        # "and more." marks a description that deliberately truncates a long enum.
        if missing and 'and more' not in desc:
            shown = ', '.join(missing[:8]) + (' ...' if len(missing) > 8 else '')
            out.append(Finding(schema_name, prop.name, 'enum',
                               f'{len(missing)} value(s) not in description: {shown}'))

    if prop.obsolete and 'bsolete' not in desc:
        out.append(Finding(schema_name, prop.name, 'obsolete', prop.obsolete))

    return out


def main() -> None:
    base = Path(__file__).parent
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--yaml', type=Path, default=base / 'openapi.yaml')
    ap.add_argument('--txt-dir', type=Path, default=base / 'api.monitor.se' / 'api' / 'txt')
    ap.add_argument('--only-changed', action='store_true',
                    help='Restrict to files listed in changes.json')
    ap.add_argument('--out', type=Path, default=None)
    args = ap.parse_args()

    spec = yaml.safe_load(args.yaml.read_text(encoding='utf-8'))
    schemas = spec['components']['schemas']
    path_index, _ = build_path_schema_index(spec)
    claims = build_name_ambiguity(args.txt_dir, set(schemas))

    txt_files = sorted(p for p in args.txt_dir.glob('*.txt') if p.name != 'toc.txt')
    if args.only_changed:
        changes = json.loads((base / 'changes.json').read_text())
        wanted = set(changes['api']['changed']) | set(changes['api']['added'])
        txt_files = [p for p in txt_files if p.name in wanted]

    findings: List[Finding] = []
    unresolved: List[str] = []

    for txt in txt_files:
        content = txt.read_text(encoding='utf-8', errors='replace')

        # Resolve the way a consumer would: commands via their POST path, helper
        # types via the spec's <parent><Type> convention, entities by name. Never
        # by bare name alone — a Commands.* helper can share its name with an
        # unrelated entity, and guessing writes one type's facts onto the other.
        post_path = extract_post_path(content)
        if post_path:
            schema_name = path_index.get(post_path)
        else:
            schema_name = type_schema_name(txt, set(schemas), claims)

        if not schema_name or schema_name not in schemas:
            unresolved.append(txt.name)
            continue

        spec_props = (schemas[schema_name] or {}).get('properties') or {}
        for prop in parse_properties(content):
            sp = spec_props.get(prop.name)
            if not isinstance(sp, dict):
                continue
            findings.extend(check_property(schema_name, prop, sp))

    by_kind: Dict[str, List[Finding]] = {}
    for f in findings:
        by_kind.setdefault(f.kind, []).append(f)

    print('DESCRIPTION AUDIT — TXT facts vs openapi.yaml')
    print(f'Files checked: {len(txt_files)} | unresolved: {len(unresolved)} | findings: {len(findings)}')
    print()
    for kind in ('type', 'format', 'nullable', 'enum', 'obsolete'):
        items = by_kind.get(kind, [])
        if not items:
            continue
        print(f'--- {kind.upper()} ({len(items)})')
        for f in items:
            print(f'    {f.schema}.{f.prop}: {f.detail}')
        print()

    if args.out:
        args.out.write_text(json.dumps({
            'summary': {k: len(v) for k, v in by_kind.items()},
            'unresolved': unresolved,
            'findings': [f.__dict__ for f in findings],
        }, indent=2), encoding='utf-8')
        print(f'JSON report written to: {args.out}', file=sys.stderr)


if __name__ == '__main__':
    main()
