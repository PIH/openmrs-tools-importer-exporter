"""Per-row change log and undo of fix-user-mappings (HAI-1349): every row the run changes is recorded in the
table fix_user_mappings_log, in the same transaction as the change, and the undo script is made from it.

One log row per changed column per row (update), per deleted row (delete, with its value) or per inserted row
(insert, by its key). The log is written by INSERT ... SELECT with the same FROM / JOIN / WHERE as the change:
before an UPDATE or DELETE (so it holds the old values), after an INSERT (by the new row's key). Values go into
utf8mb4 TEXT columns as text (dates as 'YYYY-MM-DD HH:MM:SS'), and are read back as HEX() so no character set or
escaping can change them. The SQL uses the session variables @fix_run (the run id) and @fix_now (the group's
time, which the changes use instead of NOW()), set by actions.run_script.
"""
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from db import Mysql, Schema

LOG_TABLE = 'fix_user_mappings_log'
LOG_COLUMNS = ['log_id', 'run_id', 'grp', 'action', 'tbl', 'pk1_col', 'pk1_val', 'pk2_col', 'pk2_val', 'row_uuid',
               'col', 'old_value', 'new_value', 'logged_at']
REDACTED = '(secret)'
SECRET_USER_COLUMNS = {'password', 'salt', 'secret_question', 'secret_answer'}
SECRET_PROPERTY_PREFIX = 'authentication.'
UNDO_BATCH = 500
KEPT_REASON = 'HAI-1349 undo: account kept, still referenced'
# Rows that only describe their parent row: the undo keeps them while it keeps the parent (a kept account keeps
# its names and phone)
DEPENDENT_TABLES = {'person_name': 'person', 'person_attribute': 'person'}
_IDENT = re.compile(r'^[A-Za-z0-9_]{1,64}$')
# A run id: at most 40 characters, so '<run id>-undo-YYYYMMDD-HHMMSS' (21 more) fits run_id VARCHAR(64)
RUN_ID_MAX = 40
UNDO_MARK = '-undo-'
_RUN_ID = re.compile(r'^[A-Za-z0-9_-]{1,%d}$' % RUN_ID_MAX)
_INSERT = ('INSERT INTO %s (run_id, grp, action, tbl, pk1_col, pk1_val, pk2_col, pk2_val, row_uuid, col, old_value, '
           'new_value, logged_at) SELECT DISTINCT @fix_run, ' % LOG_TABLE)


def _s(value) -> str:
    """A SQL literal (as actions._s; kept here so this module does not import actions)."""
    if value is None:
        return 'NULL'
    text = str(value)
    if '\\' in text:
        raise ValueError('value with a backslash')
    return "'" + text.replace("'", "''") + "'"


def table_sql(temporary: bool) -> str:
    """Create the log table if needed: a real table for --apply (run it before the first START TRANSACTION, DDL
    commits), a TEMPORARY one for a dry run (no commit; it shadows a real one for the session and goes away with
    it). Default character set: that of users.uuid, as fix_entry, so row_uuid joins use the target's keys; the
    key and value columns are utf8mb4, so any value fits."""
    return ("SET @fix_charset = (SELECT CONCAT(' CHARACTER SET ', character_set_name, ' COLLATE ', collation_name) "
            "FROM information_schema.columns WHERE table_schema = DATABASE() AND table_name = 'users' "
            "AND column_name = 'uuid');\n"
            "SET @fix_ddl = CONCAT('CREATE %sTABLE IF NOT EXISTS %s (log_id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY, "
            "run_id VARCHAR(64) NOT NULL, grp VARCHAR(80) NOT NULL, action VARCHAR(8) NOT NULL, tbl VARCHAR(64), "
            "pk1_col VARCHAR(64), pk1_val VARCHAR(255) CHARACTER SET utf8mb4, pk2_col VARCHAR(64) NULL, "
            "pk2_val VARCHAR(255) CHARACTER SET utf8mb4 NULL, row_uuid CHAR(38) NULL, col VARCHAR(64) NULL, "
            "old_value TEXT CHARACTER SET utf8mb4 NULL, new_value TEXT CHARACTER SET utf8mb4 NULL, "
            "logged_at DATETIME NOT NULL, KEY (run_id), KEY (tbl, pk1_val(191))) ENGINE=InnoDB', "
            "IFNULL(@fix_charset, ''));\n"
            "PREPARE fix_ddl FROM @fix_ddl;\nEXECUTE fix_ddl;\nDEALLOCATE PREPARE fix_ddl;\n"
            % ('TEMPORARY ' if temporary else '', LOG_TABLE))


def _bin(expr: str) -> str:
    """The value as utf8mb4 bytes: compares exactly (case, trailing spaces), whatever the column's type."""
    return 'BINARY CONVERT(%s USING utf8mb4)' % expr


class ChangeLog:
    """Builds the log SQL of the changes, from the schema's primary keys (Schema.primary_keys) and uuid columns."""

    def __init__(self, schema: Schema):
        self.schema = schema

    def keys(self, table: str) -> List[str]:
        """The table's primary key columns; ValueError without one or with more than two (the log holds two)."""
        pk = self.schema.primary_keys.get(table)
        if not pk:
            raise ValueError('%s: no primary key, so its changes cannot be logged' % table)
        if len(pk) > 2:
            raise ValueError('%s: primary key has %d columns, the change log holds at most 2' % (table, len(pk)))
        return pk

    def _row(self, grp: str, action: str, table: str, alias: str, frm: str, where: str,
             col: Optional[str], old: str, new: str, keys: Optional[Dict[str, str]] = None) -> str:
        pk = self.keys(table)
        if keys is not None and set(keys) != set(pk):
            raise ValueError('%s: keys %s are not the primary key %s' % (table, sorted(keys), pk))
        # the row's own uuid, unless the keys are given (then alias is the source table, not the logged one)
        uuid = '%s.uuid' % alias if keys is None and table in self.schema.uuid_tables else 'NULL'
        keys = keys or {c: '%s.%s' % (alias, c) for c in pk}
        pairs = [(_s(c), keys[c]) for c in pk] + [('NULL', 'NULL')] * (2 - len(pk))
        return (_INSERT + '%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, @fix_now FROM %s WHERE %s;\n'
                % (_s(grp), _s(action), _s(table), pairs[0][0], pairs[0][1], pairs[1][0], pairs[1][1], uuid, _s(col),
                   old, new, frm, where))

    def update(self, grp: str, table: str, alias: str, frm: str, where: str, sets: List[Tuple[str, str]]) -> str:
        """Run BEFORE an UPDATE ... FROM frm WHERE where SET <alias>.<col> = <new>, ...: one statement per column,
        logging (old value, new value) of each row where the two differ. A column of the primary key is refused
        (ValueError): its row would be logged under the old key."""
        for col, _ in sets:
            if col in self.keys(table):
                raise ValueError('%s.%s is part of the primary key; a move of it cannot be logged' % (table, col))
        return ''.join(self._row(grp, 'update', table, alias, frm, '%s AND NOT (%s <=> %s)'
                                 % (where, _bin('%s.%s' % (alias, col)), _bin(new)),
                                 col, '%s.%s' % (alias, col), new) for col, new in sets)

    def delete(self, grp: str, table: str, alias: str, frm: str, where: str, value_col: str) -> str:
        """Run BEFORE a DELETE with the same FROM / WHERE: each row's key and its value_col as old value."""
        return self._row(grp, 'delete', table, alias, frm, where, value_col, '%s.%s' % (alias, value_col), 'NULL')

    def insert(self, grp: str, table: str, alias: str, frm: str, where: str, value_col: Optional[str] = None,
               keys: Optional[Dict[str, str]] = None) -> str:
        """Log inserted rows by their key: FROM frm WHERE where must select exactly the rows the INSERT added (the
        caller's job; see actions). value_col: also log that column as the new value (user_property). keys: key
        expressions instead of <alias>.<pk> (to log, before an INSERT ... SELECT, the rows it will add)."""
        new = '%s.%s' % (alias, value_col) if value_col else 'NULL'
        return self._row(grp, 'insert', table, alias, frm, where, value_col, 'NULL', new, keys)


def valid_run_id(run_id: str) -> bool:
    """A run id is letters, digits, '-' and '_' (the time stamp and site), at most RUN_ID_MAX (40) characters: an
    undo's run id adds '-undo-<time>' (21 characters) and run_id holds 64."""
    return bool(_RUN_ID.match(run_id or ''))


@dataclass
class LogRow:
    """A log row as read back: key and value columns as bytes (utf-8), None for NULL."""
    log_id: int
    run_id: str
    grp: str
    action: str
    tbl: str
    pk1_col: Optional[str]
    pk1_val: Optional[bytes]
    pk2_col: Optional[str]
    pk2_val: Optional[bytes]
    row_uuid: Optional[bytes]
    col: Optional[str]
    old: Optional[bytes]
    new: Optional[bytes]
    logged_at: str


def read_log(db: Mysql, run_id: str) -> List[LogRow]:
    """The run's log rows in log_id order ([] if the table does not exist)."""
    exists = db.run("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = DATABASE() "
                    "AND table_name = '%s';" % LOG_TABLE)
    if exists[0][0] == '0':
        return []
    out = db.run('SELECT log_id, run_id, grp, action, tbl, pk1_col, HEX(pk1_val), pk2_col, HEX(pk2_val), HEX(row_uuid), '
                 'col, HEX(old_value), HEX(new_value), logged_at FROM %s WHERE run_id = %s ORDER BY log_id;'
                 % (LOG_TABLE, _s(run_id)))
    b = lambda h: None if h is None else bytes.fromhex(h)
    return [LogRow(int(r[0]), r[1], r[2], r[3], r[4], r[5], b(r[6]), r[7], b(r[8]), b(r[9]), r[10], b(r[11]),
                   b(r[12]), r[13]) for r in out]


def _text(v: Optional[bytes]) -> str:
    return '' if v is None else v.decode('utf-8', errors='replace')


def _secret(r: LogRow) -> bool:
    return ((r.tbl == 'users' and r.col in SECRET_USER_COLUMNS)
            or (r.tbl == 'user_property' and _text(r.pk2_val).startswith(SECRET_PROPERTY_PREFIX)))


def csv_rows(rows: List[LogRow]) -> List[list]:
    """The fix-log CSV rows (LOG_COLUMNS), old and new values '(secret)' for users.password / salt /
    secret_question / secret_answer and user properties named 'authentication.*'. The database keeps them."""
    out = []
    for r in rows:
        old, new = (REDACTED, REDACTED) if _secret(r) else (_text(r.old), _text(r.new))
        out.append([r.log_id, r.run_id, r.grp, r.action, r.tbl, r.pk1_col or '', _text(r.pk1_val), r.pk2_col or '',
                    _text(r.pk2_val), _text(r.row_uuid), r.col or '', old, new, r.logged_at])
    return out


def _hex(v: Optional[bytes]) -> str:
    """A value as a utf8mb4 hex literal (or NULL): no quoting, escaping or character set question."""
    return 'NULL' if v is None else "_utf8mb4 X'%s'" % v.hex().upper()


def _q(name: Optional[str]) -> str:
    if not name or not _IDENT.match(name):
        raise ValueError('unexpected table or column name in the change log')
    return '`%s`' % name


def _key_where(r: LogRow) -> str:
    where = '%s = %s' % (_q(r.pk1_col), _hex(r.pk1_val))
    if r.pk2_col:
        where += ' AND %s = %s' % (_q(r.pk2_col), _hex(r.pk2_val))
    return where


def _stamps(schema: Schema, table: str, setting: List[str]) -> str:
    """', `c` = `c`' for the table's ON UPDATE CURRENT_TIMESTAMP columns not set (they then stay as they are)."""
    return ''.join(', %s = %s' % (_q(c), _q(c)) for c in schema.on_update_columns.get(table, []) if c not in setting)


def _self_log(schema: Schema, r: LogRow, action: str, where: str, col: Optional[str], old: str, new: str) -> str:
    """The undo's own log row(s), like ChangeLog's: FROM the row's table (alias t) WHERE `where`, run_id
    @undo_run, logged_at @undo_now."""
    pk = [(_s(r.pk1_col), 't.%s' % _q(r.pk1_col))] + ([(_s(r.pk2_col), 't.%s' % _q(r.pk2_col))] if r.pk2_col
                                                       else [('NULL', 'NULL')])
    uuid = 't.`uuid`' if r.tbl in schema.uuid_tables else 'NULL'
    return ('INSERT INTO %s (run_id, grp, action, tbl, pk1_col, pk1_val, pk2_col, pk2_val, row_uuid, col, old_value, '
            'new_value, logged_at) SELECT DISTINCT @undo_run, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, @undo_now '
            'FROM %s t WHERE %s;' % (LOG_TABLE, _s(r.grp), _s(action), _s(r.tbl), pk[0][0], pk[0][1], pk[1][0],
                                     pk[1][1], uuid, _s(col), old, new, _q(r.tbl), where))


def _references(schema: Schema, r: LogRow) -> str:
    """SET @undo_ref: '' when no foreign key references the row (alias p), otherwise the referencing columns. A row
    of DEPENDENT_TABLES also counts what references its parent, other than its own kind of rows."""
    checks = ["IF(EXISTS(SELECT 1 FROM %s c WHERE %s), %s, NULL)"
              % (_q(child), ' AND '.join('c.%s = p.%s' % (_q(cc), _q(pc)) for cc, pc in zip(ccols, pcols)),
                 _s('%s.%s' % (child, ','.join(ccols))))
              for child, ccols, pcols in schema.references.get(r.tbl, [])]
    parent = DEPENDENT_TABLES.get(r.tbl)
    links = [(cc, pc) for child, ccols, pcols in schema.references.get(parent, []) if child == r.tbl
             for cc, pc in zip(ccols, pcols)] if parent else []
    if links:
        on_parent = ' AND '.join('q.%s = p.%s' % (_q(pc), _q(cc)) for cc, pc in links)
        checks += ["IF(EXISTS(SELECT 1 FROM %s c JOIN %s q ON %s WHERE %s), %s, NULL)"
                   % (_q(child), _q(parent), ' AND '.join('c.%s = q.%s' % (_q(cc), _q(pc)) for cc, pc in
                                                          zip(ccols, pcols)),
                      on_parent, _s('%s: %s.%s' % (parent, child, ','.join(ccols))))
                   for child, ccols, pcols in schema.references.get(parent, []) if child not in DEPENDENT_TABLES]
    return ("SET @undo_ref = IFNULL((SELECT CONCAT_WS(',', NULL%s) FROM %s p WHERE %s), '');"
            % (''.join(', ' + c for c in checks), _q(r.tbl), _key_where(r)))


def _undo_insert(schema: Schema, r: LogRow) -> Tuple[List[str], List[str]]:
    """(statements, after the count) of undoing an insert: delete the row if it is as the run left it and no foreign
    key references it; else report it (KEPT) and, for a users row, retire it."""
    where = _key_where(r)
    if r.row_uuid is not None:
        where += ' AND %s <=> %s' % (_bin('`uuid`'), _hex(r.row_uuid))
    if r.col:
        where += ' AND %s <=> %s' % (_bin(_q(r.col)), _hex(r.new))
    where += " AND @undo_ref = ''"
    old = 't.%s' % _q(r.col) if r.col else 'NULL'
    stmts = [_references(schema, r), _self_log(schema, r, 'delete', where, r.col, old, 'NULL'),
             'DELETE FROM %s WHERE %s;' % (_q(r.tbl), where)]
    after = ["SELECT 'KEPT', %s, CONCAT_WS(',', %s), CONCAT('still referenced: ', @undo_ref) FROM DUAL "
             "WHERE @undo_ref <> '';" % (_s(r.tbl), ', '.join(_hex(v) for v in (r.pk1_val, r.pk2_val) if v is not None))]
    if r.tbl == 'users':
        sets = [('retired', '1'), ('retired_by', '@undo_acting'), ('date_retired', '@undo_now'),
                ('retire_reason', _s(KEPT_REASON))]
        kept = ("%s AND @undo_ref <> '' AND NOT (`retired` = 1 AND `retire_reason` <=> %s)"
                % (_key_where(r), _s(KEPT_REASON)))
        after += [_self_log(schema, r, 'update', kept + ' AND NOT (%s <=> %s)' % (_bin('t.%s' % _q(c)), _bin(v)), c,
                            't.%s' % _q(c), v) for c, v in sets]
        after.append('UPDATE `users` SET %s%s WHERE %s;' % (', '.join('%s = %s' % (_q(c), v) for c, v in sets),
                                                            _stamps(schema, 'users', [c for c, _ in sets]), kept))
    return stmts, after


def _undo_delete(schema: Schema, r: LogRow) -> Tuple[List[str], List[str]]:
    """Insert the deleted row again unless a row has its key; its log row after, if inserted."""
    cols = [r.pk1_col] + ([r.pk2_col] if r.pk2_col else []) + [r.col]
    vals = [r.pk1_val] + ([r.pk2_val] if r.pk2_col else []) + [r.old]
    stmt = ('INSERT INTO %s (%s) SELECT %s FROM DUAL WHERE NOT EXISTS (SELECT 1 FROM %s WHERE %s);'
            % (_q(r.tbl), ', '.join(_q(c) for c in cols), ', '.join(_hex(v) for v in vals), _q(r.tbl), _key_where(r)))
    return [stmt], [_self_log(schema, r, 'insert', _key_where(r) + ' AND @undo_rc > 0', r.col, 'NULL',
                              't.%s' % _q(r.col))]


def _undo_update(schema: Schema, group: List[LogRow]) -> Tuple[List[str], List[str]]:
    """Set the old value back where the row still holds the new one: one row by its key, or several (single-key
    rows of one table, column and values) by IN (...). The undo's log rows first, with the same WHERE."""
    r = group[0]
    where = '%s <=> %s AND ' % (_bin(_q(r.col)), _hex(r.new))
    if len(group) == 1 and r.pk2_col:
        where += _key_where(r)
    else:
        where += '%s IN (%s)' % (_q(r.pk1_col), ', '.join(_hex(g.pk1_val) for g in group))
    return [_self_log(schema, r, 'update', where, r.col, 't.%s' % _q(r.col), _hex(r.old)),
            'UPDATE %s SET %s = %s%s WHERE %s;' % (_q(r.tbl), _q(r.col), _hex(r.old), _stamps(schema, r.tbl, [r.col]),
                                                   where)], []


def _batches(rows: List[LogRow], batch: int) -> List[List[LogRow]]:
    """Rows in reverse log order; neighbouring single-key updates of the same group, table, column, old and new
    value go together (one UPDATE ... IN (...)), up to `batch` rows."""
    out: List[List[LogRow]] = []
    for r in sorted(rows, key=lambda r: r.log_id, reverse=True):
        last = out[-1][-1] if out else None
        if (last is not None and r.action == 'update' and last.action == 'update' and not r.pk2_col
                and not last.pk2_col and (r.grp, r.tbl, r.col, r.pk1_col, r.old, r.new)
                == (last.grp, last.tbl, last.col, last.pk1_col, last.old, last.new) and len(out[-1]) < batch):
            out[-1].append(r)
        else:
            out.append([r])
    return out


def undo_sql(rows: List[LogRow], run_id: str, schema: Schema, acting_user: str, batch: int = UNDO_BATCH) -> str:
    """The undo script of a run's log rows: one transaction, in reverse log order. update -> set the old value
    back where the row still holds the new one; delete -> insert the row again unless its key exists; insert ->
    delete the row by its key (and uuid / logged value) if it is still as the run left it and no foreign key
    (schema.references, read when the file is written) references it, else a KEPT line and, for a users row, retired
    by acting_user with KEPT_REASON. Every value is a hex literal; ON UPDATE CURRENT_TIMESTAMP columns are kept.
    The undo logs its own changes in fix_user_mappings_log, run_id '<run_id>-undo-<time it runs>', in the same
    transaction. After each statement a line SELECT 'UNDO', first log_id, last log_id, action, table, column, rows
    expected, rows changed; at the end 'UNDO-TOTAL', expected, changed. Ends in ROLLBACK (see the header)."""
    out = ['-- fix-user-mappings: undo of run %s (%d change log rows).' % (run_id, len(rows)),
           '-- Holds password hashes and salts: do not share; delete it when no longer needed.',
           '-- Run it like the fix: <mysql command> -N -B < this file. It reverses the run in reverse log order. A row',
           '-- is changed back only if it still holds what the run left there (a deleted row comes back only if no',
           '-- row took its key); a row changed since is skipped. After each statement a line shows:',
           '--   UNDO  first log_id  last log_id  action  table  column  rows expected  rows changed',
           '-- Fewer rows changed than expected means rows were skipped. The last line: UNDO-TOTAL expected changed.',
           '-- A row the run inserted is deleted only if nothing references it now. Otherwise it stays and a line',
           '--   KEPT  table  key  still referenced: <referencing table.column, ...>',
           "-- shows it; a kept account (users row) is retired with the reason '%s'." % KEPT_REASON,
           '-- The undo records its own changes in %s, run id %s-undo-<time> (line UNDO-RUN).' % (LOG_TABLE, run_id),
           '-- This file ends in ROLLBACK, so running it changes nothing. Check the UNDO and KEPT lines, then',
           '-- change the last line to COMMIT; and run it again.',
           'SET autocommit=0;', 'SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ;', 'START TRANSACTION;',
           "SET @undo_run = CONCAT(%s, '-undo-', DATE_FORMAT(NOW(), '%%Y%%m%%d-%%H%%i%%s'));" % _s(run_id),
           'SET @undo_now = NOW();',
           'SET @undo_acting = (SELECT user_id FROM users WHERE username = %s);' % _s(acting_user),
           'SET @undo_done = 0;', "SELECT 'UNDO-RUN', @undo_run;"]
    for group in _batches(rows, batch):
        first = group[0]
        if first.action == 'update':
            stmts, after = _undo_update(schema, group)
        elif first.action == 'delete':
            stmts, after = _undo_delete(schema, first)
        elif first.action == 'insert':
            stmts, after = _undo_insert(schema, first)
        else:
            raise ValueError('unexpected action in the change log')
        ids = [r.log_id for r in group]
        out += stmts + ['SET @undo_rc = ROW_COUNT();', 'SET @undo_done = @undo_done + @undo_rc;'] + after
        out.append("SELECT 'UNDO', %d, %d, %s, %s, %s, %d, @undo_rc;"
                   % (min(ids), max(ids), _s(first.action), _s(first.tbl), _s(first.col or ''), len(group)))
    out += ["SELECT 'UNDO-TOTAL', %d, @undo_done;" % len(rows), 'ROLLBACK;']
    return '\n'.join(out) + '\n'
