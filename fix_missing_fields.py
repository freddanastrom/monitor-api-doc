#!/usr/bin/env python3
"""fix_missing_fields.py — Add missing scalar fields from audit_report.json to openapi.yaml.

One-time fixer: reads audit report, parses field types from TXT docs,
inserts missing properties into the correct schema in openapi.yaml.
"""

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml

# ---------------------------------------------------------------------------
# Type mapping: TXT type string → YAML property lines (10-space indent)
# ---------------------------------------------------------------------------

# Primitive base types recognized in the TXT docs
_PRIM_BASE = {'Int64', 'Int32', 'Int16', 'String', 'Boolean', 'Decimal',
               'DateTimeOffset', 'Guid', 'Double', 'Float', 'Byte', 'Char', 'TimeSpan'}


def type_to_yaml(type_str: str) -> Optional[List[str]]:
    """Convert a TXT type string to a list of YAML property attribute lines.

    Returns None if the type is a navigation property (entity reference).
    """
    nullable = type_str.endswith('?')
    base = type_str.rstrip('?').rstrip('[]')
    is_array = '[]' in type_str

    if base not in _PRIM_BASE:
        return None  # entity navigation property — skip

    lines: List[str] = []

    if is_array:
        lines.append('          type: array')
        lines.append('          items:')
        lines.append('            ' + _base_type_line(base))
    else:
        lines.append('          ' + _base_type_line(base))
        if base in ('Int64', 'Int32', 'Int16'):
            if base in ('Int32', 'Int16'):
                lines.append('          format: int32')
        elif base == 'DateTimeOffset':
            lines.append('          format: date-time')
        elif base == 'Guid':
            lines.append('          format: uuid')

    if nullable:
        lines.append('          nullable: true')

    return lines


def _base_type_line(base: str) -> str:
    if base == 'Int64':
        return 'type: string'         # Int64 serialises as JSON string
    elif base in ('Int32', 'Int16', 'Byte', 'Char'):
        return 'type: integer'
    elif base in ('Decimal', 'Double', 'Float'):
        return 'type: number'
    elif base == 'Boolean':
        return 'type: boolean'
    elif base in ('String', 'DateTimeOffset', 'Guid', 'TimeSpan'):
        return 'type: string'
    return 'type: string'


# ---------------------------------------------------------------------------
# TXT parsing
# ---------------------------------------------------------------------------

_NON_FIELD_STARTS = frozenset([
    'References', 'Introduced', 'Name', 'GET', 'POST', 'PUT', 'DELETE',
    'PATCH', 'GUID', 'Required', 'Queryable', 'Represents', 'Properties',
    'Example', 'Show', 'In', 'Bitmask', 'Obsolete',
])

_PRIM_TYPE_RE = re.compile(
    r'^(Int64|Int32|Int16|String|Boolean|Decimal|DateTimeOffset|Guid'
    r'|Double|Float|Byte|Char|TimeSpan)\??(\[\])?$'
)


def _is_field_line(stripped: str) -> Tuple[bool, str, str]:
    """Return (is_field, name, type_str)."""
    parts = stripped.split(None, 2)
    if len(parts) < 2:
        return False, '', ''
    name, type_str = parts[0], parts[1]
    if name in _NON_FIELD_STARTS:
        return False, '', ''
    if not re.match(r'^[A-Z][A-Za-z0-9]*$', name):
        return False, '', ''
    if _PRIM_TYPE_RE.match(type_str) or re.match(r'^[A-Z][A-Za-z0-9]*\??(\[\])?$', type_str):
        return True, name, type_str
    return False, '', ''


def parse_field_types(content: str) -> Dict[str, str]:
    """Parse Properties section → {field_name: type_str}."""
    props_match = re.search(r'^Properties\s*$', content, re.MULTILINE)
    example_match = re.search(r'^Example\s*$', content, re.MULTILINE)
    if not props_match or not example_match:
        return {}

    section = content[props_match.end():example_match.start()]
    fields: Dict[str, str] = {}
    for line in section.split('\n'):
        if line.startswith('   ') and not line.startswith('    '):
            is_field, name, type_str = _is_field_line(line.strip())
            if is_field:
                fields[name] = type_str
    return fields


def parse_field_descriptions(content: str) -> Dict[str, str]:
    """Parse Properties section → {field_name: first_line_description}."""
    props_match = re.search(r'^Properties\s*$', content, re.MULTILINE)
    example_match = re.search(r'^Example\s*$', content, re.MULTILINE)
    if not props_match or not example_match:
        return {}

    section = content[props_match.end():example_match.start()]
    descs: Dict[str, str] = {}
    for line in section.split('\n'):
        if line.startswith('   ') and not line.startswith('    '):
            stripped = line.strip()
            parts = stripped.split(None, 2)
            if len(parts) >= 3:
                is_field, name, _ = _is_field_line(stripped)
                if is_field:
                    desc = parts[2].strip()
                    if desc:
                        descs[name] = desc
    return descs


# ---------------------------------------------------------------------------
# YAML schema location
# ---------------------------------------------------------------------------

def build_schema_index(lines: List[str], schemas_start: int) -> Dict[str, int]:
    """Return {schema_name: line_index} for all schemas after schemas_start."""
    index: Dict[str, int] = {}
    schema_re = re.compile(r'^    ([A-Za-z][A-Za-z0-9]+):\s*$')
    for i in range(schemas_start, len(lines)):
        m = schema_re.match(lines[i])
        if m:
            index[m.group(1)] = i
    return index


def find_schemas_section(lines: List[str]) -> int:
    """Return line index of '  schemas:' line."""
    for i, line in enumerate(lines):
        if line.rstrip() == '  schemas:':
            return i
    raise RuntimeError("Could not find '  schemas:' in openapi.yaml")


def find_schema_end(lines: List[str], schema_start: int, next_schema_start: int) -> int:
    """Return the line index of the last non-blank content line in this schema block."""
    end = next_schema_start - 1
    while end > schema_start and not lines[end].strip():
        end -= 1
    return end  # inclusive last content line


# ---------------------------------------------------------------------------
# Field insertion
# ---------------------------------------------------------------------------

def build_property_yaml(field_name: str, type_str: str, description: Optional[str]) -> List[str]:
    """Build YAML lines for a single property (8-space + 10-space indent)."""
    attr_lines = type_to_yaml(type_str)
    if attr_lines is None:
        return []

    result = [f'        {field_name}:']
    result.extend(attr_lines)
    if description:
        # Escape description for YAML
        safe_desc = description.replace('"', '\\"')
        if any(c in safe_desc for c in (':', '#', '{', '}')):
            result.append(f'          description: "{safe_desc}"')
        else:
            result.append(f'          description: {safe_desc}')
    return result


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    base = Path(__file__).parent
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--dry-run', action='store_true',
                    help='Report what would be inserted without writing')
    args = ap.parse_args()

    audit_path = base / 'audit_report.json'
    yaml_path = base / 'openapi.yaml'
    txt_dir = base / 'api.monitor.se' / 'api' / 'txt'

    if not audit_path.exists():
        sys.exit('ERROR: audit_report.json not found — run audit_schema.py first')

    report = json.loads(audit_path.read_text())
    yaml_text = yaml_path.read_text(encoding='utf-8')
    lines = yaml_text.splitlines(keepends=True)

    schemas_start = find_schemas_section(lines)
    schema_index = build_schema_index(lines, schemas_start)

    # Sort schema names by position descending so insertions don't shift line numbers
    entities_with_missing = [
        e for e in report['results'] if e['missing_scalar']
    ]

    # Map entity → txt file
    entity_txt: Dict[str, Path] = {}
    for e in entities_with_missing:
        schema_name = e['schema_name']
        txt_name = e['txt_file']
        p = txt_dir / txt_name
        if p.exists():
            entity_txt[schema_name] = p
        else:
            print(f'WARN: TXT not found: {txt_name}', file=sys.stderr)

    # Collect all insertions: {schema_name: list_of_new_lines}
    insertions: Dict[str, List[str]] = {}
    skipped_nav: Dict[str, List[str]] = {}

    for e in entities_with_missing:
        schema_name = e['schema_name']
        missing = e['missing_scalar']

        if schema_name not in schema_index:
            print(f'WARN: schema {schema_name!r} not found in YAML index', file=sys.stderr)
            continue

        txt_path = entity_txt.get(schema_name)
        if txt_path is None:
            continue

        content = txt_path.read_text(encoding='utf-8', errors='replace')
        field_types = parse_field_types(content)
        field_descs = parse_field_descriptions(content)

        new_lines: List[str] = []
        nav_props: List[str] = []

        for field_name in missing:
            type_str = field_types.get(field_name)
            if type_str is None:
                print(f'  {schema_name}.{field_name}: type not found in TXT — skipped', file=sys.stderr)
                continue

            prop_lines = build_property_yaml(field_name, type_str, field_descs.get(field_name))
            if not prop_lines:
                nav_props.append(f'{field_name} ({type_str})')
                continue

            new_lines.extend(prop_lines)

        if new_lines:
            insertions[schema_name] = new_lines
        if nav_props:
            skipped_nav[schema_name] = nav_props

    if skipped_nav:
        print('\nNavigation properties skipped (no * Expandable marker in TXT, but entity type):')
        for s, fields in sorted(skipped_nav.items()):
            print(f'  {s}: {", ".join(fields)}')

    if not insertions:
        print('Nothing to insert.')
        return

    # Apply insertions from bottom to top to preserve line numbers
    sorted_schemas = sorted(insertions.keys(), key=lambda s: schema_index[s], reverse=True)

    all_schema_positions = sorted(schema_index.values())

    for schema_name in sorted_schemas:
        start_line = schema_index[schema_name]
        pos_idx = all_schema_positions.index(start_line)
        if pos_idx + 1 < len(all_schema_positions):
            next_start = all_schema_positions[pos_idx + 1]
        else:
            next_start = len(lines)

        end_line = find_schema_end(lines, start_line, next_start)

        new_props = insertions[schema_name]
        # Build insertion text (each property line already has \n content, add newline)
        insert_text = ''.join(line + '\n' for line in new_props)

        # Insert after end_line (after the last content line of this schema)
        insert_at = end_line + 1
        if not args.dry_run:
            lines.insert(insert_at, insert_text)

        total_fields = sum(1 for l in new_props if l.startswith('        ') and not l.startswith('          '))
        print(f'  {schema_name}: +{total_fields} fields inserted at line {insert_at}')

    if args.dry_run:
        print('\n(dry run — no changes written)')
        return

    out = ''.join(lines)
    yaml.safe_load(out)      # fail before writing rather than after
    yaml_path.write_text(out, encoding='utf-8')
    print(f'\nWrote {yaml_path}')
    print(f'Added fields to {len(insertions)} schemas.')


if __name__ == '__main__':
    main()
