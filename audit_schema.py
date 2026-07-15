#!/usr/bin/env python3
"""audit_schema.py — Compare Monitor ERP TXT docs against OpenAPI schemas.

Reports fields present in JSON examples but missing from the YAML spec.
"""

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

import yaml

import monitor_txt


# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------

@dataclass
class FieldInfo:
    type_str: str
    is_expandable: bool = False


@dataclass
class AuditResult:
    schema_name: str
    txt_file: str
    missing_scalar: List[str]
    missing_expandable: List[str]
    extra_in_yaml: List[str]


# ---------------------------------------------------------------------------
# OpenAPI loading
# ---------------------------------------------------------------------------

def load_openapi_schemas(yaml_path: Path) -> Dict[str, Set[str]]:
    """Load YAML spec, return {schema_name: set_of_property_names}."""
    with yaml_path.open(encoding='utf-8') as f:
        spec = yaml.safe_load(f)
    schemas = spec.get('components', {}).get('schemas', {})
    result: Dict[str, Set[str]] = {}
    for name, schema in schemas.items():
        props = schema.get('properties', {})
        if props:
            result[name] = set(props.keys())
    return result


# ---------------------------------------------------------------------------
# TXT parsing helpers
# ---------------------------------------------------------------------------

# Words that start with uppercase but are NOT property field names
_NON_FIELD_STARTS = frozenset([
    'References', 'Introduced', 'Name', 'GET', 'POST', 'PUT', 'DELETE',
    'PATCH', 'GUID', 'Required', 'Queryable', 'Represents', 'Properties',
    'Example', 'Show', 'In', 'Bitmask', 'Obsolete',
])

# Known primitive type patterns (nullable variants end with ?)
_PRIM_TYPE_RE = re.compile(
    r'^(Int64|Int32|Int16|String|Boolean|Decimal|DateTimeOffset|Guid'
    r'|Double|Float|Byte|Char|TimeSpan)\??(\[\])?$'
)


def _is_field_line(stripped: str) -> Tuple[bool, str]:
    """Check if a stripped line looks like a property definition.

    Returns (is_field, name).
    Heuristic: first token is CamelCase not in exclusion list,
    second token is a known primitive type or a CamelCase entity name.
    """
    parts = stripped.split(None, 2)
    if len(parts) < 2:
        return False, ''
    name = parts[0]
    if name in _NON_FIELD_STARTS:
        return False, ''
    if not re.match(r'^[A-Z][A-Za-z0-9]*$', name):
        return False, ''
    type_str = parts[1]
    # Accept primitive types or CamelCase entity names (with optional ? and [])
    if _PRIM_TYPE_RE.match(type_str) or re.match(r'^[A-Z][A-Za-z0-9]*\??(\[\])?$', type_str):
        return True, name
    return False, ''


def parse_properties_section(content: str) -> Dict[str, FieldInfo]:
    """Walk lines between 'Properties' and 'Example' headers.

    Returns {field_name: FieldInfo(type_str, is_expandable)}.
    """
    props_match = re.search(r'^Properties\s*$', content, re.MULTILINE)
    example_match = re.search(r'^Example\s*$', content, re.MULTILINE)
    if not props_match or not example_match:
        return {}

    section = content[props_match.end():example_match.start()]
    lines = section.split('\n')

    fields: Dict[str, FieldInfo] = {}
    last_field: Optional[str] = None

    for line in lines:
        # Expandable marker: 5+ spaces + "* Expandable"
        if re.match(r'^     \* Expandable', line):
            if last_field and last_field in fields:
                fields[last_field].is_expandable = True
            continue

        # Property field line: exactly 3-space indent + CamelCase
        # (continuation lines either start with lowercase or have deeper indent)
        if line.startswith('   ') and not line.startswith('    '):
            stripped = line.strip()
            is_field, name = _is_field_line(stripped)
            if is_field:
                parts = stripped.split(None, 2)
                type_str = parts[1] if len(parts) > 1 else ''
                fields[name] = FieldInfo(type_str=type_str, is_expandable=False)
                last_field = name

    return fields


def extract_json_example(content: str) -> Optional[dict]:
    """Find Example section, extract JSON using brace-counting, return parsed dict."""
    example_match = re.search(r'^Example\s*$', content, re.MULTILINE)
    if not example_match:
        return None

    after = content[example_match.end():]
    brace_start = after.find('{')
    if brace_start == -1:
        return None

    # Brace-count to find end of the JSON object
    depth = 0
    in_string = False
    escape_next = False
    chars: List[str] = []

    for ch in after[brace_start:]:
        if escape_next:
            escape_next = False
            chars.append(ch)
            continue
        if ch == '\\' and in_string:
            escape_next = True
            chars.append(ch)
            continue
        if ch == '"':
            in_string = not in_string
        if not in_string:
            if ch == '{':
                depth += 1
            elif ch == '}':
                depth -= 1
                if depth == 0:
                    chars.append(ch)
                    break
        chars.append(ch)

    try:
        return json.loads(''.join(chars))
    except json.JSONDecodeError:
        return None


# ---------------------------------------------------------------------------
# Schema name resolution
# ---------------------------------------------------------------------------

def resolve_schema_name(name: str, schemas: Dict[str, Set[str]]) -> Optional[str]:
    """Try exact match, then common plural forms."""
    if name in schemas:
        return name
    for suffix in ('s', 'es'):
        plural = name + suffix
        if plural in schemas:
            return plural
    return None


# ---------------------------------------------------------------------------
# Core audit
# ---------------------------------------------------------------------------

def audit_entity(
    txt_path: Path,
    schemas: Dict[str, Set[str]],
) -> Tuple[Optional['AuditResult'], str]:
    """Parse a TXT file and compare against YAML schemas.

    Returns (result, status) where status is one of:
      'ok'              — audited successfully (result may have zero gaps)
      'not_queryable'   — silent skip; entity is not queryable
      'no_schema_match' — queryable but no schema found in YAML
      'no_example'      — queryable + schema found but no JSON example
    """
    content = txt_path.read_text(encoding='utf-8', errors='replace')

    # Must be queryable
    if 'Queryable' not in content[:500]:
        return None, 'not_queryable'

    # Resolve schema name from filename stem's last segment
    entity_name = txt_path.stem.split('.')[-1]
    schema_key = resolve_schema_name(entity_name, schemas)
    if schema_key is None:
        return None, 'no_schema_match'

    yaml_props = schemas[schema_key]

    # Extract JSON example
    example = extract_json_example(content)
    if example is None:
        return None, 'no_example'

    json_keys = set(example.keys())

    # A field is expandable if it has the * Expandable marker, OR if its type is a
    # non-primitive entity reference — navigation properties are omitted from
    # schemas by convention, so they must not be reported as missing scalars.
    #
    # monitor_txt's parser is used rather than the local parse_properties_section:
    # the latter cannot see fields named `Name` or `References`, nor properties
    # whose table row lynx indented differently, and misreports them as scalars.
    parsed = {p.name: p for p in monitor_txt.parse_properties(content)}
    expandable_fields = {name for name, p in parsed.items() if p.is_navigation}

    # Fallback for fields the parser cannot see at all — lynx wraps a long name
    # onto its own line, splitting it from its type (BusinessOpportunityType.txt).
    # Monitor pairs a navigation property `Foo` with a scalar FK `FooId`, so an
    # unparsed field whose `<name>Id` sibling exists is navigation. This must not
    # override the parser: real scalars like Address.PostalCode sit beside a
    # PostalCodeId and would be hidden by the `FooId` rule alone.
    expandable_fields |= {
        k for k in json_keys if k not in parsed and f'{k}Id' in json_keys
    }

    # Classify gaps
    missing = json_keys - yaml_props
    missing_scalar = sorted(missing - expandable_fields)
    missing_expandable = sorted(missing & expandable_fields)
    extra_in_yaml = sorted(yaml_props - json_keys)

    return AuditResult(
        schema_name=schema_key,
        txt_file=txt_path.name,
        missing_scalar=missing_scalar,
        missing_expandable=missing_expandable,
        extra_in_yaml=extra_in_yaml,
    ), 'ok'


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

def format_report(
    results: List[AuditResult],
    skipped: List[str],
    show_extra: bool,
) -> str:
    """Format stdout report sorted by missing-scalar count descending."""
    lines = ['AUDIT REPORT — Monitor ERP OpenAPI Schema vs TXT Examples']

    with_missing = [r for r in results if r.missing_scalar]
    total_missing = sum(len(r.missing_scalar) for r in results)

    lines.append(
        f'Checked: {len(results)} entities | '
        f'{len(with_missing)} with missing scalar fields | '
        f'{total_missing} total missing scalars'
    )
    if skipped:
        lines.append(f'Skipped (no schema match): {len(skipped)}')
    lines.append('')

    if with_missing:
        lines.append('TOP ISSUES:')
        for r in sorted(with_missing, key=lambda r: len(r.missing_scalar), reverse=True)[:20]:
            lines.append(f'  {r.schema_name:<40}: {len(r.missing_scalar)} scalar missing')
        lines.append('')

    for r in sorted(results, key=lambda r: len(r.missing_scalar), reverse=True):
        has_output = r.missing_scalar or r.missing_expandable or (show_extra and r.extra_in_yaml)
        if not has_output:
            continue

        parts = []
        if r.missing_scalar:
            parts.append(f'{len(r.missing_scalar)} scalar missing')
        if r.missing_expandable:
            parts.append(f'{len(r.missing_expandable)} expandable omitted')
        lines.append(f'--- {r.schema_name} [{", ".join(parts)}] ---')

        if r.missing_scalar:
            lines.append('  MISSING SCALAR FIELDS:')
            for fname in r.missing_scalar:
                lines.append(f'    {fname}')
        if r.missing_expandable:
            lines.append('  EXPANDABLE FIELDS (expected omissions):')
            lines.append('    ' + ', '.join(r.missing_expandable))
        if show_extra and r.extra_in_yaml:
            lines.append('  EXTRA IN YAML (not in JSON example):')
            for fname in r.extra_in_yaml:
                lines.append(f'    {fname}')
        lines.append('')

    return '\n'.join(lines)


def write_json_report(
    results: List[AuditResult],
    skipped: List[str],
    path: Path,
) -> None:
    """Write machine-readable JSON report."""
    with_missing = [r for r in results if r.missing_scalar]
    data = {
        'generated_at': datetime.now(timezone.utc).isoformat(),
        'summary': {
            'total_entities': len(results),
            'entities_with_missing_scalar': len(with_missing),
            'total_missing_scalar': sum(len(r.missing_scalar) for r in results),
            'skipped_count': len(skipped),
        },
        'skipped': skipped,
        'results': [
            {
                'schema_name': r.schema_name,
                'txt_file': r.txt_file,
                'missing_scalar': r.missing_scalar,
                'missing_expandable': r.missing_expandable,
            }
            for r in sorted(results, key=lambda r: len(r.missing_scalar), reverse=True)
            if r.missing_scalar or r.missing_expandable
        ],
    }
    path.write_text(json.dumps(data, indent=2), encoding='utf-8')


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> None:
    script_dir = Path(__file__).parent
    default_txt = script_dir / 'api.monitor.se' / 'api' / 'txt'
    default_yaml = script_dir / 'openapi.yaml'

    parser = argparse.ArgumentParser(
        description='Audit Monitor ERP OpenAPI schemas against TXT documentation examples.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        '--txt-dir', type=Path, default=default_txt,
        help='Directory containing entity TXT files (default: api.monitor.se/api/txt/)',
    )
    parser.add_argument(
        '--yaml', type=Path, default=default_yaml,
        help='Path to openapi.yaml (default: ./openapi.yaml)',
    )
    parser.add_argument(
        '--out', type=Path, default=None,
        help='Write JSON report to this file',
    )
    parser.add_argument(
        '--schema', type=str, default=None,
        help='Only audit this schema name (e.g. CustomerOrderRow)',
    )
    parser.add_argument(
        '--show-extra', action='store_true',
        help='Also report fields in YAML not present in JSON example',
    )
    args = parser.parse_args()

    if not args.txt_dir.is_dir():
        sys.exit(f'ERROR: TXT directory not found: {args.txt_dir}')
    if not args.yaml.is_file():
        sys.exit(f'ERROR: OpenAPI YAML not found: {args.yaml}')

    print('Loading OpenAPI schemas...', file=sys.stderr)
    schemas = load_openapi_schemas(args.yaml)

    # Find candidate TXT files
    txt_files = sorted(
        p for p in args.txt_dir.glob('*.txt')
        if 'Commands' not in p.name and p.name != 'toc.txt'
    )

    if args.schema:
        schema_lower = args.schema.lower()
        txt_files = [
            p for p in txt_files
            if p.stem.split('.')[-1].lower() == schema_lower
        ]
        if not txt_files:
            sys.exit(f'ERROR: No TXT file found for schema: {args.schema}')

    print(f'Scanning {len(txt_files)} candidate TXT files...', file=sys.stderr)

    results: List[AuditResult] = []
    skipped: List[str] = []
    status_counts: Dict[str, int] = {}

    for txt_path in txt_files:
        result, status = audit_entity(txt_path, schemas)
        status_counts[status] = status_counts.get(status, 0) + 1
        if status == 'ok':
            results.append(result)  # type: ignore[arg-type]
        elif status == 'no_schema_match':
            skipped.append(txt_path.name)
        # 'not_queryable' and 'no_example' are silent skips

    print(
        f'  queryable entities audited: {status_counts.get("ok", 0)}'
        f', no schema match: {status_counts.get("no_schema_match", 0)}'
        f', skipped (not queryable/no example): '
        f'{status_counts.get("not_queryable", 0) + status_counts.get("no_example", 0)}',
        file=sys.stderr,
    )

    print(format_report(results, skipped, args.show_extra))

    if args.out:
        write_json_report(results, skipped, args.out)
        print(f'\nJSON report written to: {args.out}', file=sys.stderr)


if __name__ == '__main__':
    main()
