"""Case 1 and 2 SQL of fix-user-mappings (HAI-1349): load the export entries, create or reuse the site person's
account, move the site's records exactly as the export says, and retire and wipe a Central account the merge
reactivated. Case 2 also moves everything X / P did after the merge and swaps the logins.

Each function returns SQL text. The fix_entry temporary table and the @acting, @new_user and @new_provider
variables live in one mysql session, so the caller sends a group's SQL as one script. Statements that move
rows are followed by SELECT 'COUNT', '<group>', '<table>', '<column>', '<source>', ROW_COUNT().
"""
from datetime import datetime
from typing import Iterable, List, Optional, Tuple
from zoneinfo import ZoneInfo

from db import Schema
from exports import Entry, collect_entries, layout_columns
from inputs import Row, Settings, Site, load_mapping_file
from passwords import openmrs_hash

BATCH = 500
TOLERANCE_S = 1  # the importer's AUDIT_DATE_TOLERANCE_MS = 1000
REACTIVATED_REASON = 'HAI-1349: reactivated by the merge for another person; retired again'
SECOND_FACTOR_PROPERTIES = ('authentication.secondaryType', 'authentication.totp.secret')
# Case 2: the login state the swap copies from X to the new account. forcePassword goes with the password: the
# new account's own (set for its random password) is dropped, and X's, if any, is kept with X's password.
SWAP_PROPERTIES = SECOND_FACTOR_PROPERTIES + ('allowedVisitLocations', 'defaultLocale', 'forcePassword')
# Account tables the since-merge moves leave alone (the swap handles the accounts themselves)
ACCOUNT_TABLES = {'users', 'user_property', 'user_role', 'provider'}
# Tables whose provider column says whom the row belongs to (not who did something): a provider's attributes,
# schedules and room. From the provider foreign keys of openmrs-core 2.7 and the appointmentscheduling,
# appointments, queue and fhir2 modules; the others (encounter_provider, orders.orderer,
# medication_dispense.dispenser, patient_appointment(_provider), appointmentscheduling_appointment_request,
# queue_entry.provider_waiting_for, fhir_diagnostic_report_performers) record work and do move.
PROVIDER_OWNERSHIP_TABLES = {'provider', 'provider_attribute', 'appointmentscheduling_appointment_block',
                             'appointmentscheduling_provider_schedule', 'room_provider_map'}
# Login state wiped from X by the swap, besides the second factor
X_WIPED_PROPERTIES = ('forcePassword', 'loginAttempts', 'lockoutTimestamp')
EXCLUDE_SUFFIX = ':exclude'  # fix_entry group of the records later sites imported under X / P

# Entry keys of these tables start with a kind tag ('person' / 'encounter') that fix_entry leaves out
_TAGGED_KEYS = {'patient', 'person_address', 'encounter_provider'}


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
    return 'SET @acting = (SELECT user_id FROM users WHERE username = %s);\n' % _s(acting_user)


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
    """UPDATE fix_entry e STRAIGHT_JOIN <table> t, by its record key (see load_entries_sql).

    STRAIGHT_JOIN keeps fix_entry first, so the target table is reached through its uuid (or parent) key.
    """
    if table == 'patient':
        return ('UPDATE fix_entry e STRAIGHT_JOIN person k ON k.uuid = e.k1 '
                'STRAIGHT_JOIN patient t ON t.patient_id = k.person_id')
    if table == 'person_address':
        return ('UPDATE fix_entry e STRAIGHT_JOIN person k ON k.uuid = e.k1 '
                'STRAIGHT_JOIN person_address t ON t.person_id = k.person_id '
                'AND ABS(TIMESTAMPDIFF(SECOND, t.date_created, e.k2)) <= %d' % TOLERANCE_S)
    if table == 'encounter_provider':
        # k2 (the site provider uuid) is not used: on the target that provider is P or the new provider
        return ('UPDATE fix_entry e STRAIGHT_JOIN encounter k ON k.uuid = e.k1 '
                'STRAIGHT_JOIN encounter_provider t ON t.encounter_id = k.encounter_id '
                'STRAIGHT_JOIN encounter_role r ON r.encounter_role_id = t.encounter_role_id AND r.uuid = e.k3')
    return 'UPDATE fix_entry e STRAIGHT_JOIN %s t ON t.uuid = e.k1' % table


def export_moves_sql(group_key: str, schema: Schema, x_id: int, p_id: int, entries: Iterable[Entry]) -> str:
    """Move the group's site records off X / P exactly where the entries say, one UPDATE per (table, column).

    A user column moves from x_id to @new_user only where its paired date still equals the entry's date
    (within a second). A provider column moves from p_id to @new_provider where the record is the entry's;
    encounter providers (no uuid in the export) also need date_created to equal the entry's, so a later
    encounter provider with the same encounter and role stays. A (table, column) that is not a user column
    with a date or a provider column on the target is not moved and is reported with SELECT 'SKIP', ...
    """
    users, providers = set(schema.user_columns), set(schema.provider_columns)
    sql = ''
    for table, column in dict.fromkeys((e.table, e.column) for e in entries):
        on = 'e.grp = %s AND e.tbl = %s AND e.col = %s' % (_s(group_key), _s(table), _s(column))
        if (table, column) in providers:
            new, old = '@new_provider', p_id
            date_col = 'date_created' if table == 'encounter_provider' else None
        elif (table, column) in users and (table, column) in schema.date_pairs:
            new, old, date_col = '@new_user', x_id, schema.date_pairs[(table, column)]
        else:
            sql += ("SELECT 'SKIP', %s, %s, %s, COUNT(*) FROM fix_entry e WHERE %s;\n"
                    % (_s(group_key), _s(table), _s(column), on))
            continue
        where = '%s AND t.%s = %d AND %s IS NOT NULL' % (on, column, old, new)
        if date_col:
            where += ' AND ABS(TIMESTAMPDIFF(SECOND, t.%s, e.dt)) <= %d' % (date_col, TOLERANCE_S)
        sql += '%s SET t.%s = %s WHERE %s;\n' % (_join(table), column, new, where)
        sql += _count(group_key, table, column, 'export')
    return sql


def _provider_sql(person_var: str, provider_uuid: str, export_provider: Optional[dict], only_if_none: bool,
                  group_key: str) -> str:
    """Insert a provider on a person: the site provider uuid, the site provider role if it exists on the
    target, the site identifier only if no provider has it. Sets @new_provider."""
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
    vals += ['@acting', 'NOW()', _s(provider_uuid)]
    sql += 'INSERT INTO provider (%s) SELECT %s FROM DUAL%s;\n' % (
        ', '.join(cols), ', '.join(vals), ' WHERE @new_provider IS NULL' if only_if_none else '')
    sql += _account(group_key, 'provider')
    if only_if_none:
        sql += ('SET @new_provider = IFNULL(@new_provider, (SELECT provider_id FROM provider WHERE uuid = %s));\n'
                % _s(provider_uuid))
    else:
        sql += 'SET @new_provider = LAST_INSERT_ID();\n'
    return sql


def create_account_sql(row: Row, site: Site, export_user: dict, acting_user: str, username: str, password: str,
                       salt: str, system_id: str, lock_reason: Optional[str] = None,
                       export_provider: Optional[dict] = None, group_key: Optional[str] = None) -> str:
    """Create the site person's account with the site uuids; sets @new_user and @new_provider.

    Person (gender), names, and phone attributes whose type exists on the target (type name contains
    'phone'), from the site user's export; the user with the hashed password, the export's roles that exist
    on the target and the properties forcePassword=true, allowedVisitLocations=<site facility> and the
    export's defaultLocale; the provider from export_provider (the site's _provider.json). With lock_reason
    the user is created retired with that reason (users are locked, Task 12). group_key (default: the row's
    site user uuid) labels the COUNT lines. Fails the script if @new_user or @new_provider ends up NULL.
    """
    grp = group_key or row.site_user_uuid
    person = export_user.get('person') or {}
    sql = 'SET @new_user = NULL, @new_person = NULL, @new_provider = NULL;\n' + _acting(acting_user)
    sql += ('INSERT INTO person (gender, creator, date_created, uuid) VALUES (%s, @acting, NOW(), %s);\n'
            % (_s(person.get('gender') or ''), _s(row.site_person_uuid))
            + _account(grp, 'person') + 'SET @new_person = LAST_INSERT_ID();\n')
    for n in person.get('names') or []:
        sql += ('INSERT INTO person_name (person_id, preferred, given_name, middle_name, family_name, creator, '
                'date_created, uuid) VALUES (@new_person, %d, %s, %s, %s, @acting, NOW(), %s);\n'
                % (1 if n.get('preferred') else 0, _s(n.get('givenName')), _s(n.get('middleName')),
                   _s(n.get('familyName')), _s(n['uuid']) if n.get('uuid') else 'UUID()'))
        sql += _account(grp, 'person_name')
    for a in person.get('attributes') or []:
        type_uuid = (a.get('attributeType') or {}).get('uuid')
        if not type_uuid or a.get('value') is None:
            continue
        sql += ("INSERT INTO person_attribute (person_id, value, person_attribute_type_id, creator, date_created, "
                "uuid) SELECT @new_person, %s, person_attribute_type_id, @acting, NOW(), %s "
                "FROM person_attribute_type WHERE uuid = %s AND name LIKE '%%phone%%';\n"
                % (_s(a['value']), _s(a['uuid']) if a.get('uuid') else 'UUID()', _s(type_uuid)))
        sql += _account(grp, 'person_attribute')
    retired = ('1, @acting, NOW(), %s' % _s(lock_reason)) if lock_reason else '0, NULL, NULL, NULL'
    sql += ('INSERT INTO users (system_id, username, password, salt, creator, date_created, person_id, retired, '
            'retired_by, date_retired, retire_reason, uuid) VALUES (%s, %s, %s, %s, @acting, NOW(), @new_person, '
            '%s, %s);\n'
            % (_s(system_id), _s(username), _s(openmrs_hash(password, salt)), _s(salt), retired,
               _s(row.site_user_uuid))
            + _account(grp, 'users') + 'SET @new_user = LAST_INSERT_ID();\n')
    roles = [r.get('uuid') for r in export_user.get('roles') or [] if isinstance(r, dict) and r.get('uuid')]
    if roles:
        sql += ('INSERT INTO user_role (user_id, role) SELECT @new_user, role FROM role WHERE uuid IN (%s);\n'
                % ', '.join(_s(r) for r in roles)) + _account(grp, 'user_role')
    props = [('forcePassword', 'true'), ('allowedVisitLocations', site.facility)]
    locale = (export_user.get('userProperties') or {}).get('defaultLocale')
    if locale:
        props.append(('defaultLocale', locale))
    sql += ('INSERT INTO user_property (user_id, property, property_value) VALUES %s;\n'
            % ', '.join('(@new_user, %s, %s)' % (_s(k), _s(v)) for k, v in props)) + _account(grp, 'user_property')
    sql += _provider_sql('@new_person', row.site_provider_uuid, export_provider, False, grp)
    return sql + _guard('@new_user IS NULL OR @new_provider IS NULL')


def reuse_account_sql(row: Row, reuse_uuid: str, site: Site, acting_user: str,
                      export_provider: Optional[dict] = None, group_key: Optional[str] = None) -> str:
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
            + _provider_sql('@new_person', row.site_provider_uuid, export_provider, True, grp)
            + _guard('@new_user IS NULL OR @new_provider IS NULL'))


def retire_and_wipe_sql(x_id: int, acting_user: str, reason: str, group_key: str = '') -> str:
    """Retire X again and wipe the login state the merge copied onto it (password, salt, secret question and
    answer, second-factor properties), recording the acting user as changed_by. allowedVisitLocations stays."""
    return (_acting(acting_user)
            + 'UPDATE users SET retired = 1, retired_by = @acting, date_retired = NOW(), retire_reason = %s, '
              'password = NULL, salt = NULL, secret_question = NULL, secret_answer = NULL, changed_by = @acting, '
              'date_changed = NOW() WHERE user_id = %d;\n' % (_s(reason), x_id)
            + _account(group_key, 'users')
            + 'DELETE FROM user_property WHERE user_id = %d AND property IN (%s);\n'
            % (x_id, ', '.join(_s(p) for p in SECOND_FACTOR_PROPERTIES))
            + _account(group_key, 'user_property'))


def merge_local(merge_time_utc: datetime, tz: ZoneInfo) -> str:
    """The merge time (aware, UTC) as server-local wall clock 'YYYY-MM-DD HH:MM:SS' (DST-aware)."""
    return merge_time_utc.astimezone(tz).strftime('%Y-%m-%d %H:%M:%S')


def exclude_key(group_key: str) -> str:
    """The fix_entry group holding the entries of later_site_entries for a group."""
    return group_key + EXCLUDE_SUFFIX


def later_site_entries(settings: Settings, site: str, central_user_uuid: str,
                       central_provider_uuid: str) -> List[Entry]:
    """Export entries of the sites merged after `site` whose user / provider was mapped onto X / P: the records
    those imports brought in under X / P (load them with load_entries_sql under exclude_key(group_key)).

    Reads each later site's user_mappings, provider_mappings and exports (checks.later_site_problems makes
    sure they are configured); ValueError if one is not.
    """
    out: List[Entry] = []
    for later in settings.sites.values():
        if later.merge_time <= settings.sites[site].merge_time:
            continue
        if later.user_mappings is None or later.provider_mappings is None:
            raise ValueError('%s: user_mappings and provider_mappings are needed' % later.name)
        users = {src for src, tgt in load_mapping_file(later.user_mappings) if tgt == central_user_uuid.lower()}
        providers = {src for src, tgt in load_mapping_file(later.provider_mappings)
                     if tgt == central_provider_uuid.lower()}
        if users or providers:
            out += collect_entries(later.exports, users, providers, settings.server_timezone)
    return out


def _not_imported(exclude: str, table: str, column: str, date_col: Optional[str]) -> str:
    """' AND NOT EXISTS (...)': the row's column is not one a later site's import set (fix_entry group
    `exclude`), matched as export_moves_sql matches: by uuid, by person uuid (patient; person_address with its
    date_created), by encounter uuid and role (encounter_provider), and the paired date (within a second; an
    entry without a date matches any). Uses fix_entry's (grp, tbl, col, k1) key."""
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
    if date_col:
        key += ' AND (e.dt IS NULL OR ABS(TIMESTAMPDIFF(SECOND, t.%s, e.dt)) <= %d)' % (date_col, TOLERANCE_S)
    return (' AND NOT EXISTS (SELECT 1 FROM fix_entry e WHERE e.grp = %s AND e.tbl = %s AND e.col = %s AND %s)'
            % (_s(exclude), _s(table), _s(column), key))


def since_merge_moves_sql(group_key: str, schema: Schema, x_id: int, p_id: int, merge_at: str,
                          exclude: str) -> str:
    """Case 2: move to @new_user / @new_provider everything X / P did on ZL Central after the merge (merge_at:
    server-local 'YYYY-MM-DD HH:MM:SS', see merge_local).

    A user column (not on an account table) moves where it is x_id and its paired date is after the merge; a
    provider column moves where it is p_id and the row's date_created is after the merge. Rows a later site's
    import brought in under X / P (the fix_entry group `exclude`, from later_site_entries) stay; the check is
    added only for (table, column) pairs an export can hold (exports.layout_columns). Run after
    export_moves_sql, so it only counts what those left. Not moved, only reported with a
    (tag, '<group>', '<table>', '<column>', COUNT(*)) line:
    'NODATE' a column without such a date; 'SKIP' a provider column on a PROVIDER_OWNERSHIP_TABLES table
    (rows after the merge); 'NOFK' an audit column without a foreign key (schema.unkeyed_audit_columns; X's
    rows, after the merge where the column is creator and the table has date_created).
    Safe to run again, but must NOT run once the swap is done (TargetState.swap_done): by then X may be the
    ZL Central person's again, and their new work would move.
    """
    q = lambda v: _s(v)
    report = lambda tag, table, column, where: ("SELECT '%s', %s, %s, %s, COUNT(*) FROM %s WHERE %s;\n"
                                                % (tag, q(group_key), q(table), q(column), table, where))
    after = lambda date_col: ' AND %s > %s' % (date_col, q(merge_at))
    exported = layout_columns()

    def move(table, column, new, old, date_col, match_date):
        sql = ('UPDATE %s t SET t.%s = %s WHERE t.%s = %d AND t.%s > %s AND %s IS NOT NULL'
               % (table, column, new, column, old, date_col, q(merge_at), new))
        if (table, column) in exported:
            sql += _not_imported(exclude, table, column, date_col if match_date else None)
        return sql + ';\n' + _count(group_key, table, column, 'since-merge')

    sql = ''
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
        if table in PROVIDER_OWNERSHIP_TABLES:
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
             reset_password: Optional[Tuple[str, str]], group_key: str = '') -> str:
    """Case 2: give the new account (@new_user) X's login, and X the '-central' name.

    The new account gets X's password, salt, secret question and answer, X's user properties in
    SWAP_PROPERTIES (each replacing the new account's; one X lacks keeps the new account's, apart from
    forcePassword, which is dropped) and X's roles. X is renamed to central_username first (usernames are
    unique), then the new account to original_username. X loses its password, salt, secret question and
    answer, second-factor properties, forcePassword, loginAttempts and lockoutTimestamp; then it is retired
    again (x_retired_before) or gets reset_password (hash, salt) with forcePassword=true. group_key labels the
    COUNT lines (source 'swap'; the renames are columns username_x / username_new). Fails the script, before
    any change, if @new_user is NULL.
    """
    if not x_retired_before and not reset_password:
        raise ValueError('X needs retiring or a reset password')
    props = ', '.join(_s(p) for p in SWAP_PROPERTIES)
    count = lambda table, column: _count(group_key, table, column, 'swap')
    sql = _guard('@new_user IS NULL') + _acting(acting_user)
    sql += ('UPDATE users n JOIN users x ON x.user_id = %d SET n.password = x.password, n.salt = x.salt, '
            'n.secret_question = x.secret_question, n.secret_answer = x.secret_answer, n.changed_by = @acting, '
            'n.date_changed = NOW() WHERE n.user_id = @new_user;\n' % x_id) + count('users', 'password')
    sql += ("DELETE n FROM user_property n LEFT JOIN user_property x ON x.user_id = %d AND x.property = n.property "
            "WHERE n.user_id = @new_user AND n.property IN (%s) AND (x.user_id IS NOT NULL "
            "OR n.property = 'forcePassword');\n" % (x_id, props)) + count('user_property', 'new')
    sql += ('INSERT INTO user_property (user_id, property, property_value) SELECT @new_user, property, '
            'property_value FROM user_property WHERE user_id = %d AND property IN (%s);\n' % (x_id, props)
            + count('user_property', 'copied'))
    sql += ('INSERT IGNORE INTO user_role (user_id, role) SELECT @new_user, role FROM user_role WHERE user_id = %d;\n'
            % x_id) + count('user_role', 'role')
    sql += ('UPDATE users SET username = %s, changed_by = @acting, date_changed = NOW() WHERE user_id = %d;\n'
            % (_s(central_username), x_id)) + count('users', 'username_x')
    sql += ('UPDATE users SET username = %s WHERE user_id = @new_user;\n' % _s(original_username)
            + count('users', 'username_new'))
    if x_retired_before:
        login = ('password = NULL, salt = NULL, retired = 1, retired_by = @acting, date_retired = NOW(), '
                 'retire_reason = %s' % _s(REACTIVATED_REASON))
    else:
        login = 'password = %s, salt = %s' % (_s(reset_password[0]), _s(reset_password[1]))
    sql += ('UPDATE users SET %s, secret_question = NULL, secret_answer = NULL, changed_by = @acting, '
            'date_changed = NOW() WHERE user_id = %d;\n' % (login, x_id)) + count('users', 'x_login')
    sql += ('DELETE FROM user_property WHERE user_id = %d AND property IN (%s);\n'
            % (x_id, ', '.join(_s(p) for p in SECOND_FACTOR_PROPERTIES + X_WIPED_PROPERTIES)))
    sql += count('user_property', 'x_wiped')
    if not x_retired_before:
        sql += ("INSERT INTO user_property (user_id, property, property_value) VALUES (%d, 'forcePassword', 'true');\n"
                % x_id) + count('user_property', 'x_force')
    return sql
