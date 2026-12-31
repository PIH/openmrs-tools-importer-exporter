"""Unit tests for db.py that need no database."""
import unittest
from unittest import mock

import db


class DbUnitTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(db._parse("a\\tb\\\\c\tNULL\t\n\n"), [['a\tb\\c', None, ''], ['']])
        self.assertEqual(db._parse(''), [])

    def test_error_line_is_redacted(self):
        proc = mock.Mock(returncode=1, stdout='', stderr="ERROR 1062 (23000): Duplicate entry 'rjeanty' for key 'users_username'\n")
        with mock.patch('subprocess.run', return_value=proc):
            with self.assertRaises(db.MysqlError) as cm:
                db.Mysql('mysql x').run('select 1;')
        self.assertIn('1062', cm.exception.message)
        self.assertNotIn('rjeanty', cm.exception.message)

    def test_discover_primary_keys_and_uuid_tables(self):
        rows = [['db', 'openmrs'], ['fk', 'obs', 'creator', 'users'], ['pk', 'obs', 'obs_id', '1'],
                ['pk', 'user_role', 'role', '2'], ['pk', 'user_role', 'user_id', '1'], ['uuid', 'obs']]
        with mock.patch.object(db.Mysql, 'run', return_value=rows) as run:
            s = db.discover_schema(db.Mysql('mysql x'))
        self.assertEqual(s.primary_keys, {'obs': ['obs_id'], 'user_role': ['user_id', 'role']})
        self.assertEqual(s.uuid_tables, {'obs'})
        self.assertIn("constraint_name = 'PRIMARY'", run.call_args[0][0])

    def test_discover_references_and_on_update_columns(self):
        rows = [['db', 'openmrs'], ['ref', 'fk_a', 'obs', 'creator', 'users', 'user_id', '1'],
                ['ref', 'fk_b', 'x', 'b', 'pair', 'q', '2'], ['ref', 'fk_b', 'x', 'a', 'pair', 'p', '1'],
                ['onupd', 'chartsearch_history', 'last_searched_at']]
        with mock.patch.object(db.Mysql, 'run', return_value=rows) as run:
            s = db.discover_schema(db.Mysql('mysql x'))
        self.assertEqual(s.references, {'users': [('obs', ('creator',), ('user_id',))],
                                        'pair': [('x', ('a', 'b'), ('p', 'q'))]})
        self.assertEqual(s.on_update_columns, {'chartsearch_history': ['last_searched_at']})
        self.assertIn("extra like '%on_update%'", run.call_args[0][0])

    def test_trial_check_snapshots_are_not_audit_tables(self):
        """trial_check.py's snapshot tables (fixcheck_*) copy creator columns without foreign keys: the fix must not
        report or scan them as unkeyed audit columns."""
        with mock.patch.object(db.Mysql, 'run', return_value=[['db', 'zl_fix_trial']]) as run:
            db.discover_schema(db.Mysql('mysql x'))
        self.assertIn("left(c.table_name, 9) <> 'fixcheck_'", run.call_args[0][0])


if __name__ == '__main__':
    unittest.main()
