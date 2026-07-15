#!/usr/bin/env python3
"""generate_new_entries.py — Render OpenAPI fragments for Monitor ERP TXT docs.

Emits, for each TXT file, the schema block and (when the doc declares a URL) the
path block, following the conventions already established in openapi.yaml:

  queryable entity -> schema + GET /Collection + GET /Collection/{id}
  command          -> schema + POST /Module/Group/Action
  helper type      -> schema only

Output is written as YAML fragments for review; insert_entries.py splices them in.
"""

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Set

import yaml

from monitor_txt import parse_properties, property_yaml, section, unwrap, yaml_quote

MODULE_TAGS = {
    'Accounting': 'Accounting', 'Common': 'Common', 'Inventory': 'Inventory',
    'Manufacturing': 'Manufacturing', 'Purchase': 'Purchase', 'Sales': 'Sales',
    'TimeRecording': 'TimeRecording',
}


@dataclass
class Doc:
    txt_file: str
    title: str
    kind: str                    # 'entity' | 'command' | 'helper'
    module: str
    url_path: Optional[str]
    summary: str
    guid: Optional[str]
    permission: Optional[str]
    introduced: Optional[str]
    returns: Optional[str]
    properties: list


def _first_url(lines: List[str]) -> Optional[tuple]:
    """Return (verb, path, index_after_url) for the doc's request line."""
    for i, l in enumerate(lines):
        if l.startswith('GET ') or l.startswith('POST '):
            joined, nxt = unwrap(lines, i)
            verb = joined.split(None, 1)[0]
            m = re.search(r'/api/v1(/\S+)', joined)
            if m:
                return verb, m.group(1), nxt
    return None


def _para_after(content: str, header: str) -> Optional[str]:
    """Return the first non-empty paragraph following a bare header line."""
    m = re.search(rf'^{re.escape(header)}\s*$', content, re.MULTILINE)
    if not m:
        return None
    out: List[str] = []
    for line in content[m.end():].split('\n'):
        if not line.strip():
            if out:
                break
            continue
        out.append(line.strip())
    return re.sub(r'\s+', ' ', ' '.join(out)).strip() or None


def parse_doc(txt_path: Path) -> Doc:
    content = txt_path.read_text(encoding='utf-8', errors='replace')
    lines = content.split('\n')

    stem_parts = txt_path.stem.split('.')
    module = stem_parts[2] if len(stem_parts) > 2 else 'Common'
    title = stem_parts[-1]

    url = _first_url(lines)
    verb, url_path, url_end = url if url else (None, None, 0)

    header = content[:600]
    introduced = None
    m = re.search(r'Introduced in version ([\d.]+)', header)
    if m:
        introduced = m.group(1)

    if verb == 'GET' and 'Queryable' in header:
        kind = 'entity'
    elif verb == 'POST':
        kind = 'command'
    else:
        kind = 'helper'

    # The summary is the prose between the URL line and the GUID/Required/Properties
    # header. Start after the URL's wrapped continuation lines, or their leftovers
    # ("...SetPropertie" / "s") land in the description.
    summary = ''
    if url_path:
        buf: List[str] = []
        for line in lines[url_end:]:
            s = line.strip()
            if s in ('GUID', 'Required permission', 'Properties', 'Remarks', 'Example'):
                break
            if s.startswith('Returns '):
                continue
            buf.append(s)
        summary = re.sub(r'\s+', ' ', ' '.join(buf)).strip()

    guid = None
    g = _para_after(content, 'GUID')
    if g and re.match(r'^[0-9a-fA-F-]{36}$', g):
        guid = g

    permission = _para_after(content, 'Required permission')

    returns = None
    m = re.search(r'^\s*Returns (.+)$', content, re.MULTILINE)
    if m:
        returns = m.group(1).strip().rstrip('.')

    return Doc(
        txt_file=txt_path.name, title=title, kind=kind, module=module,
        url_path=url_path, summary=summary, guid=guid, permission=permission,
        introduced=introduced, returns=returns,
        properties=parse_properties(content),
    )


def schema_description(doc: Doc) -> str:
    bits: List[str] = []
    if doc.summary:
        s = doc.summary
        if not s.endswith('.'):
            s += '.'
        bits.append(s)
    if doc.guid:
        bits.append(f'GUID {doc.guid}.')
    if doc.permission:
        bits.append(f'Required permission: {doc.permission}.')
    if doc.introduced:
        bits.append(f'Introduced in version {doc.introduced}.')
    return ' '.join(bits)


def render_schema(doc: Doc, name: str, components: Set[str]) -> List[str]:
    out = [f'    {name}:', '      type: object']
    desc = schema_description(doc)
    if desc:
        out.append(f'      description: {yaml_quote(desc)}')
    body: List[str] = []
    for p in doc.properties:
        body.extend(property_yaml(p, components))
    if body:
        out.append('      properties:')
        out.extend(body)
    return out


def _singular_summary(doc: Doc) -> str:
    words = re.sub(r'(?<!^)(?=[A-Z])', ' ', doc.title).lower()
    return words


def render_entity_paths(doc: Doc, name: str) -> List[str]:
    tag = MODULE_TAGS.get(doc.module, doc.module)
    coll = doc.url_path
    op_base = f'{tag}_{coll.strip("/").split("/")[-1]}'
    human = _singular_summary(doc)
    out = [
        f'  {coll}:',
        '    get:',
        f'      tags: [{tag}]',
        f'      summary: List {human}s',
        f'      operationId: {op_base}_List',
        '      parameters:',
        "        - $ref: '#/components/parameters/filter'",
        "        - $ref: '#/components/parameters/select'",
        "        - $ref: '#/components/parameters/expand'",
        "        - $ref: '#/components/parameters/orderby'",
        "        - $ref: '#/components/parameters/top'",
        "        - $ref: '#/components/parameters/skip'",
        '      responses:',
        "        '200':",
        '          description: Success',
        '          content:',
        '            application/json:',
        '              schema:',
        '                type: array',
        '                items:',
        f"                  $ref: '#/components/schemas/{name}'",
        '      security:',
        '        - MonitorSession: []',
        f'  {coll}/{{id}}:',
        '    get:',
        f'      tags: [{tag}]',
        f'      summary: Get {human} by ID',
        f'      operationId: {op_base}_Get',
        '      parameters:',
        '        - name: id',
        '          in: path',
        '          required: true',
        '          schema:',
        '            type: string',
        '      responses:',
        "        '200':",
        '          description: Success',
        '          content:',
        '            application/json:',
        '              schema:',
        f"                $ref: '#/components/schemas/{name}'",
        '      security:',
        '        - MonitorSession: []',
    ]
    return out


def _response_ref(doc: Doc, components: Set[str]) -> str:
    """Pick the response schema $ref for a command, defaulting to EntityCommandResponse."""
    if doc.returns:
        base = doc.returns.split()[0].rstrip('.').replace('[]', '')
        if base in components:
            return base
    return 'EntityCommandResponse'


def render_command_path(doc: Doc, schema_name: str, components: Set[str]) -> List[str]:
    tag = MODULE_TAGS.get(doc.module, doc.module)
    resp = _response_ref(doc, components)
    is_array = bool(doc.returns and '[]' in doc.returns)
    summary = doc.summary.split('.')[0] if doc.summary else doc.title
    op_id = schema_name[0].lower() + schema_name[1:]

    out = [
        f'  {doc.url_path}:',
        '    post:',
        f'      tags: [{tag}]',
        f'      summary: {yaml_quote(summary)}',
        f'      operationId: {op_id}',
        '      security:',
        '        - MonitorSession: []',
        '      requestBody:',
        '        required: true',
        '        content:',
        '          application/json:',
        '            schema:',
        f"              $ref: '#/components/schemas/{schema_name}'",
        '      responses:',
    ]
    if is_array:
        out += [
            "        '200':",
            '          description: OK',
            '          content:',
            '            application/json:',
            '              schema:',
            '                type: array',
            '                items:',
            f"                  $ref: '#/components/schemas/{resp}'",
        ]
    else:
        out.append(
            f"        '200': {{description: OK, content: {{application/json: "
            f"{{schema: {{$ref: '#/components/schemas/{resp}'}}}}}}}}"
        )
    out += [
        "        '400': {description: Bad Request}",
        "        '401': {description: Unauthorized}",
    ]
    return out


def main() -> None:
    base = Path(__file__).parent
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('files', nargs='+', help='TXT filenames (under api.monitor.se/api/txt)')
    ap.add_argument('--yaml', type=Path, default=base / 'openapi.yaml')
    ap.add_argument('--txt-dir', type=Path, default=base / 'api.monitor.se' / 'api' / 'txt')
    ap.add_argument('--out-schemas', type=Path, required=True)
    ap.add_argument('--out-paths', type=Path, required=True)
    ap.add_argument('--name-map', type=Path, default=None,
                    help='JSON {txt_file: schema_name} overriding the default name')
    args = ap.parse_args()

    spec = yaml.safe_load(args.yaml.read_text(encoding='utf-8'))
    components = set(spec['components']['schemas'].keys())
    existing_paths = set(spec['paths'].keys())
    name_map: Dict[str, str] = json.loads(args.name_map.read_text()) if args.name_map else {}

    # Names of schemas we are about to create resolve too, so cross-refs between
    # new types (e.g. a command referencing a new row type) render as $ref.
    docs = [parse_doc(args.txt_dir / f) for f in args.files]
    planned = {d.txt_file: name_map.get(d.txt_file, d.title) for d in docs}
    components |= set(planned.values())

    schema_out: List[str] = []
    path_out: List[str] = []
    report: List[str] = []

    for doc in docs:
        name = planned[doc.txt_file]
        if name in set(spec['components']['schemas'].keys()):
            report.append(f'SKIP schema {name} — already exists ({doc.txt_file})')
        else:
            schema_out.append(f'    # {doc.txt_file}')
            schema_out.extend(render_schema(doc, name, components))
            schema_out.append('')

        if doc.kind == 'entity':
            if doc.url_path in existing_paths:
                report.append(f'SKIP paths {doc.url_path} — already exist')
            else:
                path_out.append(f'  # ── {doc.module} / {doc.url_path.strip("/").split("/")[-1]} '
                                + '─' * 20)
                path_out.extend(render_entity_paths(doc, name))
                path_out.append('')
        elif doc.kind == 'command':
            if doc.url_path in existing_paths:
                report.append(f'SKIP path {doc.url_path} — already exists')
            else:
                path_out.extend(render_command_path(doc, name, components))
                path_out.append('')
        else:
            report.append(f'helper type (schema only): {name} ({doc.txt_file})')

    args.out_schemas.write_text('\n'.join(schema_out) + '\n', encoding='utf-8')
    args.out_paths.write_text('\n'.join(path_out) + '\n', encoding='utf-8')

    print(f'schemas -> {args.out_schemas}')
    print(f'paths   -> {args.out_paths}')
    for r in report:
        print(f'  {r}')


if __name__ == '__main__':
    main()
