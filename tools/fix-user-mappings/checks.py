"""Database pre-checks of fix-user-mappings (HAI-1349) and the per-group target state the planner uses.

One batched query per kind of fact (`WHERE ... IN (...)`), never one per row. Problems are
'<site> <username>: <reason>' with the row's own CSV username and no other values.
Values from the CSVs are checked for shape (uuid, username characters) before they reach SQL.
"""
import csv
import difflib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

from db import Mysql, tagged
from exports import mapped_file, site_user_file
from inputs import PLANNED_CASES, Group, Row, Settings, load_mapping_file, select_site

UUID_RE = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
NAME_RE = re.compile(r'[A-Za-z0-9._@-]+')


@dataclass
class TargetState:
    """What the target database holds for one group.

    existing_new_account_id: the owner's new account from an earlier run (cases 1 and 2 create it with the
    site uuids), accepted only if its person uuid is site_person_uuid, the site provider (if any) belongs to
    that person and the row is not a reuse row.
    swap_done (case 2): X (the Central account) is already renamed to '<name>-central' (X's username ends
    with '-central') and the new account exists. x_username is X's current username.
    reuse_user_id / reuse_provider_id: the reuse account and the provider of its person, if any.
    retired_before_merge: X is in the retired_log of one of the group's own sites (that merge reactivated it for
    this person). Case 1 then retires X again; case 2's swap retires X instead of resetting it. For case 2, X in
    any other site's log is refused (reactivated_problems). Case retire needs it for each of its rows' own sites
    (retire_problems).
    logged_in_since_merge: X's lastLoginTimestamp is after the owner row's merge time (case 2 needs it; retire is
    refused with it).
    """
    central_user_id: int
    central_person_id: int
    central_provider_id: Optional[int]
    retired_before_merge: bool
    logged_in_since_merge: bool
    existing_new_account_id: Optional[int]
    swap_done: bool
    x_username: str = ''
    reuse_user_id: Optional[int] = None
    reuse_provider_id: Optional[int] = None


def _q(value: str) -> str:
    """A SQL string literal (single quotes doubled; callers only pass validated values)."""
    return "'" + value.replace("'", "''") + "'"


def _valid_uuids(values: Iterable[str]) -> List[str]:
    return sorted({v for v in values if v and UUID_RE.fullmatch(v)})


def _in(values: List[str]) -> str:
    return ', '.join(_q(v) for v in values) if values else "''"


@dataclass
class _User:
    user_id: int
    person_id: int
    username: str
    person_uuid: str
    no_password: bool = False   # password or salt is NULL (wiped)


@dataclass
class _Facts:
    users: Dict[str, _User]                      # uuid (lower) -> account
    providers: Dict[str, Tuple[int, int]]        # uuid (lower) -> (provider_id, person_id)
    persons: Set[str]                            # person uuids found
    names: Dict[str, List[str]]                  # lower(username) -> user uuids holding it
    acting_found: bool
    logins: Dict[int, int]                       # user_id -> lastLoginTimestamp (epoch ms)
    person_provider: Dict[int, int]              # person_id -> a provider_id (reuse accounts)
    max_user_id: int


SIMILAR_USERNAME = 0.6  # reuse sanity check: lowest username similarity accepted


def username_similarity(a: str, b: str) -> float:
    """How alike two usernames are, 0..1: letters and digits only, letter case ignored; 1.0 when one contains the
    other (e.g. 'rjeanty' and 'rjeanty2'), else difflib's ratio ('rjeanty' / 'rojeanty' = 0.93)."""
    x = ''.join(c for c in a.lower() if c.isalnum())
    y = ''.join(c for c in b.lower() if c.isalnum())
    if not x or not y:
        return 0.0
    if x in y or y in x:
        return 1.0
    return difflib.SequenceMatcher(None, x, y).ratio()


def _name_ok(v: str) -> bool:
    return bool(NAME_RE.fullmatch(v))


def _fetch(groups: List[Group], settings: Settings, db: Mysql) -> _Facts:
    rows = [r for g in groups for r in g.rows]
    user_uuids = _valid_uuids({r.central_user_uuid for r in rows} | {r.site_user_uuid for r in rows}
                              | {r.reuse_account_uuid for r in rows})
    provider_uuids = _valid_uuids({r.central_provider_uuid for r in rows} | {r.site_provider_uuid for r in rows})
    names = set()
    for r in rows:
        if r.new_username and _name_ok(r.new_username):
            names.add(r.new_username.lower())
        if r.case == '2' and _name_ok(r.username):
            names.add(('%s-central' % r.username).lower())
    acting = settings.acting_user if _name_ok(settings.acting_user) else ''
    reuse = _valid_uuids({r.reuse_account_uuid for r in rows})
    out = db.run(
        "select 'u', u.uuid, u.user_id, u.person_id, u.username, p.uuid, "
        "(u.password is null or u.salt is null) from users u "
        "left join person p on p.person_id = u.person_id where u.uuid in (%s);"
        "select 'p', uuid, provider_id, person_id from provider where uuid in (%s);"
        "select 'pe', uuid from person where uuid in (%s);"
        "select 'n', lower(username), uuid from users where lower(username) in (%s);"
        "select 'a', user_id from users where username = %s;"
        "select 'l', user_id, property_value from user_property where property = 'lastLoginTimestamp' "
        "and user_id in (select user_id from users where uuid in (%s));"
        "select 'rp', person_id, provider_id from provider where person_id in "
        "(select person_id from users where uuid in (%s)) order by retired desc, provider_id desc;"
        "select 'm', ifnull(max(user_id), 0) from users;"
        % (_in(user_uuids), _in(provider_uuids), _in(_valid_uuids(r.site_person_uuid for r in rows)),
           _in(sorted(names)), _q(acting), _in(_valid_uuids(r.central_user_uuid for r in rows)), _in(reuse)))
    by_name: Dict[str, List[str]] = {}
    for name, uuid in tagged(out, 'n'):
        by_name.setdefault(name.lower(), []).append(uuid.lower())
    logins = {}
    for uid, val in tagged(out, 'l'):
        try:
            logins[int(uid)] = int(val)
        except (TypeError, ValueError):
            pass
    return _Facts(
        users={u.lower(): _User(int(i), int(p) if p is not None else 0, n, (pu or '').lower(), nopw == '1')
               for u, i, p, n, pu, nopw in tagged(out, 'u')},
        providers={u.lower(): (int(i), int(p) if p is not None else 0) for u, i, p in tagged(out, 'p')},
        persons={u.lower() for (u,) in tagged(out, 'pe')},
        names=by_name,
        acting_found=bool(acting) and bool(tagged(out, 'a')),
        logins=logins,
        # the last row per person wins: its non-retired provider with the lowest id, as reuse_account_sql picks
        person_provider={int(p): int(i) for p, i in tagged(out, 'rp')},
        max_user_id=int(tagged(out, 'm')[0][0]))


def _retired_logs(settings: Settings, sites: Iterable[str]) -> Tuple[Dict[str, Set[str]], List[str]]:
    """target_uuid values of each site's retired-on-target log, and problems for a configured log that
    is missing or lacks the target_uuid column. A site without retired_log has an empty set."""
    found, problems = {}, []
    for name in sorted(set(sites)):
        path = settings.sites[name].retired_log
        found[name] = set()
        if path is None:
            continue
        if not path.is_file():
            problems.append('%s: retired_log not found' % name)
            continue
        with open(path, encoding='utf-8-sig', newline='') as f:
            reader = csv.DictReader(f)
            if 'target_uuid' not in (reader.fieldnames or []):
                problems.append('%s: retired_log has no target_uuid column' % name)
                continue
            found[name] = {(rec.get('target_uuid') or '').strip().lower() for rec in reader}
    return found, problems


def _own_account(o: Row, f: _Facts) -> Optional[_User]:
    """The owner's new account from an earlier run, or None. It must carry the site user uuid on the
    site person, the site provider (if any) must belong to that person, and the row must not be a reuse row."""
    acc = f.users.get(o.site_user_uuid)
    if acc is None or o.reuse_account_uuid or acc.person_uuid != o.site_person_uuid:
        return None
    if o.site_provider_uuid:
        prov = f.providers.get(o.site_provider_uuid)
        if prov is not None and prov[1] != acc.person_id:
            return None
    return acc


def _swap_done(o: Row, f: _Facts) -> bool:
    """Case 2: X's username already ends with '-central' and the new account exists."""
    x = f.users.get(o.central_user_uuid)
    return (o.case == '2' and x is not None and x.username.lower().endswith('-central')
            and _own_account(o, f) is not None)


def _logged_in_since_merge(o: Row, x: _User, f: _Facts, settings: Settings) -> bool:
    """X's last login (user_property lastLoginTimestamp, epoch ms) is after the merge of the owner row's site."""
    login = f.logins.get(x.user_id)
    return login is not None and login > int(settings.sites[o.site].merge_time.timestamp() * 1000)


def load_state(groups: List[Group], settings: Settings, db: Mysql) -> Tuple[Dict[str, TargetState], int]:
    """TargetState per group, keyed by the owner row's site_user_uuid (lowercase); groups whose Central
    user is missing are left out. Also the current MAX(user_id): new accounts get luhn_system_id(max + 1),
    max + 2, ... in plan order."""
    f = _fetch(groups, settings, db)
    retired, _ = _retired_logs(settings, settings.sites)
    states = {}
    for g in groups:
        o = g.owner
        x = f.users.get(o.central_user_uuid)
        if x is None:
            continue
        prov = f.providers.get(o.central_provider_uuid)
        new = _own_account(o, f)
        reuse = f.users.get(o.reuse_account_uuid) if o.reuse_account_uuid else None
        states[o.site_user_uuid] = TargetState(
            central_user_id=x.user_id, central_person_id=x.person_id,
            central_provider_id=prov[0] if prov else None,
            retired_before_merge=any(o.central_user_uuid in retired.get(s, ()) for s in {r.site for r in g.rows}),
            logged_in_since_merge=_logged_in_since_merge(o, x, f, settings),
            existing_new_account_id=new.user_id if new else None,
            swap_done=_swap_done(o, f),
            x_username=x.username,
            reuse_user_id=reuse.user_id if reuse else None,
            reuse_provider_id=f.person_provider.get(reuse.person_id) if reuse else None)
    return states, f.max_user_id


def _export_person(path: Path) -> Optional[str]:
    """person.uuid of a site user's export file; None when it cannot be read or has no person."""
    try:
        person = json.loads(path.read_text(encoding='utf-8')).get('person')
    except (OSError, ValueError):
        return None
    if not isinstance(person, dict):
        return None
    return str(person.get('uuid') or '').lower() or None


OTHER_PROVIDER_MAPPED = ('another site provider is mapped onto the same Central provider; mark manual or fix the '
                         'mapping')
PROVIDER_NOT_MAPPED = ('provider_mappings does not map site_provider_uuid onto central_provider_uuid; check both '
                       'uuids in the CSV')
RETIRE_PROVIDER_MISSING = ('the site person has a provider in provider_mappings; fill site_provider_uuid / '
                           'central_provider_uuid')


def provider_set_problems(rows: List[Row], settings: Settings, site: Optional[str] = None) -> List[str]:
    """Find each case 1 / 2 / retire row's other site providers (Row.other_providers) and the rows that cannot run.

    Step 08 mapped every provider of a site person onto the target provider, so a site person with two providers
    has both imported onto P. For each row, every provider its own site's provider_mappings maps onto
    central_provider_uuid, besides site_provider_uuid, is either the site_provider_uuid of another CSV row of the
    site (any case; that row decides about it), or of the row's own site person (its mapped_to_existing
    _provider.json says so; it joins the row's provider set and its records move like site_provider_uuid's), or
    else (another person, or no _provider.json) a problem for the row. `rows`: every CSV row (manual rows too);
    with `site`, only that site's problems are returned (every row's set is still found). A site whose
    provider_mappings file is missing is one problem '<site>: provider_mappings not found'. A retire row without
    site_provider_uuid is a problem (RETIRE_PROVIDER_MISSING) when any provider of its site's provider_mappings has
    a _provider.json of the row's site person: its records would be missed by the "no export records" refusal."""
    problems: List[str] = []
    site_providers: Dict[str, Set[str]] = {}
    for r in rows:
        if r.site_provider_uuid:
            site_providers.setdefault(r.site, set()).add(r.site_provider_uuid)
    maps: Dict[str, Optional[List[Tuple[str, str]]]] = {}
    for r in rows:
        if r.case not in PLANNED_CASES or r.site not in settings.sites:
            continue
        r.other_providers = ()
        s = settings.sites[r.site]
        if r.site not in maps:
            path = s.provider_mappings
            maps[r.site] = load_mapping_file(path) if path is not None and path.is_file() else None
            if maps[r.site] is None and site in (None, r.site):
                problems.append('%s: provider_mappings not found' % r.site)
        if maps[r.site] is None:
            continue
        if r.case == 'retire' and not r.site_provider_uuid:
            for prov in sorted({src for src, _ in maps[r.site]}):
                path = mapped_file(s.exports, '%s_provider.json' % prov)
                if path is not None and _export_person(path) == r.site_person_uuid:
                    if site in (None, r.site):
                        problems.append('%s %s: %s' % (r.site, r.username, RETIRE_PROVIDER_MISSING))
                    break
        mapped = sorted({src for src, tgt in maps[r.site] if tgt == r.central_provider_uuid})
        if r.site_provider_uuid and r.site_provider_uuid not in mapped:
            if site in (None, r.site):
                problems.append('%s %s: %s' % (r.site, r.username, PROVIDER_NOT_MAPPED))
            continue
        mine = []
        for prov in mapped:
            if prov == r.site_provider_uuid or prov in site_providers.get(r.site, ()):
                continue
            path = mapped_file(s.exports, '%s_provider.json' % prov)
            if path is not None and _export_person(path) == r.site_person_uuid:
                mine.append(prov)
            elif site in (None, r.site):
                p = '%s %s: %s' % (r.site, r.username, OTHER_PROVIDER_MAPPED)
                if p not in problems:
                    problems.append(p)
        r.other_providers = tuple(mine)
    return problems


def row_providers(row: Row) -> Set[str]:
    """The row's provider set: site_provider_uuid (if any: a retire row may have none) and its other_providers
    (ValueError if they were not looked up with provider_set_problems)."""
    if row.other_providers is None:
        raise ValueError('%s %s: the site providers mapped onto the Central provider were not looked up'
                         % (row.site, row.username))
    return {p for p in (row.site_provider_uuid,) + tuple(row.other_providers) if p}


def later_site_problems(groups: List[Group], settings: Settings, site: Optional[str] = None) -> List[str]:
    """Case 2 rows missing what their since-merge moves need from each site merged later: [general] merges
    (with the row's site in it, and a section for every merge listed after it), and each later site's
    user_mappings and provider_mappings files and its export directories (the records it imported under X / P
    are left alone, see actions.later_site_entries). With `site`, only that site's rows are checked."""
    problems: List[str] = []

    def add(r, reason):
        p = '%s %s: %s' % (r.site, r.username, reason)
        if p not in problems:
            problems.append(p)

    for g, rows in select_site(groups, site):
        for r in rows:
            if r.case != '2':
                continue
            if not settings.merges:
                add(r, 'case 2 needs [general] merges (every merge into ZL Central, in order)')
            elif r.site not in settings.merges:
                add(r, 'case 2 needs %s in [general] merges' % r.site)
            else:
                for m in settings.merges[settings.merges.index(r.site) + 1:]:
                    if m not in settings.sites:
                        add(r, 'case 2 needs a settings section for later merge %s' % m)
            for later in settings.sites.values():
                if later.merge_time <= settings.sites[r.site].merge_time:
                    continue
                files = (later.user_mappings, later.provider_mappings)
                if (any(f is None or not f.is_file() for f in files)
                        or not later.exports or any(not e.exists() for e in later.exports)):
                    p = ('%s %s: case 2 needs user_mappings, provider_mappings and exports for later site %s'
                         % (r.site, r.username, later.name))
                    if p not in problems:
                        problems.append(p)
    return problems


def reactivated_problems(groups: List[Group], settings: Settings, site: Optional[str] = None) -> List[str]:
    """Case 2 rows whose ZL Central account is in the retired_log of another site: that merge reactivated X and
    copied its own site person's password (and secret question, second factor) onto it (migration step 15,
    HAI-1321/1334/1335), so X's login may not be this row's person's, and X's work since then may be that other
    person's. Such rows must be marked manual. X in the log of the row's own site, or of another site of its
    same_person_as group (the same person), is fine: the password is that person's own, and the swap retires X.
    Reads only the logs; with `site`, only that site's rows."""
    retired, _ = _retired_logs(settings, settings.sites)
    problems: List[str] = []
    for g, rows in select_site(groups, site):
        own_sites = {r.site for r in g.rows}
        for r in rows:
            if r.case != '2':
                continue
            for s in settings.sites:
                if s not in own_sites and r.central_user_uuid in retired.get(s, ()):
                    p = ("%s %s: case 2 but the ZL Central account was reactivated by the %s merge, which copied "
                         "that person's password; mark manual" % (r.site, r.username, s))
                    if p not in problems:
                        problems.append(p)
    return problems


RETIRE_HAS_RECORDS = 'has %d export record(s) to move; use case 1 or 2'
RETIRE_NOT_REACTIVATED = 'X was not reactivated by this merge; nothing to retire (mark manual)'
RETIRE_LOGGED_IN = ('X has logged in since the merge; retiring it would lock that person out (decide case 2 or '
                    'manual)')


def retire_problems(selected: List[Tuple[Group, List[Row]]], settings: Settings, states: Dict[str, TargetState],
                    record_counts: Dict[Tuple[str, str], int]) -> List[str]:
    """Case retire rows of the selected groups (select_site output) that must not run: the site's export has records
    of the row's site user or provider set to move (record_counts[(site, site_user_uuid)], the number of entries
    the moves would collect: actions.row_record_counts), X is not in the retired_log of the row's own site (that
    merge did not reactivate X, so there is nothing to undo), or X has logged in since the merge
    (TargetState.logged_in_since_merge of the row's group: retiring X would lock out the person using it). A group
    without a state (X not found) is left to db_problems. Reads only the logs."""
    retired, _ = _retired_logs(settings, settings.sites)
    problems: List[str] = []
    for g, rows in selected:
        state = states.get(g.owner.site_user_uuid)
        for r in rows:
            if r.case != 'retire':
                continue
            key = (r.site, r.site_user_uuid)
            if key not in record_counts:
                raise ValueError('%s %s: export records not counted' % (r.site, r.username))
            if record_counts[key]:
                problems.append('%s %s: %s' % (r.site, r.username, RETIRE_HAS_RECORDS % record_counts[key]))
            if r.central_user_uuid not in retired.get(r.site, ()):
                problems.append('%s %s: %s' % (r.site, r.username, RETIRE_NOT_REACTIVATED))
            if state is not None and state.logged_in_since_merge:
                problems.append('%s %s: %s' % (r.site, r.username, RETIRE_LOGGED_IN))
    return problems


def case2_group_problems(groups: List[Group], site: Optional[str] = None) -> List[str]:
    """Case 2 rows whose ZL Central account another, unlinked case 2 group also maps: the swap gives X's login to
    one person only, so such rows must be linked with same_person_as or marked manual. Case 1 groups beside one
    case 2 group are fine. With `site`, only that site's rows are reported."""
    groups_per_account: Dict[str, int] = {}
    for g in groups:
        if any(r.case == '2' for r in g.rows):
            groups_per_account[g.central_user_uuid] = groups_per_account.get(g.central_user_uuid, 0) + 1
    return ['%s %s: case 2 but another unlinked row maps the same ZL Central account' % (r.site, r.username)
            for g, rows in select_site(groups, site) if groups_per_account.get(g.central_user_uuid, 0) > 1
            for r in rows if r.case == '2']


def db_problems(groups: List[Group], settings: Settings, db: Mysql, site: Optional[str] = None) -> List[str]:
    """Reasons the target does not look the way the rows expect, as '<site> <username>: <reason>'.

    With `site`, only that site's rows are checked, and a later row of a same_person_as group fails
    with 'run <owner site> first' while the owner's account does not exist yet.
    """
    f = _fetch(groups, settings, db)
    problems: List[str] = []

    def add(r, reason):
        p = '%s %s: %s' % (r.site, r.username, reason)
        if p not in problems:
            problems.append(p)

    if not settings.acting_user or not _name_ok(settings.acting_user):
        problems.append('acting user has unexpected characters')
    elif not f.acting_found:
        problems.append('acting user not found on the target')
    selected = select_site(groups, site)
    # every configured log: case 2 rows are checked against all of them (reactivated_problems)
    _, log_problems = _retired_logs(settings, settings.sites)
    problems.extend(log_problems)
    problems.extend(later_site_problems(groups, settings, site))
    problems.extend(reactivated_problems(groups, settings, site))
    problems.extend(case2_group_problems(groups, site))
    for g, rows in selected:
        o = g.owner
        own = _own_account(o, f)
        swap_done = _swap_done(o, f)
        x = f.users.get(o.central_user_uuid)
        for r in rows:
            for col in ('central_user_uuid', 'central_provider_uuid', 'site_user_uuid', 'site_person_uuid',
                        'site_provider_uuid', 'reuse_account_uuid'):
                v = getattr(r, col)
                if v and not UUID_RE.fullmatch(v):
                    add(r, '%s is not a uuid' % col)
            for col in ('username', 'new_username'):
                v = getattr(r, col)
                if v and not _name_ok(v):
                    add(r, '%s has unexpected characters' % col)
            cu = f.users.get(r.central_user_uuid)
            if cu is None:
                add(r, 'ZL Central user not found on the target')
            prov = f.providers.get(r.central_provider_uuid)
            if prov is None and (r.case != 'retire' or r.central_provider_uuid):
                add(r, 'ZL Central provider not found on the target')
            elif prov is not None and cu is not None and prov[1] != cu.person_id:
                add(r, 'ZL Central provider belongs to another person than the user')
            # the export index is built once per site (exports.mapped_index), not walked per row
            user_file = site_user_file(settings.sites[r.site].exports, r.site_user_uuid)
            if user_file is None:
                add(r, 'site user export file not found')
            elif _export_person(user_file) != r.site_person_uuid:
                add(r, 'site user export file has another person than site_person_uuid')
            # the site's own ids must not be on the target, except the owner's account from an earlier run
            if not (r is o and own is not None):
                if r.site_user_uuid in f.users:
                    add(r, 'site_user_uuid already exists on the target')
                if r.site_person_uuid in f.persons:
                    add(r, 'site_person_uuid already exists on the target')
                if r.site_provider_uuid in f.providers:
                    add(r, 'site_provider_uuid already exists on the target')
            own_uuid = o.site_user_uuid if own is not None else None
            if r.case == '1' and r.new_username and _name_ok(r.new_username):
                if [u for u in f.names.get(r.new_username.lower(), []) if u != own_uuid]:
                    add(r, 'new_username is already taken on the target')
            if r.case == '2' and r is o and not swap_done and x is not None and _name_ok(r.username):
                # X is renamed to '<x_username>-central'; nobody may hold that name yet
                name = ('%s-central' % x.username).lower()
                if [u for u in f.names.get(name, []) if u != own_uuid]:
                    add(r, 'the -central username is already taken on the target')
            if r.reuse_account_uuid and r.reuse_account_uuid not in f.users:
                add(r, 'reuse_account_uuid not found on the target')
            elif r.reuse_account_uuid:
                # sanity check: the reused account should be the same person's, so its login should look like theirs
                score = username_similarity(r.username, f.users[r.reuse_account_uuid].username or '')
                if score < SIMILAR_USERNAME:
                    add(r, "reuse_account_uuid's username does not look like this row's username (similarity %.2f, "
                           "needs %.2f); check the uuid" % (score, SIMILAR_USERNAME))
            if r.case == '2' and r is o and not swap_done and cu is not None and cu.no_password:
                # the swap copies X's password and salt to the site person's account
                add(r, 'case 2 but the ZL Central account has no password (already wiped?); fix by hand or mark manual')
            if r.case == '2' and r is o and cu is not None and own is None:
                login = f.logins.get(cu.user_id)
                if login is None or login <= int(settings.sites[o.site].merge_time.timestamp() * 1000):
                    add(r, 'case 2 but the ZL Central account has not logged in since the merge')
            if site is not None and r is not o and r.case != 'retire':   # retire creates no account
                owner_exists = (o.site_user_uuid in f.users
                                or (o.reuse_account_uuid and o.reuse_account_uuid in f.users))
                if not owner_exists:
                    add(r, 'run %s first' % o.site)
    return problems
