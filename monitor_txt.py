#!/usr/bin/env python3
"""monitor_txt.py — Shared parser for Monitor ERP lynx-dumped TXT docs.

The TXT files are `lynx -dump -nolist` renderings, so they hard-wrap at 80
columns and flatten the HTML property table into indented prose:

       OurReferenceName String Our reference name of the blanket order.
         * Max length is 80

       Introduced in version 26.5

This module turns that back into structured `Property` records and renders them
as OpenAPI YAML following the conventions already used in openapi.yaml:

  * Int64 serialises as a JSON string  -> type: string
  * `*Input` wrapper types are objects -> $ref (wrapped in allOf when the
    property also carries a description)
  * expandable navigation properties are omitted from schemas
"""

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set

LYNX_WRAP_COL = 80

PRIMITIVES = frozenset({
    'Int64', 'Int32', 'Int16', 'String', 'Boolean', 'Decimal', 'DateTimeOffset',
    'DateTime', 'Guid', 'Double', 'Float', 'Byte', 'Char', 'TimeSpan',
})

# First tokens that begin a non-property line inside the Properties section.
# `Name` and `References` are deliberately absent: both are real field names
# (Customer.References, ShipmentCustomsDocument.Name). The column header that
# would otherwise be mistaken for a `Name` property is matched exactly instead.
_NON_FIELD_STARTS = frozenset({
    'Introduced', 'GET', 'POST', 'PUT', 'DELETE', 'PATCH',
    'GUID', 'Required', 'Queryable', 'Represents', 'Properties', 'Example',
    'Show', 'In', 'Bitmask', 'Obsolete', 'Returns', 'The', 'This',
    'Specifies', 'Note', 'Remarks', 'If', 'When', 'Only', 'Used', 'Applies',
})

# lynx sizes the property table's columns to their content, so a property line
# may start at any indent from 0 to 4 and the header is padded arbitrarily.
_TABLE_HEADER_RE = re.compile(r'^Name\s+Type\s+Summary\s+Introduced in\s*$')
_MAX_PROP_INDENT = 4

# A bare "References Foo" line is the reference annotation rendered as prose
# rather than as a bullet. The genuine `References` property (Customer, Supplier)
# always carries a summary, so token count discriminates the two.
_REF_PROSE_RE = re.compile(r'^References\s+(\S+)$')

# 33 docs carry a dangling "References" with no target — the cross-reference is
# empty in Monitor's HTML too, not lost by lynx. Drop it rather than letting it
# trail into the summary as "... belongs to. References."
_REF_DANGLING_RE = re.compile(r'^References$')

_TYPE_RE = re.compile(r'^[A-Z][A-Za-z0-9_]*\??(\[\])?$')
_ENUM_RE = re.compile(r'^\*\s+([A-Za-z][A-Za-z0-9_]*)\s*:\s*(-?\d+)')
_MAXLEN_RE = re.compile(r'^\*\s+Max length is (\d+)')
_REFS_RE = re.compile(r'^\*\s+References\s+(\S+)')
_INTRO_RE = re.compile(r'^Introduced in version ([\d.]+)')
_OBSOLETE_RE = re.compile(r'^\*\s+Obsolete since version ([\d.]+)\s*(?:\((.*?)\))?', re.S)


@dataclass
class Property:
    name: str
    type_str: str
    summary: str = ''
    enum_values: List[tuple] = field(default_factory=list)
    max_length: Optional[int] = None
    references: Optional[str] = None
    expandable: bool = False
    bitmask: bool = False
    introduced: Optional[str] = None
    obsolete: Optional[str] = None
    defaults: List[str] = field(default_factory=list)

    @property
    def base_type(self) -> str:
        return self.type_str.rstrip('?').replace('[]', '')

    @property
    def nullable(self) -> bool:
        return self.type_str.rstrip('[]').endswith('?')

    @property
    def is_array(self) -> bool:
        return '[]' in self.type_str

    @property
    def is_primitive(self) -> bool:
        return self.base_type in PRIMITIVES

    @property
    def is_input_wrapper(self) -> bool:
        return self.base_type.endswith('Input')

    @property
    def is_navigation(self) -> bool:
        """Expandable entity reference — omitted from schemas by convention."""
        return self.expandable or (not self.is_primitive and not self.is_input_wrapper)


def unwrap(lines: List[str], i: int) -> tuple:
    """Join lynx's 80-column continuations of an unbreakable token at line i.

    Only safe for URLs. lynx breaks prose at whitespace, so a wrapped prose line
    is normally shorter than 80 columns and an exactly-80 prose line (the
    property table header is one) has no continuation — joining those would
    swallow the following line.

    Returns (joined_text, next_index).
    """
    buf = lines[i]
    j = i
    while len(lines[j]) == LYNX_WRAP_COL and j + 1 < len(lines):
        j += 1
        buf += lines[j]
    return buf, j + 1


def _is_property_start(stripped: str) -> Optional[tuple]:
    """Return (name, type_str) if the line starts a property, else None."""
    if _TABLE_HEADER_RE.match(stripped):
        return None
    parts = stripped.split(None, 2)
    if len(parts) < 2:
        return None
    name, type_str = parts[0], parts[1]
    if name in _NON_FIELD_STARTS:
        return None
    if name == 'References' and len(parts) < 3:
        return None                      # annotation prose, not the property
    if not re.match(r'^[A-Z][A-Za-z0-9]*$', name):
        return None
    if not _TYPE_RE.match(type_str):
        return None
    return name, type_str


def section(content: str, start: str, end: str) -> Optional[str]:
    """Return the text between two headers, or None if either is absent."""
    m1 = re.search(rf'^{start}\s*$', content, re.MULTILINE)
    if not m1:
        return None
    m2 = re.search(rf'^{end}\s*$', content[m1.end():], re.MULTILINE)
    if not m2:
        return content[m1.end():]
    return content[m1.end():m1.end() + m2.start()]


def parse_properties(content: str) -> List[Property]:
    """Parse the Properties section into ordered Property records."""
    sec = section(content, 'Properties', 'Example')
    if sec is None:
        return []

    props: List[Property] = []
    current: Optional[Property] = None
    summary_parts: List[str] = []
    bullet_parts: List[str] = []

    def flush_bullet() -> None:
        if bullet_parts and current is not None:
            _apply_bullet(current, re.sub(r'\s+', ' ', ' '.join(bullet_parts)).strip())
        bullet_parts.clear()

    def flush_prop() -> None:
        flush_bullet()
        if current is not None:
            current.summary = re.sub(r'\s+', ' ', ' '.join(summary_parts)).strip()
            props.append(current)

    for line in sec.split('\n'):
        if not line.strip():
            flush_bullet()
            continue

        indent = len(line) - len(line.lstrip())
        stripped = line.strip()

        # Indent alone separates the two regions: properties and their prose sit
        # shallow, bullets and their continuations sit at 5+.
        if indent > _MAX_PROP_INDENT:
            if stripped.startswith('*'):
                flush_bullet()
                bullet_parts.append(stripped)
            elif bullet_parts:
                bullet_parts.append(stripped)
            continue

        flush_bullet()

        m = _INTRO_RE.match(stripped)
        if m:
            if current is not None:
                current.introduced = m.group(1)
            continue

        m = _REF_PROSE_RE.match(stripped)
        if m:
            if current is not None and current.references is None:
                current.references = m.group(1)
            continue

        if _REF_DANGLING_RE.match(stripped):
            continue

        start = _is_property_start(stripped)
        if start:
            flush_prop()
            name, type_str = start
            current = Property(name=name, type_str=type_str)
            parts = stripped.split(None, 2)
            summary_parts = [parts[2]] if len(parts) > 2 else []
        elif current is not None:
            summary_parts.append(stripped)

    flush_prop()
    return props


def _apply_bullet(prop: Property, bullet: str) -> None:
    m = _ENUM_RE.match(bullet)
    if m:
        prop.enum_values.append((m.group(1), int(m.group(2))))
        return
    m = _MAXLEN_RE.match(bullet)
    if m:
        prop.max_length = int(m.group(1))
        return
    m = _REFS_RE.match(bullet)
    if m:
        prop.references = m.group(1)
        return
    m = _OBSOLETE_RE.match(bullet)
    if m:
        prop.obsolete = f'Obsolete since version {m.group(1)}'
        if m.group(2):
            prop.obsolete += f' ({re.sub(r"\s+", " ", m.group(2)).strip()})'
        return
    if bullet.startswith('* Expandable'):
        prop.expandable = True
        return
    if bullet.startswith('* Bitmask'):
        prop.bitmask = True
        return
    prop.defaults.append(bullet.lstrip('* ').strip())


def compose_description(prop: Property, include_int64_note: bool = True) -> str:
    """Build a description string matching openapi.yaml's existing style."""
    bits: List[str] = []

    if include_int64_note and prop.base_type == 'Int64' and not prop.is_input_wrapper:
        bits.append('Int64.')

    if prop.summary:
        s = prop.summary.strip()
        if not s.endswith('.'):
            s += '.'
        bits.append(s)

    if prop.enum_values:
        vals = ', '.join(f'{n}({v})' for n, v in prop.enum_values)
        bits.append(('Bitmask. ' if prop.bitmask else '') + f'Values: {vals}.')

    if prop.max_length is not None:
        bits.append(f'Max length {prop.max_length}.')

    if prop.references:
        # The reference target may already carry the sentence period when lynx
        # rendered it as prose ("References FileLink.") rather than as a bullet.
        bits.append(f'References {prop.references.rstrip(".")}.')

    for d in prop.defaults:
        d = d.strip()
        if d and not d.endswith('.'):
            d += '.'
        bits.append(d)

    if prop.obsolete:
        bits.append(prop.obsolete + '.')

    if prop.introduced:
        bits.append(f'Introduced in version {prop.introduced}.')

    return ' '.join(b for b in bits if b).strip()


def _scalar_type_lines(prop: Property, indent: str) -> List[str]:
    base = prop.base_type
    if base == 'Int64':
        lines = [f'{indent}type: string']          # Int64 serialises as a JSON string
    elif base in ('Int32', 'Int16', 'Byte', 'Char'):
        lines = [f'{indent}type: integer', f'{indent}format: int32']
    elif base in ('Decimal', 'Double', 'Float'):
        lines = [f'{indent}type: number']
    elif base == 'Boolean':
        lines = [f'{indent}type: boolean']
    elif base in ('DateTimeOffset', 'DateTime'):
        lines = [f'{indent}type: string', f'{indent}format: date-time']
    elif base == 'Guid':
        lines = [f'{indent}type: string', f'{indent}format: uuid']
    else:                                           # String, TimeSpan
        lines = [f'{indent}type: string']
    return lines


def yaml_quote(text: str) -> str:
    """Render a description as a single-line YAML scalar, quoting when needed.

    Whitespace is collapsed first: a value read back from a folded block
    (`description: >`) carries newlines, and emitting those verbatim puts the
    closing quote on its own line. That still parses, but it breaks every
    subsequent line-based edit of that property.
    """
    text = re.sub(r'\s+', ' ', text).strip()
    if any(c in text for c in (':', '#', '{', '}', '[', ']', ',', '"', "'", '*', '&')):
        return '"' + text.replace('\\', '\\\\').replace('"', '\\"') + '"'
    return text


def property_yaml(prop: Property, components: Set[str], indent: int = 8) -> List[str]:
    """Render one Property as OpenAPI YAML lines.

    Returns [] for expandable navigation properties, which are omitted by convention.
    """
    if prop.is_navigation and prop.base_type not in components:
        return []

    pad = ' ' * indent
    inner = ' ' * (indent + 2)
    desc = compose_description(prop)
    out = [f'{pad}{prop.name}:']

    # Wrapper/entity types render as a $ref; a description forces an allOf wrapper
    # because $ref siblings are ignored in OpenAPI 3.0.
    if prop.base_type in components and not prop.is_primitive:
        ref = f"$ref: '#/components/schemas/{prop.base_type}'"
        if prop.is_array:
            out.append(f'{inner}type: array')
            if desc:
                out.append(f'{inner}description: {yaml_quote(desc)}')
            out.append(f'{inner}items:')
            out.append(f'{inner}  {ref}')
        elif desc:
            out.append(f'{inner}description: {yaml_quote(desc)}')
            out.append(f'{inner}allOf:')
            out.append(f'{inner}  - {ref}')
        else:
            out.append(f'{inner}{ref}')
        return out

    if prop.is_array:
        out.append(f'{inner}type: array')
        if desc:
            out.append(f'{inner}description: {yaml_quote(desc)}')
        out.append(f'{inner}items:')
        out.extend(_scalar_type_lines(prop, inner + '  '))
        return out

    out.extend(_scalar_type_lines(prop, inner))
    if prop.nullable:
        out.append(f'{inner}nullable: true')
    if desc:
        out.append(f'{inner}description: {yaml_quote(desc)}')
    return out
