#!/usr/bin/env python3
"""verify_spec.py — Verify openapi.yaml against every documented JSON example.

Checks all three kinds of documented type in one pass, and resolves each the way
a consumer would rather than by filename:

  entity   TXT declares GET  -> paths[url].get  -> response items $ref
  command  TXT declares POST -> paths[url].post -> requestBody $ref
  type     no URL            -> by name, and only when unambiguous

and reports both directions:

  MISSING  a key in the docs example that the schema lacks   (consumer cannot see the field)
  EXTRA    a schema property no example or TXT documents     (consumer uses a field that does not exist)

Expandable navigation properties are omitted from schemas by convention and are
not counted as missing.

This exists because name-based resolution has blind spots that hide real bugs:
PurchaseOrderDelivery -> PurchaseOrderDeliveries is an irregular plural that
audit_schema.py cannot form, and it masked two missing fields.
"""

import argparse
import json
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

import yaml

from audit_schema import extract_json_example
from monitor_txt import parse_properties, unwrap


def duplicate_keys(path: Path) -> Dict[str, List[str]]:
    """Return {'schemas': [...], 'paths': [...]} for keys defined more than once.

    yaml.safe_load silently keeps the last of a duplicated key, so a schema
    appended twice parses clean and only fails later in vacuum. Detect it here.
    """
    lines = path.read_text(encoding='utf-8').split('\n')
    start = next(i for i, l in enumerate(lines) if l.rstrip() == '  schemas:')
    schemas = [m.group(1) for l in lines[start:]
               if (m := re.match(r'^    ([A-Za-z][A-Za-z0-9_]*):\s*$', l))]
    paths = [m.group(1) for l in lines[:start]
             if (m := re.match(r'^  (/\S+):\s*$', l))]
    dup = lambda xs: sorted({x for x in xs if xs.count(x) > 1})
    return {'schemas': dup(schemas), 'paths': dup(paths)}


@dataclass
class Result:
    txt: str
    kind: str
    ref: str
    schema: str
    example_keys: int
    schema_props: int
    nav_omitted: int
    missing: List[str] = field(default_factory=list)
    extra: List[str] = field(default_factory=list)


def declared_url(content: str) -> Tuple[Optional[str], Optional[str]]:
    """Return (verb, /api/v1-relative path) declared by the doc, or (None, None)."""
    lines = content.split('\n')
    for i, l in enumerate(lines):
        if l.startswith('GET ') or l.startswith('POST '):
            joined, _ = unwrap(lines, i)
            m = re.search(r'/api/v1(/\S+)', joined)
            if m:
                return joined.split(None, 1)[0], m.group(1)
    return None, None


def schema_for_url(spec: dict, verb: str, url: str) -> Optional[str]:
    op = (spec['paths'].get(url) or {}).get(verb.lower())
    if not op:
        return None
    if verb == 'GET':
        try:
            s = op['responses']['200']['content']['application/json']['schema']
        except (KeyError, TypeError):
            return None
        ref = (s.get('items') or s).get('$ref')
    else:
        try:
            ref = op['requestBody']['content']['application/json']['schema']['$ref']
        except (KeyError, TypeError):
            return None
    return ref.split('/')[-1] if ref else None


def build_name_ambiguity(txt_dir: Path, schemas: Set[str]) -> Dict[str, List[str]]:
    """Return {schema_name: [txt files claiming it]} for name-resolved docs."""
    claims: Dict[str, List[str]] = defaultdict(list)
    for f in txt_dir.glob('*.txt'):
        stem = f.stem.split('.')[-1]
        name = stem if stem in schemas else next(
            (stem + s for s in ('s', 'es') if stem + s in schemas), None)
        if name:
            claims[name].append(f.name)
    return claims


def main() -> None:
    base = Path(__file__).parent
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--yaml', type=Path, default=base / 'openapi.yaml')
    ap.add_argument('--txt-dir', type=Path, default=base / 'api.monitor.se' / 'api' / 'txt')
    ap.add_argument('--kind', choices=['entity', 'command', 'type'], default=None,
                    help='Restrict to one kind')
    ap.add_argument('--out', type=Path, default=None)
    args = ap.parse_args()

    spec = yaml.safe_load(args.yaml.read_text(encoding='utf-8'))
    schemas = spec['components']['schemas']
    names = set(schemas)
    claims = build_name_ambiguity(args.txt_dir, names)

    results: List[Result] = []
    unresolved: List[Tuple[str, str]] = []
    ambiguous: List[Tuple[str, str]] = []
    no_example: List[str] = []

    for f in sorted(args.txt_dir.glob('*.txt')):
        if f.name == 'toc.txt':
            continue
        content = f.read_text(encoding='utf-8', errors='replace')
        verb, url = declared_url(content)

        if verb == 'GET' and 'Queryable' in content[:500]:
            kind, ref = 'entity', f'GET {url}'
            name = schema_for_url(spec, 'GET', url)
        elif verb == 'POST':
            kind, ref = 'command', f'POST {url}'
            name = schema_for_url(spec, 'POST', url)
        else:
            kind, ref = 'type', 'by name'
            stem = f.stem.split('.')[-1]
            name = stem if stem in names else next(
                (stem + s for s in ('s', 'es') if stem + s in names), None)
            # A name claimed by several docs cannot be resolved safely — the command
            # and entity BlanketOrderPurchaseRow are different types sharing a name.
            if name and len(claims.get(name, [])) > 1:
                ambiguous.append((f.name, name))
                continue

        if args.kind and kind != args.kind:
            continue
        if not name or name not in schemas:
            unresolved.append((f.name, ref))
            continue

        example = extract_json_example(content)
        if example is None:
            no_example.append(f.name)
            continue

        # $id / $ref / $values are JSON.NET reference-tracking artefacts that leak
        # into the examples; they are not fields and no schema should declare them.
        example = {k: v for k, v in example.items() if not k.startswith('$')}

        props = set((schemas[name] or {}).get('properties') or {})
        parsed = {p.name: p for p in parse_properties(content)}
        nav = {n for n, p in parsed.items() if p.is_navigation}
        nav |= {k for k in example if k not in parsed and f'{k}Id' in example}

        missing = set(example) - props
        # EXTRA means the property is in neither the example nor the documented
        # property table — i.e. it does not exist in the API at all.
        extra = sorted(p for p in props - set(example) if p not in parsed)

        results.append(Result(
            txt=f.name, kind=kind, ref=ref, schema=name,
            example_keys=len(example), schema_props=len(props),
            nav_omitted=len(missing & nav),
            missing=sorted(missing - nav), extra=extra,
        ))

    by_kind: Dict[str, List[Result]] = defaultdict(list)
    for r in results:
        by_kind[r.kind].append(r)

    print('SPEC VERIFICATION — openapi.yaml vs documented JSON examples')
    print()

    dupes = duplicate_keys(args.yaml)
    dangling = sorted(set(re.findall(r'#/components/schemas/([A-Za-z0-9_]+)',
                                     args.yaml.read_text(encoding='utf-8'))) - names)
    if dupes['schemas'] or dupes['paths'] or dangling:
        print('STRUCTURAL:')
        if dupes['schemas']:
            print(f'  duplicate schema keys: {", ".join(dupes["schemas"])}')
        if dupes['paths']:
            print(f'  duplicate path keys:   {", ".join(dupes["paths"])}')
        if dangling:
            print(f'  dangling $refs:        {", ".join(dangling)}')
        print()
    print(f'{"kind":<9} {"checked":>8} {"missing":>9} {"extra":>7}')
    print('-' * 36)
    for kind in ('entity', 'command', 'type'):
        rs = by_kind.get(kind, [])
        if not rs and args.kind:
            continue
        print(f'{kind:<9} {len(rs):>8} '
              f'{sum(1 for r in rs if r.missing):>9} {sum(1 for r in rs if r.extra):>7}')
    print('-' * 36)
    print(f'{"total":<9} {len(results):>8} '
          f'{sum(1 for r in results if r.missing):>9} {sum(1 for r in results if r.extra):>7}')
    print()
    print(f'unresolved: {len(unresolved)} | ambiguous name: {len(ambiguous)} '
          f'| no example: {len(no_example)}')
    print()

    bad = [r for r in results if r.missing]
    if bad:
        print('MISSING — documented in the example, absent from the schema:')
        for r in bad:
            print(f'  [{r.kind}] {r.schema} ({r.ref})')
            print(f'          {", ".join(r.missing)}')
        print()

    ext = [r for r in results if r.extra]
    if ext:
        print('EXTRA — in the schema, documented nowhere:')
        for r in ext:
            print(f'  [{r.kind}] {r.schema} ({r.ref})')
            print(f'          {", ".join(r.extra)}')
        print()

    if unresolved:
        print('UNRESOLVED — doc has no schema in the spec:')
        for n, ref in unresolved:
            print(f'  {n:<58} {ref}')
        print()

    if ambiguous:
        print('AMBIGUOUS — name claimed by several docs, not checked:')
        for n, s in ambiguous:
            print(f'  {n:<58} -> {s}')
        print()

    if args.out:
        args.out.write_text(json.dumps({
            'summary': {
                k: {'checked': len(v),
                    'with_missing': sum(1 for r in v if r.missing),
                    'with_extra': sum(1 for r in v if r.extra)}
                for k, v in by_kind.items()
            },
            'unresolved': [{'txt': n, 'ref': r} for n, r in unresolved],
            'ambiguous': [{'txt': n, 'schema': s} for n, s in ambiguous],
            'no_example': no_example,
            'results': [r.__dict__ for r in results if r.missing or r.extra],
        }, indent=2), encoding='utf-8')
        print(f'JSON report written to: {args.out}', file=sys.stderr)

    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
