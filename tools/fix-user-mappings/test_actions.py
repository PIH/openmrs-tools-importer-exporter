"""Tests for actions.py: the SQL that loads export entries and moves a group's site records."""
import re
import unittest
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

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


    def test_merge_local_winter_and_summer(self):
        tz = ZoneInfo('America/Port-au-Prince')
        self.assertEqual(actions.merge_local(datetime(2026, 12, 10, 2, 18, tzinfo=timezone.utc), tz),
                         '2026-12-09 21:18:00')   # UTC-5
        self.assertEqual(actions.merge_local(datetime(2026, 10, 22, 21, 47, tzinfo=timezone.utc), tz),
                         '2026-10-22 17:47:00')   # DST, UTC-4


def account_schema():
    """schema() plus the account tables and a few columns with no date pair."""
    s = schema()
    s.user_columns += [('users', 'creator'), ('users', 'changed_by'), ('provider', 'creator'),
                       ('user_role', 'user_id'), ('user_property', 'user_id'), ('notification', 'user_id')]
    s.date_pairs.update({('users', 'creator'): 'date_created', ('users', 'changed_by'): 'date_changed',
                         ('provider', 'creator'): 'date_created'})
    s.has_date_created |= {'users', 'provider', 'encounter_provider'}
    return s


MERGE = '2026-10-22 17:47:00'


class SinceMergeTest(unittest.TestCase):
    def test_since_merge_skips_account_tables(self):
        sql = actions.since_merge_moves_sql(GRP, account_schema(), 3, 7, MERGE)
        for table in ('users', 'provider', 'user_role', 'user_property'):
            self.assertNotIn(' %s ' % table, sql.replace("'", ' '), table)
        self.assertIn("UPDATE encounter SET creator = @new_user WHERE creator = 3 AND date_created > '%s' "
                      "AND @new_user IS NOT NULL;" % MERGE, sql)
        self.assertIn("UPDATE obs SET voided_by = @new_user WHERE voided_by = 3 AND date_voided > '%s'" % MERGE, sql)
        self.assertIn("SELECT 'COUNT', '%s', 'encounter', 'creator', 'since-merge', ROW_COUNT();" % GRP, sql)
        self.assertEqual(sql.count('UPDATE '), sql.count("'since-merge'"))

    def test_since_merge_reports_columns_without_date(self):
        s = account_schema()
        del s.date_pairs[('obs', 'changed_by')]
        sql = actions.since_merge_moves_sql(GRP, s, 3, 7, MERGE)
        self.assertNotIn('UPDATE obs SET changed_by', sql)
        self.assertIn("SELECT 'NODATE', '%s', 'obs', 'changed_by', COUNT(*) FROM obs WHERE changed_by = 3;" % GRP,
                      sql)
        self.assertIn("SELECT 'NODATE', '%s', 'notification', 'user_id', COUNT(*) FROM notification "
                      "WHERE user_id = 3;" % GRP, sql)
        # provider columns: moved on tables with date_created, reported on the others
        self.assertIn("UPDATE encounter_provider SET provider_id = @new_provider WHERE provider_id = 7 AND "
                      "date_created > '%s' AND @new_provider IS NOT NULL;" % MERGE, sql)
        self.assertNotIn('UPDATE orders', sql)
        self.assertIn("SELECT 'NODATE', '%s', 'orders', 'orderer', COUNT(*) FROM orders WHERE orderer = 7;" % GRP,
                      sql)

    def test_since_merge_skips_provider_ownership_tables(self):
        s = account_schema()
        s.provider_columns += [('provider_attribute', 'provider_id'),
                               ('appointmentscheduling_appointment_block', 'provider_id')]
        s.has_date_created |= {'provider_attribute', 'appointmentscheduling_appointment_block'}
        sql = actions.since_merge_moves_sql(GRP, s, 3, 7, MERGE)
        self.assertNotIn('UPDATE provider_attribute', sql)
        self.assertNotIn('UPDATE appointmentscheduling_appointment_block', sql)
        self.assertIn("SELECT 'SKIP', '%s', 'provider_attribute', 'provider_id', COUNT(*) FROM provider_attribute "
                      "WHERE provider_id = 7 AND date_created > '%s';" % (GRP, MERGE), sql)
        self.assertIn('UPDATE encounter_provider SET provider_id = @new_provider', sql)

    def test_since_merge_reports_unkeyed_audit_columns(self):
        s = account_schema()
        s.unkeyed_audit_columns = [('mod_thing', 'creator'), ('mod_thing', 'changed_by')]
        s.has_date_created.add('mod_thing')
        sql = actions.since_merge_moves_sql(GRP, s, 3, 7, MERGE)
        self.assertNotIn('UPDATE mod_thing', sql)
        self.assertIn("SELECT 'NOFK', '%s', 'mod_thing', 'creator', COUNT(*) FROM mod_thing WHERE creator = 3 "
                      "AND date_created > '%s';" % (GRP, MERGE), sql)
        self.assertIn("SELECT 'NOFK', '%s', 'mod_thing', 'changed_by', COUNT(*) FROM mod_thing "
                      "WHERE changed_by = 3;" % GRP, sql)


class SwapTest(unittest.TestCase):
    def test_swap_order_and_guard(self):
        sql = actions.swap_sql(3, 'rjeanty', 'rjeanty-central', 'admin', True, None, GRP)
        self.assertTrue(sql.startswith('SET @fix_guard'))
        self.assertIn('@new_user IS NULL', sql.split('\n')[0])
        rename_x = sql.index("SET username = 'rjeanty-central'")
        rename_new = sql.index("SET username = 'rjeanty'")
        self.assertLess(rename_x, rename_new)
        for prop in ('authentication.secondaryType', 'authentication.totp.secret', 'allowedVisitLocations',
                     'defaultLocale'):
            self.assertIn("'%s'" % prop, sql)
        self.assertIn('INSERT IGNORE INTO user_role', sql)
        self.assertIn("'swap', ROW_COUNT();", sql)
        self.assertNotIn("'account'", sql)
        self.assertIn('retired = 1', sql)
        self.assertIn(actions.REACTIVATED_REASON.replace("'", "''"), sql)

    def test_swap_reset(self):
        sql = actions.swap_sql(3, 'rjeanty', 'rjeanty-central', 'admin', False, ('HASH', 'SALT'), GRP)
        self.assertNotIn('retired = 1', sql)
        self.assertIn("password = 'HASH', salt = 'SALT'", sql)
        self.assertIn("(3, 'forcePassword', 'true')", sql)
        wipe = [l for l in sql.split('\n') if l.startswith('DELETE FROM user_property WHERE user_id = 3')][0]
        for prop in ('loginAttempts', 'lockoutTimestamp', 'authentication.totp.secret', 'forcePassword'):
            self.assertIn("'%s'" % prop, wipe)
        self.assertIn("'users', 'username_x', 'swap'", sql)
        self.assertIn("'users', 'username_new', 'swap'", sql)

    def test_swap_needs_retire_or_reset(self):
        with self.assertRaises(ValueError):
            actions.swap_sql(3, 'rjeanty', 'rjeanty-central', 'admin', False, None, GRP)


if __name__ == '__main__':
    unittest.main()
