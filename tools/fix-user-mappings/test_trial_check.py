"""Unit tests for trial_check.py that need no database."""
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import db
import trial_check


def fake_schema():
    s = db.Schema(user_columns=[('encounter', 'creator'), ('obs', 'creator'), ('user_property', 'user_id')],
                  provider_columns=[('encounter_provider', 'provider_id')], date_pairs={}, has_date_created=set(),
                  database='zl_fix_trial')
    s.primary_keys = {'encounter': ['encounter_id'], 'obs': ['obs_id'], 'user_property': ['user_id', 'property'],
                      'encounter_provider': ['encounter_provider_id'], 'users': ['user_id'],
                      'provider': ['provider_id'], 'person': ['person_id'], 'person_name': ['person_name_id']}
    return s


def run_main(argv, rows):
    """main() with a fake mysql whose every call returns `rows`; returns (exit code, output, the SQL run)."""
    out = io.StringIO()
    with mock.patch.object(db.Mysql, 'run', return_value=rows) as run, contextlib.redirect_stdout(out), \
            contextlib.redirect_stderr(out):
        try:
            code = trial_check.main(argv)
        except SystemExit as e:
            code = e.code
    return code, out.getvalue(), [c[0][0] for c in run.call_args_list]


class SafetyTest(unittest.TestCase):
    def test_allowed_database(self):
        self.assertIsNone(trial_check.allowed_database('zl_fix_trial', 'zl_fix_trial'))
        self.assertIsNone(trial_check.allowed_database('fixum_TEST', 'fixum_TEST'))
        self.assertIn('does not match', trial_check.allowed_database('zl_fix_trial', 'other_trial'))
        self.assertIn('does not match', trial_check.allowed_database(None, 'x_trial'))
        self.assertIn('trial copies only', trial_check.allowed_database('openmrs', 'openmrs'))

    def test_name_rule_is_a_whole_word(self):
        for name in ('zl_fix_trial', 'fixum_test', 'TRIAL-zl', 'test'):
            self.assertIsNone(trial_check.allowed_database(name, name), name)
        for name in ('latest_prod', 'contest_db', 'trials', 'openmrs'):
            self.assertIn('trial copies only', trial_check.allowed_database(name, name), name)

    def test_mysql_error_text_is_redacted(self):
        proc = mock.Mock(returncode=1, stdout='',
                         stderr="ERROR 1062 (23000): Duplicate entry 'rjeanty' for key 'users_username'\n")
        out = io.StringIO()
        with mock.patch('subprocess.run', return_value=proc), contextlib.redirect_stdout(out):
            self.assertEqual(trial_check.main(['drop', '--mysql', 'm', '--confirm-db', 'x_trial']), 4)
        self.assertIn('1062', out.getvalue())
        self.assertNotIn('rjeanty', out.getvalue())
        out = io.StringIO()
        with mock.patch.object(db.Mysql, 'run', side_effect=db.MysqlError("Duplicate entry 'wdorvil'", [])), \
                contextlib.redirect_stdout(out):
            self.assertEqual(trial_check.main(['drop', '--mysql', 'm', '--confirm-db', 'x_trial']), 4)
        self.assertNotIn('wdorvil', out.getvalue())

    def test_refuses_wrong_database_before_anything(self):
        for db_name, confirm in (('zl_fix_trial', 'zl_fix_other_trial'), ('openmrs', 'openmrs')):
            for cmd in (['snapshot', 'before', 'x.ini'], ['drop'], ['compare-log', 'x.ini', '--run', 'r1']):
                code, out, sql = run_main(cmd + ['--mysql', 'mysql x', '--confirm-db', confirm], [[db_name]])
                self.assertEqual(code, 2, out)
                self.assertEqual(sql, ['SELECT DATABASE();'])   # nothing else ran
                self.assertIn('nothing was done', out)

    def test_usage_errors(self):
        base = ['--mysql', 'mysql x', '--confirm-db', 'x_trial']
        for argv in (['snapshot', 'after', 'x.ini'] + base,           # --run needed
                     ['compare-log', 'x.ini'] + base,
                     ['compare-undo', '--run', 'r1'] + base,           # settings needed
                     ['snapshot', 'before', 'x.ini', '--run', "r'1"] + base,
                     ['snapshot', 'before', 'x.ini', '--settings', 'y.ini'] + base,
                     []):
            code, out, sql = run_main(argv, [['x_trial']])
            self.assertEqual(code, 2, argv)
            self.assertEqual(sql, [])

    def test_mysql_error_exit_4(self):
        out = io.StringIO()
        with mock.patch.object(db.Mysql, 'run', side_effect=db.MysqlError('ERROR 2002', [])), \
                contextlib.redirect_stdout(out):
            self.assertEqual(trial_check.main(['drop', '--mysql', 'm', '--confirm-db', 'x_trial']), 4)


class RowSetTest(unittest.TestCase):
    def test_branches_from_schema(self):
        ids = trial_check.Ids(users={3, 7}, providers={2}, persons={5, 9})
        b = trial_check.row_branches(fake_schema(), ids)
        self.assertEqual(b['encounter'], ['`creator` IN (3, 7)'])
        self.assertEqual(b['obs'], ['`creator` IN (3, 7)'])
        self.assertEqual(b['encounter_provider'], ['`provider_id` IN (2)'])
        self.assertEqual(b['users'], ['`user_id` IN (3, 7)', '`person_id` IN (5, 9)'])
        self.assertEqual(b['provider'], ['`provider_id` IN (2)', '`person_id` IN (5, 9)'])
        for t in ('person', 'person_name', 'person_attribute'):
            self.assertEqual(b[t], ['`person_id` IN (5, 9)'])
        self.assertEqual(b['user_property'], ['`user_id` IN (3, 7)'])
        self.assertEqual(b['user_role'], [])                     # listed, no condition without such a foreign key

    def test_no_ids_no_conditions(self):
        b = trial_check.row_branches(fake_schema(), trial_check.Ids())
        self.assertEqual({t: v for t, v in b.items() if v}, {})

    def test_snapshot_sql_one_insert_select(self):
        sql = trial_check.snapshot_sql('user_property', 'fixcheck_after_user_property', ['user_id', 'property'],
                                       ['`user_id` IN (3)'], ['fixcheck_before_user_property',
                                                              'fixcheck_log_user_property'])
        self.assertIn('CREATE TABLE `fixcheck_after_user_property` LIKE `user_property`;', sql)
        self.assertEqual(sql.count('INSERT INTO'), 1)
        self.assertIn('SELECT `user_id`, `property` FROM `user_property` WHERE `user_id` IN (3)', sql)
        self.assertIn('UNION SELECT `user_id`, `property` FROM `fixcheck_before_user_property`', sql)
        self.assertIn('UNION SELECT `user_id`, `property` FROM `fixcheck_log_user_property`', sql)
        self.assertIn('STRAIGHT_JOIN `user_property` t ON t.`user_id` = k.`user_id` AND t.`property` = k.`property`',
                      sql)
        empty = trial_check.snapshot_sql('obs', 'fixcheck_before_obs', ['obs_id'], [], [])
        self.assertNotIn('INSERT', empty)

    def test_estimate_sql_counts_only(self):
        """snapshot estimate: one SELECT COUNT(*) of the keys the before snapshot would copy, and the table's size
        per row from information_schema; read-only (no CREATE, INSERT, UPDATE, DELETE, DROP)."""
        sql = trial_check.estimate_sql('user_property', ['user_id', 'property'], ['`user_id` IN (3)',
                                                                                 '`user_id` IN (7)'])
        self.assertIn("SELECT 'E', 'user_property', COUNT(*) FROM (SELECT `user_id`, `property` FROM `user_property` "
                      "WHERE `user_id` IN (3)\nUNION SELECT `user_id`, `property` FROM `user_property` WHERE "
                      "`user_id` IN (7)) k;", sql)
        self.assertIn("SELECT 'S', 'user_property', IFNULL(table_rows, 0), IFNULL(data_length, 0) + "
                      "IFNULL(index_length, 0) FROM information_schema.tables WHERE table_schema = DATABASE() "
                      "AND table_name = 'user_property';", sql)
        for word in ('CREATE', 'INSERT', 'UPDATE', 'DELETE', 'DROP'):
            self.assertNotIn(word, sql)
        self.assertEqual(trial_check.estimate_sql('obs', ['obs_id'], []), '')

    def test_estimate_report(self):
        """Counts and a rough size per table (bytes per row from the table's own size), only tables with rows."""
        rows = [['E', 'obs', '1000'], ['S', 'obs', '4000', '8192000'], ['E', 'users', '0'],
                ['S', 'users', '10', '16384'], ['E', 'person', '2'], ['S', 'person', '0', '16384']]
        lines, total_rows, total_bytes = trial_check.estimate_lines(rows)
        self.assertEqual(lines, [('obs', 1000, 2048000), ('person', 2, 0)])
        self.assertEqual((total_rows, total_bytes), (1002, 2048000))

    def test_estimate_needs_no_run_id(self):
        code, out, sql = run_main(['snapshot', 'estimate', 'x.ini', '--mysql', 'm', '--confirm-db', 'x_trial',
                                   '--run', 'r1'], [['x_trial']])
        self.assertEqual(code, 2, out)   # --run does not go with estimate
        self.assertEqual(sql, [])

    def test_snap_name_fits(self):
        self.assertEqual(trial_check.snap_name('before', 'obs'), 'fixcheck_before_obs')
        long = trial_check.snap_name('before', 'a' * 64)
        self.assertLessEqual(len(long), 64)
        self.assertNotEqual(long, trial_check.snap_name('before', 'a' * 63 + 'b'))

    def test_log_copy_takes_the_run_and_its_undo(self):
        cols = [trial_check.Column('user_id', 'int(11)', None, None),
                trial_check.Column('property', 'varchar(100)', 'utf8', 'utf8_general_ci'),
                trial_check.Column('property_value', 'text', 'utf8', 'utf8_general_ci')]
        sql = trial_check.log_copy_sql('user_property', ['user_id', 'property'], cols, 'r1', True)
        self.assertIn('`user_id` int(11) NULL, `property` varchar(100) CHARACTER SET utf8 COLLATE utf8_general_ci NULL',
                      sql)
        self.assertIn("tbl = 'user_property' AND pk1_col <=> 'user_id' AND pk2_col <=> 'property' AND "
                      "(run_id = 'r1' OR LEFT(run_id, 8) = 'r1-undo-')", sql)
        self.assertNotIn('LEFT(run_id', trial_check.log_copy_sql('user_property', ['user_id', 'property'], cols,
                                                                 'r1', False))


class CompareSqlTest(unittest.TestCase):
    def test_compare_sql_is_null_safe_and_byte_exact(self):
        cols = [trial_check.Column('encounter_id', 'int(11)', None, None)]
        sql = trial_check.compare_log_sql('encounter', ['encounter_id'], ['creator', 'changed_by'], 'r1', cols, True)
        sql += trial_check.compare_log_column_sql('encounter', ['encounter_id'], 'creator', True, True)
        sql += trial_check.compare_undo_sql('encounter', ['encounter_id'], ['creator'], 'r1', cols, True)
        sql += trial_check.compare_undo_column_sql('encounter', ['encounter_id'], 'creator', True, True)
        self.assertIn('IFNULL(SUM(NOT (BINARY b.`creator` <=> BINARY a.`creator`)), 0)', sql)
        self.assertIn('BINARY CONVERT(a.`creator` USING utf8mb4) <=> BINARY t.new_value', sql)
        self.assertIn('BINARY CONVERT(b.`creator` USING utf8mb4) <=> BINARY l.old_value', sql)
        self.assertIn('IS NOT TRUE', sql)
        self.assertNotIn('b.`creator` = ', sql)
        self.assertNotIn('a.`creator` = ', sql)

    def test_kept_users_may_differ_only_in_retire_columns(self):
        cols = [trial_check.Column('user_id', 'int(11)', None, None)]
        sql = trial_check.compare_undo_sql('users', ['user_id'], ['username', 'retired', 'retire_reason'], 'r1', cols,
                                           True)
        kd = [l for l in sql.split('\n') if l.startswith("SELECT 'KD'")][0]
        self.assertIn('a.`username`', kd)
        self.assertNotIn('retire', kd)
        self.assertIn("'kept account not retired by the undo'", sql)
        self.assertIn("HAI-1349 undo: account kept, still referenced", sql)


class KeptTest(unittest.TestCase):
    def test_kept_rows_only_of_kept_accounts(self):
        cols = [trial_check.Column('person_name_id', 'int(11)', None, None)]
        sql = trial_check.compare_undo_sql('person_name', ['person_name_id'], ['person_id'], 'r1', cols, True)
        self.assertIn('WHERE u.`person_id` IN (SELECT `person_id` FROM fixcheck_kept_users)', sql)
        sql = trial_check.compare_undo_sql('user_role', ['user_id', 'role'], [], 'r1', cols[:0] + [
            trial_check.Column('user_id', 'int(11)', None, None), trial_check.Column('role', 'varchar(50)', 'utf8',
                                                                                   'utf8_general_ci')], True)
        self.assertIn('WHERE u.`user_id` IN (SELECT `user_id` FROM fixcheck_kept_users)', sql)
        # any other table: nothing can be kept
        sql = trial_check.compare_undo_sql('encounter', ['encounter_id'], ['creator'], 'r1',
                                           [trial_check.Column('encounter_id', 'int(11)', None, None)], True)
        self.assertIn('WHERE 1 = 0', sql)

    def test_kept_users_need_the_undo_retire(self):
        sql = trial_check.kept_users_sql('r1')
        self.assertIn("l.run_id = 'r1' AND l.tbl = 'users' AND l.action = 'insert'", sql)
        self.assertIn("LEFT(l.run_id, 8) = 'r1-undo-' AND l.tbl = 'users' AND l.pk1_val = u.user_id AND "
                      "l.action = 'delete'", sql)
        self.assertIn("l.col = 'retire_reason' AND BINARY l.new_value = BINARY 'HAI-1349 undo: account kept, "
                      "still referenced'", sql)


class DetailsTest(unittest.TestCase):
    def test_details_hold_no_values(self):
        m = mock.Mock()
        m.run.return_value = [['compare-log', 'users', '3', 'password', 'log: old value does not match']]
        rows = trial_check.detail_rows(m)
        self.assertIn('SELECT chk, tbl, k, col, problem FROM fixcheck_bad', m.run.call_args[0][0])
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'trial-check-compare-log-x.csv'
            trial_check.write_details(path, rows)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            data = path.read_bytes()
            self.assertTrue(data.startswith(b'\xef\xbb\xbf'))
            self.assertEqual(data.decode('utf-8-sig').splitlines(),
                             ['check,table,key,column,problem', 'compare-log,users,3,password,log: old value does not match'])
            with self.assertRaises(trial_check.OutputExists):
                trial_check.write_details(path, rows)
        # the problem table has no value columns at all
        self.assertNotIn('value', trial_check.bad_table_sql().replace('problem', ''))


if __name__ == '__main__':
    unittest.main()
