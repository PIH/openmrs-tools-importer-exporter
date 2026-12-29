"""Case 1 SQL of fix-user-mappings (HAI-1349): load the export entries, create or reuse the site person's account,
move the site's records exactly as the export says, and retire and wipe a Central account the merge reactivated.

Each function returns SQL text. The fix_entry temporary table and the @acting, @new_user and @new_provider
variables live in one mysql session, so the caller sends a group's SQL as one script. Statements that move
rows are followed by SELECT 'COUNT', '<group>', '<table>', '<column>', '<source>', ROW_COUNT().
"""
from typing import Iterable, List, Optional, Tuple

from db import Schema
from exports import Entry
from inputs import Row, Site
from passwords import openmrs_hash

BATCH = 500
TOLERANCE_S = 1  # the importer's AUDIT_DATE_TOLERANCE_MS = 1000
REACTIVATED_REASON = 'HAI-1349: reactivated by the merge for another person; retired again'
SECOND_FACTOR_PROPERTIES = ('authentication.secondaryType', 'authentication.totp.secret')

# Entry keys of these tables start with a kind tag ('person' / 'encounter') that fix_entry leaves out
_TAGGED_KEYS = {'patient', 'person_address', 'encounter_provider'}


def _s(value) -> str:
    """A SQL literal: NULL, or a quoted string (backslash and single quote escaped)."""
    if value is None:
        return 'NULL'
    return "'" + str(value).replace('\\', '\\\\').replace("'", "''") + "'"


def _acting(acting_user: str) -> str:
    return 'SET @acting = (SELECT user_id FROM users WHERE username = %s);\n' % _s(acting_user)


def _count(group_key: str, table: str, column: str, source: str) -> str:
    return "SELECT 'COUNT', %s, %s, %s, %s, ROW_COUNT();\n" % (_s(group_key), _s(table), _s(column), _s(source))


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
    sql = ('CREATE TEMPORARY TABLE IF NOT EXISTS fix_entry (grp VARCHAR(40), tbl VARCHAR(64), k1 CHAR(38), '
           'k2 CHAR(38), k3 VARCHAR(38), col VARCHAR(64), site_value CHAR(38), dt DATETIME, KEY(grp, tbl, col));\n')
    rows = []
    for e in entries:
        k1, k2, k3 = _keys(e)
        rows.append('(%s)' % ', '.join(_s(v) for v in (group_key, e.table, k1, k2, k3, e.column, e.site_value,
                                                       e.date)))
    for i in range(0, len(rows), BATCH):
        sql += ('INSERT INTO fix_entry (grp, tbl, k1, k2, k3, col, site_value, dt) VALUES\n'
                + ',\n'.join(rows[i:i + BATCH]) + ';\n')
    return sql


def _join(table: str, on: str) -> str:
    """UPDATE ... JOIN fix_entry e for a table, by its record key (see load_entries_sql)."""
    if table == 'patient':
        return ('UPDATE patient t JOIN person k ON k.person_id = t.patient_id '
                'JOIN fix_entry e ON %s AND k.uuid = e.k1' % on)
    if table == 'person_address':
        return ('UPDATE person_address t JOIN person k ON k.person_id = t.person_id '
                'JOIN fix_entry e ON %s AND k.uuid = e.k1 AND ABS(TIMESTAMPDIFF(SECOND, t.date_created, e.k2)) <= %d'
                % (on, TOLERANCE_S))
    if table == 'encounter_provider':
        # k2 (the site provider uuid) is not used: on the target that provider is P or the new provider
        return ('UPDATE encounter_provider t JOIN encounter k ON k.encounter_id = t.encounter_id '
                'JOIN encounter_role r ON r.encounter_role_id = t.encounter_role_id '
                'JOIN fix_entry e ON %s AND k.uuid = e.k1 AND r.uuid = e.k3' % on)
    return 'UPDATE %s t JOIN fix_entry e ON %s AND t.uuid = e.k1' % (table, on)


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
        where = 't.%s = %d' % (column, old)
        if date_col:
            where += ' AND ABS(TIMESTAMPDIFF(SECOND, t.%s, e.dt)) <= %d' % (date_col, TOLERANCE_S)
        sql += '%s SET t.%s = %s WHERE %s;\n' % (_join(table, on), column, new, where)
        sql += _count(group_key, table, column, 'export')
    return sql


def _provider_sql(person_var: str, provider_uuid: str, export_provider: Optional[dict], only_if_none: bool) -> str:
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
    if only_if_none:
        sql += ('SET @new_provider = IFNULL(@new_provider, (SELECT provider_id FROM provider WHERE uuid = %s));\n'
                % _s(provider_uuid))
    else:
        sql += 'SET @new_provider = LAST_INSERT_ID();\n'
    return sql


def create_account_sql(row: Row, site: Site, export_user: dict, acting_user: str, username: str, password: str,
                       salt: str, system_id: str, lock_reason: Optional[str] = None,
                       export_provider: Optional[dict] = None) -> str:
    """Create the site person's account with the site uuids; sets @new_user and @new_provider.

    Person (gender), names, and phone attributes whose type exists on the target (type name contains
    'phone'), from the site user's export; the user with the hashed password, the export's roles that exist
    on the target and the properties forcePassword=true, allowedVisitLocations=<site facility> and the
    export's defaultLocale; the provider from export_provider (the site's _provider.json). With lock_reason
    the user is created retired with that reason (users are locked, Task 12).
    """
    person = export_user.get('person') or {}
    sql = _acting(acting_user)
    sql += ('INSERT INTO person (gender, creator, date_created, uuid) VALUES (%s, @acting, NOW(), %s);\n'
            'SET @new_person = LAST_INSERT_ID();\n' % (_s(person.get('gender') or ''), _s(row.site_person_uuid)))
    for n in person.get('names') or []:
        sql += ('INSERT INTO person_name (person_id, preferred, given_name, middle_name, family_name, creator, '
                'date_created, uuid) VALUES (@new_person, %d, %s, %s, %s, @acting, NOW(), %s);\n'
                % (1 if n.get('preferred') else 0, _s(n.get('givenName')), _s(n.get('middleName')),
                   _s(n.get('familyName')), _s(n['uuid']) if n.get('uuid') else 'UUID()'))
    for a in person.get('attributes') or []:
        type_uuid = (a.get('attributeType') or {}).get('uuid')
        if not type_uuid or a.get('value') is None:
            continue
        sql += ("INSERT INTO person_attribute (person_id, value, person_attribute_type_id, creator, date_created, "
                "uuid) SELECT @new_person, %s, person_attribute_type_id, @acting, NOW(), %s "
                "FROM person_attribute_type WHERE uuid = %s AND name LIKE '%%phone%%';\n"
                % (_s(a['value']), _s(a['uuid']) if a.get('uuid') else 'UUID()', _s(type_uuid)))
    retired = ('1, @acting, NOW(), %s' % _s(lock_reason)) if lock_reason else '0, NULL, NULL, NULL'
    sql += ('INSERT INTO users (system_id, username, password, salt, creator, date_created, person_id, retired, '
            'retired_by, date_retired, retire_reason, uuid) VALUES (%s, %s, %s, %s, @acting, NOW(), @new_person, '
            '%s, %s);\nSET @new_user = LAST_INSERT_ID();\n'
            % (_s(system_id), _s(username), _s(openmrs_hash(password, salt)), _s(salt), retired,
               _s(row.site_user_uuid)))
    roles = [r.get('uuid') for r in export_user.get('roles') or [] if isinstance(r, dict) and r.get('uuid')]
    if roles:
        sql += ('INSERT INTO user_role (user_id, role) SELECT @new_user, role FROM role WHERE uuid IN (%s);\n'
                % ', '.join(_s(r) for r in roles))
    props = [('forcePassword', 'true'), ('allowedVisitLocations', site.facility)]
    locale = (export_user.get('userProperties') or {}).get('defaultLocale')
    if locale:
        props.append(('defaultLocale', locale))
    sql += ('INSERT INTO user_property (user_id, property, property_value) VALUES %s;\n'
            % ', '.join('(@new_user, %s, %s)' % (_s(k), _s(v)) for k, v in props))
    sql += _provider_sql('@new_person', row.site_provider_uuid, export_provider, only_if_none=False)
    return sql


def reuse_account_sql(row: Row, reuse_uuid: str, site: Site, acting_user: str,
                      export_provider: Optional[dict] = None) -> str:
    """Use an existing account: @new_user is it, @new_provider the first provider of its person; if the
    person has none, one is created with the site provider uuid (see _provider_sql). Safe to run again."""
    return (_acting(acting_user)
            + 'SELECT user_id, person_id INTO @new_user, @new_person FROM users WHERE uuid = %s;\n' % _s(reuse_uuid)
            + 'SET @new_provider = (SELECT MIN(provider_id) FROM provider WHERE person_id = @new_person);\n'
            + _provider_sql('@new_person', row.site_provider_uuid, export_provider, only_if_none=True))


def retire_and_wipe_sql(x_id: int, acting_user: str, reason: str) -> str:
    """Retire X again and wipe the login state the merge copied onto it (password, salt, secret question and
    answer, second-factor properties). allowedVisitLocations stays."""
    return (_acting(acting_user)
            + 'UPDATE users SET retired = 1, retired_by = @acting, date_retired = NOW(), retire_reason = %s, '
              'password = NULL, salt = NULL, secret_question = NULL, secret_answer = NULL WHERE user_id = %d;\n'
            % (_s(reason), x_id)
            + 'DELETE FROM user_property WHERE user_id = %d AND property IN (%s);\n'
            % (x_id, ', '.join(_s(p) for p in SECOND_FACTOR_PROPERTIES)))
