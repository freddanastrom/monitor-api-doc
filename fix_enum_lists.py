#!/usr/bin/env python3
"""fix_enum_lists.py — Rebuild each property's enum listing from the docs.

Three problems, one repair. Measured against the documentation, a description's
enum listing is either absent (126 properties), partial (13), or — worst —
actively wrong (14):

    PaymentMethod.PaymentType
      spec:  Manual: 0, AutoGiro: 1, BankGiro: 2, PlusGiro: 3, BankFile: 4
      docs:  ManualPayment: 0, ElectronicPayment: 1, ElectronicIncomingPayment: 2

Those names were invented by the original generation: plausible Swedish payment
systems, but not what the API accepts. A consumer sending PaymentType: 1 reads
"AutoGiro" from the spec and gets ElectronicPayment. Appending the correct values
would leave two names per number, so the whole listing is replaced.

The existing enum run is located and swapped in place, keeping the surrounding
prose and the description's own style (`Name(0)`, `Name: 0` or `0=Name`). Where a
description has no listing, one is appended as `Values: A(0), B(1).`

Every value is written out, including the 40+ enums; "and more." is dropped where
it truncated a listing this can now state in full. A spec is read by machines —
completeness beats brevity.
"""

import argparse
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml

from audit_commands import build_path_schema_index, extract_post_path
from fix_new_enums import _COLON_RE, _EQUALS_RE, _PAREN_RE, description_span, enum_names_in
from monitor_txt import parse_properties, yaml_quote
from regen_property_descriptions import find_schema_bounds, find_property_block
from verify_spec import build_name_ambiguity, type_schema_name


_TRUNCATION_RE = re.compile(
    r',?\s*(?:'
    r'and (?:many |several )?more'
    r'|and others as defined in the system'
    r'|and many [a-z-]+ (?:values|types|codes|entries)'
    r'|etc'
    r')\.?',
    re.IGNORECASE)


def find_enum_run(desc: str) -> Optional[Tuple[int, int, str, str]]:
    """Locate the description's enum listing.

    Returns (start, end, style, colon_gap) for the longest contiguous run of enum
    values, or None. A run is values separated only by ", " — anything past that
    is prose ("... Annual(8). No(0) by default.") and must not be swallowed.
    """
    best = None
    for style, rx in (('paren', _PAREN_RE), ('colon', _COLON_RE), ('equals', _EQUALS_RE)):
        matches = list(rx.finditer(desc))
        if not matches:
            continue
        run_start = 0
        for i in range(len(matches) + 1):
            broken = i == len(matches) or (
                i > 0 and not re.fullmatch(r',\s*', desc[matches[i - 1].end():matches[i].start()]))
            if broken:
                run = matches[run_start:i]
                if len(run) >= 2 or (len(run) == 1 and best is None):
                    cand = (run[0].start(), run[-1].end(), style, len(run))
                    if best is None or cand[3] > best[3]:
                        gap = run[0].group(2) if style == 'colon' else ' '
                        best = (cand[0], cand[1], style, cand[3], gap)
                run_start = i
    if best is None:
        return None
    return best[0], best[1], best[2], best[4]


def render(values: List[Tuple[str, int]], style: str, gap: str) -> str:
    if style == 'paren':
        return ', '.join(f'{n}({v})' for n, v in values)
    if style == 'equals':
        return ', '.join(f'{v}={n}' for n, v in values)
    return ', '.join(f'{n}:{gap}{v}' for n, v in values)


def rebuild(desc: str, values: List[Tuple[str, int]]) -> Optional[str]:
    """Return the description with its enum listing restated from the docs."""
    run = find_enum_run(desc)
    if run:
        start, end, style, gap = run
        new = desc[:start] + render(values, style, gap) + desc[end:]
    else:
        style = 'paren'
        base = desc.rstrip()
        if base and not base.endswith('.'):
            base += '.'
        new = (base + ' ' if base else '') + 'Values: ' + render(values, style, ' ') + '.'
    # A listing now stated in full must not still claim to be abridged. The docs
    # phrase that four ways: "and more.", "and many more.", "etc." and
    # "and others as defined in the system."
    new = _TRUNCATION_RE.sub('', new)
    new = re.sub(r'\s*,\s*\.', '.', new)
    new = re.sub(r'\.{2,}', '.', new).rstrip()
    if new and not new.endswith(('.', ')', ']', '"')):
        new += '.'
    return new if new != desc else None


def main() -> None:
    base = Path(__file__).parent
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--yaml', type=Path, default=base / 'openapi.yaml')
    ap.add_argument('--txt-dir', type=Path, default=base / 'api.monitor.se' / 'api' / 'txt')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--show', action='store_true')
    args = ap.parse_args()

    src = args.yaml.read_text(encoding='utf-8')
    spec = yaml.safe_load(src)
    schemas = spec['components']['schemas']
    path_index, _ = build_path_schema_index(spec)
    claims = build_name_ambiguity(args.txt_dir, set(schemas))
    lines = src.split('\n')

    plan: List[Tuple[Tuple[int, int], List[str], str, str, str]] = []
    skipped: List[str] = []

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
            if not prop.enum_values:
                continue
            sp = props.get(prop.name)
            if not isinstance(sp, dict) or '$ref' in sp or 'allOf' in sp:
                continue
            desc = sp.get('description') or ''
            have = enum_names_in(desc)
            want = {v: n for n, v in prop.enum_values}
            if all(have.get(v) == n for v, n in want.items()):
                continue

            new = rebuild(desc, prop.enum_values)
            if new is None:
                continue

            block = find_property_block(lines, bounds[0], bounds[1], prop.name)
            if block is None:
                skipped.append(f'{name}.{prop.name}: property block not found')
                continue
            first, last = block
            idx = [i for i in range(first, last) if lines[i].strip().startswith('description:')]
            if len(idx) > 1:
                skipped.append(f'{name}.{prop.name}: {len(idx)} description lines')
                continue

            indent = ' ' * (len(lines[first]) - len(lines[first].lstrip()) + 2)
            repl = [f'{indent}description: {yaml_quote(new)}']
            span = description_span(lines, idx[0], last) if idx else (last, last)
            plan.append((span, repl, f'{name}.{prop.name}', desc, new))

    if skipped:
        print('Skipped:')
        for s in skipped:
            print(f'  {s}')
        print()

    print(f'Enum listings to rebuild: {len(plan)}')
    if args.show:
        for _, _, label, old, new in plan:
            print(f'\n--- {label}')
            print(f'  - {old}')
            print(f'  + {new}')
    print()

    if not plan:
        print('Nothing to rebuild.')
        return

    for span, repl, _, _, _ in sorted(plan, key=lambda p: p[0][0], reverse=True):
        if not args.dry_run:
            lines[span[0]:span[1]] = repl

    if args.dry_run:
        print('(dry run — no changes written)')
        return

    out = '\n'.join(lines)
    yaml.safe_load(out)      # fail before writing rather than after
    args.yaml.write_text(out, encoding='utf-8')
    print(f'Rebuilt {len(plan)} enum listings in {args.yaml}')


if __name__ == '__main__':
    main()
