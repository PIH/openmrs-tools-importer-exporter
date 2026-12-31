"""Case 1 and 2 SQL of fix-user-mappings (HAI-1349): load the export entries, create or reuse the site person's
account, move the site's records exactly as the export says, and retire and wipe a Central account the merge
reactivated. Case 2 also moves everything X / P did after the merge and swaps the logins. Case retire only retires
and wipes X (plan_retire).

Each function returns SQL text. The fix_entry temporary table and the @acting, @new_user and @new_provider
variables live in one mysql session, so the caller sends a group's SQL as one script. Statements that move
rows are followed by SELECT 'COUNT', '<group>', '<table>', '<column>', '<source>', ROW_COUNT().

With `log` (a changelog.ChangeLog; plan_group always passes one) every data-changing statement also writes its
rows to fix_user_mappings_log in the same transaction (see changelog). Times are @fix_now (set once per group by
run_script), not NOW(), so the log holds the exact value the change wrote.

plan_group puts one group's statements together (skipping what an earlier run did), run_script runs each group
in its own transaction (COMMIT with --apply, ROLLBACK for a dry run), and parse_counts / parse_details read the
output back.
"""
import json
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from itertools import count
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Set, Tuple
from zoneinfo import ZoneInfo

from changelog import ChangeLog, table_sql as log_table_sql, LOG_TABLE
from checks import TargetState, row_providers
from db import Schema
from exports import Entry, collect_entries, layout_columns, mapped_file
from inputs import Group, Row, Settings, Site, load_mapping_file
from passwords import luhn_system_id, new_salt, openmrs_hash, random_password

BATCH = 500
TOLERANCE_S = 1  # the importer's AUDIT_DATE_TOLERANCE_MS = 1000
REACTIVATED_REASON = 'HAI-1349: reactivated by the merge for another person; retired again'
SECOND_FACTOR_PROPERTIES = ('authentication.secondaryType', 'authentication.totp.secret')
# Case 2: the login state the swap copies from X to the new account. forcePassword goes with the password: the
# new account's own (set for its random password) is dropped, and X's, if any, is kept with X's password.
SWAP_PROPERTIES = SECOND_FACTOR_PROPERTIES + ('allowedVisitLocations', 'defaultLocale', 'forcePassword')
# Account tables the since-merge moves leave alone (the swap handles the accounts themselves)
ACCOUNT_TABLES = {'users', 'user_property', 'user_role', 'provider'}
# Case 2 since-merge moves: the provider columns that say the provider DID something, or was booked for it
# (allowlist). Every other provider foreign key is reported with a SKIP line and never moved. Checked against the
# provider foreign keys of openmrs-core (2.7 schema snapshot and updates) and the appointmentscheduling,
# appointments (Bahmni), queue and fhir2 modules:
#   moved: encounter_provider.provider_id (took part in the encounter), orders.orderer (ordered),
#     medication_dispense.dispenser (dispensed), fhir_diagnostic_report_performers.provider_id (performed),
#     appointmentscheduling_appointment_request.requested_by (requested), and appointments booked since the merge
#     (user ruling 2026-12-30): patient_appointment.provider_id, patient_appointment_provider.provider_id,
#     appointmentscheduling_appointment_request.provider_id, appointmentscheduling_appointment_block.provider_id;
#   reported only (whom the row belongs to, standing set-up): provider_attribute.provider_id,
#     appointmentscheduling_provider_schedule.provider_id, appointment_unavailability.provider_id,
#     queue_entry.provider_waiting_for, room_provider_map.provider_id.
# A moved table without date_created on the target is reported (NODATE), never moved.
PROVIDER_ACT_COLUMNS = {('encounter_provider', 'provider_id'), ('orders', 'orderer'),
                        ('medication_dispense', 'dispenser'), ('fhir_diagnostic_report_performers', 'provider_id'),
                        ('appointmentscheduling_appointment_request', 'requested_by'),
                        ('patient_appointment', 'provider_id'), ('patient_appointment_provider', 'provider_id'),
                        ('appointmentscheduling_appointment_request', 'provider_id'),
                        ('appointmentscheduling_appointment_block', 'provider_id')}
# Login state wiped from X by the swap, besides the second factor
X_WIPED_PROPERTIES = ('forcePassword', 'loginAttempts', 'lockoutTimestamp')
EXCLUDE_SUFFIX = ':exclude'  # fix_entry group of the records later sites imported under X / P
TEMP_SUFFIX = '-fixtmp'     # case 2: the new account's username until the swap
CENTRAL_SUFFIX = '-central'  # case 2: X's username after the swap
USER_ENTRY_COLUMNS = {'creator', 'changed_by'}  # Entry columns holding a user; the others hold a provider

# Entry keys of these tables start with a kind tag ('person' / 'encounter') that fix_entry leaves out
_TAGGED_KEYS = {'patient', 'person_address', 'encounter_provider'}
# Tables whose export record has no uuid: their user columns always match the paired date too
DATE_KEYED_TABLES = {'person_address', 'encounter_provider'}
# encounter_provider (no uuid in the export) matches date_created by a window instead of the export's date: at or
# before the row's site merge time + this many days. Imported rows keep their source dates or are stamped during
# the merge (also when the import shifted them, e.g. DST); a provider added on ZL Central later stays.
EP_WINDOW_HOURS = 10
# The clinical provider columns an export holds: who was the provider, who ordered, who dispensed (CLINLEFT)
CLINICAL_COLUMNS = (('encounter_provider', 'provider_id'), ('orders', 'orderer'), ('medication_dispense', 'dispenser'))


def match_date(table: str, column: str) -> bool:
    """Whether an export entry of a user column must also match its paired date (within a second).

    Not for creator on a uuid-keyed table or patient: creator and date_created never change after the import
    inserts the row, so the record key and creator = X already pin it (a date that drifted in the import, e.g. DST
    or a stripped midnight, must not leave it behind). changed_by / voided_by / retired_by can change again on ZL
    Central after the merge, and person_address / encounter_provider have no uuid, so those keep the date.
    """
    return column != 'creator' or table in DATE_KEYED_TABLES


def date_match(table: str, date_col: str, merge_at: str, entry_date: str = 'e.dt') -> str:
    """' AND ...' matching a target row's date (alias t) to its export entry: encounter_provider date_created
    within the window (at or before merge_at + EP_WINDOW_HOURS; merge_at is the row's site merge time, server-local,
    see merge_local), otherwise equal to entry_date within a second."""
    if table == 'encounter_provider' and date_col == 'date_created':
        return ' AND t.date_created <= DATE_ADD(%s, INTERVAL %d HOUR)' % (_s(merge_at), EP_WINDOW_HOURS)
    return ' AND ABS(TIMESTAMPDIFF(SECOND, t.%s, %s)) <= %d' % (date_col, entry_date, TOLERANCE_S)


def _s(value) -> str:
    """A SQL literal: NULL, or a quoted string with single quotes doubled.

    A value with a backslash is refused (ValueError): its meaning depends on the server's sql_mode.
    """
    if value is None:
        return 'NULL'
    text = str(value)
    if '\\' in text:
        raise ValueError('value with a backslash')
    return "'" + text.replace("'", "''") + "'"


def _acting(acting_user: str) -> str:
    """Sets @acting, and @fix_now (the time new and changed rows get) unless run_script has set it."""
    return ('SET @acting = (SELECT user_id FROM users WHERE username = %s);\n' % _s(acting_user)
            + 'SET @fix_now = IFNULL(@fix_now, NOW());\n')


def _keep_stamps(schema: Optional[Schema], table: str, alias: str = '', setting: Iterable[str] = ()) -> str:
    """', <alias><col> = <alias><col>' for each ON UPDATE CURRENT_TIMESTAMP column of the table that the UPDATE does
    not set: a column set to its own value is not auto-updated, so MySQL changes nothing the log does not hold."""
    cols = [c for c in (schema.on_update_columns.get(table, []) if schema else []) if c not in set(setting)]
    return ''.join(', %s%s = %s%s' % (alias, c, alias, c) for c in cols)


def _log(log: Optional[ChangeLog], method: str, *args, **kwargs) -> str:
    """The log SQL of a change ('' without a log)."""
    return getattr(log, method)(*args, **kwargs) if log else ''


def _count(group_key: str, table: str, column: str, source: str) -> str:
    return "SELECT 'COUNT', %s, %s, %s, %s, ROW_COUNT();\n" % (_s(group_key), _s(table), _s(column), _s(source))


def _account(group_key: str, table: str) -> str:
    """COUNT line for a statement of the account SQL (create, reuse, retire): column '*', source 'account'."""
    return _count(group_key, table, '*', 'account')


def _guard(condition: str) -> str:
    """Fails the script (error 1242, subquery returns more than 1 row) when the condition is true."""
    return ('SET @fix_guard = (SELECT 1 FROM DUAL UNION ALL SELECT 2 FROM DUAL WHERE %s);\n' % condition)


def _keys(entry: Entry) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    parts = list(entry.key[1:] if entry.table in _TAGGED_KEYS else entry.key) + [None, None, None]
    return parts[0], parts[1], parts[2]


def load_entries_sql(entries: List[Entry], group_key: str) -> str:
    """Create the fix_entry temporary table (if needed) and insert the group's entries, 500 rows per INSERT.

    Keys: k1 is the record uuid, or for patient and person_address the person uuid, or for encounter_provider
    the encounter uuid. k2 is the address's date_created (person_address) or the SITE provider uuid
    (encounter_provider). k3 is the encounter role uuid (encounter_provider). dt is the entry's server-local
    date: the audit date paired with a user column, the record's date_created for a provider column.
    """
    # Same character set and collation as users.uuid, read at run time, so the uuid joins can use the
    # target's unique keys (a mismatch would convert t.uuid and scan, or fail with error 1267)
    sql = ("SET @fix_charset = (SELECT CONCAT(' CHARACTER SET ', character_set_name, ' COLLATE ', collation_name) "
           "FROM information_schema.columns WHERE table_schema = DATABASE() AND table_name = 'users' "
           "AND column_name = 'uuid');\n"
           "SET @fix_ddl = CONCAT('CREATE TEMPORARY TABLE IF NOT EXISTS fix_entry (grp VARCHAR(64), tbl VARCHAR(64), "
           "k1 CHAR(38), k2 CHAR(38), k3 VARCHAR(38), col VARCHAR(64), site_value CHAR(38), dt DATETIME, "
           "KEY(grp, tbl, col, k1))', IFNULL(@fix_charset, ''));\n"
           "PREPARE fix_ddl FROM @fix_ddl;\nEXECUTE fix_ddl;\nDEALLOCATE PREPARE fix_ddl;\n")
    rows = []
    for e in entries:
        k1, k2, k3 = _keys(e)
        rows.append('(%s)' % ', '.join(_s(v) for v in (group_key, e.table, k1, k2, k3, e.column, e.site_value,
                                                       e.date)))
    for i in range(0, len(rows), BATCH):
        sql += ('INSERT INTO fix_entry (grp, tbl, k1, k2, k3, col, site_value, dt) VALUES\n'
                + ',\n'.join(rows[i:i + BATCH]) + ';\n')
    return sql


def _join(table: str) -> str:
    """fix_entry e STRAIGHT_JOIN <table> t, by its record key (see load_entries_sql): the FROM of an export move.

    STRAIGHT_JOIN keeps fix_entry first, so the target table is reached through its uuid (or parent) key.
    """
    if table == 'patient':
        return ('fix_entry e STRAIGHT_JOIN person k ON k.uuid = e.k1 '
                'STRAIGHT_JOIN patient t ON t.patient_id = k.person_id')
    if table == 'person_address':
        return ('fix_entry e STRAIGHT_JOIN person k ON k.uuid = e.k1 '
                'STRAIGHT_JOIN person_address t ON t.person_id = k.person_id '
                'AND ABS(TIMESTAMPDIFF(SECOND, t.date_created, e.k2)) <= %d' % TOLERANCE_S)
    if table == 'encounter_provider':
        # k2 (the site provider uuid) is not used: on the target that provider is P or the new provider
        return ('fix_entry e STRAIGHT_JOIN encounter k ON k.uuid = e.k1 '
                'STRAIGHT_JOIN encounter_provider t ON t.encounter_id = k.encounter_id '
                'STRAIGHT_JOIN encounter_role r ON r.encounter_role_id = t.encounter_role_id AND r.uuid = e.k3')
    return 'fix_entry e STRAIGHT_JOIN %s t ON t.uuid = e.k1' % table


def export_moves_sql(group_key: str, schema: Schema, x_id, p_id, entries: Iterable[Entry], merge_at: str,
                     log: Optional[ChangeLog] = None) -> str:
    """Move the group's site records off X / P exactly where the entries say, one UPDATE per (table, column).

    A user column moves from x_id to @new_user where the record is the entry's and, unless match_date says
    otherwise (creator on a uuid-keyed table or patient), its paired date still equals the entry's date (within a
    second). A provider column moves from p_id to @new_provider where the record is the entry's.
    encounter_provider (no uuid in the export) matches date_created by the window instead (see date_match:
    at or before merge_at + EP_WINDOW_HOURS), for provider_id and creator, so a provider added on ZL Central to
    the same encounter and role after the merge stays. A (table, column) that is not a user column
    with a date or a provider column on the target is not moved and is reported with SELECT 'SKIP', ...
    x_id / p_id: an id, or a SQL variable holding one (e.g. '@row_x' for a later same_person_as row).
    merge_at: the entries' site merge time, server-local (merge_local). log: log each UPDATE's rows first.
    """
    users, providers = set(schema.user_columns), set(schema.provider_columns)
    sql = ''
    for table, column in dict.fromkeys((e.table, e.column) for e in entries):
        on = 'e.grp = %s AND e.tbl = %s AND e.col = %s' % (_s(group_key), _s(table), _s(column))
        if (table, column) in providers:
            new, old = '@new_provider', p_id
            date_col = 'date_created' if table == 'encounter_provider' else None
        elif (table, column) in users and (table, column) in schema.date_pairs:
            new, old = '@new_user', x_id
            date_col = schema.date_pairs[(table, column)] if match_date(table, column) else None
        else:
            sql += ("SELECT 'SKIP', %s, %s, %s, COUNT(*) FROM fix_entry e WHERE %s;\n"
                    % (_s(group_key), _s(table), _s(column), on))
            continue
        where = '%s AND t.%s = %s AND %s IS NOT NULL' % (on, column, old, new)
        if date_col:
            where += date_match(table, date_col, merge_at)
        sql += _log(log, 'update', group_key, table, 't', _join(table), where, [(column, new)])
        sql += 'UPDATE %s SET t.%s = %s%s WHERE %s;\n' % (_join(table), column, new,
                                                          _keep_stamps(schema, table, 't.', [column]), where)
        sql += _count(group_key, table, column, 'export')
    return sql


def record_match(table: str) -> Tuple[str, str]:
    """(FROM, WHERE) finding the target rows (alias t) of a fix_entry row (alias e) by the record keys of _join
    (uuid; person uuid for patient and person_address, with the address's date_created; encounter uuid and role
    for encounter_provider), for EXISTS subqueries."""
    if table == 'patient':
        return 'person k JOIN patient t ON t.patient_id = k.person_id', 'k.uuid = e.k1'
    if table == 'person_address':
        return ('person k JOIN person_address t ON t.person_id = k.person_id',
                'k.uuid = e.k1 AND ABS(TIMESTAMPDIFF(SECOND, t.date_created, e.k2)) <= %d' % TOLERANCE_S)
    if table == 'encounter_provider':
        return ('encounter k JOIN encounter_provider t ON t.encounter_id = k.encounter_id '
                'JOIN encounter_role r ON r.encounter_role_id = t.encounter_role_id', 'k.uuid = e.k1 AND r.uuid = e.k3')
    return '%s t' % table, 't.uuid = e.k1'


def ep_report_sql(label: str, schema: Schema, p_id, merge_at: str) -> str:
    """Encounter provider reports of a label's entries (run before the moves, while the rows still hold p_id;
    counts only, not errors). Changing an encounter's provider in OpenMRS voids the old row and inserts a new one.
    SELECT 'EPCHANGED', label, COUNT: imported rows (p_id, created within the window) voided on ZL Central after
    the merge; they still move (their history is the site person's), the replacement row was created after the
    window and stays. SELECT 'EPAMBIG', label, COUNT: encounters with more than one non-voided row of the entry's
    role on p_id created within the window (all of them move). '' without encounter_provider.provider_id."""
    if ('encounter_provider', 'provider_id') not in set(schema.provider_columns):
        return ''
    frm = ('fix_entry e JOIN encounter k ON k.uuid = e.k1 JOIN encounter_provider t ON t.encounter_id = k.encounter_id '
           'JOIN encounter_role r ON r.encounter_role_id = t.encounter_role_id AND r.uuid = e.k3')
    where = ("e.grp = %s AND e.tbl = 'encounter_provider' AND e.col = 'provider_id' AND t.provider_id = %s%s"
             % (_s(label), p_id, date_match('encounter_provider', 'date_created', merge_at)))
    return ("SELECT 'EPCHANGED', %s, COUNT(DISTINCT t.encounter_provider_id) FROM %s WHERE %s AND t.voided = 1 "
            "AND t.date_voided > %s;\n" % (_s(label), frm, where, _s(merge_at))
            + "SELECT 'EPAMBIG', %s, COUNT(DISTINCT a.encounter_id) FROM (SELECT t.encounter_id FROM %s WHERE %s "
              "AND t.voided = 0 GROUP BY t.encounter_id, t.encounter_role_id "
              "HAVING COUNT(DISTINCT t.encounter_provider_id) > 1) a;\n" % (_s(label), frm, where))


def ep_late_sql(label: str, schema: Schema, p_id, merge_at: str) -> str:
    """SELECT 'EPLATE', label, COUNT(*): the label's encounter_provider entries with a row of the entry's role on
    p_id created after the window and none inside it on p_id or @new_provider (where the moves put the in-window
    row). Such references may be the site's but are left because their date falls after merge + EP_WINDOW_HOURS
    (the import did not finish within the window, or merge_time is wrong), or are a later edit on ZL Central. Not an
    error in the script; the CLI warns and exits 1, as for CLINLEFT. Run after the moves, with clinical_left_sql.
    '' without encounter_provider.provider_id."""
    if ('encounter_provider', 'provider_id') not in set(schema.provider_columns):
        return ''
    frm, key = record_match('encounter_provider')
    end = 'DATE_ADD(%s, INTERVAL %d HOUR)' % (_s(merge_at), EP_WINDOW_HOURS)
    return ("SELECT 'EPLATE', %s, COUNT(*) FROM fix_entry e WHERE e.grp = %s AND e.tbl = 'encounter_provider' "
            "AND e.col = 'provider_id' AND EXISTS (SELECT 1 FROM %s WHERE %s AND t.provider_id = %s "
            "AND t.date_created > %s) AND NOT EXISTS (SELECT 1 FROM %s WHERE %s "
            "AND t.provider_id IN (%s, @new_provider) AND t.date_created <= %s);\n"
            % (_s(label), _s(label), frm, key, p_id, end, frm, key, p_id, end))


def clinical_left_sql(label: str, schema: Schema, p_id, merge_at: str) -> str:
    """SELECT 'CLINLEFT', label, table, column, COUNT(*) per CLINICAL_COLUMNS pair in the schema's provider
    columns: the label's export entries whose record still holds p_id (encounter_provider: only rows within the
    window, as export_moves_sql; later ones are left on purpose). Run after the moves; anything above 0 is a
    clinical reference still on the wrong provider."""
    sql = ''
    providers = set(schema.provider_columns)
    for table, column in CLINICAL_COLUMNS:
        if (table, column) not in providers:
            continue
        frm, key = record_match(table)
        if table == 'encounter_provider':
            key += date_match(table, 'date_created', merge_at)
        sql += ("SELECT 'CLINLEFT', %s, %s, %s, COUNT(*) FROM fix_entry e WHERE e.grp = %s AND e.tbl = %s "
                "AND e.col = %s AND EXISTS (SELECT 1 FROM %s WHERE %s AND t.%s = %s);\n"
                % (_s(label), _s(table), _s(column), _s(label), _s(table), _s(column), frm, key, column, p_id))
    return sql


def _provider_sql(person_var: str, provider_uuid: str, export_provider: Optional[dict], only_if_none: bool,
                  group_key: str, log: Optional[ChangeLog] = None) -> str:
    """Insert a provider on a person: the site provider uuid, the site provider role if it exists on the
    target, the site identifier only if no provider has it. Sets @new_provider. only_if_none: insert only when
    @new_provider is NULL (logged by uuid only then: @fix_insert)."""
    export_provider = export_provider or {}
    ident = export_provider.get('identifier') or None
    role = export_provider.get('providerRole')
    role_uuid = role.get('uuid') if isinstance(role, dict) else role
    sql = ('SET @provider_identifier = IF((SELECT COUNT(*) FROM provider WHERE identifier = %s) > 0, NULL, %s);\n'
           % (_s(ident), _s(ident)))
    cols, vals = ['person_id', 'identifier'], [person_var, '@provider_identifier']
    if role_uuid:
        sql += ('SET @provider_role = (SELECT provider_role_id FROM providermanagement_provider_role '
                'WHERE uuid = %s);\n' % _s(role_uuid))
        cols.append('provider_role_id')
        vals.append('@provider_role')
    cols += ['creator', 'date_created', 'uuid']
    vals += ['@acting', '@fix_now', _s(provider_uuid)]
    if only_if_none and log:
        sql += 'SET @fix_insert = (@new_provider IS NULL);\n'
    sql += 'INSERT INTO provider (%s) SELECT %s FROM DUAL%s;\n' % (
        ', '.join(cols), ', '.join(vals), ' WHERE @new_provider IS NULL' if only_if_none else '')
    sql += _account(group_key, 'provider')
    if only_if_none:
        sql += ('SET @new_provider = IFNULL(@new_provider, (SELECT provider_id FROM provider WHERE uuid = %s));\n'
                % _s(provider_uuid))
        sql += _log(log, 'insert', group_key, 'provider', 't', 'provider t', 't.uuid = %s AND @fix_insert = 1'
                    % _s(provider_uuid))
    else:
        sql += 'SET @new_provider = LAST_INSERT_ID();\n'
        sql += _log(log, 'insert', group_key, 'provider', 't', 'provider t', 't.provider_id = @new_provider')
    return sql


def create_account_sql(row: Row, site: Site, export_user: dict, acting_user: str, username: str, password: str,
                       salt: str, system_id: str, lock_reason: Optional[str] = None,
                       export_provider: Optional[dict] = None, group_key: Optional[str] = None,
                       log: Optional[ChangeLog] = None) -> str:
    """Create the site person's account with the site uuids; sets @new_user and @new_provider.

    Person (gender), names, and phone attributes whose type exists on the target (type name contains
    'phone'), from the site user's export; the user with the hashed password, the export's roles that exist
    on the target and the properties forcePassword=true, allowedVisitLocations=<site facility> and the
    export's defaultLocale; the provider from export_provider (the site's _provider.json). With lock_reason
    the user is created retired with that reason (users are locked, Task 12). group_key (default: the row's
    site user uuid) labels the COUNT lines. Fails the script if @new_user or @new_provider ends up NULL.

    log: each insert is logged after it, by the new row's key: person, users and provider by the id just taken
    from LAST_INSERT_ID() (before a log INSERT changes it), names and attributes by @new_person and their uuid
    (a generated one is put in @fix_uuid first), roles and properties by @new_user (a new user has no others).
    Each INSERT inserts all its rows or fails, so these are exactly the inserted rows.
    """
    grp = group_key or row.site_user_uuid
    person = export_user.get('person') or {}
    sql = 'SET @new_user = NULL, @new_person = NULL, @new_provider = NULL;\n' + _acting(acting_user)
    sql += ('INSERT INTO person (gender, creator, date_created, uuid) VALUES (%s, @acting, @fix_now, %s);\n'
            % (_s(person.get('gender') or ''), _s(row.site_person_uuid))
            + _account(grp, 'person') + 'SET @new_person = LAST_INSERT_ID();\n'
            + _log(log, 'insert', grp, 'person', 't', 'person t', 't.person_id = @new_person'))

    def uuid_of(item: dict) -> Tuple[str, str]:
        """(SET statement or '', uuid expression): a generated uuid goes into @fix_uuid, so the log finds it."""
        return ('', _s(item['uuid'])) if item.get('uuid') else ('SET @fix_uuid = UUID();\n', '@fix_uuid')

    for n in person.get('names') or []:
        pre, uuid = uuid_of(n)
        sql += pre + ('INSERT INTO person_name (person_id, preferred, given_name, middle_name, family_name, creator, '
                      'date_created, uuid) VALUES (@new_person, %d, %s, %s, %s, @acting, @fix_now, %s);\n'
                      % (1 if n.get('preferred') else 0, _s(n.get('givenName')), _s(n.get('middleName')),
                         _s(n.get('familyName')), uuid))
        sql += _account(grp, 'person_name')
        sql += _log(log, 'insert', grp, 'person_name', 't', 'person_name t',
                    't.person_id = @new_person AND t.uuid = %s' % uuid)
    for a in person.get('attributes') or []:
        type_uuid = (a.get('attributeType') or {}).get('uuid')
        if not type_uuid or a.get('value') is None:
            continue
        pre, uuid = uuid_of(a)
        sql += pre + ("INSERT INTO person_attribute (person_id, value, person_attribute_type_id, creator, "
                      "date_created, uuid) SELECT @new_person, %s, person_attribute_type_id, @acting, @fix_now, %s "
                      "FROM person_attribute_type WHERE uuid = %s AND name LIKE '%%phone%%';\n"
                      % (_s(a['value']), uuid, _s(type_uuid)))
        sql += _account(grp, 'person_attribute')
        sql += _log(log, 'insert', grp, 'person_attribute', 't', 'person_attribute t',
                    't.person_id = @new_person AND t.uuid = %s' % uuid)
    retired = ('1, @acting, @fix_now, %s' % _s(lock_reason)) if lock_reason else '0, NULL, NULL, NULL'
    sql += ('INSERT INTO users (system_id, username, password, salt, creator, date_created, person_id, retired, '
            'retired_by, date_retired, retire_reason, uuid) VALUES (%s, %s, %s, %s, @acting, @fix_now, @new_person, '
            '%s, %s);\n'
            % (_s(system_id), _s(username), _s(openmrs_hash(password, salt)), _s(salt), retired,
               _s(row.site_user_uuid))
            + _account(grp, 'users') + 'SET @new_user = LAST_INSERT_ID();\n'
            + _log(log, 'insert', grp, 'users', 't', 'users t', 't.user_id = @new_user'))
    roles = [r.get('uuid') for r in export_user.get('roles') or [] if isinstance(r, dict) and r.get('uuid')]
    if roles:
        sql += ('INSERT INTO user_role (user_id, role) SELECT @new_user, role FROM role WHERE uuid IN (%s);\n'
                % ', '.join(_s(r) for r in roles)) + _account(grp, 'user_role')
        sql += _log(log, 'insert', grp, 'user_role', 't', 'user_role t', 't.user_id = @new_user')
    props = [('forcePassword', 'true'), ('allowedVisitLocations', site.facility)]
    locale = (export_user.get('userProperties') or {}).get('defaultLocale')
    if locale:
        props.append(('defaultLocale', locale))
    sql += ('INSERT INTO user_property (user_id, property, property_value) VALUES %s;\n'
            % ', '.join('(@new_user, %s, %s)' % (_s(k), _s(v)) for k, v in props)) + _account(grp, 'user_property')
    sql += _log(log, 'insert', grp, 'user_property', 't', 'user_property t', 't.user_id = @new_user',
                'property_value')
    sql += _provider_sql('@new_person', row.site_provider_uuid, export_provider, False, grp, log)
    return sql + _guard('@new_user IS NULL OR @new_provider IS NULL')


def reuse_account_sql(row: Row, reuse_uuid: str, site: Site, acting_user: str,
                      export_provider: Optional[dict] = None, group_key: Optional[str] = None,
                      log: Optional[ChangeLog] = None) -> str:
    """Use an existing account: @new_user is it, @new_provider its person's provider (non-retired first, then
    the lowest id); if the person has none, one is created with the site provider uuid (see _provider_sql).
    Fails the script, before any change, if the account is not found. Safe to run again."""
    grp = group_key or row.site_user_uuid
    q = _s(reuse_uuid)
    return ('SET @new_user = NULL, @new_person = NULL, @new_provider = NULL;\n' + _acting(acting_user)
            + 'SET @new_user = (SELECT user_id FROM users WHERE uuid = %s);\n' % q
            + 'SET @new_person = (SELECT person_id FROM users WHERE uuid = %s);\n' % q
            + _guard('@new_user IS NULL OR @new_person IS NULL')
            + 'SET @new_provider = (SELECT provider_id FROM provider WHERE person_id = @new_person '
              'ORDER BY retired, provider_id LIMIT 1);\n'
            + _provider_sql('@new_person', row.site_provider_uuid, export_provider, True, grp, log)
            + _guard('@new_user IS NULL OR @new_provider IS NULL'))


def _sets(sets: List[Tuple[str, str]], alias: str = '') -> str:
    return ', '.join('%s%s = %s' % (alias, c, v) for c, v in sets)


def retire_and_wipe_sql(x_id: int, acting_user: str, reason: str, group_key: str = '',
                        log: Optional[ChangeLog] = None) -> str:
    """Retire X again and wipe the login state the merge copied onto it (password, salt, secret question and
    answer, second-factor properties), recording the acting user as changed_by. allowedVisitLocations stays.
    Safe to run again: X already retired with `reason` and wiped is left as it is (0 rows)."""
    sets = [('retired', '1'), ('retired_by', '@acting'), ('date_retired', '@fix_now'), ('retire_reason', _s(reason)),
            ('password', 'NULL'), ('salt', 'NULL'), ('secret_question', 'NULL'), ('secret_answer', 'NULL'),
            ('changed_by', '@acting'), ('date_changed', '@fix_now')]
    where = ('user_id = %d AND NOT (retired = 1 AND retire_reason <=> %s AND password IS NULL AND salt IS NULL '
             'AND secret_question IS NULL AND secret_answer IS NULL)' % (x_id, _s(reason)))
    wipe = 'user_id = %d AND property IN (%s)' % (x_id, ', '.join(_s(p) for p in SECOND_FACTOR_PROPERTIES))
    return (_acting(acting_user)
            + _log(log, 'update', group_key, 'users', 't', 'users t', where, sets)
            + 'UPDATE users SET %s%s WHERE %s;\n' % (_sets(sets), _keep_stamps(log and log.schema, 'users', '',
                                                                                 [c for c, _ in sets]), where)
            + _account(group_key, 'users')
            + _log(log, 'delete', group_key, 'user_property', 't', 'user_property t', wipe, 'property_value')
            + 'DELETE FROM user_property WHERE %s;\n' % wipe
            + _account(group_key, 'user_property'))


def merge_local(merge_time_utc: datetime, tz: ZoneInfo) -> str:
    """The merge time (aware, UTC) as server-local wall clock 'YYYY-MM-DD HH:MM:SS' (DST-aware)."""
    return merge_time_utc.astimezone(tz).strftime('%Y-%m-%d %H:%M:%S')


def exclude_key(group_key: str) -> str:
    """The fix_entry group holding the entries of later_site_entries for a group."""
    return group_key + EXCLUDE_SUFFIX


def later_sources(settings: Settings, site: str, central_user_uuid: str, central_provider_uuid: str,
                  _cache: Optional[Dict[Path, List[Tuple[str, str]]]] = None) -> List[Tuple[str, Set[str], Set[str]]]:
    """(later site, its source users mapped to X, its source providers mapped to P) for every site merged after
    `site`, in merge order (also when nothing was mapped to X / P). Reads each later site's user_mappings and
    provider_mappings (checks.later_site_problems makes sure they are configured); ValueError if one is not."""
    cache = _cache if _cache is not None else {}

    def mapped(path: Path, target: str) -> Set[str]:
        if path not in cache:
            cache[path] = load_mapping_file(path)
        return {src for src, tgt in cache[path] if tgt == target.lower()}

    out = []
    for later in settings.sites.values():
        if later.merge_time <= settings.sites[site].merge_time:
            continue
        if later.user_mappings is None or later.provider_mappings is None:
            raise ValueError('%s: user_mappings and provider_mappings are needed' % later.name)
        out.append((later.name, mapped(later.user_mappings, central_user_uuid),
                    mapped(later.provider_mappings, central_provider_uuid)))
    return out


def exclude_entries(entries: List[Entry], merge_time_utc: datetime, tz: ZoneInfo) -> List[Entry]:
    """A later site's entries as the case 2 exclusion loads them: encounter_provider entries of columns paired
    with date_created (provider_id, creator) carry, instead of the export's date, that site's cutoff: its merge time
    (server-local) + EP_WINDOW_HOURS, so _not_imported matches them by the window rule as export_moves_sql would.
    Other entries are unchanged."""
    cutoff = (datetime.strptime(merge_local(merge_time_utc, tz), '%Y-%m-%d %H:%M:%S')
              + timedelta(hours=EP_WINDOW_HOURS)).strftime('%Y-%m-%d %H:%M:%S')
    return [replace(e, date=cutoff) if e.table == 'encounter_provider' and e.column in ('provider_id', 'creator')
            else e for e in entries]


def later_site_entries(settings: Settings, site: str, central_user_uuid: str,
                       central_provider_uuid: str) -> List[Entry]:
    """Export entries of the sites merged after `site` whose user / provider was mapped onto X / P: the records
    those imports brought in under X / P (load them with load_entries_sql under exclude_key(group_key)).
    Reads the later sites' exports itself; plan_group takes them from entries_by_site instead."""
    out: List[Entry] = []
    for name, users, providers in later_sources(settings, site, central_user_uuid, central_provider_uuid):
        if users or providers:
            out += exclude_entries(collect_entries(settings.sites[name].exports, users, providers,
                                                   settings.server_timezone),
                                   settings.sites[name].merge_time, settings.server_timezone)
    return out


def _not_imported(exclude: str, table: str, column: str, date_col: Optional[str]) -> str:
    """' AND NOT EXISTS (...)': the row's column is not one a later site's import set (fix_entry group
    `exclude`), matched as export_moves_sql matches: by uuid, by person uuid (patient; person_address with its
    date_created), by encounter uuid and role (encounter_provider), and, when date_col is given, the paired date
    (within a second; an entry without a date matches any). encounter_provider's date_created uses the window
    instead: at or before the entry's dt, which exclude_entries set to its own site's cutoff (merge + 10 hours).
    Uses fix_entry's (grp, tbl, col, k1) key."""
    if table == 'patient':
        key = 'e.k1 = (SELECT uuid FROM person WHERE person_id = t.patient_id)'
    elif table == 'person_address':
        key = ('e.k1 = (SELECT uuid FROM person WHERE person_id = t.person_id) '
               'AND ABS(TIMESTAMPDIFF(SECOND, t.date_created, e.k2)) <= %d' % TOLERANCE_S)
    elif table == 'encounter_provider':
        key = ('e.k1 = (SELECT uuid FROM encounter WHERE encounter_id = t.encounter_id) '
               'AND e.k3 = (SELECT uuid FROM encounter_role WHERE encounter_role_id = t.encounter_role_id)')
    else:
        key = 'e.k1 = t.uuid'
    if date_col and table == 'encounter_provider' and date_col == 'date_created':
        key += ' AND (e.dt IS NULL OR t.date_created <= e.dt)'
    elif date_col:
        key += ' AND (e.dt IS NULL OR ABS(TIMESTAMPDIFF(SECOND, t.%s, e.dt)) <= %d)' % (date_col, TOLERANCE_S)
    return (' AND NOT EXISTS (SELECT 1 FROM fix_entry e WHERE e.grp = %s AND e.tbl = %s AND e.col = %s AND %s)'
            % (_s(exclude), _s(table), _s(column), key))


def _since_condition(table: str, column: str, old: int, date_col: str, merge_at: str, exclude: str,
                     dated: bool, guard: str = '') -> str:
    """WHERE of a since-merge move (target alias t): column = old, date_col after the merge, the guard (e.g.
    ' AND @new_user IS NOT NULL'), and, for a (table, column) an export can hold, not one a later site's import
    set (see _not_imported; matched with the date when `dated` and match_date say so, as export_moves_sql)."""
    cond = 't.%s = %d AND t.%s > %s%s' % (column, old, date_col, _s(merge_at), guard)
    if (table, column) in layout_columns():
        cond += _not_imported(exclude, table, column, date_col if dated and match_date(table, column) else None)
    return cond


def encounter_locations_sql(group_key: str, schema: Schema, x_id: int, merge_at: str, exclude: str) -> str:
    """Case 2: SELECT 'ENCLOC', '<group>', <location name or '(none)'>, COUNT(*) per location of the encounters
    whose creator the since-merge moves would move (same WHERE). Run it just before those moves."""
    date_col = schema.date_pairs.get(('encounter', 'creator'))
    if not date_col:
        return ''
    return ("SELECT 'ENCLOC', %s, IFNULL(l.name, '(none)'), COUNT(*) FROM encounter t "
            "LEFT JOIN location l ON l.location_id = t.location_id WHERE %s GROUP BY t.location_id, l.name;\n"
            % (_s(group_key), _since_condition('encounter', 'creator', x_id, date_col, merge_at, exclude, True)))


def since_merge_moves_sql(group_key: str, schema: Schema, x_id: int, p_id: int, merge_at: str,
                          exclude: str, log: Optional[ChangeLog] = None) -> str:
    """Case 2: move to @new_user / @new_provider everything X / P did on ZL Central after the merge (merge_at:
    server-local 'YYYY-MM-DD HH:MM:SS', see merge_local).

    Starts with the encounters-by-location lines (encounter_locations_sql). A user column (not on an account
    table) moves where it is x_id and its paired date is after the merge; a provider column in
    PROVIDER_ACT_COLUMNS moves where it is p_id and the row's date_created is after the merge. Rows a later
    site's import brought in under X / P (the fix_entry group `exclude`, from later_site_entries) stay; the check
    is added only for (table, column) pairs an export can hold (exports.layout_columns). Run after
    export_moves_sql, so it only counts what those left. Not moved, only reported with a
    (tag, '<group>', '<table>', '<column>', COUNT(*)) line:
    'NODATE' a column without such a date; 'SKIP' a provider column not in PROVIDER_ACT_COLUMNS (P's rows, after
    the merge where the table has date_created); 'NOFK' an audit column without a foreign key
    (schema.unkeyed_audit_columns; X's rows, after the merge where the column is creator and the table has
    date_created).
    Safe to run again, but must NOT run once the swap is done (TargetState.swap_done): by then X may be the
    ZL Central person's again, and their new work would move.
    """
    q = lambda v: _s(v)
    report = lambda tag, table, column, where: ("SELECT '%s', %s, %s, %s, COUNT(*) FROM %s WHERE %s;\n"
                                                % (tag, q(group_key), q(table), q(column), table, where))
    after = lambda date_col: ' AND %s > %s' % (date_col, q(merge_at))

    def move(table, column, new, old, date_col, dated):
        where = _since_condition(table, column, old, date_col, merge_at, exclude, dated, ' AND %s IS NOT NULL' % new)
        return (_log(log, 'update', group_key, table, 't', '%s t' % table, where, [(column, new)])
                + 'UPDATE %s t SET t.%s = %s%s WHERE %s;\n' % (table, column, new,
                                                              _keep_stamps(schema, table, 't.', [column]), where)
                + _count(group_key, table, column, 'since-merge'))

    sql = encounter_locations_sql(group_key, schema, x_id, merge_at, exclude)
    for table, column in schema.user_columns:
        if table in ACCOUNT_TABLES:
            continue
        date_col = schema.date_pairs.get((table, column))
        if not date_col:
            sql += report('NODATE', table, column, '%s = %d' % (column, x_id))
            continue
        sql += move(table, column, '@new_user', x_id, date_col, True)
    for table, column in schema.provider_columns:
        if table in ACCOUNT_TABLES:
            continue
        dated = table in schema.has_date_created
        if (table, column) not in PROVIDER_ACT_COLUMNS:
            sql += report('SKIP', table, column, '%s = %d%s' % (column, p_id, after('date_created') if dated else ''))
        elif not dated:
            sql += report('NODATE', table, column, '%s = %d' % (column, p_id))
        else:
            # export moves match provider columns by record only, except encounter providers (also by date)
            sql += move(table, column, '@new_provider', p_id, 'date_created', table == 'encounter_provider')
    for table, column in schema.unkeyed_audit_columns:
        dated = column == 'creator' and table in schema.has_date_created
        sql += report('NOFK', table, column, '%s = %d%s' % (column, x_id, after('date_created') if dated else ''))
    return sql


def swap_sql(x_id: int, original_username: str, central_username: str, acting_user: str, x_retired_before: bool,
             reset_password: Optional[Tuple[str, str]], group_key: str = '', log: Optional[ChangeLog] = None) -> str:
    """Case 2: give the new account (@new_user) X's login, and X the '-central' name.

    The new account gets X's password, salt, secret question and answer, X's user properties in
    SWAP_PROPERTIES (each replacing the new account's; one X lacks keeps the new account's, apart from
    forcePassword, which is dropped) and X's roles (those it lacks). X is renamed to central_username first
    (usernames are unique), then the new account to original_username. X loses its password, salt, secret question
    and answer, second-factor properties, forcePassword, loginAttempts and lockoutTimestamp; then it is retired
    again (x_retired_before) or gets reset_password (hash, salt) with forcePassword=true. group_key labels the
    COUNT lines (source 'swap'; the renames are columns username_x / username_new). Fails the script, before
    any change, if @new_user is NULL or X has no password or salt to copy (already wiped).

    log: updates and deletes are logged before, inserts after. The copied properties are found by joining the
    new account's rows to X's (after the delete, every such row was just inserted). The roles are logged before
    their INSERT: the keys that do not exist yet, which a plain INSERT of the same rows then adds (all or error).
    """
    if not x_retired_before and not reset_password:
        raise ValueError('X needs retiring or a reset password')
    props = ', '.join(_s(p) for p in SWAP_PROPERTIES)
    count = lambda table, column: _count(group_key, table, column, 'swap')
    sql = _guard('@new_user IS NULL OR NOT EXISTS (SELECT 1 FROM users WHERE user_id = %d AND password IS NOT NULL '
                 'AND salt IS NOT NULL)' % x_id) + _acting(acting_user)
    copy = [('password', 'x.password'), ('salt', 'x.salt'), ('secret_question', 'x.secret_question'),
            ('secret_answer', 'x.secret_answer'), ('changed_by', '@acting'), ('date_changed', '@fix_now')]
    frm = 'users n JOIN users x ON x.user_id = %d' % x_id
    sql += _log(log, 'update', group_key, 'users', 'n', frm, 'n.user_id = @new_user', copy)
    schema = log.schema if log else None
    sql += ('UPDATE %s SET %s%s WHERE n.user_id = @new_user;\n'
            % (frm, _sets(copy, 'n.'), _keep_stamps(schema, 'users', 'n.', [c for c, _ in copy]))
            + count('users', 'password'))
    frm = 'user_property n LEFT JOIN user_property x ON x.user_id = %d AND x.property = n.property' % x_id
    where = ("n.user_id = @new_user AND n.property IN (%s) AND (x.user_id IS NOT NULL OR n.property = 'forcePassword')"
             % props)
    sql += _log(log, 'delete', group_key, 'user_property', 'n', frm, where, 'property_value')
    sql += 'DELETE n FROM %s WHERE %s;\n' % (frm, where) + count('user_property', 'new')
    sql += ('INSERT INTO user_property (user_id, property, property_value) SELECT @new_user, property, '
            'property_value FROM user_property WHERE user_id = %d AND property IN (%s);\n' % (x_id, props)
            + count('user_property', 'copied'))
    sql += _log(log, 'insert', group_key, 'user_property', 'n',
                'user_property n JOIN user_property x ON x.user_id = %d AND x.property = n.property' % x_id,
                'n.user_id = @new_user AND n.property IN (%s)' % props, 'property_value')
    roles = ('x.user_id = %d AND NOT EXISTS (SELECT 1 FROM user_role n WHERE n.user_id = @new_user AND n.role = x.role)'
             % x_id)
    sql += _log(log, 'insert', group_key, 'user_role', 'x', 'user_role x', roles,
                keys={'user_id': '@new_user', 'role': 'x.role'})
    sql += ('INSERT INTO user_role (user_id, role) SELECT @new_user, x.role FROM user_role x WHERE %s;\n' % roles
            + count('user_role', 'role'))

    def update(sets, where, column):
        return (_log(log, 'update', group_key, 'users', 't', 'users t', where, sets)
                + 'UPDATE users SET %s%s WHERE %s;\n' % (_sets(sets), _keep_stamps(schema, 'users', '',
                                                                                    [c for c, _ in sets]), where)
                + count('users', column))

    sql += update([('username', _s(central_username)), ('changed_by', '@acting'), ('date_changed', '@fix_now')],
                  'user_id = %d' % x_id, 'username_x')
    sql += update([('username', _s(original_username))], 'user_id = @new_user', 'username_new')
    if x_retired_before:
        login = [('password', 'NULL'), ('salt', 'NULL'), ('retired', '1'), ('retired_by', '@acting'),
                 ('date_retired', '@fix_now'), ('retire_reason', _s(REACTIVATED_REASON))]
    else:
        login = [('password', _s(reset_password[0])), ('salt', _s(reset_password[1]))]
    sql += update(login + [('secret_question', 'NULL'), ('secret_answer', 'NULL'), ('changed_by', '@acting'),
                           ('date_changed', '@fix_now')], 'user_id = %d' % x_id, 'x_login')
    wipe = 'user_id = %d AND property IN (%s)' % (x_id, ', '.join(_s(p) for p in SECOND_FACTOR_PROPERTIES
                                                                   + X_WIPED_PROPERTIES))
    sql += _log(log, 'delete', group_key, 'user_property', 't', 'user_property t', wipe, 'property_value')
    sql += 'DELETE FROM user_property WHERE %s;\n' % wipe + count('user_property', 'x_wiped')
    if not x_retired_before:
        sql += ("INSERT INTO user_property (user_id, property, property_value) VALUES (%d, 'forcePassword', 'true');\n"
                % x_id) + count('user_property', 'x_force')
        sql += _log(log, 'insert', group_key, 'user_property', 't', 'user_property t',
                    "t.user_id = %d AND t.property = 'forcePassword'" % x_id, 'property_value')
    return sql


def row_label(group_key: str, row: Row) -> str:
    """The fix_entry group and COUNT label of a later (same_person_as) row's export moves: '<group key>:<site>'.
    The owner row's are the group key itself."""
    return '%s:%s' % (group_key, row.site)


def _pick(entries: Iterable[Entry], users: Set[str], providers: Set[str]) -> List[Entry]:
    """The entries whose site value is one of `users` (user columns) or `providers` (provider columns)."""
    return [e for e in entries
            if e.site_value in (users if e.column in USER_ENTRY_COLUMNS else providers)]


def _row_entries(entries_by_site: Dict[str, List[Entry]], row: Row) -> List[Entry]:
    """The row's export entries: its site user's and those of every provider in its provider set
    (checks.row_providers: site_provider_uuid and the site person's other providers mapped onto P)."""
    if row.site not in entries_by_site:
        raise ValueError('%s: no entries collected for this site' % row.site)
    return _pick(entries_by_site[row.site], {row.site_user_uuid}, row_providers(row))


def _mapped_json(export_dirs: List[Path], uuid: str, suffix: str) -> Optional[dict]:
    """The mapped_to_existing/<uuid><suffix> export file (the site's _user.json / _provider.json), or None."""
    path = mapped_file(export_dirs, uuid + suffix)
    return json.loads(path.read_text(encoding='utf-8')) if path else None


def entry_sources(selected: List[Tuple[Group, List[Row]]], settings: Settings,
                  states: Optional[Dict[str, TargetState]] = None) -> Dict[str, Tuple[Set[str], Set[str]]]:
    """Per site, the site users and providers whose export entries the plans need: each selected row's own (its
    site user and its provider set, checks.row_providers), and for a selected case 2 owner row whose swap is not done (per `states`, if given) the later sites' users
    and providers mapped onto X / P (its since-merge exclusion), also for sites not selected by --site."""
    out: Dict[str, Tuple[Set[str], Set[str]]] = {}
    cache: Dict[Path, List[Tuple[str, str]]] = {}

    def add(site, users, providers):
        u, p = out.setdefault(site, (set(), set()))
        u.update(users)
        p.update(providers)

    for g, rows in selected:
        for r in rows:
            add(r.site, {r.site_user_uuid}, row_providers(r))
        o = g.owner
        state = (states or {}).get(o.site_user_uuid)
        if any(r is o for r in rows) and o.case == '2' and not (state and state.swap_done):
            for name, users, providers in later_sources(settings, o.site, o.central_user_uuid,
                                                        o.central_provider_uuid, cache):
                add(name, users, providers)
    return out


def row_record_counts(selected: List[Tuple[Group, List[Row]]],
                      entries_by_site: Dict[str, List[Entry]]) -> Dict[Tuple[str, str], int]:
    """Per case retire row of the selected groups, keyed (site, site_user_uuid): the number of export entries the
    row's moves would collect (_row_entries: its site user's and its provider set's), for checks.retire_problems."""
    return {(r.site, r.site_user_uuid): len(_row_entries(entries_by_site, r))
            for _, rows in selected for r in rows if r.case == 'retire'}


def collect_by_site(settings: Settings, sources: Dict[str, Tuple[Set[str], Set[str]]]) -> Dict[str, List[Entry]]:
    """entries_by_site for plan_group: one pass over each site's exports for the users and providers of
    entry_sources."""
    return {site: collect_entries(settings.sites[site].exports, users, providers, settings.server_timezone)
            for site, (users, providers) in sources.items()}


@dataclass
class GroupPlan:
    """One group's transaction. passwords: (username, password) of the logins this run creates or resets, as
    they will be after it (a case 2 new account takes X's password, so it has none here). entries:
    (fix_entry group, entry) for run_script to load: the group key, '<key>:exclude' (case 2) and row_label of
    later rows. sql: the statements after loading. rows: the rows planned. later_sites: the sites in the case 2
    exclusion."""
    key: str
    group: Group
    passwords: List[Tuple[str, str]]
    sql: str
    entries: List[Tuple[str, Entry]] = field(default_factory=list)
    rows: List[Row] = field(default_factory=list)
    later_sites: List[str] = field(default_factory=list)


def plan_group(group: Group, state: TargetState, settings: Settings, schema: Schema,
               entries_by_site: Dict[str, List[Entry]], next_user_id: Iterator[int],
               rows: Optional[List[Row]] = None, lock_reason: Optional[str] = None,
               x_has_case2: bool = False) -> GroupPlan:
    """The SQL of one group (key: the owner's site user uuid), for the rows select_site picked (`rows`, default
    all), skipping what an earlier run did.

    Owner row: case 1 creates the account (named new_username), or reuses reuse_account_uuid; case 2 creates it
    as '<X's username>-fixtmp'. If the account exists already (an earlier run) it is only looked up: no create,
    no password, no system id. Then the export moves; case 2 then (unless the swap is done) loads the later
    sites' entries under exclude_key, reports 'LATER' per later site (with the number of its entries excluded)
    and the encounters by location, moves what
    X / P did since the merge and swaps the logins (X's reset password made here when X was not retired before
    the merge). Later rows (same_person_as), in merge order, move their own site's entries from their own row's
    Central user and provider (@row_x / @row_p, looked up by uuid; the script fails if either is missing) onto
    the owner's account, looked up by the owner's site user uuid (or reuse uuid) when the owner's row is not
    planned. Each row's export moves use its own site's merge time (encounter provider window), are preceded by
    ep_report_sql and followed by clinical_left_sql and ep_late_sql (case 2 owner: after the since-merge moves). Case 1 ends by retiring and wiping X again if a merge reactivated it, unless x_has_case2 (another
    group on X is case 2: its swap decides X's final state, and must still find X's password).

    entries_by_site needs each planned row's site and, for a case 2 owner whose swap is not done, every later
    site (see entry_sources). New system ids come from next_user_id (luhn_system_id). lock_reason: create new
    accounts locked (users are locked, Task 12). Every change is logged (changelog.ChangeLog); a table it changes
    with no primary key or one of more than two columns stops the plan (ValueError).
    """
    log = ChangeLog(schema)
    o = group.owner
    key = o.site_user_uuid
    rows = list(group.rows if rows is None else rows)
    acting = settings.acting_user
    x, p = state.central_user_id, state.central_provider_id
    if p is None:
        raise ValueError('%s %s: ZL Central provider not found' % (o.site, o.username))
    owner_site = settings.sites[o.site]
    merge_at = lambda site: merge_local(settings.sites[site].merge_time, settings.server_timezone)
    export_provider = _mapped_json(owner_site.exports, o.site_provider_uuid, '_provider.json')
    plan = GroupPlan(key, group, [], '', rows=rows)

    if any(r is o for r in rows):
        own = _row_entries(entries_by_site, o)
        plan.entries += [(key, e) for e in own]
        if o.reuse_account_uuid:
            plan.sql += reuse_account_sql(o, o.reuse_account_uuid, owner_site, acting, export_provider, key, log)
        elif state.existing_new_account_id is not None:
            plan.sql += reuse_account_sql(o, o.site_user_uuid, owner_site, acting, export_provider, key, log)
        else:
            password, salt = random_password(), new_salt()
            username = state.x_username + TEMP_SUFFIX if o.case == '2' else o.new_username
            if o.case != '2':
                plan.passwords.append((username, password))
            export_user = _mapped_json(owner_site.exports, o.site_user_uuid, '_user.json')
            if export_user is None:
                raise ValueError('%s %s: site user export file not found' % (o.site, o.username))
            plan.sql += create_account_sql(o, owner_site, export_user, acting, username, password, salt,
                                           luhn_system_id(next(next_user_id)), lock_reason, export_provider, key,
                                           log)
        plan.sql += ep_report_sql(key, schema, p, merge_at(o.site))
        plan.sql += export_moves_sql(key, schema, x, p, own, merge_at(o.site), log)
        if o.case != '2' or state.swap_done:
            plan.sql += clinical_left_sql(key, schema, p, merge_at(o.site)) + ep_late_sql(key, schema, p,
                                                                                          merge_at(o.site))
        else:
            exclude = exclude_key(key)
            for name, users, providers in later_sources(settings, o.site, o.central_user_uuid,
                                                        o.central_provider_uuid):
                if name not in entries_by_site:
                    raise ValueError('%s: no entries collected for later site %s' % (o.site, name))
                picked = exclude_entries(_pick(entries_by_site[name], users, providers),
                                         settings.sites[name].merge_time, settings.server_timezone)
                plan.later_sites.append(name)
                plan.entries += [(exclude, e) for e in picked]
                plan.sql += "SELECT 'LATER', %s, %s, %d;\n" % (_s(key), _s(name), len(picked))
            plan.sql += since_merge_moves_sql(key, schema, x, p, merge_at(o.site), exclude, log)
            plan.sql += clinical_left_sql(key, schema, p, merge_at(o.site)) + ep_late_sql(key, schema, p,
                                                                                          merge_at(o.site))
            reset = None
            if not state.retired_before_merge:
                password, salt = random_password(), new_salt()
                reset = (openmrs_hash(password, salt), salt)
                plan.passwords.append((state.x_username + CENTRAL_SUFFIX, password))
            plan.sql += swap_sql(x, state.x_username, state.x_username + CENTRAL_SUFFIX, acting,
                                 state.retired_before_merge, reset, key, log)
    else:
        # the owner's site ran earlier: find its account
        plan.sql += reuse_account_sql(o, o.reuse_account_uuid or o.site_user_uuid, owner_site, acting,
                                      export_provider, key, log)
    for r in rows:
        if r is o:
            continue
        label = row_label(key, r)
        own = _row_entries(entries_by_site, r)
        plan.entries += [(label, e) for e in own]
        plan.sql += ('SET @row_x = (SELECT user_id FROM users WHERE uuid = %s);\n' % _s(r.central_user_uuid)
                     + 'SET @row_p = (SELECT provider_id FROM provider WHERE uuid = %s);\n'
                     % _s(r.central_provider_uuid)
                     + _guard('@row_x IS NULL OR @row_p IS NULL'))
        plan.sql += ep_report_sql(label, schema, '@row_p', merge_at(r.site))
        plan.sql += export_moves_sql(label, schema, '@row_x', '@row_p', own, merge_at(r.site), log)
        plan.sql += (clinical_left_sql(label, schema, '@row_p', merge_at(r.site))
                     + ep_late_sql(label, schema, '@row_p', merge_at(r.site)))
    if o.case == '1' and state.retired_before_merge and not x_has_case2:
        plan.sql += retire_and_wipe_sql(x, acting, REACTIVATED_REASON, key, log)
    return plan


def plan_retire(group: Group, state: TargetState, settings: Settings, schema: Schema,
                rows: Optional[List[Row]] = None, retire: bool = True) -> GroupPlan:
    """Case retire (key: the owner's site user uuid): no account, no moves, no provider change. X is retired again
    and its password, salt, secret question and answer and second factor wiped, by retire_and_wipe_sql as case 1
    does for a reactivated X (logged; safe to run again: 0 rows once done). retire=False when another group decides
    X in this run (a case 1 group that retires it, a case 2 group's swap, or an earlier retire group on X): then
    the plan has no SQL. checks.retire_problems refuses a row whose X the merge did not reactivate; such a state
    here is a ValueError."""
    o = group.owner
    if retire and not state.retired_before_merge:
        raise ValueError('%s %s: retire but X was not reactivated by this merge' % (o.site, o.username))
    plan = GroupPlan(o.site_user_uuid, group, [], '', rows=list(group.rows if rows is None else rows))
    if retire:
        plan.sql = retire_and_wipe_sql(state.central_user_id, settings.acting_user, REACTIVATED_REASON, plan.key,
                                       ChangeLog(schema))
    return plan


def build_plans(selected: List[Tuple[Group, List[Row]]], states: Dict[str, TargetState], settings: Settings,
                schema: Schema, entries_by_site: Dict[str, List[Entry]], max_user_id: int,
                lock_reason: Optional[str] = None, *, all_groups: List[Group]) -> List[GroupPlan]:
    """plan_group (plan_retire for a case retire group) for each selected group (select_site), in order; new system
    ids from max_user_id + 1. all_groups: every group of the full CSVs (not only the selected site's), to find the
    ZL Central accounts with a case 2 group (x_has_case2).

    X is retired and wiped once per run: a retire group adds nothing (no SQL) when X has a case 2 group (its swap
    decides X), when a selected case 1 group retires X (X in that group's own sites' logs), or when an earlier
    retire group of this run already does."""
    case2 = {g.central_user_uuid for g in all_groups if any(r.case == '2' for r in g.rows)}
    by_case1 = {g.central_user_uuid for g, _ in selected
                if g.owner.case == '1' and states[g.owner.site_user_uuid].retired_before_merge}
    ids = count(max_user_id + 1)
    plans, retired = [], set()
    for g, rows in selected:
        state = states[g.owner.site_user_uuid]
        if g.owner.case == 'retire':
            x = g.central_user_uuid
            retire = x not in case2 and x not in by_case1 and x not in retired
            if retire:
                retired.add(x)
            plans.append(plan_retire(g, state, settings, schema, rows, retire))
        else:
            plans.append(plan_group(g, state, settings, schema, entries_by_site, ids, rows, lock_reason,
                                    x_has_case2=g.central_user_uuid in case2))
    return plans


def run_script(plans: List[GroupPlan], apply: bool, entries_note: Optional[str] = None,
               run_id: Optional[str] = None) -> str:
    """The whole run: SET autocommit=0, REPEATABLE READ (so the log's INSERT ... SELECT locks the rows it reads
    and they cannot change before the UPDATE that follows), @fix_run = run_id (default: now, YYYYMMDD-HHMMSS),
    the change log table (changelog.table_sql: a real one with --apply, before any transaction, a temporary one for
    a dry run). Then per group START TRANSACTION, @fix_now = NOW(), @fix_log_from (the last log_id so far), its
    entries, its SQL, a SELECT 'LOGROWS', '<label>', <log rows> line per label (group key or row_label) with log
    rows (those after @fix_log_from), the group's fix_entry rows
    deleted, COMMIT (apply) or ROLLBACK (dry run), then SELECT 'DONE', '<key>' (so a DONE line means the group's
    transaction ended). Run without --force: the first error stops the script, and the open transaction is rolled
    back when the connection closes.

    entries_note: instead of the entry INSERTs, a comment '-- entries: see <note> (group <g>: <n> rows)' (for
    the plan file; such a script is for reading, not running)."""
    run_id = run_id or datetime.now().strftime('%Y%m%d-%H%M%S')
    out = ('SET autocommit=0;\nSET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ;\n'
           'SET @fix_run = %s;\n' % _s(run_id) + log_table_sql(temporary=not apply))
    for plan in plans:
        by_group: Dict[str, List[Entry]] = {plan.key: []}
        for grp, e in plan.entries:
            by_group.setdefault(grp, []).append(e)
        out += ('START TRANSACTION;\nSET @fix_now = NOW();\n'
                'SET @fix_log_from = (SELECT IFNULL(MAX(log_id), 0) FROM %s);\n' % LOG_TABLE)
        for grp, entries in by_group.items():
            if entries_note is None:
                out += load_entries_sql(entries, grp)
            elif entries:
                out += '-- entries: see %s (group %s: %d rows)\n' % (entries_note, grp, len(entries))
        out += plan.sql
        out += ("SELECT 'LOGROWS', grp, COUNT(*) FROM %s WHERE log_id > @fix_log_from AND run_id = @fix_run "
                "GROUP BY grp;\n" % LOG_TABLE)
        out += 'DELETE FROM fix_entry WHERE grp IN (%s);\n' % ', '.join(_s(g) for g in by_group)
        out += ('COMMIT;\n' if apply else 'ROLLBACK;\n') + "SELECT 'DONE', %s;\n" % _s(plan.key)
    return out


def parse_counts(rows: List[List[Optional[str]]]) -> Tuple[Dict[str, List[Tuple[str, str, str, int]]], List[str]]:
    """From run_script's output (or MysqlError.rows): COUNT lines per label (group key, or row_label for a later
    row) as (table, column, source, rows), and the keys of the groups that got to DONE, in order. Counts of a
    group without a DONE line (the failed group, rolled back) are left out."""
    done = [r[1] for r in rows if r and r[0] == 'DONE' and len(r) == 2]
    finished = set(done)
    counts: Dict[str, List[Tuple[str, str, str, int]]] = {}
    for r in rows:
        if r and r[0] == 'COUNT' and len(r) == 6 and r[1].split(':', 1)[0] in finished:
            counts.setdefault(r[1], []).append((r[2], r[3], r[4], int(r[5])))
    return counts, done


@dataclass
class Details:
    """The other lines of a run, per group key: encounter_locations ('ENCLOC': location name or '(none)',
    encounters the since-merge moves), later_sites ('LATER': site, entries excluded), reports ('SKIP', 'NODATE', 'NOFK': tag, table,
    column, rows not moved). clinical_left, per label (group key or row_label): ('CLINLEFT': table, column,
    export entries still on the wrong provider); ep_changed ('EPCHANGED') and ep_ambiguous ('EPAMBIG'), per label:
    the counts of ep_report_sql; ep_late ('EPLATE'), per label: the count of ep_late_sql; log_rows ('LOGROWS'),
    per label: the change log rows its group wrote (a dry run: would write)."""
    encounter_locations: Dict[str, List[Tuple[str, int]]]
    later_sites: Dict[str, List[Tuple[str, int]]]
    reports: Dict[str, List[Tuple[str, str, str, int]]]
    clinical_left: Dict[str, List[Tuple[str, str, int]]] = field(default_factory=dict)
    ep_changed: Dict[str, int] = field(default_factory=dict)
    ep_ambiguous: Dict[str, int] = field(default_factory=dict)
    ep_late: Dict[str, int] = field(default_factory=dict)
    log_rows: Dict[str, int] = field(default_factory=dict)


def parse_details(rows: List[List[Optional[str]]]) -> Details:
    """The ENCLOC, LATER, SKIP, NODATE, NOFK, CLINLEFT, EPCHANGED, EPAMBIG, EPLATE and LOGROWS lines of run_script's
    output."""
    d = Details({}, {}, {})
    for r in rows:
        if not r:
            continue
        if r[0] == 'ENCLOC' and len(r) == 4:
            d.encounter_locations.setdefault(r[1], []).append((r[2] if r[2] is not None else '(none)', int(r[3])))
        elif r[0] == 'LATER' and len(r) == 4:
            d.later_sites.setdefault(r[1], []).append((r[2], int(r[3])))
        elif r[0] in ('SKIP', 'NODATE', 'NOFK') and len(r) == 5:
            d.reports.setdefault(r[1], []).append((r[0], r[2], r[3], int(r[4])))
        elif r[0] == 'CLINLEFT' and len(r) == 5:
            d.clinical_left.setdefault(r[1], []).append((r[2], r[3], int(r[4])))
        elif r[0] in ('EPCHANGED', 'EPAMBIG', 'EPLATE', 'LOGROWS') and len(r) == 3:
            {'EPCHANGED': d.ep_changed, 'EPAMBIG': d.ep_ambiguous, 'EPLATE': d.ep_late,
             'LOGROWS': d.log_rows}[r[0]][r[1]] = int(r[2])
    return d
