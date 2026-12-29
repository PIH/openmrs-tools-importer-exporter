"""Tests for actions.py: the SQL that loads export entries and moves a group's site records."""
import re
import unittest

import actions
from db import Schema
from exports import Entry
from inputs import Row, Site

GRP = '11111111-2222-3333-4444-555555555555'
SU = 'aaaaaaaa-0000-0000-0000-000000000001'
SP = 'aaaaaaaa-0000-0000-0000-000000000002'
L = '2026-03-01 10:00:00'


def schema():
    users = [(t, c) for t in ('encounter', 'obs', 'concept', 'person_address', 'encounter_provider', 'patient')
             for c in ('creator', 'changed_by', 'voided_by', 'retired_by')]
    pairs = {(t, c): {'creator': 'date_created', 'changed_by': 'date_changed', 'voided_by': 'date_voided',
                      'retired_by': 'date_retired'}[c] for t, c in users}
    return Schema(users, [('encounter_provider', 'provider_id'), ('orders', 'orderer')], pairs,
                  {'encounter', 'obs', 'concept'}, 'db')


def entry(table, key, column='creator', value=SU, date=L):
    return Entry(table, key, column, value, date)


class ActionsTest(unittest.TestCase):
    def test_export_moves_sql_only_touches_entry_tables(self):
        entries = [entry('encounter', ('e1',)), entry('obs', ('o1',)), entry('encounter', ('e1',), 'changed_by')]
        sql = actions.export_moves_sql(GRP, schema(), 3, 1, entries)
        self.assertEqual(set(re.findall(r'STRAIGHT_JOIN (\w+) t ', sql)), {'encounter', 'obs'})
        self.assertEqual(sql.count('UPDATE fix_entry e STRAIGHT_JOIN'), 3)
        self.assertNotIn('concept', sql)
        self.assertEqual(sql.count("SELECT 'COUNT'"), 3)
        self.assertIn("SELECT 'COUNT', '%s', 'encounter', 'changed_by', 'export', ROW_COUNT();" % GRP, sql)
        self.assertIn('t.date_changed', sql)

    def test_moves_need_value_and_date(self):
        sql = actions.export_moves_sql(GRP, schema(), 3, 1, [entry('obs', ('o1',))])
        self.assertIn('t.creator = 3', sql)
        self.assertIn('ABS(TIMESTAMPDIFF(SECOND, t.date_created, e.dt)) <= 1', sql)
        self.assertIn('SET t.creator = @new_user', sql)
        self.assertIn('@new_user IS NOT NULL', sql)

    def test_provider_moves(self):
        entries = [entry('orders', ('o1',), 'orderer', SP),
                   entry('encounter_provider', ('encounter', 'e1', SP, 'r1'), 'provider_id', SP)]
        sql = actions.export_moves_sql(GRP, schema(), 3, 7, entries)
        self.assertIn('SET t.orderer = @new_provider', sql)
        self.assertIn('t.orderer = 7', sql)
        self.assertIn('@new_provider IS NOT NULL', sql)
        ep = sql[sql.index('STRAIGHT_JOIN encounter_provider'):]
        self.assertIn('t.provider_id = 7', ep)
        self.assertIn('ABS(TIMESTAMPDIFF(SECOND, t.date_created, e.dt)) <= 1', ep)

    def test_unknown_column_is_skipped_and_reported(self):
        sql = actions.export_moves_sql(GRP, schema(), 3, 1, [entry('visit', ('v1',))])
        self.assertNotIn('STRAIGHT_JOIN visit', sql)
        self.assertIn("SELECT 'SKIP', '%s', 'visit', 'creator'" % GRP, sql)

    def test_load_entries_batches(self):
        entries = [entry('obs', ('o%d' % i,)) for i in range(1201)]
        sql = actions.load_entries_sql(entries, GRP)
        self.assertEqual(sql.count('INSERT INTO fix_entry'), 3)
        self.assertIn('CREATE TEMPORARY TABLE IF NOT EXISTS fix_entry', sql)
        self.assertIn('KEY(grp, tbl, col, k1)', sql)
        self.assertIn("table_name = 'users' AND column_name = 'uuid'", sql)
        self.assertEqual(sql.count("('%s', 'obs'," % GRP), 1201)

    def test_load_entries_keys(self):
        sql = actions.load_entries_sql([
            entry('patient', ('person', 'p1')),
            entry('person_address', ('person', 'p1', '2026-01-01 08:00:00'), 'changed_by'),
            entry('encounter_provider', ('encounter', 'e1', SP, 'r1'), 'provider_id', SP)], GRP)
        self.assertIn("'patient', 'p1', NULL, NULL, 'creator'", sql)
        self.assertIn("'person_address', 'p1', '2026-01-01 08:00:00', NULL, 'changed_by'", sql)
        self.assertIn("'encounter_provider', 'e1', '%s', 'r1', 'provider_id'" % SP, sql)

    def test_load_entries_quotes_values(self):
        sql = actions.load_entries_sql([entry('obs', ("o'1",), date=None)], GRP)
        self.assertIn("'o''1'", sql)
        self.assertIn(', NULL)', sql)

    def test_backslash_refused(self):
        with self.assertRaises(ValueError):
            actions.load_entries_sql([entry('obs', ('o\\1',))], GRP)

    def test_retire_and_wipe(self):
        sql = actions.retire_and_wipe_sql(3, 'admin', actions.REACTIVATED_REASON)
        self.assertIn("'HAI-1349: reactivated by the merge for another person; retired again'", sql)
        self.assertIn('password = NULL', sql)
        self.assertNotIn('allowedVisitLocations', sql)
        self.assertIn('changed_by = @acting', sql)
        self.assertEqual(sql.count("SELECT 'COUNT', '%s', 'user"), 0)
        sql = actions.retire_and_wipe_sql(3, 'admin', actions.REACTIVATED_REASON, GRP)
        self.assertEqual(sql.count("SELECT 'COUNT', '%s', 'user" % GRP), 2)

    def test_account_sql_resets_and_guards(self):
        row = Row('cange', 'rjeanty', '1', 'rjeanty-cange', '', '', 'c', 'cp', SU, 'sp', SP)
        site = Site('cange', None, [], None, 'loc', None)
        for sql in (actions.reuse_account_sql(row, 'r', site, 'admin'),
                    actions.create_account_sql(row, site, {}, 'admin', 'n', 'pw', 'salt', '5-9')):
            self.assertTrue(sql.startswith('SET @new_user = NULL, @new_person = NULL, @new_provider = NULL;'))
            self.assertTrue(sql.rstrip().endswith('WHERE @new_user IS NULL OR @new_provider IS NULL);'))
            self.assertIn("'account', ROW_COUNT();", sql)


if __name__ == '__main__':
    unittest.main()
