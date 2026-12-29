"""Database pre-checks of fix-user-mappings (HAI-1349) and the per-group target state the planner uses.

One batched query per kind of fact (`WHERE ... IN (...)`), never one per row. Problems are
'<site> <username>: <reason>' with the row's own CSV username and no other values.
"""
import csv
import json
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Set, Tuple

from db import Mysql, tagged
from exports import site_user_file
from inputs import Group, Row, Settings, select_site


@dataclass
class TargetState:
    """What the target database holds for one group.

    swap_done (case 2): the Central account's username is already `<username>-central`, i.e. an earlier
    --apply renamed it. existing_new_account_id: the account carrying the owner's site user uuid (case 1 and 2
    create the new account with the site uuids), set when an earlier run already created it.
    """
    central_user_id: int
    central_person_id: int
    central_provider_id: Optional[int]
    retired_before_merge: bool
    logged_in_since_merge: bool
    existing_new_account_id: Optional[int]
    swap_done: bool


def _q(value: str) -> str:
    """A SQL string literal (backslashes and single quotes escaped)."""
    return "'" + value.replace('\\', '\\\\').replace("'", "\\'") + "'"


def _in(values: Iterable[str]) -> str:
    vals = sorted({v for v in values if v})
    return ', '.join(_q(v) for v in vals) if vals else "''"


@dataclass
class _Facts:
    users: Dict[str, Tuple[int, int, str]]       # uuid -> (user_id, person_id, username)
    providers: Dict[str, Tuple[int, int]]        # uuid -> (provider_id, person_id)
    persons: Set[str]                            # person uuids found
    names: Dict[str, List[str]]                  # lower(username) -> user uuids holding it
    acting_found: bool
    logins: Dict[int, int]                       # user_id -> lastLoginTimestamp (epoch ms)
    max_user_id: int


def _fetch(groups: List[Group], settings: Settings, db: Mysql) -> _Facts:
    rows = [r for g in groups for r in g.rows]
    user_uuids = ({r.central_user_uuid for r in rows} | {r.site_user_uuid for r in rows}
                  | {r.reuse_account_uuid for r in rows})
    provider_uuids = {r.central_provider_uuid for r in rows} | {r.site_provider_uuid for r in rows}
    names = set()
    for r in rows:
        if r.new_username:
            names.add(r.new_username.lower())
        if r.case == '2':
            names.add(('%s-central' % r.username).lower())
    out = db.run(
        "select 'u', uuid, user_id, person_id, username from users where uuid in (%s);"
        "select 'p', uuid, provider_id, person_id from provider where uuid in (%s);"
        "select 'pe', uuid from person where uuid in (%s);"
        "select 'n', lower(username), uuid from users where lower(username) in (%s);"
        "select 'a', user_id from users where username = %s;"
        "select 'l', user_id, property_value from user_property where property = 'lastLoginTimestamp' "
        "and user_id in (select user_id from users where uuid in (%s));"
        "select 'm', ifnull(max(user_id), 0) from users;"
        % (_in(user_uuids), _in(provider_uuids), _in(r.site_person_uuid for r in rows),
           _in(names), _q(settings.acting_user), _in(r.central_user_uuid for r in rows)))
    by_name: Dict[str, List[str]] = {}
    for name, uuid in tagged(out, 'n'):
        by_name.setdefault(name, []).append(uuid)
    logins = {}
    for uid, val in tagged(out, 'l'):
        try:
            logins[int(uid)] = int(val)
        except (TypeError, ValueError):
            pass
    return _Facts(
        users={u: (int(i), int(p) if p is not None else 0, n) for u, i, p, n in tagged(out, 'u')},
        providers={u: (int(i), int(p) if p is not None else 0) for u, i, p in tagged(out, 'p')},
        persons={u for (u,) in tagged(out, 'pe')},
        names=by_name,
        acting_found=bool(tagged(out, 'a')),
        logins=logins,
        max_user_id=int(tagged(out, 'm')[0][0]))


def _retired_uuids(settings: Settings, site: str) -> Set[str]:
    """target_uuid column of the site's retired-on-target log (empty when there is none)."""
    path = settings.sites[site].retired_log
    if path is None or not path.is_file():
        return set()
    with open(path, encoding='utf-8-sig', newline='') as f:
        return {(rec.get('target_uuid') or '').strip().lower() for rec in csv.DictReader(f)}


def _swap_done(g: Group, f: _Facts) -> bool:
    """Case 2 only: the Central account is already named `<username>-central`."""
    cu = f.users.get(g.owner.central_user_uuid)
    return g.owner.case == '2' and cu is not None and cu[2].lower() == ('%s-central' % g.owner.username).lower()


def load_state(groups: List[Group], settings: Settings, db: Mysql) -> Tuple[Dict[str, TargetState], int]:
    """TargetState per group (keyed by central_user_uuid; groups whose Central user is missing are left out)
    and the current MAX(user_id): new accounts get luhn_system_id(max + 1), max + 2, ... in plan order."""
    f = _fetch(groups, settings, db)
    states = {}
    for g in groups:
        o = g.owner
        cu = f.users.get(o.central_user_uuid)
        if cu is None:
            continue
        prov = f.providers.get(o.central_provider_uuid)
        new = f.users.get(o.site_user_uuid)
        merge_ms = int(settings.sites[o.site].merge_time.timestamp() * 1000)
        login = f.logins.get(cu[0])
        states[o.central_user_uuid] = TargetState(
            central_user_id=cu[0], central_person_id=cu[1],
            central_provider_id=prov[0] if prov else None,
            retired_before_merge=o.central_user_uuid in _retired_uuids(settings, o.site),
            logged_in_since_merge=login is not None and login > merge_ms,
            existing_new_account_id=new[0] if new else None,
            swap_done=_swap_done(g, f))
    return states, f.max_user_id


def _export_person(settings: Settings, r: Row) -> Optional[str]:
    """person.uuid of the site user's export file; None when there is no file or it has no person."""
    path = site_user_file(settings.sites[r.site].exports, r.site_user_uuid)
    if path is None:
        return None
    try:
        person = json.loads(path.read_text(encoding='utf-8')).get('person')
    except (OSError, ValueError):
        return None
    if not isinstance(person, dict):
        return None
    return str(person.get('uuid') or '').lower() or None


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

    if not f.acting_found:
        problems.append('acting user not found on the target')
    for g, rows in select_site(groups, site):
        o = g.owner
        own = f.users.get(o.site_user_uuid)          # the owner's new (or swapped-in) account, if it exists
        swap_done = _swap_done(g, f)
        own_account = own is not None or swap_done
        for r in rows:
            cu = f.users.get(r.central_user_uuid)
            if cu is None:
                add(r, 'ZL Central user not found on the target')
            prov = f.providers.get(r.central_provider_uuid)
            if prov is None:
                add(r, 'ZL Central provider not found on the target')
            elif cu is not None and prov[1] != cu[1]:
                add(r, 'ZL Central provider belongs to another person than the user')
            if site_user_file(settings.sites[r.site].exports, r.site_user_uuid) is None:
                add(r, 'site user export file not found')
            elif _export_person(settings, r) != r.site_person_uuid:
                add(r, 'site user export file has another person than site_person_uuid')
            # the site's own ids must not be on the target, except this owner's account from an earlier run
            exempt = r is o and own_account
            if not exempt:
                if r.site_user_uuid in f.users:
                    add(r, 'site_user_uuid already exists on the target')
                if r.site_person_uuid in f.persons:
                    add(r, 'site_person_uuid already exists on the target')
                if r.site_provider_uuid in f.providers:
                    add(r, 'site_provider_uuid already exists on the target')
            for name in ([r.new_username] if r.new_username else []) + (
                    ['%s-central' % r.username] if r.case == '2' and r is o and not swap_done else []):
                holders = [u for u in f.names.get(name.lower(), []) if u != o.site_user_uuid]
                if holders:
                    add(r, '%s is already taken on the target' %
                        ('new_username' if name == r.new_username else 'the -central username'))
            if r.reuse_account_uuid and r.reuse_account_uuid not in f.users:
                add(r, 'reuse_account_uuid not found on the target')
            if r.case == '2' and r is o and cu is not None and not own_account:
                login = f.logins.get(cu[0])
                if login is None or login <= int(settings.sites[o.site].merge_time.timestamp() * 1000):
                    add(r, 'case 2 but the ZL Central account has not logged in since the merge')
            if site is not None and r is not o:
                owner_exists = (own is not None or (o.reuse_account_uuid and o.reuse_account_uuid in f.users))
                if not owner_exists:
                    add(r, 'run %s first' % o.site)
    return problems
