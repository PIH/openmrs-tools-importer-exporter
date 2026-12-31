#!/usr/bin/env python3
"""trial_check (HAI-1349): prove, on a trial copy of ZL Central, that the change log of fix_user_mappings.py holds
exactly what the apply changed and that the undo script gives back exactly the before state.

    trial_check.py snapshot estimate <settings.ini> --mysql "<cmd>" --confirm-db zl_fix_trial   (read-only)
    trial_check.py snapshot before  <settings.ini> --mysql "<cmd>" --confirm-db zl_fix_trial
    fix_user_mappings.py --settings <settings.ini> --mysql "<cmd>" --apply --confirm-db zl_fix_trial ...
    trial_check.py snapshot after   <settings.ini> --mysql "<cmd>" --confirm-db zl_fix_trial --run <run id>
    trial_check.py compare-log      <settings.ini> --mysql "<cmd>" --confirm-db zl_fix_trial --run <run id>
    (run fix-undo-<time>.sql with its last line changed to COMMIT;)
    trial_check.py snapshot undone  <settings.ini> --mysql "<cmd>" --confirm-db zl_fix_trial --run <run id>
    trial_check.py compare-undo     <settings.ini> --mysql "<cmd>" --confirm-db zl_fix_trial --run <run id>
    trial_check.py drop                            --mysql "<cmd>" --confirm-db zl_fix_trial

For trial copies only: it refuses (exit 2) unless the connected database is --confirm-db and its name contains
'trial' or 'test'. It writes only its own tables (fixcheck_*) in that database; `drop` removes them.

Snapshots: fixcheck_<kind>_<table> is CREATE TABLE ... LIKE <table> (same columns, same primary key), filled by one
INSERT ... SELECT per table. The catalog fixcheck_tables lists each snapshot (kind, table, snapshot table, run id).
"before" holds, for every user / provider column, the rows that hold a ZL Central user or provider of any CSV row
(X / P) or an account the run creates or reuses (where it exists), and the accounts' own rows (users, provider,
person, person_name, person_attribute of those people); "after" the same row set again (accounts resolved now) plus
the before keys and the keys the run's log names; "undone" the before keys plus the keys the run's and the undo's
log rows name. A key in one snapshot and not in another is a row inserted or deleted.

Comparisons run in SQL (joins of the snapshots and the log); Python reads only counts and key lists. The screen
shows table names and counts; details of each problem (table, key, column, what does not match: never a value)
go to trial-check-<kind>-<time>.csv (mode 600) in the settings folder or --out.

Exit codes: 0 all explained / equal, 1 mismatches, 2 bad command line or refused database, 4 database error.
"""
import argparse
import hashlib
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import changelog
import checks
import db
import inputs
from fix_user_mappings import OutputExists, _csv

PREFIX = 'fixcheck_'
CATALOG = 'fixcheck_tables'
BAD = 'fixcheck_bad'
KINDS = ('before', 'after', 'undone')
# rows of the accounts' people: (table, its person column)
PERSON_TABLES = {'person': 'person_id', 'person_name': 'person_id', 'person_attribute': 'person_id'}
ACCOUNT_TABLES = ['users', 'user_property', 'user_role', 'provider'] + list(PERSON_TABLES)
# the columns the undo's retire of a kept account sets
RETIRE_COLUMNS = ['retired', 'retired_by', 'date_retired', 'retire_reason']
DETAIL_COLUMNS = ['check', 'table', 'key', 'column', 'problem']
# trial or test as a whole word of the database name
TRIAL_NAME = re.compile(r'(^|[_-])(trial|test)([_-]|$)', re.I)
KEPT_USERS = 'fixcheck_kept_users'
# the rows an undo may keep with a kept account: table -> its owner column in fixcheck_kept_users
KEPT_OWNER = {'users': 'user_id', 'user_property': 'user_id', 'user_role': 'user_id', 'person': 'person_id',
              'person_name': 'person_id', 'person_attribute': 'person_id', 'provider': 'person_id'}
LOG = changelog.LOG_TABLE


class Refused(Exception):
    """The database or the command line does not allow this (exit 2)."""


class NoUndo(Exception):
    """compare-undo: the undo of the run has not been committed (no '<run id>-undo-<time>' log rows; exit 1)."""


def _q(name: str) -> str:
    """A backquoted identifier."""
    return '`%s`' % name.replace('`', '``')


_s = changelog._s
_bin = changelog._bin


def _ids(values) -> str:
    return ', '.join(str(int(v)) for v in sorted(set(values)))


def snap_name(kind: str, table: str) -> str:
    """fixcheck_<kind>_<table>, shortened with a hash when longer than MySQL's 64 characters."""
    name = '%s%s_%s' % (PREFIX, kind, table)
    if len(name) <= 64:
        return name
    return '%s%s_%s_%s' % (PREFIX, kind, table[:30], hashlib.md5(table.encode()).hexdigest()[:10])


def allowed_database(database: Optional[str], confirm: str) -> Optional[str]:
    """None if the tool may run on `database`, else the reason it refuses."""
    if not database or database != confirm:
        return '--confirm-db does not match the connected database'
    if not TRIAL_NAME.search(database):
        return ("the database name has no word 'trial' or 'test' (e.g. zl_fix_trial): trial_check is for trial "
                "copies only")
    return None


# ---- row set ----

@dataclass
class Ids:
    """Ids of the CSV rows' ZL Central accounts (X / P) and of the accounts the run creates or reuses."""
    users: Set[int] = field(default_factory=set)       # X and the new / reused users
    providers: Set[int] = field(default_factory=set)   # P and the new / reused providers
    persons: Set[int] = field(default_factory=set)     # their persons


def resolve_ids(mysql: db.Mysql, rows: List[inputs.Row], settings: inputs.Settings) -> Ids:
    """Look up, by uuid, X / P of every CSV row and the accounts the run creates or reuses (site user, person and
    provider uuids, reuse account and its person's providers), as far as they exist now (checks._fetch)."""
    facts = checks._fetch([inputs.Group(r.central_user_uuid, [r], r) for r in rows], settings, mysql)
    ids = Ids()
    for u in facts.users.values():
        ids.users.add(u.user_id)
        if u.person_id:
            ids.persons.add(u.person_id)
    for provider_id, person_id in facts.providers.values():
        ids.providers.add(provider_id)
        if person_id:
            ids.persons.add(person_id)
    person_uuids = checks._valid_uuids(r.site_person_uuid for r in rows)
    reuse = checks._valid_uuids(r.reuse_account_uuid for r in rows)
    out = mysql.run("SELECT 'pe', person_id FROM person WHERE uuid IN (%s);"
                    "SELECT 'rp', provider_id, person_id FROM provider WHERE person_id IN "
                    "(SELECT person_id FROM users WHERE uuid IN (%s));" % (checks._in(person_uuids), checks._in(reuse)))
    ids.persons |= {int(p) for (p,) in db.tagged(out, 'pe')}
    for provider_id, person_id in db.tagged(out, 'rp'):
        ids.providers.add(int(provider_id))
        ids.persons.add(int(person_id))
    return ids


def row_branches(schema: db.Schema, ids: Ids) -> Dict[str, List[str]]:
    """Per table, the conditions (each a WHERE) of the rows to snapshot: every user column holding one of ids.users,
    every provider column holding one of ids.providers, and the accounts' own rows (users, provider, person,
    person_name, person_attribute by user, provider and person id). A table with no condition is still listed."""
    out: Dict[str, List[str]] = {t: [] for t in ACCOUNT_TABLES}

    def add(table, column, values):
        out.setdefault(table, [])
        if values:
            cond = '%s IN (%s)' % (_q(column), _ids(values))
            if cond not in out[table]:
                out[table].append(cond)

    for table, column in schema.user_columns:
        add(table, column, ids.users)
    for table, column in schema.provider_columns:
        add(table, column, ids.providers)
    add('users', 'user_id', ids.users)
    add('users', 'person_id', ids.persons)
    add('provider', 'provider_id', ids.providers)
    add('provider', 'person_id', ids.persons)
    for table, column in PERSON_TABLES.items():
        add(table, column, ids.persons)
    return out


def _on(pk: Sequence[str], a: str, b: str) -> str:
    return ' AND '.join('%s.%s = %s.%s' % (a, _q(c), b, _q(c)) for c in pk)


def _key_text(pk: Sequence[str], alias: str) -> str:
    return "CONCAT_WS(',', %s)" % ', '.join('%s.%s' % (alias, _q(c)) for c in pk)


def snapshot_sql(table: str, snap: str, pk: List[str], branches: List[str], key_tables: List[str]) -> str:
    """Recreate snapshot `snap` of `table` (CREATE TABLE ... LIKE) and fill it with one INSERT ... SELECT: the
    rows whose key is selected by any branch (a WHERE on the table) or held by any of key_tables (tables with the
    primary key columns: an earlier snapshot, the run's log keys)."""
    cols = ', '.join(_q(c) for c in pk)
    parts = ['SELECT %s FROM %s WHERE %s' % (cols, _q(table), b) for b in branches]
    parts += ['SELECT %s FROM %s' % (cols, _q(k)) for k in key_tables]
    sql = 'DROP TABLE IF EXISTS %s;\nCREATE TABLE %s LIKE %s;\n' % (_q(snap), _q(snap), _q(table))
    if parts:
        sql += ('INSERT INTO %s SELECT t.* FROM (%s) k STRAIGHT_JOIN %s t ON %s;\n'
                % (_q(snap), '\nUNION '.join(parts), _q(table), _on(pk, 't', 'k')))
    return sql


def estimate_sql(table: str, pk: List[str], branches: List[str]) -> str:
    """snapshot estimate, one table (read-only): SELECT 'E', table, COUNT(*) of the keys the before snapshot would
    copy (the same UNION as snapshot_sql), and SELECT 'S', table, table_rows, data_length + index_length from
    information_schema.tables. '' without branches."""
    if not branches:
        return ''
    cols = ', '.join(_q(c) for c in pk)
    parts = ['SELECT %s FROM %s WHERE %s' % (cols, _q(table), b) for b in branches]
    return ("SELECT 'E', %s, COUNT(*) FROM (%s) k;\n" % (_s(table), '\nUNION '.join(parts))
            + "SELECT 'S', %s, IFNULL(table_rows, 0), IFNULL(data_length, 0) + IFNULL(index_length, 0) FROM "
              "information_schema.tables WHERE table_schema = DATABASE() AND table_name = %s;\n" % (_s(table), _s(table)))


def estimate_lines(rows: List[List[str]]) -> Tuple[List[Tuple[str, int, int]], int, int]:
    """From estimate_sql's output: (table, rows, rough bytes) for tables with rows to copy, in table order, and the
    totals. Bytes = rows x the table's size (data and indexes) per row; information_schema's table_rows is itself
    an estimate for InnoDB, so this is rough."""
    sizes = {r[1]: (int(r[2]), int(r[3])) for r in rows if r and r[0] == 'S'}
    lines = []
    for r in rows:
        if r and r[0] == 'E' and int(r[2]) > 0:
            n_table, size = sizes.get(r[1], (0, 0))
            lines.append((r[1], int(r[2]), int(r[2]) * size // n_table if n_table else 0))
    return lines, sum(l[1] for l in lines), sum(l[2] for l in lines)


def estimate(mysql: db.Mysql, schema: db.Schema, settings_path: Path) -> int:
    """snapshot estimate: read-only counts per table of the rows `snapshot before` would copy, and a rough size;
    table names and numbers only. Writes nothing."""
    settings, rows = _rows_of(settings_path)
    branches = row_branches(schema, resolve_ids(mysql, rows, settings))
    sql = ''.join(estimate_sql(t, schema.primary_keys[t], b) for t, b in sorted(branches.items())
                  if schema.primary_keys.get(t))
    lines, total_rows, total_bytes = estimate_lines(mysql.run(sql) if sql else [])
    mb = lambda b: '%.1f' % (b / 1048576.0)
    print('table\trows\tMB')
    for t, n, b in lines:
        print('%s\t%d\t%s' % (t, n, mb(b)))
    print('TOTAL\t%d\t%s' % (total_rows, mb(total_bytes)))
    print('snapshot estimate: about %s MB per snapshot, about %s MB for before, after and undone (rough: from '
          'information_schema sizes; nothing was written)' % (mb(total_bytes), mb(3 * total_bytes)))
    return 0


# ---- table facts and catalog ----

@dataclass
class Column:
    name: str
    column_type: str
    charset: Optional[str]
    collation: Optional[str]

    def ddl(self) -> str:
        """The column's type, with its character set, as NULL-able (for the typed key columns of a log copy)."""
        cs = ' CHARACTER SET %s COLLATE %s' % (self.charset, self.collation) if self.charset else ''
        return '%s %s%s NULL' % (_q(self.name), self.column_type, cs)


def table_columns(mysql: db.Mysql) -> Dict[str, List[Column]]:
    """Every table's columns in order."""
    out: Dict[str, List[Column]] = {}
    for t, c, ct, cs, co in db.tagged(mysql.run(
            "SELECT 'c', table_name, column_name, column_type, character_set_name, collation_name "
            "FROM information_schema.columns WHERE table_schema = DATABASE() ORDER BY table_name, ordinal_position;"),
            'c'):
        out.setdefault(t, []).append(Column(c, ct, cs, co))
    return out


def catalog_sql() -> str:
    return ('CREATE TABLE IF NOT EXISTS %s (kind VARCHAR(16) NOT NULL, tbl VARCHAR(64) NOT NULL, '
            'snap VARCHAR(64) NOT NULL, run_id VARCHAR(64) NULL, rows_taken BIGINT NULL, taken_at DATETIME NOT NULL, '
            'PRIMARY KEY (kind, tbl)) ENGINE=InnoDB;\n' % CATALOG)


def read_catalog(mysql: db.Mysql) -> Dict[str, Dict[str, Tuple[str, Optional[str]]]]:
    """kind -> table -> (snapshot table, run id); empty without a catalog."""
    exists = mysql.run("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = DATABASE() "
                       "AND table_name = '%s';" % CATALOG)
    out: Dict[str, Dict[str, Tuple[str, Optional[str]]]] = {}
    if exists[0][0] == '0':
        return out
    for kind, tbl, snap, run_id in mysql.run('SELECT kind, tbl, snap, run_id FROM %s;' % CATALOG):
        out.setdefault(kind, {})[tbl] = (snap, run_id)
    return out


def log_exists(mysql: db.Mysql) -> bool:
    return mysql.run("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = DATABASE() "
                     "AND table_name = '%s';" % LOG)[0][0] != '0'


def run_filter(run_id: str, undo: bool, alias: str = '') -> str:
    """The run's log rows, and with undo also its undo runs' ('<run id>-undo-<time>')."""
    a = alias + '.' if alias else ''
    cond = '%srun_id = %s' % (a, _s(run_id))
    if undo:
        mark = run_id + changelog.UNDO_MARK
        cond = '(%s OR LEFT(%srun_id, %d) = %s)' % (cond, a, len(mark), _s(mark))
    return cond


def log_copy_sql(table: str, pk: List[str], columns: List[Column], run_id: str, undo: bool) -> str:
    """Recreate fixcheck_log_<table>: the run's (and with undo its undo runs') log rows of the table, with the key
    as typed columns named like the primary key (so it joins the snapshots by key). Rows whose key columns are not
    the primary key are left out (compare-log reports them)."""
    name = snap_name('log', table)
    by_name = {c.name: c for c in columns}
    keys = ', '.join(by_name[c].ddl() for c in pk)
    pk_cols = (pk + [None])[:2]
    return ('DROP TABLE IF EXISTS %s;\n'
            'CREATE TABLE %s (log_id BIGINT NOT NULL, run_id VARCHAR(64) NOT NULL, action VARCHAR(8) NOT NULL, '
            'col VARCHAR(64) NULL, old_value TEXT CHARACTER SET utf8mb4 NULL, new_value TEXT CHARACTER SET utf8mb4 '
            'NULL, %s, PRIMARY KEY (log_id), KEY k (%s, log_id), KEY c (col)) ENGINE=InnoDB;\n'
            'INSERT INTO %s SELECT log_id, run_id, action, col, old_value, new_value, %s FROM %s '
            'WHERE tbl = %s AND pk1_col <=> %s AND pk2_col <=> %s AND %s;\n'
            % (_q(name), _q(name), keys, ', '.join(_q(c) for c in pk), _q(name),
               ', '.join(['pk1_val', 'pk2_val'][:len(pk)]), LOG, _s(table), _s(pk_cols[0]), _s(pk_cols[1]),
               run_filter(run_id, undo)))


# ---- commands ----

def _rows_of(settings_path: Path) -> Tuple[inputs.Settings, List[inputs.Row]]:
    settings = inputs.load_settings(settings_path)
    return settings, [r for s in settings.sites.values() for r in inputs.load_rows(s)]


def snapshot(kind: str, mysql: db.Mysql, schema: db.Schema, settings_path: Path, run_id: Optional[str]) -> int:
    """Take the before / after / undone snapshot (see the module docstring)."""
    catalog = read_catalog(mysql)
    if kind == 'before' and catalog.get('before'):
        raise Refused('a before snapshot exists already; run `trial_check.py drop` first to start again')
    if kind != 'before' and not catalog.get('before'):
        raise Refused('take the before snapshot first')
    columns = table_columns(mysql)
    if kind == 'undone':
        tables = sorted(catalog['before'])
        branches: Dict[str, List[str]] = {t: [] for t in tables}
    else:
        settings, rows = _rows_of(settings_path)
        branches = row_branches(schema, resolve_ids(mysql, rows, settings))
        tables = sorted(t for t in branches if t in columns)
    logged: Set[str] = set()
    if kind != 'before':
        if log_exists(mysql):
            logged = {t for (t,) in mysql.run('SELECT DISTINCT tbl FROM %s WHERE %s;' % (LOG, run_filter(run_id, True)))}
        n_log = int(mysql.run('SELECT COUNT(*) FROM %s WHERE %s;' % (LOG, run_filter(run_id, False)))[0][0]) \
            if logged else 0
        print('change log rows of run %s: %d' % (run_id, n_log))
        if kind == 'after':
            tables = sorted(set(tables) | set(catalog['before']) | (logged & set(columns)))
    unkeyed = [t for t in tables if not schema.primary_keys.get(t)]
    tables = [t for t in tables if schema.primary_keys.get(t)]
    sql = catalog_sql()
    missing_before = []
    for t in tables:
        pk = schema.primary_keys[t]
        keys = []
        if kind != 'before':
            if t not in catalog['before']:
                # named by the log but not in the before snapshot: an empty one, so compare-log reports its rows
                missing_before.append(t)
                sql += snapshot_sql(t, snap_name('before', t), pk, [], [])
                sql += ("REPLACE INTO %s VALUES ('before', %s, %s, NULL, 0, NOW());\n"
                        % (CATALOG, _s(t), _s(snap_name('before', t))))
            keys.append(snap_name('before', t))
            if t in logged and len(pk) <= 2:
                sql += log_copy_sql(t, pk, columns[t], run_id, True)
                keys.append(snap_name('log', t))
        sql += snapshot_sql(t, snap_name(kind, t), pk, branches.get(t, []) if kind != 'undone' else [], keys)
        sql += ("REPLACE INTO %s SELECT %s, %s, %s, %s, COUNT(*), NOW() FROM %s;\n"
                % (CATALOG, _s(kind), _s(t), _s(snap_name(kind, t)), _s(run_id), _q(snap_name(kind, t))))
    mysql.run(sql)
    total = mysql.run("SELECT COUNT(*), IFNULL(SUM(rows_taken), 0) FROM %s WHERE kind = %s;" % (CATALOG, _s(kind)))[0]
    print('snapshot %s: %s table(s), %s row(s)' % (kind, total[0], total[1]))
    if unkeyed:
        print('tables without a primary key, not in the snapshot (the fix cannot change them): %s'
              % ', '.join(unkeyed))
    if missing_before:
        print('tables named by the log but not in the before snapshot (their rows will not match): %s'
              % ', '.join(missing_before))
    return 0


@dataclass
class Counts:
    rows: int = 0
    differences: int = 0
    unexplained_diff: int = 0
    unexplained_log: int = 0
    kept: int = 0
    log_rows: int = 0


def _bad(check: str, table: str, key: str, col: str, problem: str, side: str) -> str:
    """INSERT INTO fixcheck_bad SELECT ...: a problem line (no values: table, key, column, problem). key, col,
    problem: SQL expressions; side: 'diff', 'log' or 'kept', or a SQL expression giving one (starting with IF)."""
    return ('INSERT INTO %s (chk, tbl, k, col, problem, side) SELECT %s, %s, %s, %s, %s, %s'
            % (BAD, _s(check), _s(table), key, col, problem, side if side.startswith('IF(') else _s(side)))


def bad_table_sql() -> str:
    return ('DROP TABLE IF EXISTS %s;\nCREATE TABLE %s (id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY, '
            'chk VARCHAR(16) NOT NULL, tbl VARCHAR(64) NOT NULL, k TEXT CHARACTER SET utf8mb4, col VARCHAR(64), '
            'problem VARCHAR(80) NOT NULL, side VARCHAR(8) NOT NULL, KEY (tbl, side)) ENGINE=InnoDB;\n' % (BAD, BAD))


def _last(kc: str, kx: str) -> str:
    """The log row that last touched (key, column): the later of its last update / insert of that column and the
    key's last insert / delete."""
    return ('IF(%s.last_col IS NULL, %s.last_exist, IF(%s.last_exist IS NULL, %s.last_col, '
            'GREATEST(%s.last_col, %s.last_exist)))' % (kc, kx, kx, kc, kc, kx))


def compare_log_sql(table: str, pk: List[str], cols: List[str], run_id: str, columns: List[Column],
                    with_log: bool) -> str:
    """Pass 1 of compare-log for one table: the log copy and its helper tables (previous related row of each log
    row; per key first, last and last insert/delete; per key and column the last update/insert), the row
    existence checks, the per-log-row checks that need no column, and the counts (tags N, EX, CD, LC, LR)."""
    B, A = _q(snap_name('before', table)), _q(snap_name('after', table))
    L, P, KX, KC = (_q(snap_name(k, table)) for k in ('log', 'lp', 'kx', 'kc'))
    on = lambda a, b: _on(pk, a, b)
    key = lambda a: _key_text(pk, a)
    p1 = _q(pk[0])
    pkc = ', '.join(_q(c) for c in pk)
    sql = ''
    if with_log:
        sql += log_copy_sql(table, pk, columns, run_id, False)
        sql += ('DROP TABLE IF EXISTS %s;\nCREATE TABLE %s (log_id BIGINT NOT NULL PRIMARY KEY, prev_exist BIGINT NULL, '
                'prev_col BIGINT NULL) ENGINE=InnoDB;\n' % (P, P))
        sql += ("INSERT INTO %s SELECT l.log_id, (SELECT MAX(p.log_id) FROM %s p WHERE %s AND p.action IN "
                "('insert', 'delete') AND p.log_id < l.log_id), (SELECT MAX(p.log_id) FROM %s p WHERE %s AND "
                "p.col = l.col AND p.action IN ('update', 'insert') AND p.log_id < l.log_id) FROM %s l;\n"
                % (P, L, on('p', 'l'), L, on('p', 'l'), L))
        sql += ("DROP TABLE IF EXISTS %s;\nCREATE TABLE %s (KEY k (%s)) ENGINE=InnoDB SELECT %s, MIN(log_id) first_id, "
                "MAX(log_id) last_id, MAX(IF(action IN ('insert', 'delete'), log_id, NULL)) last_exist FROM %s "
                "GROUP BY %s;\n" % (KX, KX, pkc, pkc, L, pkc))
        sql += ("DROP TABLE IF EXISTS %s;\nCREATE TABLE %s (KEY k (%s, col)) ENGINE=InnoDB SELECT %s, col, "
                "MAX(log_id) last_col FROM %s WHERE col IS NOT NULL AND action IN ('update', 'insert') "
                "GROUP BY %s, col;\n" % (KC, KC, pkc, pkc, L, pkc))
        inb, ina = 'b.%s IS NOT NULL' % p1, 'a.%s IS NOT NULL' % p1
        exp_b, exp_a = "f.action <> 'insert'", "z.action <> 'delete'"
        # a key the log names: existed before = its first log row is not an insert; exists after = its last is not
        # a delete. Rows inserted or deleted (B and A differ) that the log does not match are unexplained diffs
        sql += _bad('compare-log', table, key('x'), "''",
                    "IF((%s) = (%s), 'log: row existence does not match the snapshots', IF(%s, "
                    "'row deleted, log does not match', 'row inserted, log does not match'))" % (inb, ina, inb),
                    "IF((%s) = (%s), 'log', 'diff')" % (inb, ina)) \
            + (" FROM %s x JOIN %s f ON f.log_id = x.first_id JOIN %s z ON z.log_id = x.last_id "
               "LEFT JOIN %s b ON %s LEFT JOIN %s a ON %s WHERE (%s) <> (%s) OR (%s) <> (%s);\n"
               % (KX, L, L, B, on('b', 'x'), A, on('a', 'x'), inb, exp_b, ina, exp_a))
        # an insert must follow a delete of the key, or the key did not exist before
        sql += _bad('compare-log', table, key('l'), "''", "'log: insert of a row that existed'", 'log') \
            + (" FROM %s l JOIN %s p ON p.log_id = l.log_id LEFT JOIN %s e ON e.log_id = p.prev_exist "
               "LEFT JOIN %s b ON %s WHERE l.action = 'insert' AND ((e.log_id IS NULL AND b.%s IS NULL) "
               "OR e.action = 'delete') IS NOT TRUE;\n" % (L, P, L, B, on('b', 'l'), p1))
        # rows of an unknown kind or column
        sql += _bad('compare-log', table, key('l'), "IFNULL(l.col, '')", "'log: unexpected action or column'", 'log') \
            + (" FROM %s l WHERE l.action NOT IN ('update', 'delete', 'insert') OR (l.action IN ('update', 'delete') "
               "AND l.col IS NULL) OR (l.col IS NOT NULL AND l.col NOT IN (%s));\n"
               % (L, ', '.join(_s(c) for c in cols) or "''"))
        sql += "SELECT 'LC', col FROM %s WHERE col IS NOT NULL GROUP BY col;\n" % L
        sql += "SELECT 'LR', COUNT(*) FROM %s;\n" % L
    # log rows of this table that could not be copied (key columns other than the primary key)
    pk_cols = (pk + [None])[:2]
    sql += _bad('compare-log', table, "CONCAT_WS(',', l.pk1_val, l.pk2_val)", "IFNULL(l.col, '')",
                "'log: key columns are not the primary key'", 'log') \
        + (" FROM %s l WHERE l.tbl = %s AND %s AND NOT (l.pk1_col <=> %s AND l.pk2_col <=> %s AND %d <= 2);\n"
           % (LOG, _s(table), run_filter(run_id, False, 'l'), _s(pk_cols[0]), _s(pk_cols[1]), len(pk)))
    # rows inserted or deleted with no log row for their key
    kx_join = lambda a: (' LEFT JOIN %s x ON %s' % (KX, on('x', a))) if with_log else ''
    no_log = ' AND x.%s IS NULL' % p1 if with_log else ''
    sql += _bad('compare-log', table, key('b'), "''", "'row deleted, not in the log'", 'diff') \
        + ' FROM %s b LEFT JOIN %s a ON %s%s WHERE a.%s IS NULL%s;\n' % (B, A, on('a', 'b'), kx_join('b'), p1, no_log)
    sql += _bad('compare-log', table, key('a'), "''", "'row inserted, not in the log'", 'diff') \
        + ' FROM %s a LEFT JOIN %s b ON %s%s WHERE b.%s IS NULL%s;\n' % (A, B, on('b', 'a'), kx_join('a'), p1, no_log)
    union = 'SELECT %s FROM %s UNION SELECT %s FROM %s' % (pkc, B, pkc, A)
    if with_log:
        union += ' UNION SELECT %s FROM %s' % (pkc, KX)
    sql += "SELECT 'N', COUNT(*) FROM (%s) u;\n" % union
    sql += ("SELECT 'EX', (SELECT COUNT(*) FROM %s b LEFT JOIN %s a ON %s WHERE a.%s IS NULL), "
            "(SELECT COUNT(*) FROM %s a LEFT JOIN %s b ON %s WHERE b.%s IS NULL);\n"
            % (B, A, on('a', 'b'), p1, A, B, on('b', 'a'), p1))
    if cols:
        sql += ("SELECT 'CD', %s FROM %s b JOIN %s a ON %s;\n"
                % (', '.join('IFNULL(SUM(NOT (BINARY b.%s <=> BINARY a.%s)), 0)' % (_q(c), _q(c)) for c in cols),
                   B, A, on('a', 'b')))
    return sql


def compare_log_column_sql(table: str, pk: List[str], col: str, differs: bool, logged: bool) -> str:
    """Pass 2 of compare-log for one column. differs: rows whose value differs between before and after must end
    in a log row with the after value (or a whole-row insert). logged: each update / delete row's old value must be
    the value just before it (the previous related log row's new value, or the before value), and the last log row
    of (key, column) must have the after value."""
    B, A = _q(snap_name('before', table)), _q(snap_name('after', table))
    L, P, KX, KC = (_q(snap_name(k, table)) for k in ('log', 'lp', 'kx', 'kc'))
    on = lambda a, b: _on(pk, a, b)
    key = lambda a: _key_text(pk, a)
    p1, c, cs = _q(pk[0]), _q(col), _s(col)
    sql = ''
    if differs:
        if logged:
            sql += _bad('compare-log', table, key('b'), cs, "IF(t.log_id IS NULL, 'value changed, not in the log', "
                        "'value changed, log does not match')", 'diff') \
                + (" FROM %s b JOIN %s a ON %s LEFT JOIN %s x ON %s LEFT JOIN %s kc ON %s AND kc.col = %s "
                   "LEFT JOIN %s t ON t.log_id = %s WHERE NOT (BINARY b.%s <=> BINARY a.%s) AND (t.log_id IS NOT NULL "
                   "AND ((t.action IN ('update', 'insert') AND t.col <=> %s AND %s <=> BINARY t.new_value) "
                   "OR (t.action = 'insert' AND NOT (t.col <=> %s)))) IS NOT TRUE;\n"
                   % (B, A, on('a', 'b'), KX, on('x', 'b'), KC, on('kc', 'b'), cs, L, _last('kc', 'x'), c, c, cs,
                      _bin('a.%s' % c), cs))
        else:
            sql += _bad('compare-log', table, key('b'), cs, "'value changed, not in the log'", 'diff') \
                + (' FROM %s b JOIN %s a ON %s WHERE NOT (BINARY b.%s <=> BINARY a.%s);\n'
                   % (B, A, on('a', 'b'), c, c))
    if logged:
        sql += _bad('compare-log', table, key('a'), cs, "'log: last value is not the after value'", 'log') \
            + (" FROM %s kc JOIN %s x ON %s JOIN %s t ON t.log_id = kc.last_col JOIN %s a ON %s LEFT JOIN %s b ON %s "
               "WHERE kc.col = %s AND kc.last_col >= IFNULL(x.last_exist, 0) AND NOT (%s <=> BINARY t.new_value) "
               "AND (b.%s IS NULL OR BINARY b.%s <=> BINARY a.%s);\n"
               % (KC, KX, on('x', 'kc'), L, A, on('a', 'kc'), B, on('b', 'kc'), cs, _bin('a.%s' % c), p1, c, c))
        prev = 'IF(p.prev_col IS NULL, p.prev_exist, IF(p.prev_exist IS NULL, p.prev_col, GREATEST(p.prev_col, p.prev_exist)))'
        sql += _bad('compare-log', table, key('l'), cs,
                    "IF(q.log_id IS NULL AND b.%s IS NULL, 'log: row not in the before snapshot', "
                    "IF(q.action = 'delete', 'log: change after the row was deleted', 'log: old value does not match'))"
                    % p1, 'log') \
            + (" FROM %s l JOIN %s p ON p.log_id = l.log_id LEFT JOIN %s q ON q.log_id = %s LEFT JOIN %s b ON %s "
               "WHERE l.col = %s AND l.action IN ('update', 'delete') AND ((q.log_id IS NULL AND b.%s IS NOT NULL "
               "AND %s <=> BINARY l.old_value) OR (q.action IN ('update', 'insert') AND q.col <=> %s "
               "AND BINARY q.new_value <=> BINARY l.old_value) OR (q.action = 'insert' AND NOT (q.col <=> %s))) "
               "IS NOT TRUE;\n" % (L, P, L, prev, B, on('b', 'l'), cs, p1, _bin('b.%s' % c), cs, cs))
    return sql


def compare_undo_sql(table: str, pk: List[str], cols: List[str], run_id: str, columns: List[Column],
                     with_log: bool) -> str:
    """Pass 1 of compare-undo for one table: rows missing or left after the undo, kept rows, and the counts (tags N,
    KEPT, UD, KD). A kept row was inserted by the run, not deleted by the undo (its own log rows), and belongs to a
    kept account (fixcheck_kept_users, kept_users_sql): the users row itself, or its person, names, attributes,
    provider (by person_id), roles or properties (by user_id). Any other row the run inserted that is still there
    is a difference."""
    B, U, A = (_q(snap_name(k, table)) for k in ('before', 'undone', 'after'))
    L, KK = _q(snap_name('log', table)), _q(snap_name('kk', table))
    on = lambda a, b: _on(pk, a, b)
    key = lambda a: _key_text(pk, a)
    p1 = _q(pk[0])
    pkc = ', '.join(_q(c) for c in pk)
    mark = run_id + changelog.UNDO_MARK
    sql = 'DROP TABLE IF EXISTS %s;\n' % KK
    owner = KEPT_OWNER.get(table)
    if with_log and owner:
        sql += log_copy_sql(table, pk, columns, run_id, True)
        sql += ("CREATE TABLE %s (KEY k (%s)) ENGINE=InnoDB SELECT %s FROM (SELECT %s FROM %s GROUP BY %s HAVING "
                "SUM(run_id = %s AND action = 'insert') > 0 AND SUM(LEFT(run_id, %d) = %s AND action = 'delete') = 0"
                ") g JOIN %s u ON %s WHERE u.%s IN (SELECT %s FROM %s);\n"
                % (KK, pkc, ', '.join('g.%s' % _q(c) for c in pk), pkc, L, pkc, _s(run_id), len(mark), _s(mark),
                   U, on('u', 'g'), _q(owner), _q(owner), KEPT_USERS))
    else:
        sql += 'CREATE TABLE %s ENGINE=InnoDB SELECT %s FROM %s WHERE 1 = 0;\n' % (KK, pkc, B)
    sql += _bad('compare-undo', table, key('b'), "''", "'row missing after the undo'", 'diff') \
        + ' FROM %s b LEFT JOIN %s u ON %s WHERE u.%s IS NULL;\n' % (B, U, on('u', 'b'), p1)
    sql += _bad('compare-undo', table, key('u'), "''", "IF(k.%s IS NULL, 'row left after the undo', "
                "'kept: the undo kept this row (still referenced)')" % p1, "IF(k.%s IS NULL, 'diff', 'kept')" % p1) \
        + ' FROM %s u LEFT JOIN %s b ON %s LEFT JOIN %s k ON %s WHERE b.%s IS NULL;\n' % (
            U, B, on('b', 'u'), KK, on('k', 'u'), p1)
    sql += _bad('compare-undo', table, key('k'), "''", "'kept row not in the after snapshot'", 'diff') \
        + ' FROM %s k JOIN %s u ON %s LEFT JOIN %s a ON %s WHERE a.%s IS NULL;\n' % (
            KK, U, on('u', 'k'), A, on('a', 'k'), p1)
    if table == 'users':
        sql += _bad('compare-undo', table, key('u'), "'retired'", "'kept account not retired by the undo'", 'diff') \
            + (' FROM %s k JOIN %s u ON %s LEFT JOIN %s b ON %s WHERE b.%s IS NULL AND NOT (u.retired <=> 1 AND '
               'BINARY u.retire_reason <=> BINARY %s);\n'
               % (KK, U, on('u', 'k'), B, on('b', 'k'), p1, _s(changelog.KEPT_REASON)))
    sql += "SELECT 'N', COUNT(*) FROM (SELECT %s FROM %s UNION SELECT %s FROM %s) x;\n" % (pkc, B, pkc, U)
    sql += "SELECT 'KEPT', COUNT(*) FROM %s k JOIN %s u ON %s LEFT JOIN %s b ON %s WHERE b.%s IS NULL;\n" % (
        KK, U, on('u', 'k'), B, on('b', 'k'), p1)
    if cols:
        sql += ("SELECT 'UD', %s FROM %s b JOIN %s u ON %s;\n"
                % (', '.join('IFNULL(SUM(NOT (BINARY b.%s <=> BINARY u.%s)), 0)' % (_q(c), _q(c)) for c in cols),
                   B, U, on('u', 'b')))
        kept_cols = [c for c in cols if not (table == 'users' and c in RETIRE_COLUMNS)]
        if kept_cols:
            sql += ("SELECT 'KD', %s FROM %s k JOIN %s u ON %s JOIN %s a ON %s LEFT JOIN %s b ON %s WHERE b.%s IS NULL;\n"
                    % (', '.join('IFNULL(SUM(NOT (BINARY a.%s <=> BINARY u.%s)), 0)' % (_q(c), _q(c))
                                 for c in kept_cols), KK, U, on('u', 'k'), A, on('a', 'k'), B, on('b', 'k'), p1))
    return sql


def compare_undo_column_sql(table: str, pk: List[str], col: str, differs: bool, kept_differs: bool) -> str:
    """Pass 2 of compare-undo for one column: rows whose value differs between before and undone; kept rows whose
    value differs from after (a users row's retire columns may)."""
    B, U, A = (_q(snap_name(k, table)) for k in ('before', 'undone', 'after'))
    KK = _q(snap_name('kk', table))
    on = lambda a, b: _on(pk, a, b)
    key = lambda a: _key_text(pk, a)
    c, cs = _q(col), _s(col)
    sql = ''
    if differs:
        sql += _bad('compare-undo', table, key('b'), cs, "'value differs from before'", 'diff') \
            + ' FROM %s b JOIN %s u ON %s WHERE NOT (BINARY b.%s <=> BINARY u.%s);\n' % (B, U, on('u', 'b'), c, c)
    if kept_differs:
        sql += _bad('compare-undo', table, key('u'), cs, "'kept row changed since the apply'", 'diff') \
            + (' FROM %s k JOIN %s u ON %s JOIN %s a ON %s LEFT JOIN %s b ON %s WHERE b.%s IS NULL '
               'AND NOT (BINARY a.%s <=> BINARY u.%s);\n'
               % (KK, U, on('u', 'k'), A, on('a', 'k'), B, on('b', 'k'), _q(pk[0]), c, c))
    return sql


def kept_users_sql(run_id: str) -> str:
    """Recreate fixcheck_kept_users (user_id, person_id): the accounts the undo kept. A users row the run inserted,
    still in the undone snapshot, that the undo's own log (<run id>-undo-<time>) did not delete but retired with
    the KEPT reason."""
    mark = run_id + changelog.UNDO_MARK
    undo = "LEFT(l.run_id, %d) = %s AND l.tbl = 'users' AND l.pk1_val = u.user_id" % (len(mark), _s(mark))
    return ('DROP TABLE IF EXISTS %s;\nCREATE TABLE %s ENGINE=InnoDB SELECT u.user_id, u.person_id FROM %s u '
            "WHERE EXISTS (SELECT 1 FROM %s l WHERE l.run_id = %s AND l.tbl = 'users' AND l.action = 'insert' "
            "AND l.pk1_val = u.user_id) AND NOT EXISTS (SELECT 1 FROM %s l WHERE %s AND l.action = 'delete') "
            "AND EXISTS (SELECT 1 FROM %s l WHERE %s AND l.action = 'update' AND l.col = 'retire_reason' "
            "AND BINARY l.new_value = BINARY %s);\n"
            % (KEPT_USERS, KEPT_USERS, _q(snap_name('undone', 'users')), LOG, _s(run_id), LOG, undo, LOG, undo,
               _s(changelog.KEPT_REASON)))


def _work_drop_sql(table: str) -> str:
    return ''.join('DROP TABLE IF EXISTS %s;\n' % _q(snap_name(k, table)) for k in ('lp', 'kx', 'kc', 'kk'))


def _bad_counts(mysql: db.Mysql, table: str) -> Dict[str, int]:
    return {side: int(n) for side, n in mysql.run('SELECT side, COUNT(*) FROM %s WHERE tbl = %s GROUP BY side;'
                                                  % (BAD, _s(table)))}


def compare(which: str, mysql: db.Mysql, schema: db.Schema, run_id: str) -> Dict[str, Counts]:
    """compare-log or compare-undo over every table of the snapshots; problems go to fixcheck_bad."""
    has_log = log_exists(mysql)
    if which == 'compare-undo':
        mark = run_id + changelog.UNDO_MARK
        undo = mysql.run('SELECT COUNT(*), COUNT(DISTINCT run_id) FROM %s WHERE LEFT(run_id, %d) = %s;'
                         % (LOG, len(mark), _s(mark)))[0] if has_log else ['0', '0']
        if undo[0] == '0':
            raise NoUndo(run_id)
        print('undo log rows of run %s: %s (%s undo run(s))' % (run_id, undo[0], undo[1]))
    catalog = read_catalog(mysql)
    needed = ('before', 'after') + (('undone',) if which == 'compare-undo' else ())
    for kind in needed:
        if not catalog.get(kind):
            raise Refused('take the %s snapshot first' % kind)
        runs = {r for _, r in catalog[kind].values()}
        if kind != 'before' and runs != {run_id}:
            raise Refused('the %s snapshot was taken for another run id; take it again with --run %s'
                          % (kind, run_id))
    columns = table_columns(mysql)
    logged: Set[str] = set()
    if has_log:
        logged = {t for (t,) in mysql.run('SELECT DISTINCT tbl FROM %s WHERE %s;'
                                          % (LOG, run_filter(run_id, which == 'compare-undo')))}
    mysql.run(bad_table_sql())
    tables = sorted(set(catalog['before']) & set(catalog['after']))
    if which == 'compare-undo':
        if 'users' not in catalog['undone']:
            raise Refused('the undone snapshot has no users table; take it again')
        mysql.run(kept_users_sql(run_id))
    out: Dict[str, Counts] = {}
    for t in sorted(logged - set(tables)):
        # the log names a table no snapshot holds
        mysql.run(_bad(which, t, "CONCAT_WS(',', l.pk1_val, l.pk2_val)", "IFNULL(l.col, '')",
                       "'log: table not in the snapshots'", 'log')
                  + ' FROM %s l WHERE l.tbl = %s AND %s;' % (LOG, _s(t), run_filter(run_id, False, 'l')))
        out[t] = Counts(unexplained_log=_bad_counts(mysql, t).get('log', 0))
    for t in tables:
        pk = schema.primary_keys.get(t) or []
        if not pk or t not in columns:
            continue
        cols = [c.name for c in columns[t] if c.name not in pk]
        with_log = has_log and t in logged and len(pk) <= 2
        cnt = Counts()
        if which == 'compare-log':
            rows = mysql.run(compare_log_sql(t, pk, cols, run_id, columns[t], with_log))
            cnt.rows = int(db.tagged(rows, 'N')[0][0])
            ex = db.tagged(rows, 'EX')[0]
            diffs = [int(v) for v in db.tagged(rows, 'CD')[0]] if cols else []
            logged_cols = {c for (c,) in db.tagged(rows, 'LC')} & set(cols)
            cnt.log_rows = int(db.tagged(rows, 'LR')[0][0]) if with_log else 0
            cnt.differences = int(ex[0]) + int(ex[1]) + sum(diffs)
            sql = ''.join(compare_log_column_sql(t, pk, c, n > 0, c in logged_cols)
                          for c, n in zip(cols, diffs) if n > 0 or c in logged_cols)
        else:
            rows = mysql.run(compare_undo_sql(t, pk, cols, run_id, columns[t], with_log))
            cnt.rows = int(db.tagged(rows, 'N')[0][0])
            cnt.kept = int(db.tagged(rows, 'KEPT')[0][0])
            diffs = [int(v) for v in db.tagged(rows, 'UD')[0]] if cols else []
            kept_cols = [c for c in cols if not (t == 'users' and c in RETIRE_COLUMNS)]
            kd = dict(zip(kept_cols, [int(v) for v in db.tagged(rows, 'KD')[0]])) if kept_cols else {}
            sql = ''.join(compare_undo_column_sql(t, pk, c, n > 0, kd.get(c, 0) > 0)
                          for c, n in zip(cols, diffs) if n > 0 or kd.get(c, 0) > 0)
        mysql.run(sql + _work_drop_sql(t))
        bad = _bad_counts(mysql, t)
        cnt.unexplained_diff = bad.get('diff', 0)
        cnt.unexplained_log = bad.get('log', 0)
        if which == 'compare-undo':
            cnt.differences = cnt.unexplained_diff
        out[t] = cnt
    return out


def detail_rows(mysql: db.Mysql) -> List[List[str]]:
    """The problem lines (DETAIL_COLUMNS): check, table, key, column, problem; never a value."""
    return [[r[0], r[1], r[2] or '', r[3] or '', r[4]] for r in
            mysql.run('SELECT chk, tbl, k, col, problem FROM %s ORDER BY id;' % BAD)]


def write_details(path: Path, rows: List[List[str]]):
    """trial-check-<kind>-<time>.csv: mode 600, never overwrites, utf-8-sig (fix_user_mappings._csv)."""
    _csv(path, DETAIL_COLUMNS, rows)


def report(which: str, counts: Dict[str, Counts]) -> bool:
    """Print the per-table counts (table names and numbers only); True if everything is explained / equal."""
    if which == 'compare-log':
        head = ['table', 'rows', 'log_rows', 'differences', 'explained', 'unexplained_diff', 'unexplained_log']
        line = lambda c: [c.rows, c.log_rows, c.differences, c.differences - c.unexplained_diff, c.unexplained_diff,
                          c.unexplained_log]
    else:
        head = ['table', 'rows', 'differences', 'kept']
        line = lambda c: [c.rows, c.differences, c.kept]
    print('\t'.join(head))
    total = Counts()
    for t, c in sorted(counts.items()):
        for f in ('rows', 'differences', 'unexplained_diff', 'unexplained_log', 'kept', 'log_rows'):
            setattr(total, f, getattr(total, f) + getattr(c, f))
        if c.rows or c.differences or c.unexplained_log or c.log_rows:
            print('\t'.join([t] + [str(v) for v in line(c)]))
    print('\t'.join(['TOTAL'] + [str(v) for v in line(total)]))
    if which == 'compare-log':
        ok = total.unexplained_diff == 0 and total.unexplained_log == 0
        print('compare-log: %s' % ('every difference is in the log and every log row is a difference' if ok else
                                   '%d unexplained difference(s), %d unexplained log row(s)'
                                   % (total.unexplained_diff, total.unexplained_log)))
    else:
        ok = total.differences == 0
        print('compare-undo: %s; %d kept row(s)' % ('undone equals before' if ok else
                                                   '%d difference(s) from before' % total.differences, total.kept))
    return ok


def drop(mysql: db.Mysql) -> int:
    names = [t for (t,) in mysql.run("SELECT table_name FROM information_schema.tables WHERE table_schema = "
                                     "DATABASE() AND LEFT(table_name, %d) = %s;" % (len(PREFIX), _s(PREFIX)))]
    if names:
        mysql.run(''.join('DROP TABLE IF EXISTS %s;\n' % _q(n) for n in names))
    print('dropped %d fixcheck_ table(s)' % len(names))
    return 0


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument('--settings', dest='settings_opt', type=Path, help='the settings file (instead of the argument)')
    common.add_argument('--mysql', required=True, help='command that runs mysql on the trial database')
    common.add_argument('--confirm-db', required=True, help='the trial database name (must contain trial or test)')
    common.add_argument('--run', help='the run id of the apply (shown on screen as "run id:")')
    common.add_argument('--out', type=Path, help="folder for the details file (default: the settings file's)")
    ap = argparse.ArgumentParser(description='Check the change log and the undo of fix-user-mappings on a trial '
                                             'copy (HAI-1349).')
    sub = ap.add_subparsers(dest='command')
    settings = dict(nargs='?', type=Path, help='the settings file of fix_user_mappings.py')
    sp = sub.add_parser('snapshot', parents=[common], help='take a snapshot: before, after or undone; or estimate '
                                                          "the before snapshot's rows and size (read-only)")
    sp.add_argument('kind', choices=KINDS + ('estimate',))
    sp.add_argument('settings', **settings)
    for name, text in (('compare-log', 'after = before + exactly the log, both ways'),
                       ('compare-undo', 'undone = before, except rows the undo kept'),
                       ('drop', 'drop every fixcheck_ table')):
        sub.add_parser(name, parents=[common], help=text).add_argument('settings', **settings)
    return ap


def _args(argv) -> argparse.Namespace:
    ap = _parser()
    args = ap.parse_args(argv)
    if not args.command:
        ap.error('a command is needed: snapshot, compare-log, compare-undo or drop')
    if args.settings and args.settings_opt and args.settings != args.settings_opt:
        ap.error('two different settings files given')
    args.settings = args.settings or args.settings_opt
    if args.command != 'drop' and not args.settings:
        ap.error('the settings file is needed')
    needs_run = args.command in ('compare-log', 'compare-undo') or (args.command == 'snapshot'
                                                                    and args.kind not in ('before', 'estimate'))
    if needs_run and not args.run:
        ap.error('--run <run id> is needed')
    if args.command == 'snapshot' and args.kind == 'estimate' and args.run:
        ap.error('--run does not go with snapshot estimate')
    if args.run is not None and not changelog.valid_run_id(args.run):
        ap.error('--run needs a run id as shown by the apply (letters, digits, - and _)')
    return args


def main(argv=None) -> int:
    args = _args(argv)
    mysql = db.Mysql(args.mysql)
    try:
        database = mysql.run('SELECT DATABASE();')[0][0]
        print('connected database: %s' % database)
        reason = allowed_database(database, args.confirm_db)
        if reason:
            print('%s; nothing was done.' % reason)
            return 2
        if args.command == 'drop':
            return drop(mysql)
        schema = db.discover_schema(mysql)
        if args.command == 'snapshot' and args.kind == 'estimate':
            return estimate(mysql, schema, args.settings)
        if args.command == 'snapshot':
            return snapshot(args.kind, mysql, schema, args.settings, args.run)
        counts = compare(args.command, mysql, schema, args.run)
        ok = report(args.command, counts)
        rows = detail_rows(mysql)
        if rows:
            out_dir = args.out or args.settings.resolve().parent
            path = out_dir / ('trial-check-%s-%s.csv' % (args.command, datetime.now().strftime('%Y%m%d-%H%M%S')))
            write_details(path, rows)
            print('details: %s (%d line(s))' % (path.name, len(rows)))
        return 0 if ok else 1
    except Refused as e:
        print('%s; nothing was done.' % e)
        return 2
    except NoUndo as e:
        print('no undo log rows for run %s: run the undo file with its last line changed to COMMIT; first' % e)
        return 1
    except OutputExists as e:
        print('output file %s exists already; wait a second or use --out' % e)
        return 4
    except db.MysqlError as e:
        print('stopped: %s' % db._redact(e.message))   # values in an error line are hidden
        return 4


if __name__ == '__main__':
    sys.exit(main())
