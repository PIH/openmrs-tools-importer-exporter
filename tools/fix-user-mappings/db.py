"""MySQL access for fix-user-mappings (HAI-1349): run SQL through the user's mysql command, find user columns.

The mysql command is whatever the user gives (e.g. `docker exec -i c mysql -uroot db`); this module only
adds batch flags and feeds the script on stdin. Error messages carry the last stderr line only.
"""
import shlex
import subprocess
from dataclasses import dataclass
from typing import Dict, List, Optional, Set, Tuple

DATE_PAIRS = {'creator': 'date_created', 'changed_by': 'date_changed',
              'voided_by': 'date_voided', 'retired_by': 'date_retired'}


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
                              input=script, text=True, capture_output=True)
        rows = [[None if f == 'NULL' else f for f in line.split('\t')]
                for line in proc.stdout.split('\n') if line != '']
        if proc.returncode != 0:
            lines = [l for l in proc.stderr.strip().split('\n') if l.strip()]
            raise MysqlError(lines[-1] if lines else 'mysql exited with %d' % proc.returncode, rows)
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


def discover_schema(db: Mysql) -> Schema:
    """Find the columns that reference users or provider, from the foreign keys of the current database."""
    rows = db.run(
        "select 'db', database();"
        "select 'fk', table_name, column_name, referenced_table_name from information_schema.key_column_usage "
        "where table_schema = database() and referenced_table_name in ('users', 'provider') "
        "order by table_name, column_name;"
        "select 'col', table_name, column_name from information_schema.columns "
        "where table_schema = database() and column_name in "
        "('date_created', 'date_changed', 'date_voided', 'date_retired');")
    cols = {(t, c) for t, c in tagged(rows, 'col')}
    users, providers = [], []
    pairs = {}
    for table, column, ref in tagged(rows, 'fk'):
        (users if ref == 'users' else providers).append((table, column))
        if ref == 'users' and column in DATE_PAIRS and (table, DATE_PAIRS[column]) in cols:
            pairs[(table, column)] = DATE_PAIRS[column]
    return Schema(users, providers, pairs, {t for t, c in cols if c == 'date_created'},
                  tagged(rows, 'db')[0][0])
