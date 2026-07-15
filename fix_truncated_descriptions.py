#!/usr/bin/env python3
"""fix_truncated_descriptions.py — Repair descriptions cut off at lynx's line wrap.

The original spec generation took only the *first line* of a property's summary.
lynx hard-wraps at 80 columns, so any summary longer than one line lost its tail:

    spec: "The send payment directory path of the"
    docs: "The send payment directory path of the payment method."

Only unambiguous truncations are repaired — the spec text must be an unfinished
prefix of the documented summary (no terminal punctuation). Descriptions that
merely differ in wording are a deliberate terser house style and are left alone;
some also carry enum values the doc summary lacks, and rewriting them would lose
data (AddActivityCaseEntry.Status is "Registered=1, InProgress=2, History=9"
where the doc summary is only "The status to set for the activity.").

Only the summary is restored. Enum values, max length and References belong to
the separate description-enrichment gap that audit_descriptions.py reports.
"""

import argparse
import re
from pathlib import Path
from typing import List, Optional, Tuple

import yaml

from fix_new_enums import description_span
from monitor_txt import parse_properties, yaml_quote
from regen_property_descriptions import find_schema_bounds, find_property_block
from verify_spec import build_name_ambiguity, declared_url, schema_for_url


def norm(s: str) -> str:
    return re.sub(r'\s+', ' ', s).strip()


def is_truncated(spec_desc: str, doc_summary: str) -> bool:
    """True when the spec text is an unfinished prefix of the documented summary."""
    d, s = norm(spec_desc), norm(doc_summary)
    if not d or not s or d == s:
        return False
    if d.endswith(('.', ')', ']', '!', '?')):
        return False
    return s.startswith(d.rstrip('.'))


def resolve(spec: dict, txt: Path, content: str, names: set, claims: dict) -> Optional[str]:
    verb, url = declared_url(content)
    if verb == 'GET' and 'Queryable' in content[:500]:
        return schema_for_url(spec, 'GET', url)
    if verb == 'POST':
        return schema_for_url(spec, 'POST', url)
    stem = txt.stem.split('.')[-1]
    name = stem if stem in names else next(
        (stem + s for s in ('s', 'es') if stem + s in names), None)
    # A name claimed by several docs is not safely resolvable.
    if name and len(claims.get(name, [])) > 1:
        return None
    return name


def main() -> None:
    base = Path(__file__).parent
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--yaml', type=Path, default=base / 'openapi.yaml')
    ap.add_argument('--txt-dir', type=Path, default=base / 'api.monitor.se' / 'api' / 'txt')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--show', action='store_true', help='Print each before/after')
    args = ap.parse_args()

    src = args.yaml.read_text(encoding='utf-8')
    spec = yaml.safe_load(src)
    schemas = spec['components']['schemas']
    names = set(schemas)
    claims = build_name_ambiguity(args.txt_dir, names)
    lines = src.split('\n')

    plan: List[Tuple[Tuple[int, int], List[str], str, str, str]] = []

    for f in sorted(args.txt_dir.glob('*.txt')):
        if f.name == 'toc.txt':
            continue
        content = f.read_text(encoding='utf-8', errors='replace')
        name = resolve(spec, f, content, names, claims)
        if not name or name not in schemas:
            continue
        props = (schemas[name] or {}).get('properties') or {}
        bounds = find_schema_bounds(lines, name)
        if bounds is None:
            continue

        for prop in parse_properties(content):
            sp = props.get(prop.name)
            if not isinstance(sp, dict):
                continue
            desc = sp.get('description')
            if not desc or not prop.summary or not is_truncated(desc, prop.summary):
                continue

            block = find_property_block(lines, bounds[0], bounds[1], prop.name)
            if block is None:
                continue
            first, last = block
            idx = [i for i in range(first, last) if lines[i].strip().startswith('description:')]
            if len(idx) != 1:
                continue

            full = norm(prop.summary)
            if not full.endswith('.'):
                full += '.'
            indent = ' ' * (len(lines[idx[0]]) - len(lines[idx[0]].lstrip()))
            span = description_span(lines, idx[0], last)
            plan.append((span, [f'{indent}description: {yaml_quote(full)}'],
                         f'{name}.{prop.name}', desc, full))

    print(f'Truncated descriptions found: {len(plan)}')
    if args.show:
        for _, _, label, old, new in plan:
            print(f'  {label}')
            print(f'     - {old}')
            print(f'     + {new}')
    print()

    if not plan:
        print('Nothing to repair.')
        return

    for span, repl, label, _, _ in sorted(plan, key=lambda p: p[0][0], reverse=True):
        if not args.dry_run:
            lines[span[0]:span[1]] = repl

    if args.dry_run:
        print('(dry run — no changes written)')
        return

    out = '\n'.join(lines)
    yaml.safe_load(out)      # fail before writing rather than after
    args.yaml.write_text(out, encoding='utf-8')
    print(f'Repaired {len(plan)} descriptions in {args.yaml}')


if __name__ == '__main__':
    main()
