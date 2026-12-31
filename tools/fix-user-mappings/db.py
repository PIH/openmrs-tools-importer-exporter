"""MySQL access for fix-user-mappings (HAI-1349): run SQL through the user's mysql command, find user columns.

The mysql command is whatever the user gives (e.g. `docker exec -i c mysql -uroot db`); this module only
adds batch flags and feeds the script on stdin. Error messages carry the last stderr line only.
"""
import re
import shlex
import subprocess
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

DATE_PAIRS = {'creator': 'date_created', 'changed_by': 'date_changed',
              'voided_by': 'date_voided', 'retired_by': 'date_retired'}


_QUOTED = re.compile(r"'[^']*'")
_ESCAPES = {'t': '\t', 'n': '\n', '0': '\0', '\\': '\\'}


def _redact(line: str) -> str:
    """Hide quoted values in a MySQL error line (they can be usernames, hashes, dates); keep code and wording."""
    return _QUOTED.sub("'<redacted>'", line)


def _unescape(field: str) -> str:
    """Undo mysql -B escaping (\\t, \\n, \\0, \\\\)."""
    return re.sub(r'\\(.)', lambda m: _ESCAPES.get(m.group(1), m.group(0)), field) if '\\' in field else field


def _parse(out: str) -> List[List[Optional[str]]]:
    """Rows from -N -B output. A field that is exactly NULL is None (a real 'NULL' string looks the same)."""
    lines = out.split('\n')[:-1] if out.endswith('\n') else out.split('\n') if out else []
    return [[None if f == 'NULL' else _unescape(f) for f in line.split('\t')] for line in lines]


class MysqlError(Exception):
    """The mysql command failed; `message` is the last stderr line, `rows` what it printed before."""

    def __init__(self, message: str, rows: List[List[Optional[str]]]):
        super().__init__(message)
        self.message = message
        self.rows = rows


class Mysql:
    def __init__(self, command: str):
        self.command = command

    def run(self, script: str) -> List[List[Optional[str]]]:
        """Run a SQL script; return the result rows (tab-split, NULL as None)."""
        proc = subprocess.run(shlex.split(self.command) + ['-N', '-B', '--default-character-set=utf8'],
                              input=script, text=True, encoding='utf-8', capture_output=True)
        rows = _parse(proc.stdout)
        if proc.returncode != 0:
            lines = [l for l in proc.stderr.strip().split('\n') if l.strip()]
            raise MysqlError(_redact(lines[-1]) if lines else 'mysql exited with %d' % proc.returncode, rows)
        return rows


def tagged(rows: List[List[Optional[str]]], tag: str) -> List[List[Optional[str]]]:
    """The rows whose first field is `tag`, without that field."""
    return [r[1:] for r in rows if r and r[0] == tag]


@dataclass
class Schema:
    user_columns: List[Tuple[str, str]]      # (table, column) referencing users
    provider_columns: List[Tuple[str, str]]  # (table, column) referencing provider
    date_pairs: Dict[Tuple[str, str], str]   # (table, user column) -> its date column
    has_date_created: Set[str]               # tables with a date_created column
    database: str
    unkeyed_audit_columns: List[Tuple[str, str]] = field(default_factory=list)  # creator/creator/changed_by/voided_by/retired_by columns with no foreign key
    primary_keys: Dict[str, List[str]] = field(default_factory=dict)  # table -> primary key columns, in key order
    uuid_tables: Set[str] = field(default_factory=set)                # tables with a uuid column


def discover_schema(db: Mysql) -> Schema:
    """Find the columns that reference users or provider, from the foreign keys of the current database; also the
    primary keys and the tables with a uuid column (for the change log)."""
    rows = db.run(
        "select 'db', database();"
        "select 'fk', table_name, column_name, referenced_table_name from information_schema.key_column_usage "
        "where table_schema = database() and referenced_table_name in ('users', 'provider') "
        "order by table_name, column_name;"
        "select 'col', table_name, column_name from information_schema.columns "
        "where table_schema = database() and column_name in "
        "('date_created', 'date_changed', 'date_voided', 'date_retired');"
        "select 'aud', c.table_name, c.column_name from information_schema.columns c "
        "join information_schema.tables t on t.table_schema = c.table_schema and t.table_name = c.table_name "
        "where c.table_schema = database() and t.table_type = 'BASE TABLE' and c.column_name in "
        "('creator', 'changed_by', 'voided_by', 'retired_by');"
        "select 'pk', table_name, column_name, ordinal_position from information_schema.key_column_usage "
        "where table_schema = database() and constraint_name = 'PRIMARY';"
        "select 'uuid', table_name from information_schema.columns where table_schema = database() "
        "and column_name = 'uuid';")
    cols = {(t, c) for t, c in tagged(rows, 'col')}
    users, providers = [], []
    pairs = {}
    for table, column, ref in tagged(rows, 'fk'):
        (users if ref == 'users' else providers).append((table, column))
        if ref == 'users' and column in DATE_PAIRS and (table, DATE_PAIRS[column]) in cols:
            pairs[(table, column)] = DATE_PAIRS[column]
    keyed = set(users)
    unkeyed = sorted((t, c) for t, c in tagged(rows, 'aud') if (t, c) not in keyed)
    pks: Dict[str, List[str]] = {}
    for table, column, pos in sorted(tagged(rows, 'pk'), key=lambda r: (r[0], int(r[2]))):
        pks.setdefault(table, []).append(column)
    return Schema(users, providers, pairs, {t for t, c in cols if c == 'date_created'},
                  tagged(rows, 'db')[0][0], unkeyed, pks, {t for (t,) in tagged(rows, 'uuid')})
