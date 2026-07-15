#!/usr/bin/env python3
"""audit_commands.py — Compare Monitor ERP command TXT docs against OpenAPI request schemas.

Command schema names in openapi.yaml do not follow the TXT filename (e.g.
Monitor.API.Sales.Commands.CustomerOrderInvoices.AddRow -> AddCustomerOrderInvoiceRow),
so this joins on the POST URL declared in the TXT instead:

    TXT "POST .../api/v1/Sales/CustomerOrderInvoices/AddRow"
      -> openapi paths./Sales/CustomerOrderInvoices/AddRow.post.requestBody -> $ref

Reports fields present in a command's JSON example but missing from its request schema,
plus commands whose path is absent from the spec entirely.
"""

import argparse
import json
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml

from audit_schema import extract_json_example

# lynx -dump hard-wraps at 80 columns; a URL longer than that continues on the
# next line with no indent, so any line of exactly 80 chars has a continuation.
_LYNX_WRAP_COL = 80


@dataclass
class CommandAudit:
    txt_file: str
    url_path: str
    schema_name: str
    missing: List[str]
    extra_in_yaml: List[str]


def unwrap_request_line(content: str) -> Optional[str]:
    """Return the first POST/GET line with lynx's 80-column wrapping undone."""
    lines = content.split('\n')
    for i, line in enumerate(lines):
        if line.startswith('POST ') or line.startswith('GET '):
            buf, j = line, i
            while len(lines[j]) == _LYNX_WRAP_COL and j + 1 < len(lines):
                j += 1
                buf += lines[j]
            return buf
    return None


def extract_post_path(content: str) -> Optional[str]:
    """Return the /api/v1-relative path of a command's POST URL, or None."""
    line = unwrap_request_line(content)
    if line is None or not line.startswith('POST '):
        return None
    m = re.search(r'/api/v1(/\S+)', line)
    return m.group(1) if m else None


def build_path_schema_index(spec: dict) -> Tuple[Dict[str, str], set]:
    """Return ({url_path: request_schema_name}, {all POST paths}).

    Only JSON-body POSTs get a schema name; the second set carries every POST
    path so that a multipart command (e.g. ManageFiles/UploadFileStream) is
    reported as 'no_json_body' rather than mistaken for a missing path.
    """
    index: Dict[str, str] = {}
    post_paths: set = set()
    for path, item in (spec.get('paths') or {}).items():
        op = (item or {}).get('post')
        if not op:
            continue
        post_paths.add(path)
        try:
            ref = op['requestBody']['content']['application/json']['schema']['$ref']
        except (KeyError, TypeError):
            continue
        index[path] = ref.split('/')[-1]
    return index, post_paths


def load_schema_properties(spec: dict) -> Dict[str, set]:
    schemas = (spec.get('components') or {}).get('schemas') or {}
    return {name: set((s.get('properties') or {}).keys()) for name, s in schemas.items()}


def audit_command(
    txt_path: Path,
    path_index: Dict[str, str],
    post_paths: set,
    schema_props: Dict[str, set],
) -> Tuple[Optional[CommandAudit], str]:
    """Audit one command TXT.

    Status is one of: 'ok', 'no_post_url' (helper/response type),
    'path_not_in_spec' (new command), 'no_json_body' (e.g. multipart upload),
    'schema_missing' (path present but $ref dangling), 'no_example'.
    """
    content = txt_path.read_text(encoding='utf-8', errors='replace')

    url_path = extract_post_path(content)
    if url_path is None:
        return None, 'no_post_url'

    if url_path not in path_index:
        if url_path in post_paths:
            return None, 'no_json_body'
        return CommandAudit(txt_path.name, url_path, '', [], []), 'path_not_in_spec'

    schema_name = path_index[url_path]
    if schema_name not in schema_props:
        return CommandAudit(txt_path.name, url_path, schema_name, [], []), 'schema_missing'

    example = extract_json_example(content)
    if example is None:
        return None, 'no_example'

    yaml_props = schema_props[schema_name]
    json_keys = set(example.keys())

    return CommandAudit(
        txt_file=txt_path.name,
        url_path=url_path,
        schema_name=schema_name,
        missing=sorted(json_keys - yaml_props),
        extra_in_yaml=sorted(yaml_props - json_keys),
    ), 'ok'


def main() -> None:
    script_dir = Path(__file__).parent
    parser = argparse.ArgumentParser(
        description='Audit Monitor ERP OpenAPI command request schemas against TXT examples.',
    )
    parser.add_argument('--txt-dir', type=Path, default=script_dir / 'api.monitor.se' / 'api' / 'txt')
    parser.add_argument('--yaml', type=Path, default=script_dir / 'openapi.yaml')
    parser.add_argument('--out', type=Path, default=None, help='Write JSON report here')
    parser.add_argument('--only-changed', action='store_true',
                        help='Restrict to command files listed in changes.json')
    parser.add_argument('--show-extra', action='store_true',
                        help='Also report schema properties absent from the JSON example')
    args = parser.parse_args()

    spec = yaml.safe_load(args.yaml.read_text(encoding='utf-8'))
    path_index, post_paths = build_path_schema_index(spec)
    schema_props = load_schema_properties(spec)

    txt_files = sorted(p for p in args.txt_dir.glob('*.txt') if 'Commands' in p.name)

    if args.only_changed:
        changes = json.loads((script_dir / 'changes.json').read_text())
        wanted = set(changes['api']['changed']) | set(changes['api']['added'])
        txt_files = [p for p in txt_files if p.name in wanted]

    print(f'Auditing {len(txt_files)} command TXT files against {args.yaml.name}...', file=sys.stderr)

    audited: List[CommandAudit] = []
    new_commands: List[CommandAudit] = []
    status_counts: Dict[str, int] = {}
    helpers: List[str] = []

    for txt_path in txt_files:
        result, status = audit_command(txt_path, path_index, post_paths, schema_props)
        status_counts[status] = status_counts.get(status, 0) + 1
        if status == 'ok':
            audited.append(result)
        elif status == 'path_not_in_spec':
            new_commands.append(result)
        elif status == 'no_post_url':
            helpers.append(txt_path.name)

    with_missing = [r for r in audited if r.missing]
    total_missing = sum(len(r.missing) for r in audited)

    print()
    print('AUDIT REPORT — Monitor ERP OpenAPI command schemas vs TXT examples')
    print(f'Audited: {len(audited)} commands | {len(with_missing)} with missing input fields '
          f'| {total_missing} total missing')
    print(f'New commands (path not in spec): {len(new_commands)}')
    print(f'Helper/response types (no POST url): {len(helpers)}')
    for s in ('no_json_body', 'schema_missing', 'no_example'):
        if status_counts.get(s):
            print(f'{s}: {status_counts[s]}')
    print()

    if with_missing:
        print('COMMANDS WITH MISSING INPUT FIELDS:')
        for r in sorted(with_missing, key=lambda r: len(r.missing), reverse=True):
            print(f'--- {r.schema_name}  ({r.url_path})')
            print(f'    TXT: {r.txt_file}')
            for f in r.missing:
                print(f'    MISSING: {f}')
            if args.show_extra and r.extra_in_yaml:
                print(f'    extra in yaml: {", ".join(r.extra_in_yaml)}')
        print()

    if new_commands:
        print('NEW COMMANDS (need path + schema):')
        for r in sorted(new_commands, key=lambda r: r.url_path):
            print(f'    {r.url_path:<62} {r.txt_file}')
        print()

    if args.out:
        args.out.write_text(json.dumps({
            'generated_at': datetime.now(timezone.utc).isoformat(),
            'summary': {
                'audited': len(audited),
                'with_missing': len(with_missing),
                'total_missing': total_missing,
                'new_commands': len(new_commands),
                'helper_types': len(helpers),
            },
            'with_missing': [
                {'schema_name': r.schema_name, 'url_path': r.url_path,
                 'txt_file': r.txt_file, 'missing': r.missing}
                for r in sorted(with_missing, key=lambda r: len(r.missing), reverse=True)
            ],
            'new_commands': [
                {'url_path': r.url_path, 'txt_file': r.txt_file}
                for r in sorted(new_commands, key=lambda r: r.url_path)
            ],
            'helper_types': helpers,
        }, indent=2), encoding='utf-8')
        print(f'JSON report written to: {args.out}', file=sys.stderr)


if __name__ == '__main__':
    main()
