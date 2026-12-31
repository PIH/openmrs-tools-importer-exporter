"""Verify of fix-user-mappings (HAI-1349): read-only checks that an --apply run left each row as planned.

One mysql session: the export entries loaded into the session's TEMPORARY fix_entry table (as
actions.load_entries_sql does, with autocommit on; MySQL 5.6 refuses that in a read-only transaction), then
SET SESSION TRANSACTION READ ONLY and START TRANSACTION READ ONLY, SELECTs only, and ROLLBACK. The explicit
read-only transaction holds even when the client turns autocommit off. Nothing on a real table changes, and
nothing is committed. Details hold counts and states only, never usernames or other values.

Checks per row (names used in the CSV):
  account_exists       the account the row's records go to (the owner's site user uuid, or reuse_account_uuid)
  provider_exists      the site provider on that account's person (reuse: any provider of the person)
  usernames            owner row: case 1 the account is new_username; case 2 the account has the original name
                       and X '<name>-central'
  force_password       a new case 1 account; X when case 2 reset it
  export_entries_moved the row's export entries (its site user's and its whole provider set: site_provider_uuid and
                       the site person's other providers mapped onto P, checks.row_providers): moved / changed after
                       the merge / still on X / not found
  nothing_left_on_x    no export entry still holds X or P with the export's date (encounter_provider: within the
                       merge window, see actions.date_match)
  clinical_left_on_p   no export entry of a clinical provider column (actions.CLINICAL_COLUMNS: encounter provider,
                       orderer, dispenser) still holds P; detail: counts per table
  since_merge_moved    case 2 owner: nothing X / P did between the merge and the swap is still on X / P
  retired_and_wiped    where the apply rules require it (see _retired_check)

A case retire row (no account, nothing moved) has only two checks:
  no_site_account      no account has the row's site user uuid
  retired_and_wiped    X retired, password / salt / secret NULL, no second-factor properties (as case 1 for a
                       reactivated X; 'decided by case 2' / 'pending case 2' when X has a case 2 group)

A case 2 group that has not run yet (no account with the owner's site user uuid, X not renamed to '-central')
reports every check ok with detail 'case 2 not applied yet'; anything in between fails ('case 2 partly applied').
"""
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import actions
import checks
from actions import _s
from db import Mysql, Schema
from exports import Entry
from inputs import Group, Row, Settings


NOT_APPLIED = 'case 2 not applied yet'
NO_ENTRIES = 'no export entries'
LOCKOUT_PROPERTIES = ('loginAttempts', 'lockoutTimestamp')


@dataclass
class Check:
    site: str
    username: str
    name: str
    ok: bool
    detail: str


def export_sql(label: str, schema: Schema, entries: List[Entry], merge_at: str) -> str:
    """Per (table, column) of the entries: SELECT 'EXP', label, table, column, entries, moved, still on X,
    changed after the merge (found, neither), and SELECT 'EXPSKIP', label, entries for pairs apply does not move.

    Uses @v_x / @v_p (the row's Central user and provider), @v_user / @v_person (the new account and its person).
    Still on X / P matches as export_moves_sql moves: a user column by record and, where actions.match_date says so,
    its paired date equal to the entry's (within a second; creator on a uuid-keyed table or patient is still on X
    whatever its date, so a creator move apply missed is a failure, never 'changed after the merge'), a provider
    column by record. encounter_provider (provider_id and creator) matches date_created by the window, as apply:
    at or before merge_at (the row's site merge time, server-local) + actions.EP_WINDOW_HOURS. Moved: the column
    holds the new account, or any provider of its person. An entry with any row still on X / P counts as still, even
    if another of its rows was moved (like actions.clinical_left_sql, which counts any row still on P); it counts as
    moved only when none of its rows is still on X / P and one holds the new account or provider."""
    users, providers = set(schema.user_columns), set(schema.provider_columns)
    sql = ''
    skipped = 0
    for table, column in dict.fromkeys((e.table, e.column) for e in entries):
        on = 'e.grp = %s AND e.tbl = %s AND e.col = %s' % (_s(label), _s(table), _s(column))
        frm, key = actions.record_match(table)
        if (table, column) in providers:
            if table == 'encounter_provider':
                key += actions.date_match(table, 'date_created', merge_at)
            old, new, still_date = '@v_p', 'IN (SELECT provider_id FROM provider WHERE person_id = @v_person)', ''
        elif (table, column) in users and (table, column) in schema.date_pairs:
            old, new, still_date = '@v_x', '= @v_user', ''
            if actions.match_date(table, column):
                still_date = actions.date_match(table, schema.date_pairs[(table, column)], merge_at)
        else:
            skipped += sum(1 for e in entries if (e.table, e.column) == (table, column))
            continue
        exists = lambda cond: 'EXISTS (SELECT 1 FROM %s WHERE %s%s)' % (frm, key, cond)
        still = exists(' AND t.%s = %s%s' % (column, old, still_date))
        moved = exists(' AND t.%s %s' % (column, new))
        found = exists('')
        sql += ("SELECT 'EXP', %s, %s, %s, COUNT(*), "
                "IFNULL(SUM(CASE WHEN %s THEN 0 WHEN %s THEN 1 ELSE 0 END), 0), IFNULL(SUM(%s), 0), "
                "IFNULL(SUM(CASE WHEN %s OR %s THEN 0 WHEN %s THEN 1 ELSE 0 END), 0) FROM fix_entry e WHERE %s;\n"
                % (_s(label), _s(table), _s(column), still, moved, still, still, moved, found, on))
    sql += "SELECT 'EXPSKIP', %s, %d;\n" % (_s(label), skipped)
    return sql


def since_sql(key: str, schema: Schema, x_id: int, p_id: int, merge_at: str, exclude: str) -> str:
    """Case 2: SELECT 'SINCE', key, table, column, COUNT(*) of the rows the since-merge moves would move that are
    still on X / P, up to the swap (@v_swap): actions._since_condition with the same columns (user columns with a
    paired date, PROVIDER_ACT_COLUMNS with date_created, account tables left out) and the same later-site
    exclusion (fix_entry group `exclude`)."""
    sql = ''
    for table, column in schema.user_columns:
        date_col = schema.date_pairs.get((table, column))
        if table in actions.ACCOUNT_TABLES or not date_col:
            continue
        sql += ("SELECT 'SINCE', %s, %s, %s, COUNT(*) FROM %s t WHERE %s;\n"
                % (_s(key), _s(table), _s(column), table,
                   actions._since_condition(table, column, x_id, date_col, merge_at, exclude, True,
                                            ' AND t.%s <= @v_swap' % date_col)))
    for table, column in schema.provider_columns:
        if (table in actions.ACCOUNT_TABLES or (table, column) not in actions.PROVIDER_ACT_COLUMNS
                or table not in schema.has_date_created):
            continue
        sql += ("SELECT 'SINCE', %s, %s, %s, COUNT(*) FROM %s t WHERE %s;\n"
                % (_s(key), _s(table), _s(column), table,
                   actions._since_condition(table, column, p_id, 'date_created', merge_at, exclude,
                                            table == 'encounter_provider', ' AND t.date_created <= @v_swap')))
    return sql


def _account_uuid(group: Group) -> str:
    return group.owner.reuse_account_uuid or group.owner.site_user_uuid


def _label(group: Group, row: Row) -> str:
    return group.owner.site_user_uuid if row is group.owner else actions.row_label(group.owner.site_user_uuid, row)


def _group_sql(group: Group, rows: List[Row], state: Optional[checks.TargetState], settings: Settings,
               schema: Schema, entries_by_site: Dict[str, List[Entry]]) -> Tuple[str, str]:
    """(entry loads into fix_entry, the read-only queries) of one group."""
    o = group.owner
    load = ''
    key = o.site_user_uuid
    acct = _s(_account_uuid(group))
    sql = ('SET @v_user = (SELECT user_id FROM users WHERE uuid = %s);\n' % acct
           + 'SET @v_person = (SELECT person_id FROM users WHERE uuid = %s);\n' % acct
           # ACC: account, its person uuid, forcePassword, its person's providers, the owner's site provider on it
           + "SELECT 'ACC', %s, u.user_id, p.uuid, u.username, "
             "(SELECT COUNT(*) FROM user_property WHERE user_id = u.user_id AND property = 'forcePassword' "
             "AND property_value = 'true'), (SELECT COUNT(*) FROM provider WHERE person_id = u.person_id), "
             "(SELECT COUNT(*) FROM provider WHERE uuid = %s AND person_id = u.person_id) "
             "FROM users u LEFT JOIN person p ON p.person_id = u.person_id WHERE u.uuid = %s;\n"
           % (_s(key), _s(o.site_provider_uuid), acct)
           # X: username, retired, login wiped (password, salt, secret), 2FA properties, forcePassword=true,
           # loginAttempts / lockoutTimestamp, any forcePassword, and whether X's hash is the new account's
           + "SELECT 'X', %s, x.username, x.retired, x.password IS NOT NULL, x.salt IS NOT NULL, "
             "(x.secret_question IS NOT NULL OR x.secret_answer IS NOT NULL), "
             "(SELECT COUNT(*) FROM user_property WHERE user_id = x.user_id AND property IN (%s)), "
             "(SELECT COUNT(*) FROM user_property WHERE user_id = x.user_id AND property = 'forcePassword' "
             "AND property_value = 'true'), "
             "(SELECT COUNT(*) FROM user_property WHERE user_id = x.user_id AND property IN (%s)), "
             "(SELECT COUNT(*) FROM user_property WHERE user_id = x.user_id AND property = 'forcePassword'), "
             "(x.password <=> (SELECT n.password FROM users n WHERE n.user_id = @v_user)) "
             "FROM users x WHERE x.uuid = %s;\n"
           % (_s(key), ', '.join(_s(p) for p in actions.SECOND_FACTOR_PROPERTIES),
              ', '.join(_s(p) for p in LOCKOUT_PROPERTIES), _s(o.central_user_uuid)))
    if o.case == 'retire':
        # no account and no moves: only whether an account has the site user uuid (X is the 'X' line above)
        for r in rows:
            sql += "SELECT 'RACC', %s, COUNT(*) FROM users WHERE uuid = %s;\n" % (_s(_label(group, r)),
                                                                              _s(r.site_user_uuid))
        return load, sql
    for r in rows:
        label = _label(group, r)
        entries = actions._row_entries(entries_by_site, r)
        sql += ('SET @v_x = (SELECT user_id FROM users WHERE uuid = %s);\n' % _s(r.central_user_uuid)
                + 'SET @v_p = (SELECT provider_id FROM provider WHERE uuid = %s);\n' % _s(r.central_provider_uuid)
                + "SELECT 'RX', %s, @v_x IS NULL, @v_p IS NULL;\n" % _s(label)
                + export_sql(label, schema, entries,
                             actions.merge_local(settings.sites[r.site].merge_time, settings.server_timezone)))
        load += actions.load_entries_sql(entries, label)
    if (o.case == '2' and any(r is o for r in rows) and state is not None and state.swap_done
            and state.central_provider_id is not None):
        exclude = actions.exclude_key(key)
        later: List[Entry] = []
        for name, users, providers in actions.later_sources(settings, o.site, o.central_user_uuid,
                                                            o.central_provider_uuid):
            if name not in entries_by_site:
                raise ValueError('%s: no entries collected for later site %s' % (o.site, name))
            later += actions.exclude_entries(actions._pick(entries_by_site[name], users, providers),
                                             settings.sites[name].merge_time, settings.server_timezone)
        # the swap time: X's date_changed (the rename sets it), or the new account's if earlier (the swap
        # sets both; either may change later, so the earlier one is the closer bound)
        sql += ('SET @v_swap = (SELECT LEAST(x.date_changed, IFNULL(n.date_changed, x.date_changed)) FROM users x '
                'LEFT JOIN users n ON n.user_id = @v_user WHERE x.user_id = %d);\n' % state.central_user_id
                + "SELECT 'SWAP', %s, @v_swap IS NULL;\n" % _s(key))
        load += actions.load_entries_sql(later, exclude)
        sql += since_sql(key, schema, state.central_user_id, state.central_provider_id,
                         actions.merge_local(settings.sites[o.site].merge_time, settings.server_timezone), exclude)
    return load, sql


def _retired_check(group: Group, state: Optional[checks.TargetState], x: Optional[list],
                   case2_groups: Dict[str, Group], states: Dict[str, checks.TargetState]) -> Optional[Tuple[bool, str]]:
    """retired_and_wiped as the apply rules decide X's end state, or None when nothing is required.

    Case 1 and retire: when X has a case 2 group (in the full CSVs), that group's swap decides X: ok, 'pending
    case 2' until it has swapped, then 'decided by case 2'. Otherwise required when X was retired before the merge (the
    group's own sites' logs; always for retire): retired, password / salt / secret NULL, no second-factor
    properties (what retire_and_wipe_sql removes).
    Case 2 (what swap_sql removes): retired and wiped when the log of one of the group's own sites lists X (X in
    another site's log is refused by checks.reactivated_problems, as in --apply), also without forcePassword,
    loginAttempts, lockoutTimestamp; otherwise reset: password and salt set and not the new account's,
    secret NULL, no second-factor or lockout properties, forcePassword=true. Before the swap: not ok, 'swap not
    done'."""
    o = group.owner
    if state is None or x is None:
        return False, 'central account not found'
    _, retired, has_pw, has_salt, has_secret, factors, force, lockout, force_any, same_pw = x
    wiped = retired == '1' and has_pw == '0' and has_salt == '0' and has_secret == '0' and factors == '0'
    if o.case in ('1', 'retire'):
        c2 = case2_groups.get(group.central_user_uuid)
        if c2 is not None:
            s2 = states.get(c2.owner.site_user_uuid)
            return True, 'decided by case 2' if s2 is not None and s2.swap_done else 'pending case 2'
        if o.case == '1' and not state.retired_before_merge:
            return None
        return wiped, 'retired and wiped' if wiped else 'not retired and wiped'
    if not state.swap_done:
        return False, 'swap not done'
    if state.retired_before_merge:
        wiped = wiped and lockout == '0' and force_any == '0'
        return wiped, 'retired and wiped' if wiped else 'not retired and wiped'
    reset = (has_pw == '1' and has_salt == '1' and has_secret == '0' and factors == '0' and force != '0'
             and lockout == '0' and same_pw != '1')
    return reset, 'reset' if reset else 'not reset'


def verify(groups: List[Tuple[Group, List[Row]]], settings: Settings, schema: Schema,
           entries_by_site: Dict[str, List[Entry]], db: Mysql, *, all_groups: List[Group]) -> List[Check]:
    """The checks of the selected groups (select_site output), in order. entries_by_site: each row's site and, for a
    case 2 owner, the later sites (actions.entry_sources without states). all_groups: every group of the full CSVs
    (to find X's case 2 group). One read-only mysql run (plus checks.load_state's SELECTs)."""
    states, _ = checks.load_state(all_groups, settings, db)
    case2_groups = {g.central_user_uuid: g for g in all_groups if any(r.case == '2' for r in g.rows)}
    loads, queries = '', ''
    for g, rows in groups:
        load, query = _group_sql(g, rows, states.get(g.owner.site_user_uuid), settings, schema, entries_by_site)
        loads, queries = loads + load, queries + query
    out = db.run('SET autocommit = 1;\n' + loads
                 + 'SET SESSION TRANSACTION READ ONLY;\nSTART TRANSACTION READ ONLY;\n' + queries + 'ROLLBACK;\n')
    acc = {r[1]: r[2:] for r in out if r and r[0] == 'ACC'}
    xs = {r[1]: r[2:] for r in out if r and r[0] == 'X'}
    exp: Dict[str, List[Tuple[int, int, int, int]]] = {}
    clinical: Dict[str, Dict[Tuple[str, str], int]] = {}   # label -> (table, column) -> entries still on P
    clinical_present = [c for c in actions.CLINICAL_COLUMNS if c in set(schema.provider_columns)]
    skipped: Dict[str, int] = {}
    since: Dict[str, List[int]] = {}
    row_x = {r[1]: (r[2] == '1', r[3] == '1') for r in out if r and r[0] == 'RX'}
    site_accounts = {r[1]: int(r[2]) for r in out if r and r[0] == 'RACC'}
    swap_unknown = {r[1] for r in out if r and r[0] == 'SWAP' and r[2] == '1'}
    for r in out:
        if r and r[0] == 'EXP':
            exp.setdefault(r[1], []).append(tuple(int(v) for v in r[4:8]))
            if (r[2], r[3]) in clinical_present:
                clinical.setdefault(r[1], {})[(r[2], r[3])] = int(r[6])
        elif r and r[0] == 'EXPSKIP':
            skipped[r[1]] = int(r[2])
        elif r and r[0] == 'SINCE':
            since.setdefault(r[1], []).append(int(r[4]))

    result: List[Check] = []
    for g, rows in groups:
        o = g.owner
        key = o.site_user_uuid
        state = states.get(key)
        a, x = acc.get(key), xs.get(key)
        # case 2 not swapped: untouched -> every check ok 'case 2 not applied yet'; anything in between fails
        not_applied = partly = False
        if o.case == '2' and not (state is not None and state.swap_done):
            renamed = x is not None and (x[0] or '').lower().endswith(actions.CENTRAL_SUFFIX)
            not_applied = x is not None and a is None and not renamed
            partly = not not_applied
        if o.case == 'retire':
            for r in rows:
                n = site_accounts.get(_label(g, r), 1)
                result.append(Check(r.site, r.username, 'no_site_account', n == 0,
                                    'none' if n == 0 else 'an account has the site user uuid'))
                if r is rows[0]:
                    ret = _retired_check(g, state, x, case2_groups, states)
                    if ret is not None:
                        result.append(Check(r.site, r.username, 'retired_and_wiped', *ret))
            continue
        for r in rows:
            def add(name, ok, detail, r=r):
                if not_applied:
                    ok, detail = True, NOT_APPLIED
                result.append(Check(r.site, r.username, name, ok, detail))
            if a is None:
                add('account_exists', False, 'not found')
            elif not o.reuse_account_uuid and (a[1] or '').lower() != o.site_person_uuid:
                add('account_exists', False, 'person differs')
            else:
                add('account_exists', True, 'found')
            n_providers, site_provider = (int(a[4]), int(a[5])) if a else (0, 0)
            ok = n_providers > 0 if o.reuse_account_uuid else site_provider > 0
            add('provider_exists', ok, 'providers=%d' % (n_providers if o.reuse_account_uuid else site_provider))
            if r is o:
                if o.case == '1' and not o.reuse_account_uuid:
                    ok = a is not None and a[2] == o.new_username
                    add('usernames', ok, 'new account named' if ok else 'new account not named')
                    add('force_password', a is not None and a[3] != '0', 'forcePassword=%s' % (a[3] if a else 0))
                elif o.case == '2':
                    new_ok = a is not None and (a[2] or '').lower() == o.username.lower()
                    x_ok = (x is not None and a is not None
                            and (x[0] or '').lower() == (a[2] or '').lower() + actions.CENTRAL_SUFFIX)
                    add('usernames', new_ok and x_ok, 'new account %s, central %s'
                        % ('ok' if new_ok else 'wrong', 'ok' if x_ok else 'wrong'))
                    if state is not None and not state.retired_before_merge:
                        add('force_password', x is not None and x[6] != '0',
                            'central forcePassword=%s' % (x[6] if x else 0))
            counts = exp.get(_label(g, r), [])
            total, moved, still, changed = (sum(c[i] for c in counts) for i in range(4))
            missing = total - moved - still - changed
            n_skipped = skipped.get(_label(g, r), 0)
            x_missing, p_missing = row_x.get(_label(g, r), (True, True))
            if x_missing or p_missing:
                # without the row's own Central user / provider, nothing can be found still on them
                why = 'central %s not found' % ('user' if x_missing else 'provider')
                add('export_entries_moved', False, why)
                add('nothing_left_on_x', False, why)
                add('clinical_left_on_p', False, why)
            else:
                if total == 0 and n_skipped == 0:
                    add('export_entries_moved', True, NO_ENTRIES)
                else:
                    add('export_entries_moved', still == 0 and missing == 0,
                        'moved=%d changed_after_merge=%d still_x=%d not_found=%d skipped=%d'
                        % (moved, changed, still, missing, n_skipped))
                add('nothing_left_on_x', still == 0, 'still_x=%d' % still)
                left = clinical.get(_label(g, r), {})
                add('clinical_left_on_p', not any(left.values()),
                    ' '.join('%s=%d' % (t, left.get((t, c), 0)) for t, c in clinical_present))
            if r is o and o.case == '2':
                if partly:
                    add('since_merge_moved', False, 'case 2 partly applied')
                elif state is None or not state.swap_done:
                    add('since_merge_moved', False, 'swap not done')
                elif key in swap_unknown:
                    add('since_merge_moved', False, 'swap time unknown')
                elif state.central_provider_id is None:
                    add('since_merge_moved', False, 'central provider not found')
                else:
                    left = sum(since.get(key, []))
                    add('since_merge_moved', left == 0, 'left_on_x=%d' % left)
            if r is rows[0]:
                ret = _retired_check(g, state, x, case2_groups, states)
                if partly:
                    ret = (False, 'case 2 partly applied')
                if ret is not None:
                    add('retired_and_wiped', *ret)
    return result
