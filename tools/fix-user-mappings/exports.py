"""Export entries of fix-user-mappings (HAI-1349): which columns of which records held a site user or provider.

Reads the site's export files (patient, person, user, provider, relationship JSON) and lists every
(table, record key, column) whose value is a wanted site user or provider, with the paired audit date (for a
provider column, the record's dateCreated) in server-local time. The layout follows what
src/services/exporterService.js writes. No database access.
"""
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple
from zoneinfo import ZoneInfo

MAPPED_DIR = 'mapped_to_existing'
USER_ENTRY_COLUMNS = {'creator', 'changed_by'}  # Entry columns holding a user; the others hold a provider
VOIDED_RECORDS_KEY = 'voidedRecordsForDispenses'  # src/services/voidedDispenseOrders.js

_ISO = re.compile(r'^(\d{4})-(\d{2})-(\d{2})(?:T(\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:?\d{2})?)?$')


@dataclass(frozen=True)
class Entry:
    table: str
    key: Tuple[str, ...]
    column: str
    site_value: str
    date: Optional[str]


def to_server_local(iso: str, tz: ZoneInfo) -> str:
    """Converts an exported ISO date to server-local 'YYYY-MM-DD HH:MM:SS'.

    Values with an offset or Z are converted to the server time zone (DST-aware). Values without one (bare
    dates, and the exporter's stripped midnight / second-before-midnight times) are already server wall-clock.
    """
    m = _ISO.match(iso)
    if not m:
        raise ValueError('unrecognized date format')
    y, mo, d, h, mi, s, _frac, off = m.groups()
    local = datetime(int(y), int(mo), int(d), int(h or 0), int(mi or 0), int(s or 0))
    if off is not None:
        if off == 'Z':
            minutes = 0
        else:
            digits = off[1:].replace(':', '')
            minutes = (1 if off[0] == '+' else -1) * (int(digits[:2]) * 60 + int(digits[2:]))
        aware = local.replace(tzinfo=timezone(timedelta(minutes=minutes)))
        local = aware.astimezone(tz).replace(tzinfo=None)
    return local.strftime('%Y-%m-%d %H:%M:%S')


# A node: table, key kind, user columns [(column, json field, date field)], provider columns
# [(column, json field)], and children {json field: node} (a child value is a record or a list of records).
def _node(table, key='uuid', users=(('creator', 'creator', 'dateCreated'),
                                    ('changed_by', 'changedBy', 'dateChanged')),
          providers=(), children=None):
    return {'table': table, 'key': key, 'users': list(users), 'providers': list(providers),
            'children': children if children is not None else {}}


CREATOR_ONLY = (('creator', 'creator', 'dateCreated'),)

_OBS = _node('obs', users=CREATOR_ONLY)
_OBS['children']['groupMembers'] = _OBS
_ORDER = _node('orders', users=CREATOR_ONLY, providers=(('orderer', 'orderer'),))
_PERSON = _node('person', children={
    'names': _node('person_name'),
    'addresses': _node('person_address', key='address'),
    'attributes': _node('person_attribute')})
_ENCOUNTER = _node('encounter', children={
    'encounterProviders': _node('encounter_provider', key='encounter_provider',
                                providers=(('provider_id', 'provider'),)),
    'obs': _OBS})
_VOIDED = _node(None, children={'encounters': _ENCOUNTER, 'drugOrders': _ORDER,
                                'voidedPreviousOrders': _ORDER})

# Root node per export file suffix; the patient file root is the file's JSON object itself (table None)
EXPORT_LAYOUT: Dict[str, Dict[str, Any]] = {
    '_patient.json': _node(None, children={
        'patient': _node('patient', key='patient', children={
            'identifiers': _node('patient_identifier'), 'person': _PERSON}),
        'visits': _node('visit', children={'attributes': _node('visit_attribute')}),
        'encounters': _ENCOUNTER,
        'obs': _OBS,
        'testOrders': _ORDER,
        'drugOrders': _ORDER,
        'medicationDispenses': _node('medication_dispense', providers=(('dispenser', 'dispenser'),)),
        'programEnrollments': _node('patient_program', children={'states': _node('patient_state')}),
        'allergies': _node('allergy'),
        VOIDED_RECORDS_KEY: _VOIDED}),
    '_person.json': _PERSON,
    '_user.json': _node('users', users=CREATOR_ONLY, children={'person': _PERSON}),
    '_provider.json': _node('provider', children={'person': _PERSON}),
    '_relationship.json': _node('relationship'),
}


def layout_columns() -> Set[Tuple[str, str]]:
    """Every (table, column) an export can name a user or provider in (EXPORT_LAYOUT's user and provider
    columns)."""
    found: Set[Tuple[str, str]] = set()
    seen: Set[int] = set()

    def walk(node):
        if id(node) in seen:
            return
        seen.add(id(node))
        if node['table']:
            found.update((node['table'], c[0]) for c in node['users'] + node['providers'])
        for child in node['children'].values():
            walk(child)

    for root in EXPORT_LAYOUT.values():
        walk(root)
    return found


def _uuid_of(value) -> Optional[str]:
    """The uuid in a REST reference ({'uuid': ...}) or a plain uuid string."""
    if isinstance(value, dict):
        value = value.get('uuid')
    return value if isinstance(value, str) else None


def _key(node, rec, ctx, tz) -> Optional[Tuple[str, ...]]:
    kind = node['key']
    if kind == 'uuid':
        u = rec.get('uuid')
        return (u,) if isinstance(u, str) else None
    if kind == 'patient':
        u = _uuid_of(rec.get('person')) or rec.get('uuid')
        return ('person', u) if isinstance(u, str) else None
    if kind == 'address':
        created = rec.get('dateCreated')
        if not ctx.get('person') or not isinstance(created, str):
            return None
        return ('person', ctx['person'], to_server_local(created, tz))
    if kind == 'encounter_provider':
        if not ctx.get('encounter'):
            return None
        return ('encounter', ctx['encounter'], _uuid_of(rec.get('provider')) or '',
                _uuid_of(rec.get('encounterRole')) or '')
    return None


def _local_date(rec, field, tz) -> Optional[str]:
    value = rec.get(field)
    return to_server_local(value, tz) if isinstance(value, str) else None


def _walk(node, rec, ctx, users, providers, tz, out):
    if not isinstance(rec, dict):
        return
    ctx = dict(ctx)
    if node['table'] in ('person', 'patient'):
        ctx['person'] = (_uuid_of(rec.get('person')) or rec.get('uuid')) if node['table'] == 'patient' \
            else rec.get('uuid')
    if node['table'] == 'encounter':
        ctx['encounter'] = rec.get('uuid')
    if node['table']:
        key = _key(node, rec, ctx, tz)
        if key is not None:
            # The importer sends the person's creator/dates on the patient too (importerService.js), so the
            # patient row may carry either pair; both are candidates (the later SQL matches value and date)
            sources = [rec, rec.get('person') or {}] if node['table'] == 'patient' else [rec]
            for column, field, date_field in node['users']:
                for src in sources:
                    u = _uuid_of(src.get(field))
                    if u in users:
                        out.append(Entry(node['table'], key, column, u, _local_date(src, date_field, tz)))
            for column, field in node['providers']:
                u = _uuid_of(rec.get(field))
                if u in providers:
                    # dated by the record's creation: tells an encounter provider from a later one with the same key
                    out.append(Entry(node['table'], key, column, u, _local_date(rec, 'dateCreated', tz)))
    for field, child in node['children'].items():
        value = rec.get(field)
        for item in (value if isinstance(value, list) else [value]):
            _walk(child, item, ctx, users, providers, tz, out)


def _files(export_dirs: List[Path]):
    for d in export_dirs:
        for path in sorted(Path(d).rglob('*.json')):
            yield path


def collect_entries(export_dirs: List[Path], wanted_users: Set[str], wanted_providers: Set[str],
                    tz: ZoneInfo) -> List[Entry]:
    """Entries whose site value is a wanted user (creator/changed_by) or provider; skips mapped_to_existing/."""
    out: List[Entry] = []
    for path in _files(export_dirs):
        if MAPPED_DIR in path.parts:
            continue
        suffix = next((s for s in EXPORT_LAYOUT if path.name.endswith(s)), None)
        if suffix is None:
            continue
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
        _walk(EXPORT_LAYOUT[suffix], data, {}, wanted_users, wanted_providers, tz, out)
    return list(dict.fromkeys(out))  # drop repeats, keep order


@lru_cache(maxsize=None)
def mapped_index(export_dirs: Tuple[Path, ...]) -> Dict[str, Path]:
    """File name -> path of every file under a mapped_to_existing/ directory of the export dirs (first dir wins),
    built once per set of export dirs (one walk of the tree instead of one per row or group)."""
    index: Dict[str, Path] = {}
    for d in export_dirs:
        for mapped in sorted(Path(d).rglob(MAPPED_DIR)):
            if mapped.is_dir():
                for path in sorted(mapped.iterdir()):
                    index.setdefault(path.name, path)
    return index


def mapped_file(export_dirs: List[Path], name: str) -> Optional[Path]:
    """The mapped_to_existing/<name> file (e.g. '<site user uuid>_user.json'), if any export dir has one."""
    return mapped_index(tuple(Path(d) for d in export_dirs)).get(name)


def site_user_file(export_dirs: List[Path], site_user_uuid: str) -> Optional[Path]:
    """The mapped_to_existing/<uuid>_user.json file for a site user, if any export dir has one."""
    return mapped_file(export_dirs, '%s_user.json' % site_user_uuid)


def pick_entries(entries: Iterable[Entry], users: Set[str], providers: Set[str]) -> List[Entry]:
    """The entries whose site value is one of `users` (user columns) or `providers` (provider columns): what one
    row's moves load (actions._row_entries) and what tools/check-user-mappings counts as its export records."""
    return [e for e in entries
            if e.site_value in (users if e.column in USER_ENTRY_COLUMNS else providers)]
