"""Integration tests against a throwaway MySQL 5.6 (run with tests/run-integration.sh).

FIX_TEST_MYSQL is a mysql command ending in the database name, e.g.
  docker exec -i hai1309-test-mysql env MYSQL_PWD=pw-9f3k mysql -uroot fixum_db
setUp recreates that database through the same command minus its last word (no database selected).
"""
import os
import shlex
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent / 'tests'))

import db
import fake_site

COMMAND = os.environ.get('FIX_TEST_MYSQL', '')


def admin_command(command: str) -> str:
    """The command without its trailing database name: lets us drop and create that database."""
    return ' '.join(shlex.quote(w) for w in shlex.split(command)[:-1])


@unittest.skipUnless(COMMAND, 'set FIX_TEST_MYSQL to run the integration tests (tests/run-integration.sh)')
class IntegrationBase(unittest.TestCase):
    def setUp(self):
        self.database = shlex.split(COMMAND)[-1]
        db.Mysql(admin_command(COMMAND)).run(
            'drop database if exists %s; create database %s character set utf8;' % (self.database, self.database))
        self.db = db.Mysql(COMMAND)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.site = fake_site.build(Path(self.tmp.name))
        self.db.run((Path(__file__).parent / 'tests' / 'schema.sql').read_text())
        self.db.run(self.site.seed_sql)


class DbTest(IntegrationBase):
    def test_discover_schema(self):
        s = db.discover_schema(self.db)
        self.assertIn(('encounter', 'creator'), s.user_columns)
        self.assertIn(('encounter_provider', 'provider_id'), s.provider_columns)
        self.assertIn(('orders', 'orderer'), s.provider_columns)
        self.assertIn(('medication_dispense', 'dispenser'), s.provider_columns)
        self.assertEqual(s.date_pairs[('obs', 'voided_by')], 'date_voided')
        self.assertEqual(s.date_pairs[('encounter', 'changed_by')], 'date_changed')
        self.assertEqual(s.date_pairs[('concept', 'retired_by')], 'date_retired')
        self.assertNotIn(('obs', 'changed_by'), s.date_pairs)
        self.assertNotIn(('users', 'person_id'), s.user_columns)
        self.assertIn('encounter', s.has_date_created)
        self.assertEqual(s.database, self.database)

    def test_mysql_error(self):
        with self.assertRaises(db.MysqlError) as cm:
            self.db.run('select * from no_such_table;')
        self.assertIn('no_such_table', cm.exception.message)

    def test_rows_and_tagged(self):
        rows = self.db.run("select 'a', system_id, date_changed from users order by user_id;")
        self.assertEqual(db.tagged(rows, 'a')[0], ['admin', None])


if __name__ == '__main__':
    unittest.main()
