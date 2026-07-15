#!/usr/bin/env python3
"""insert_entries.py — Splice generated YAML fragments into openapi.yaml.

Schema fragments are appended to the end of components.schemas; path fragments
to the end of the paths section (immediately before the `components:` key).
Both fragments are validated as YAML and checked for key collisions with the
spec before anything is written.
"""

import argparse
import sys
from pathlib import Path
from typing import List

import yaml


def find_components_line(lines: List[str]) -> int:
    for i, l in enumerate(lines):
        if l.rstrip() == 'components:':
            return i
    raise RuntimeError("no 'components:' key found")


def strip_trailing_blanks(block: List[str]) -> List[str]:
    while block and not block[-1].strip():
        block.pop()
    return block


def main() -> None:
    base = Path(__file__).parent
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--yaml', type=Path, default=base / 'openapi.yaml')
    ap.add_argument('--schemas', type=Path, action='append', default=[],
                    help='Schema fragment file (repeatable)')
    ap.add_argument('--paths', type=Path, action='append', default=[],
                    help='Path fragment file (repeatable)')
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()

    text = args.yaml.read_text(encoding='utf-8')
    spec = yaml.safe_load(text)

    schema_lines: List[str] = []
    for f in args.schemas:
        frag = yaml.safe_load(f.read_text(encoding='utf-8')) or {}
        clash = set(frag) & set(spec['components']['schemas'])
        if clash:
            sys.exit(f'ERROR: {f.name} redefines existing schemas: {sorted(clash)}')
        schema_lines.extend(strip_trailing_blanks(f.read_text(encoding='utf-8').split('\n')))
        schema_lines.append('')
        print(f'  {f.name}: +{len(frag)} schemas')

    path_lines: List[str] = []
    for f in args.paths:
        frag = yaml.safe_load(f.read_text(encoding='utf-8')) or {}
        clash = set(frag) & set(spec['paths'])
        if clash:
            sys.exit(f'ERROR: {f.name} redefines existing paths: {sorted(clash)}')
        path_lines.extend(strip_trailing_blanks(f.read_text(encoding='utf-8').split('\n')))
        path_lines.append('')
        print(f'  {f.name}: +{len(frag)} paths')

    lines = text.split('\n')

    # Insert paths first: appending schemas at EOF would not move this index, but
    # doing paths first keeps the arithmetic obvious either way.
    if path_lines:
        at = find_components_line(lines)
        lines[at:at] = path_lines

    if schema_lines:
        while lines and not lines[-1].strip():
            lines.pop()
        lines.extend(schema_lines)

    out = '\n'.join(lines)
    if not out.endswith('\n'):
        out += '\n'

    # Re-parse before writing so a malformed fragment can never land on disk.
    new_spec = yaml.safe_load(out)
    print(f'\npaths: {len(spec["paths"])} -> {len(new_spec["paths"])}')
    print(f'schemas: {len(spec["components"]["schemas"])} -> '
          f'{len(new_spec["components"]["schemas"])}')

    if args.dry_run:
        print('\n(dry run — no changes written)')
        return

    args.yaml.write_text(out, encoding='utf-8')
    print(f'\nWrote {args.yaml}')


if __name__ == '__main__':
    main()
