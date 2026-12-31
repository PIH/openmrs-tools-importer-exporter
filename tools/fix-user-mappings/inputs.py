"""Input layer of fix-user-mappings (HAI-1349): settings file, reviewed CSVs, offline checks, grouping.

No database access. Only the columns listed in ROW_COLUMNS are read from the reviewed CSVs.
"""
import configparser
import csv
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

ROW_COLUMNS = ['username', 'case', 'new_username', 'reuse_account_uuid', 'same_person_as',
               'central_user_uuid', 'central_provider_uuid', 'site_user_uuid',
               'site_person_uuid', 'site_provider_uuid']
ID_COLUMNS = ['reuse_account_uuid', 'central_user_uuid', 'central_provider_uuid',
              'site_user_uuid', 'site_person_uuid', 'site_provider_uuid']
REQUIRED_IDS = {'central_user_uuid', 'central_provider_uuid', 'site_user_uuid',
                'site_person_uuid', 'site_provider_uuid'}  # needed on every case 1 and 2 row
# case retire: X and the site user and person; the provider uuids only if the site person had a provider
RETIRE_REQUIRED_IDS = {'central_user_uuid', 'site_user_uuid', 'site_person_uuid'}
CASES = ('1', '2', 'retire', 'manual')
PLANNED_CASES = ('1', '2', 'retire')   # grouped and planned; manual rows are only counted
RETIRE_NO_ACCOUNT = 'retire creates no account; leave new_username and reuse_account_uuid empty'
SITE_KEYS = {'csv', 'exports', 'merge_time', 'facility', 'retired_log', 'user_mappings', 'provider_mappings'}
# provider_mappings: each row's other site providers mapped onto its Central provider are moved too
# (checks.provider_set_problems)
REQUIRED_SITE_KEYS = ['csv', 'exports', 'merge_time', 'facility', 'provider_mappings', 'retired_log']
GENERAL_KEYS = {'server_timezone', 'acting_user', 'merges'}


@dataclass
class Site:
    name: str
    csv: Path
    exports: List[Path]
    merge_time: datetime  # UTC, aware
    facility: str
    retired_log: Optional[Path]
    user_mappings: Optional[Path] = None      # the merge's user_mappings.csv (migration step 08)
    provider_mappings: Optional[Path] = None  # the merge's provider_mappings.csv (step 08; required in the settings)


@dataclass
class Settings:
    sites: Dict[str, Site]  # ordered by merge_time
    server_timezone: ZoneInfo
    acting_user: str
    # [general] merges: every merge into ZL Central, in merge order (lowercase), including merges with no section;
    # needed for case 2 (checks.later_site_problems)
    merges: List[str] = field(default_factory=list)


@dataclass
class Row:
    site: str
    username: str
    case: str  # '1', '2', 'retire' or 'manual' (anything else is reported by offline_problems)
    new_username: str
    reuse_account_uuid: str
    same_person_as: str
    central_user_uuid: str
    central_provider_uuid: str
    site_user_uuid: str
    site_person_uuid: str
    site_provider_uuid: str
    # the row's other site providers that its site's provider_mappings map onto central_provider_uuid, all of the
    # site person (set by checks.provider_set_problems; None until then, and for manual rows)
    other_providers: Optional[Tuple[str, ...]] = None


@dataclass
class Group:
    central_user_uuid: str
    rows: List[Row]  # merge order
    owner: Row  # earliest-merge row: its account is the one created or reused


def load_settings(path: Path) -> Settings:
    """Read the INI settings file; relative paths resolve against its directory."""
    path = Path(path)
    cp = configparser.ConfigParser(interpolation=None)
    if not cp.read(path, encoding='utf-8'):
        sys.exit('cannot read settings file %s' % path)
    base = path.parent
    general = cp['general'] if cp.has_section('general') else {}
    unknown = set(general) - GENERAL_KEYS
    if unknown:
        sys.exit('%s: [general] has unknown key(s): %s' % (path, ', '.join(sorted(unknown))))
    zone_name = general.get('server_timezone', 'America/New_York').strip()
    try:
        server_timezone = ZoneInfo(zone_name)
    except Exception:  # unknown zone, bad key, or no tz database
        sys.exit('%s: unknown server_timezone %r' % (path, zone_name))
    acting_user = general.get('acting_user', 'admin').strip()
    sites = []
    for name in cp.sections():
        if name == 'general':
            continue
        sec = cp[name]
        unknown = set(sec) - SITE_KEYS
        if unknown:
            sys.exit('%s: section [%s] has unknown key(s): %s' % (path, name, ', '.join(sorted(unknown))))
        for key in REQUIRED_SITE_KEYS:
            if not sec.get(key, '').strip():
                sys.exit('%s: section [%s] is missing %s' % (path, name, key))
        merge_time = datetime.strptime(sec['merge_time'].strip(), '%Y-%m-%dT%H:%MZ').replace(tzinfo=timezone.utc)
        retired = sec.get('retired_log', '').strip()
        mappings = sec.get('user_mappings', '').strip()
        provider_mappings = sec.get('provider_mappings', '').strip()
        sites.append(Site(
            name=name.strip().lower(),
            csv=base / sec['csv'].strip(),
            exports=[base / e.strip() for e in sec['exports'].split(',') if e.strip()],
            merge_time=merge_time,
            facility=sec['facility'].strip(),
            retired_log=None if retired.lower() == 'none' else base / retired,
            user_mappings=base / mappings if mappings else None,
            provider_mappings=base / provider_mappings if provider_mappings else None))
    sites.sort(key=lambda s: s.merge_time)
    merges = [m.strip().lower() for m in general.get('merges', '').split(',') if m.strip()]
    if merges and [m for m in merges if m in {s.name for s in sites}] != [s.name for s in sites]:
        sys.exit('%s: [general] merges must list every site section, in merge order' % path)
    return Settings({s.name: s for s in sites}, server_timezone, acting_user, merges)


def load_mapping_file(path: Path) -> List[Tuple[str, str]]:
    """(source uuid, target uuid), lowercase, from an importer mapping file ('<source-uuid> <label>,<target-uuid>'),
    read as tools/check-user-mappings and the importer's loadMappingFile do: the first word before and after
    the first comma; blank, '#' and comma-less lines are skipped."""
    pairs = []
    with open(path, encoding='utf-8-sig') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#') or ',' not in line:
                continue
            key, value = [part.strip() for part in line.split(',', 2)[:2]]
            if key and value:
                pairs.append((key.split(' ', 1)[0].lower(), value.split(' ')[0].lower()))
    return pairs


def _norm_case(value: str) -> str:
    v = value.strip().lower()
    return {'1.0': '1', '2.0': '2'}.get(v, v)


def load_rows(site: Site) -> List[Row]:
    """Read a site's reviewed CSV (Excel CSV UTF-8 is fine); blank rows are skipped."""
    with open(site.csv, encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        headers = {(h or '').strip(): h for h in (reader.fieldnames or [])}
        for col in ROW_COLUMNS:
            if col not in headers:
                sys.exit('%s: missing column %s' % (site.csv, col))
        rows = []
        for raw in reader:
            if not any((v or '').strip() for v in raw.values() if not isinstance(v, list)):
                continue
            get = lambda col: (raw.get(headers[col]) or '').strip()
            rows.append(Row(
                site=site.name,
                username=get('username'),
                case=_norm_case(get('case')),
                new_username=get('new_username'),
                reuse_account_uuid=get('reuse_account_uuid').lower(),
                same_person_as=get('same_person_as').lower(),
                central_user_uuid=get('central_user_uuid').lower(),
                central_provider_uuid=get('central_provider_uuid').lower(),
                site_user_uuid=get('site_user_uuid').lower(),
                site_person_uuid=get('site_person_uuid').lower(),
                site_provider_uuid=get('site_provider_uuid').lower()))
    return rows


def offline_problems(rows: List[Row], settings: Settings) -> List[str]:
    """Problems found without a database, as '<site> <username>: <reason>'."""
    problems = []

    def add(r, reason):
        problems.append('%s %s: %s' % (r.site, r.username, reason))

    central_users = {r.central_user_uuid for r in rows if r.central_user_uuid}
    for r in rows:
        if not r.case:
            add(r, 'case is empty')
        elif r.case not in CASES:
            add(r, 'case must be 1, 2, retire or manual')
        required = REQUIRED_IDS if r.case in ('1', '2') else RETIRE_REQUIRED_IDS if r.case == 'retire' else set()
        for col in ID_COLUMNS:
            v = getattr(r, col)
            if not v and col in required:
                add(r, '%s is empty' % col)
            if v and not re.fullmatch(r'[0-9a-fA-F-]{36}', v):
                add(r, '%s is not a uuid' % col)
        if r.case == 'retire' and (r.new_username or r.reuse_account_uuid):
            add(r, RETIRE_NO_ACCOUNT)
        elif r.reuse_account_uuid and r.case != '1':
            add(r, 'reuse only for case 1')
        if r.reuse_account_uuid and r.reuse_account_uuid in central_users:
            # the fix may retire and wipe X: the account meant for the site person would lose its login
            add(r, 'reuse_account_uuid is a ZL Central account of a CSV row (X); check the uuid')
        if r.case == '1' and not r.new_username and not r.reuse_account_uuid:
            add(r, 'new_username is empty (case 1 without reuse_account_uuid)')
        if r.same_person_as == r.site:
            add(r, "same_person_as names the row's own site")
        elif r.same_person_as:
            others = [o for o in rows if o.site == r.same_person_as and o is not r
                      and o.central_user_uuid == r.central_user_uuid]
            if not others:
                add(r, 'same_person_as %s has no row for the same ZL Central account' % r.same_person_as)

    # one person (a same_person_as group) has one case and one row per site; unlinked groups on one ZL Central
    # account may differ (at most one case 2 group per account: checks.case2_group_problems)
    groups = build_groups([r for r in rows if r.central_user_uuid], settings)
    for g in groups:
        if len({r.case for r in g.rows}) > 1:
            add(g.rows[0], 'rows linked by same_person_as must have the same case (also in %s)'
                % ', '.join(sorted({r.site for r in g.rows[1:]})))
        sites = [r.site for r in g.rows]
        for r in g.rows:
            if sites.count(r.site) > 1:
                add(r, 'rows linked by same_person_as include two rows of %s' % r.site)

    # one login per person: a case 1 new_username on rows of two groups (two people), letter case ignored
    group_of = {id(r): ('group', i) for i, g in enumerate(groups) for r in g.rows}
    person = lambda r: group_of.get(id(r), ('row', id(r)))
    by_name = defaultdict(list)
    for r in rows:
        if r.case == '1' and r.new_username:
            by_name[r.new_username.lower()].append(r)
    for same in by_name.values():
        for r in same:
            others = sorted({o.site for o in same if person(o) != person(r)})
            if others:
                add(r, 'new_username is also on another row (%s)' % ', '.join(others))
    return problems


def build_groups(rows: List[Row], settings: Settings) -> List[Group]:
    """Group case 1, 2 and retire rows by ZL Central account, joined by same_person_as; manual rows are left out.

    Rows of one account that are not linked stay in separate groups (different people), applied in
    merge order.
    """
    order = {name: i for i, name in enumerate(settings.sites)}
    usable = sorted((r for r in rows if r.case in PLANNED_CASES), key=lambda r: order.get(r.site, len(order)))
    parent = list(range(len(usable)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, r in enumerate(usable):
        if not r.same_person_as:
            continue
        for j, o in enumerate(usable):
            if o.site == r.same_person_as and o.central_user_uuid == r.central_user_uuid:
                parent[find(i)] = find(j)
    members = defaultdict(list)
    for i, r in enumerate(usable):
        members[find(i)].append(r)
    groups = [Group(rs[0].central_user_uuid, rs, rs[0]) for rs in members.values()]
    groups.sort(key=lambda g: order.get(g.owner.site, len(order)))
    return groups


def select_site(groups: List[Group], site: Optional[str]) -> List[Tuple[Group, List[Row]]]:
    """The groups with a row of `site`, each with only that site's rows (all rows if site is None)."""
    if site is None:
        return [(g, list(g.rows)) for g in groups]
    result = []
    for g in groups:
        mine = [r for r in g.rows if r.site == site]
        if mine:
            result.append((g, mine))
    return result
