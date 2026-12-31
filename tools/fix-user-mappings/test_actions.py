"""Tests for actions.py: the SQL that loads export entries and moves a group's site records."""
import re
import sys
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent / 'tests'))

import actions
import changelog
import checks
import fake_site
import inputs
import passwords
from db import Schema
from exports import Entry
from inputs import Row, Site

GRP = '11111111-2222-3333-4444-555555555555'
SU = 'aaaaaaaa-0000-0000-0000-000000000001'
SP = 'aaaaaaaa-0000-0000-0000-000000000002'
L = '2026-03-01 10:00:00'
MERGE_AT = '2026-10-22 17:47:00'   # Cange merge, server-local


def schema():
    users = [(t, c) for t in ('encounter', 'obs', 'concept', 'person_address', 'encounter_provider', 'patient')
             for c in ('creator', 'changed_by', 'voided_by', 'retired_by')]
    pairs = {(t, c): {'creator': 'date_created', 'changed_by': 'date_changed', 'voided_by': 'date_voided',
                      'retired_by': 'date_retired'}[c] for t, c in users}
    pks = {t: [t + '_id'] for t in ('encounter', 'obs', 'concept', 'person_address', 'encounter_provider', 'patient',
                                    'orders', 'users', 'person', 'person_name', 'person_attribute', 'provider',
                                    'visit', 'notification')}
    pks.update({'orders': ['order_id'], 'users': ['user_id'], 'user_property': ['user_id', 'property'], 'user_role': ['user_id', 'role']})
    return Schema(users, [('encounter_provider', 'provider_id'), ('orders', 'orderer')], pairs,
                  {'encounter', 'obs', 'concept'}, 'db', primary_keys=pks,
                  uuid_tables={'encounter', 'obs', 'concept', 'users', 'person', 'person_name', 'person_attribute',
                               'provider', 'orders', 'encounter_provider', 'person_address'})


def entry(table, key, column='creator', value=SU, date=L):
    return Entry(table, key, column, value, date)


class ActionsTest(unittest.TestCase):
    def test_export_moves_sql_only_touches_entry_tables(self):
        entries = [entry('encounter', ('e1',)), entry('obs', ('o1',)), entry('encounter', ('e1',), 'changed_by')]
        sql = actions.export_moves_sql(GRP, schema(), 3, 1, entries, MERGE_AT)
        self.assertEqual(set(re.findall(r'STRAIGHT_JOIN (\w+) t ', sql)), {'encounter', 'obs'})
        self.assertEqual(sql.count('UPDATE fix_entry e STRAIGHT_JOIN'), 3)
        self.assertNotIn('concept', sql)
        self.assertEqual(sql.count("SELECT 'COUNT'"), 3)
        self.assertIn("SELECT 'COUNT', '%s', 'encounter', 'changed_by', 'export', ROW_COUNT();" % GRP, sql)
        self.assertIn('t.date_changed', sql)

    def test_moves_need_value_and_date(self):
        sql = actions.export_moves_sql(GRP, schema(), 3, 1, [entry('obs', ('o1',), 'changed_by')], MERGE_AT)
        self.assertIn('t.changed_by = 3', sql)
        self.assertIn('ABS(TIMESTAMPDIFF(SECOND, t.date_changed, e.dt)) <= 1', sql)
        self.assertIn('SET t.changed_by = @new_user', sql)
        self.assertIn('@new_user IS NOT NULL', sql)

    def test_creator_matches_by_record_only(self):
        """creator never changes after the import inserts the row: a uuid-keyed record (and patient) moves by its
        key and creator = X alone; person_address and encounter_provider (no uuid in the export) keep the date."""
        for table, key in (('obs', ('o1',)), ('patient', ('person', 'p1'))):
            sql = actions.export_moves_sql(GRP, schema(), 3, 1, [entry(table, key)], MERGE_AT)
            self.assertIn('t.creator = 3', sql)
            self.assertNotIn('TIMESTAMPDIFF(SECOND, t.date_created, e.dt)', sql, table)
        sql = actions.export_moves_sql(GRP, schema(), 3, 1, [entry('person_address', ('person', 'p1', L))],
                                       MERGE_AT)
        self.assertIn('ABS(TIMESTAMPDIFF(SECOND, t.date_created, e.dt)) <= 1', sql)
        # encounter_provider: date_created within the window (merge + 10 hours), not the export's date
        sql = actions.export_moves_sql(GRP, schema(), 3, 1, [entry('encounter_provider', ('encounter', 'e1', SP,
                                                                                          'r1'))], MERGE_AT)
        self.assertIn("t.date_created <= DATE_ADD('%s', INTERVAL 10 HOUR)" % MERGE_AT, sql)
        self.assertNotIn('TIMESTAMPDIFF(SECOND, t.date_created', sql)

    def test_provider_moves(self):
        entries = [entry('orders', ('o1',), 'orderer', SP),
                   entry('encounter_provider', ('encounter', 'e1', SP, 'r1'), 'provider_id', SP)]
        sql = actions.export_moves_sql(GRP, schema(), 3, 7, entries, MERGE_AT)
        self.assertIn('SET t.orderer = @new_provider', sql)
        self.assertIn('t.orderer = 7', sql)
        self.assertIn('@new_provider IS NOT NULL', sql)
        ep = sql[sql.index('STRAIGHT_JOIN encounter_provider'):]
        self.assertIn('t.provider_id = 7', ep)
        self.assertIn("t.date_created <= DATE_ADD('%s', INTERVAL 10 HOUR)" % MERGE_AT, ep)
        self.assertNotIn('TIMESTAMPDIFF', ep)
        other = actions.export_moves_sql(GRP, schema(), 3, 7, entries, '2026-12-09 21:18:00')
        self.assertIn("DATE_ADD('2026-12-09 21:18:00', INTERVAL 10 HOUR)", other)
        self.assertNotIn(MERGE_AT, other)

    def test_clinical_left_lines(self):
        """CLINLEFT: one line per clinical (table, column) in the schema's provider columns, counting the label's
        entries whose record still holds the provider (encounter_provider: within the window)."""
        sql = actions.clinical_left_sql(GRP, schema(), 7, MERGE_AT)
        lines = [l for l in sql.split('\n') if l]
        self.assertEqual(len(lines), 2)   # the test schema has no medication_dispense.dispenser
        ep, orders = lines
        self.assertTrue(ep.startswith("SELECT 'CLINLEFT', '%s', 'encounter_provider', 'provider_id', COUNT(*) "
                                      "FROM fix_entry e WHERE e.grp = '%s'" % (GRP, GRP)), ep)
        self.assertIn('t.provider_id = 7', ep)
        self.assertIn("r.uuid = e.k3", ep)
        self.assertIn("t.date_created <= DATE_ADD('%s', INTERVAL 10 HOUR)" % MERGE_AT, ep)
        self.assertIn("'orders', 'orderer'", orders)
        self.assertIn('t.uuid = e.k1 AND t.orderer = 7', orders)
        s = schema()
        s.provider_columns = s.provider_columns + [('medication_dispense', 'dispenser'),
                                                   ('provider_attribute', 'provider_id')]
        sql = actions.clinical_left_sql(GRP, s, '@row_p', MERGE_AT)
        self.assertEqual([re.match(r"SELECT 'CLINLEFT', '[^']+', '(\w+)'", l).group(1)
                          for l in sql.split('\n') if l], ['encounter_provider', 'orders', 'medication_dispense'])
        self.assertIn('t.dispenser = @row_p', sql)

    def test_encounter_provider_after_window_report(self):
        """EPLATE: entries with a row of the role on P created after the window and none inside it on P or the new
        provider (the in-window row was moved there). Report only; '' without encounter_provider.provider_id."""
        sql = actions.ep_late_sql(GRP, schema(), 7, MERGE_AT)
        self.assertTrue(sql.startswith("SELECT 'EPLATE', '%s', COUNT(*) FROM fix_entry e WHERE e.grp = '%s' "
                                       "AND e.tbl = 'encounter_provider' AND e.col = 'provider_id'" % (GRP, GRP)), sql)
        late, inside = sql.split('NOT EXISTS')
        self.assertIn("t.provider_id = 7 AND t.date_created > DATE_ADD('%s', INTERVAL 10 HOUR)" % MERGE_AT, late)
        self.assertIn("t.provider_id IN (7, @new_provider) AND t.date_created <= DATE_ADD('%s', INTERVAL 10 HOUR)"
                      % MERGE_AT, inside)
        self.assertIn('r.uuid = e.k3', inside)
        s = schema()
        s.provider_columns = [('orders', 'orderer')]
        self.assertEqual(actions.ep_late_sql(GRP, s, 7, MERGE_AT), '')

    def test_encounter_provider_reports(self):
        """EPCHANGED: imported encounter provider rows (P, window) voided after the merge; EPAMBIG: encounters with
        more than one non-voided row of the same role on P in the window. Only when the schema has the column."""
        sql = actions.ep_report_sql(GRP, schema(), 7, MERGE_AT)
        changed, ambig = [l for l in sql.split('\n') if l]
        window = "t.date_created <= DATE_ADD('%s', INTERVAL 10 HOUR)" % MERGE_AT
        self.assertTrue(changed.startswith("SELECT 'EPCHANGED', '%s', COUNT(DISTINCT t.encounter_provider_id) "
                                           "FROM fix_entry e " % GRP), changed)
        for part in ("e.grp = '%s'" % GRP, "e.tbl = 'encounter_provider'", "e.col = 'provider_id'",
                     't.provider_id = 7', window, 't.voided = 1', "t.date_voided > '%s'" % MERGE_AT,
                     'r.uuid = e.k3', 'k.uuid = e.k1'):
            self.assertIn(part, changed)
        self.assertTrue(ambig.startswith("SELECT 'EPAMBIG', '%s', COUNT(DISTINCT a.encounter_id) FROM (" % GRP), ambig)
        for part in ('t.provider_id = 7', window, 't.voided = 0', 'GROUP BY t.encounter_id, t.encounter_role_id',
                     'HAVING COUNT(DISTINCT t.encounter_provider_id) > 1'):
            self.assertIn(part, ambig)
        s = schema()
        s.provider_columns = [('orders', 'orderer')]
        self.assertEqual(actions.ep_report_sql(GRP, s, 7, MERGE_AT), '')

    def test_unknown_column_is_skipped_and_reported(self):
        sql = actions.export_moves_sql(GRP, schema(), 3, 1, [entry('visit', ('v1',))], MERGE_AT)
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
        tz = ZoneInfo('America/New_York')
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
EXCL = GRP + ':exclude'


class SinceMergeTest(unittest.TestCase):
    def test_since_merge_skips_account_tables(self):
        sql = actions.since_merge_moves_sql(GRP, account_schema(), 3, 7, MERGE, EXCL)
        for table in ('users', 'provider', 'user_role', 'user_property'):
            self.assertNotIn(' %s ' % table, sql.replace("'", ' '), table)
        # creator: a later site's record is excluded by its uuid alone (its date may have drifted)
        self.assertIn("UPDATE encounter t SET t.creator = @new_user WHERE t.creator = 3 AND t.date_created > '%s' "
                      "AND @new_user IS NOT NULL AND NOT EXISTS (SELECT 1 FROM fix_entry e WHERE e.grp = '%s' "
                      "AND e.tbl = 'encounter' AND e.col = 'creator' AND e.k1 = t.uuid);" % (MERGE, EXCL), sql)
        self.assertIn("AND e.tbl = 'encounter' AND e.col = 'changed_by' AND e.k1 = t.uuid AND (e.dt IS NULL OR "
                      "ABS(TIMESTAMPDIFF(SECOND, t.date_changed, e.dt)) <= 1));", sql)
        # obs voided_by is never in an export: no exclusion clause
        self.assertIn("UPDATE obs t SET t.voided_by = @new_user WHERE t.voided_by = 3 AND t.date_voided > '%s' "
                      "AND @new_user IS NOT NULL;" % MERGE, sql)
        self.assertIn("SELECT 'COUNT', '%s', 'encounter', 'creator', 'since-merge', ROW_COUNT();" % GRP, sql)
        self.assertEqual(sql.count('UPDATE '), sql.count("'since-merge'"))

    def test_since_merge_reports_columns_without_date(self):
        s = account_schema()
        del s.date_pairs[('obs', 'changed_by')]
        sql = actions.since_merge_moves_sql(GRP, s, 3, 7, MERGE, EXCL)
        self.assertNotIn('UPDATE obs SET changed_by', sql)
        self.assertIn("SELECT 'NODATE', '%s', 'obs', 'changed_by', COUNT(*) FROM obs WHERE changed_by = 3;" % GRP,
                      sql)
        self.assertIn("SELECT 'NODATE', '%s', 'notification', 'user_id', COUNT(*) FROM notification "
                      "WHERE user_id = 3;" % GRP, sql)
        # provider columns: moved on tables with date_created, reported on the others
        ep = [l for l in sql.split('\n') if l.startswith('UPDATE encounter_provider t SET t.provider_id')][0]
        self.assertIn("WHERE t.provider_id = 7 AND t.date_created > '%s' AND @new_provider IS NOT NULL" % MERGE, ep)
        self.assertIn("e.k1 = (SELECT uuid FROM encounter WHERE encounter_id = t.encounter_id) AND e.k3 = (SELECT "
                      "uuid FROM encounter_role WHERE encounter_role_id = t.encounter_role_id)", ep)
        self.assertNotIn('UPDATE orders', sql)
        self.assertIn("SELECT 'NODATE', '%s', 'orders', 'orderer', COUNT(*) FROM orders WHERE orderer = 7;" % GRP,
                      sql)

    def test_since_merge_moves_only_allowlisted_provider_columns(self):
        s = account_schema()
        moved = [('medication_dispense', 'dispenser'), ('appointmentscheduling_appointment_request', 'requested_by'),
                 ('patient_appointment', 'provider_id'), ('patient_appointment_provider', 'provider_id'),
                 ('appointmentscheduling_appointment_request', 'provider_id'),
                 ('appointmentscheduling_appointment_block', 'provider_id')]
        reported = [('provider_attribute', 'provider_id'), ('queue_entry', 'provider_waiting_for'),
                    ('appointmentscheduling_provider_schedule', 'provider_id'),
                    ('appointment_unavailability', 'provider_id'), ('room_provider_map', 'provider_id')]
        s.provider_columns += moved + reported + [('mod_thing', 'provider_id')]
        s.has_date_created |= {t for t, _ in moved + reported}
        sql = actions.since_merge_moves_sql(GRP, s, 3, 7, MERGE, EXCL)
        for table, column in reported:
            self.assertNotIn('UPDATE %s t SET t.%s ' % (table, column), sql)
            self.assertIn("SELECT 'SKIP', '%s', '%s', '%s', COUNT(*) FROM %s WHERE %s = 7 AND date_created > '%s';"
                          % (GRP, table, column, table, column, MERGE), sql)
        # not on the allowlist and no date_created: reported (all of P's rows), never moved
        self.assertIn("SELECT 'SKIP', '%s', 'mod_thing', 'provider_id', COUNT(*) FROM mod_thing WHERE provider_id = 7;"
                      % GRP, sql)
        for table, column in [('encounter_provider', 'provider_id')] + moved:
            line = [l for l in sql.split('\n') if l.startswith('UPDATE %s t SET t.%s = @new_provider' % (table, column))]
            self.assertEqual(len(line), 1, (table, column))
            self.assertIn("WHERE t.%s = 7 AND t.date_created > '%s'" % (column, MERGE), line[0])
        # appointments are not in the export layout: no later-site exclusion
        self.assertNotIn('NOT EXISTS', [l for l in sql.split('\n')
                                        if l.startswith('UPDATE patient_appointment t SET')][0])
        self.assertTrue({c for c in moved if c[0].startswith(('patient_appointment', 'appointmentscheduling'))}
                        <= actions.PROVIDER_ACT_COLUMNS)
        # an allowlisted table without date_created on the target: reported NODATE, never moved
        s.has_date_created.discard('patient_appointment_provider')
        sql = actions.since_merge_moves_sql(GRP, s, 3, 7, MERGE, EXCL)
        self.assertNotIn('UPDATE patient_appointment_provider', sql)
        self.assertIn("SELECT 'NODATE', '%s', 'patient_appointment_provider', 'provider_id', COUNT(*) "
                      "FROM patient_appointment_provider WHERE provider_id = 7;" % GRP, sql)

    def test_since_merge_reports_encounters_by_location_first(self):
        sql = actions.since_merge_moves_sql(GRP, account_schema(), 3, 7, MERGE, EXCL)
        first = sql.split('\n')[0]
        self.assertTrue(first.startswith("SELECT 'ENCLOC', '%s', IFNULL(l.name, '(none)'), COUNT(*) FROM encounter t "
                                         "LEFT JOIN location l ON l.location_id = t.location_id WHERE " % GRP), first)
        move = [l for l in sql.split('\n') if l.startswith('UPDATE encounter t SET t.creator')][0]
        where = move[move.index(' WHERE ') + 7:].replace(' AND @new_user IS NOT NULL', '').rstrip(';')
        self.assertIn(' WHERE %s GROUP BY t.location_id, l.name;' % where, first)
        self.assertIn('NOT EXISTS', first)

    def test_since_merge_reports_unkeyed_audit_columns(self):
        s = account_schema()
        s.unkeyed_audit_columns = [('mod_thing', 'creator'), ('mod_thing', 'changed_by')]
        s.has_date_created.add('mod_thing')
        sql = actions.since_merge_moves_sql(GRP, s, 3, 7, MERGE, EXCL)
        self.assertNotIn('UPDATE mod_thing', sql)
        self.assertIn("SELECT 'NOFK', '%s', 'mod_thing', 'creator', COUNT(*) FROM mod_thing WHERE creator = 3 "
                      "AND date_created > '%s';" % (GRP, MERGE), sql)
        self.assertIn("SELECT 'NOFK', '%s', 'mod_thing', 'changed_by', COUNT(*) FROM mod_thing "
                      "WHERE changed_by = 3;" % GRP, sql)

    def test_since_merge_exclusion_keys(self):
        sql = actions.since_merge_moves_sql(GRP, account_schema(), 3, 7, MERGE, EXCL)
        line = lambda start: [l for l in sql.split('\n') if l.startswith(start)][0]
        self.assertIn("e.k1 = (SELECT uuid FROM person WHERE person_id = t.patient_id)",
                      line('UPDATE patient t SET t.creator'))
        pa = line('UPDATE person_address t SET t.changed_by')
        self.assertIn("e.k1 = (SELECT uuid FROM person WHERE person_id = t.person_id) AND "
                      "ABS(TIMESTAMPDIFF(SECOND, t.date_created, e.k2)) <= 1", pa)
        self.assertIn('t.date_changed, e.dt', pa)
        self.assertNotIn('NOT EXISTS', line('UPDATE concept t SET t.creator'))   # concepts are not exported

    def test_since_merge_exclusion_encounter_provider_window(self):
        """A later site's encounter provider is excluded by encounter, role and its own site's cutoff (merge + 2
        days, carried in fix_entry.dt), not by the export's date within a second."""
        sql = actions.since_merge_moves_sql(GRP, account_schema(), 3, 7, MERGE, EXCL)
        ep = [l for l in sql.split('\n') if l.startswith('UPDATE encounter_provider t SET t.provider_id')][0]
        self.assertIn('(e.dt IS NULL OR t.date_created <= e.dt)', ep)
        self.assertNotIn('TIMESTAMPDIFF(SECOND, t.date_created, e.dt)', ep)

    def test_exclude_entries_carry_the_site_cutoff(self):
        entries = [entry('encounter_provider', ('encounter', 'e1', SP, 'r1'), 'provider_id', SP),
                   entry('encounter_provider', ('encounter', 'e1', SP, 'r1')),
                   entry('encounter_provider', ('encounter', 'e1', SP, 'r1'), 'changed_by'),
                   entry('obs', ('o1',))]
        out = actions.exclude_entries(entries, datetime(2026, 12, 21, 23, 54, tzinfo=timezone.utc),
                                      ZoneInfo('America/New_York'))
        # 2026-12-21T23:54Z = 18:54 local (EST); + 10 hours
        self.assertEqual([e.date for e in out], ['2026-12-22 04:54:00', '2026-12-22 04:54:00', L, L])
        self.assertEqual([(e.table, e.column, e.key) for e in out], [(e.table, e.column, e.key) for e in entries])

    def test_exclude_key_fits_fix_entry(self):
        self.assertEqual(actions.exclude_key(GRP), EXCL)
        self.assertIn('grp VARCHAR(64)', actions.load_entries_sql([], EXCL))


class VerifySqlTest(unittest.TestCase):
    def test_creator_still_on_x_without_date(self):
        """verify counts a creator entry still on X as 'still' whatever its date (apply moves it by record);
        changed_by still needs the date (a later change on ZL Central is 'changed after the merge')."""
        import verify
        sql = verify.export_sql(GRP, schema(), [entry('obs', ('o1',)), entry('obs', ('o1',), 'changed_by')],
                                MERGE_AT)
        creator, changed = [l for l in sql.split('\n') if l.startswith("SELECT 'EXP'")]
        self.assertIn("'creator'", creator)
        self.assertIn('t.creator = @v_x)', creator)
        self.assertNotIn('TIMESTAMPDIFF', creator)
        self.assertIn('t.changed_by = @v_x AND ABS(TIMESTAMPDIFF(SECOND, t.date_changed, e.dt)) <= 1', changed)

    def test_encounter_provider_uses_the_window(self):
        """verify finds encounter providers as apply moves them: date_created within the merge window."""
        import verify
        sql = verify.export_sql(GRP, schema(), [entry('encounter_provider', ('encounter', 'e1', SP, 'r1'),
                                                      'provider_id', SP),
                                                entry('encounter_provider', ('encounter', 'e1', SP, 'r1'))],
                                MERGE_AT)
        prov, creator = [l for l in sql.split('\n') if l.startswith("SELECT 'EXP'")]
        for line in (prov, creator):
            self.assertIn("t.date_created <= DATE_ADD('%s', INTERVAL 10 HOUR)" % MERGE_AT, line)
            self.assertNotIn('TIMESTAMPDIFF', line)
        sql = verify.export_sql(GRP, schema(), [entry('person_address', ('person', 'p1', L))], MERGE_AT)
        self.assertIn('ABS(TIMESTAMPDIFF(SECOND, t.date_created, e.k2)) <= 1', sql)


class SwapTest(unittest.TestCase):
    def test_swap_order_and_guard(self):
        sql = actions.swap_sql(3, 'rjeanty', 'rjeanty-central', 'admin', True, None, GRP)
        self.assertTrue(sql.startswith('SET @fix_guard'))
        self.assertIn('@new_user IS NULL', sql.split('\n')[0])
        # and X must still have a password and salt to copy
        self.assertIn('NOT EXISTS (SELECT 1 FROM users WHERE user_id = 3 AND password IS NOT NULL '
                      'AND salt IS NOT NULL)',
                      sql.split('\n')[0])
        rename_x = sql.index("SET username = 'rjeanty-central'")
        rename_new = sql.index("SET username = 'rjeanty'")
        self.assertLess(rename_x, rename_new)
        for prop in ('authentication.secondaryType', 'authentication.totp.secret', 'allowedVisitLocations',
                     'defaultLocale'):
            self.assertIn("'%s'" % prop, sql)
        self.assertIn('INSERT INTO user_role (user_id, role) SELECT @new_user, x.role FROM user_role x', sql)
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


STATE = dict(central_user_id=3, central_person_id=3, central_provider_id=1, retired_before_merge=False,
             logged_in_since_merge=True, existing_new_account_id=None, swap_done=False, x_username='rjeanty')


class PlanTest(unittest.TestCase):
    """plan_group on the fake site's files (no database)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.site = fake_site.build(Path(self.tmp.name))

    def load(self, add_hsn=False, add_sspe=False, csv=None, second_provider=False):
        if second_provider:
            fake_site.add_second_provider(self.site)
        if add_hsn:
            fake_site.add_hsn(self.site)
        if add_sspe:
            fake_site.add_sspe(self.site)
        if csv:
            self.site.csv_path.write_text(self.site.csv_path.read_text().replace(*csv))
        self.st = inputs.load_settings(self.site.settings_path)
        rows = [r for s in self.st.sites.values() for r in inputs.load_rows(s)]
        self.assertEqual(checks.provider_set_problems(rows, self.st), [])
        self.groups = inputs.build_groups(rows, self.st)
        sources = actions.entry_sources(inputs.select_site(self.groups, None), self.st)
        self.entries = actions.collect_by_site(self.st, sources)
        return self.groups[0]

    def plan(self, group, rows=None, **state):
        s = checks.TargetState(**dict(STATE, **state))
        self.ids = iter([7, 8])
        return actions.plan_group(group, s, self.st, schema(), self.entries, self.ids, rows=rows)

    def test_second_provider_of_the_site_person_moves_too(self):
        """A second provider of the site person mapped onto P (not in the CSV): its export entries (encounter
        provider, orderer) are loaded under the row's group, so they move, and CLINLEFT / EPLATE cover them."""
        S = fake_site.FakeSite
        g = self.load(second_provider=True, csv=('rjeanty,2,,,', 'rjeanty,1,rjeanty-cange,,'))
        self.assertEqual(g.owner.other_providers, (S.second_provider_uuid,))
        plan = self.plan(g)
        values = {(e.table, e.column, e.site_value) for _, e in plan.entries}
        self.assertIn(('encounter_provider', 'provider_id', S.second_provider_uuid), values)
        self.assertIn(('orders', 'orderer', S.second_provider_uuid), values)
        self.assertIn(('orders', 'orderer', S.site_provider_uuid), values)
        self.assertEqual({grp for grp, _ in plan.entries}, {plan.key})

    def test_rows_need_their_provider_set(self):
        g = self.load()
        g.owner.other_providers = None
        with self.assertRaises(ValueError):
            self.plan(g)
        with self.assertRaises(ValueError):
            actions.entry_sources([(g, g.rows)], self.st)

    def test_case2_order_and_passwords(self):
        g = self.load(add_hsn=True, add_sspe=True)
        plan = self.plan(g, rows=[g.owner])
        key = fake_site.FakeSite.site_user_uuid
        self.assertEqual(plan.key, key)
        sql = plan.sql
        order = [sql.index(s) for s in ('INSERT INTO users', 'UPDATE fix_entry e STRAIGHT_JOIN',
                                        "SELECT 'LATER'", "SELECT 'ENCLOC'", "'since-merge'",
                                        "SET username = 'rjeanty-central'")]
        self.assertEqual(order, sorted(order))
        # the clinical leftovers come after the since-merge moves, before the swap, with the Cange merge time
        clin = sql.index("SELECT 'CLINLEFT', '%s'" % key)
        self.assertLess(sql.rindex("'since-merge'"), clin)
        self.assertLess(clin, sql.index("SET username = 'rjeanty-central'"))
        self.assertEqual(sql.count("SELECT 'CLINLEFT'"), 2)   # encounter_provider and orders in the test schema
        # the encounter provider reports come before the export moves
        self.assertLess(sql.index("SELECT 'EPCHANGED', '%s'" % key), sql.index('UPDATE fix_entry e STRAIGHT_JOIN'))
        self.assertLess(sql.index("SELECT 'EPAMBIG', '%s'" % key), sql.index('UPDATE fix_entry e STRAIGHT_JOIN'))
        self.assertIn("DATE_ADD('2026-10-22 17:47:00', INTERVAL 10 HOUR)", sql[clin:])
        self.assertLess(clin, sql.index("SELECT 'EPLATE', '%s'" % key))
        self.assertLess(sql.index("SELECT 'EPLATE', '%s'" % key), sql.index("SET username = 'rjeanty-central'"))
        self.assertIn("'rjeanty-fixtmp'", sql)
        self.assertIn("'%s'" % passwords.luhn_system_id(7), sql)
        self.assertEqual(next(self.ids), 8)
        # each later site's line carries the number of its entries excluded from the since-merge moves
        self.assertIn("SELECT 'LATER', '%s', 'hsn', 3;" % key, sql)
        self.assertIn("SELECT 'LATER', '%s', 'sspe', 3;" % key, sql)
        self.assertEqual(plan.later_sites, ['hsn', 'sspe'])
        # only X's reset password: the new account takes X's login
        self.assertEqual([u for u, _ in plan.passwords], ['rjeanty-central'])
        groups = {grp for grp, _ in plan.entries}
        self.assertEqual(groups, {key, actions.exclude_key(key)})
        excluded = sorted(e.site_value for grp, e in plan.entries if grp == actions.exclude_key(key))
        S = fake_site.FakeSite
        self.assertEqual(set(excluded), {S.hsn_user_uuid, S.hsn_provider_uuid, S.sspe_user_uuid,
                                         S.sspe_provider_uuid})

    def test_every_change_of_a_plan_is_logged(self):
        g = self.load(add_hsn=True, add_sspe=True)
        for state in ({}, {'retired_before_merge': True}):
            plan = self.plan(g, **state)
            self.assertEqual(unlogged(plan.sql), [], state)
            self.assertNotIn('NOW()', plan.sql.replace('IFNULL(@fix_now, NOW())', ''))
            self.assertGreater(plan.sql.count('INSERT INTO fix_user_mappings_log'), 20)
        g = self.load(csv=('rjeanty,2,,,', 'rjeanty,1,rjeanty-cange,,'))
        plan = self.plan(g, retired_before_merge=True)
        self.assertIn(actions.REACTIVATED_REASON, plan.sql)
        self.assertEqual(unlogged(plan.sql), [])

    def test_case2_retired_before_has_no_password(self):
        g = self.load()
        self.assertEqual(self.plan(g, retired_before_merge=True).passwords, [])

    def test_case2_swap_done_skips_create_since_merge_and_swap(self):
        g = self.load(add_hsn=True)
        plan = self.plan(g, rows=[g.owner], existing_new_account_id=50, swap_done=True,
                         x_username='rjeanty-central')
        for s in ('INSERT INTO users', "'since-merge'", "SELECT 'ENCLOC'", "SELECT 'LATER'", 'SET username'):
            self.assertNotIn(s, plan.sql)
        self.assertIn("SET @new_user = (SELECT user_id FROM users WHERE uuid = '%s');"
                      % fake_site.FakeSite.site_user_uuid, plan.sql)
        self.assertIn("'export', ROW_COUNT();", plan.sql)
        self.assertEqual(plan.passwords, [])
        self.assertEqual(next(self.ids), 7)   # no system id used

    def test_case1_beside_a_case_2_group_does_not_retire(self):
        g = self.load(csv=('rjeanty,2,,,', 'rjeanty,1,rjeanty-cange,,'))
        s = checks.TargetState(**dict(STATE, retired_before_merge=True))
        plan = actions.plan_group(g, s, self.st, schema(), self.entries, iter([7]), x_has_case2=True)
        self.assertNotIn(actions.REACTIVATED_REASON, plan.sql)
        self.assertIn("'export', ROW_COUNT()", plan.sql)

    def test_build_plans_needs_all_groups(self):
        g = self.load(csv=('rjeanty,2,,,', 'rjeanty,1,rjeanty-cange,,'))
        s = {g.owner.site_user_uuid: checks.TargetState(**dict(STATE, retired_before_merge=True))}
        case2 = inputs.Group(g.central_user_uuid, [], None)
        case2.rows = [inputs.Row('hsn', 'x', '2', '', '', '', g.central_user_uuid, '', '', '', '')]
        sel = inputs.select_site(self.groups, None)
        self.assertIn(actions.REACTIVATED_REASON,
                      actions.build_plans(sel, s, self.st, schema(), self.entries, 4, all_groups=self.groups)[0].sql)
        self.assertNotIn(actions.REACTIVATED_REASON,
                         actions.build_plans(sel, s, self.st, schema(), self.entries, 4,
                                             all_groups=self.groups + [case2])[0].sql)

    def test_case1_create_and_retire(self):
        g = self.load(csv=('rjeanty,2,,,', 'rjeanty,1,rjeanty-cange,,'))
        plan = self.plan(g, retired_before_merge=True)
        self.assertEqual([u for u, _ in plan.passwords], ['rjeanty-cange'])
        self.assertIn(actions.REACTIVATED_REASON, plan.sql)
        self.assertNotIn('since-merge', plan.sql)
        self.assertLess(plan.sql.rindex("'export', ROW_COUNT()"), plan.sql.index(actions.REACTIVATED_REASON))
        again = self.plan(g, existing_new_account_id=50)
        self.assertEqual(again.passwords, [])
        self.assertNotIn('INSERT INTO users', again.sql)

    def test_later_row_alone_uses_owner_account(self):
        g = self.load(add_hsn=True)
        hsn = [r for r in g.rows if r.site == 'hsn']
        plan = self.plan(g, rows=hsn, existing_new_account_id=50, swap_done=True, x_username='rjeanty-central')
        S = fake_site.FakeSite
        label = actions.row_label(plan.key, hsn[0])
        self.assertEqual(label, S.site_user_uuid + ':hsn')
        self.assertIn("SET @new_user = (SELECT user_id FROM users WHERE uuid = '%s');" % S.site_user_uuid, plan.sql)
        self.assertEqual({grp for grp, _ in plan.entries}, {label})
        self.assertEqual({e.site_value for _, e in plan.entries}, {S.hsn_user_uuid, S.hsn_provider_uuid})
        self.assertIn("SELECT 'COUNT', '%s', 'encounter', 'creator', 'export', ROW_COUNT();" % label, plan.sql)
        self.assertNotIn('INSERT INTO users', plan.sql)
        # moves FROM the HSN row's own Central user and provider (looked up, guarded), TO the owner's account
        self.assertIn("SET @row_x = (SELECT user_id FROM users WHERE uuid = '%s');" % hsn[0].central_user_uuid,
                      plan.sql)
        self.assertIn("SET @row_p = (SELECT provider_id FROM provider WHERE uuid = '%s');"
                      % hsn[0].central_provider_uuid, plan.sql)
        self.assertIn('@row_x IS NULL OR @row_p IS NULL', plan.sql)
        moves = plan.sql[plan.sql.index('SET @row_p'):]
        self.assertIn('t.creator = @row_x AND', moves)
        self.assertIn('t.provider_id = @row_p AND', moves)
        self.assertNotIn('t.provider_id = 1 AND', moves)
        # the later row's own merge time (HSN, 2026-12-10T02:18Z = 2026-12-09 21:18 local) and provider
        self.assertIn("DATE_ADD('2026-12-09 21:18:00', INTERVAL 10 HOUR)", moves)
        self.assertNotIn('2026-10-22 17:47:00', moves)
        self.assertIn("SELECT 'CLINLEFT', '%s', 'encounter_provider'" % label, moves)
        self.assertLess(moves.index("SELECT 'EPCHANGED', '%s'" % label), moves.index('UPDATE fix_entry e'))
        self.assertIn('t.provider_id = @row_p', moves[moves.index("SELECT 'EPCHANGED'"):moves.index('UPDATE fix_entry')])
        self.assertIn("INTERVAL 10 HOUR) AND t.provider_id = @row_p);", moves[moves.index("SELECT 'CLINLEFT'"):])
        self.assertIn("SELECT 'EPLATE', '%s'" % label, moves)
        self.assertIn('t.provider_id IN (@row_p, @new_provider)', moves)

    def test_both_rows_one_plan(self):
        g = self.load(add_hsn=True)
        plan = self.plan(g)
        S = fake_site.FakeSite
        # the HSN row's moves come after the swap, under its own label
        self.assertLess(plan.sql.index("SET username = 'rjeanty'"),
                        plan.sql.index("'%s:hsn', 'encounter', 'creator', 'export'" % S.site_user_uuid))
        self.assertEqual(plan.sql.count('INSERT INTO users'), 1)


class RetirePlanTest(unittest.TestCase):
    """plan_retire and build_plans for case retire rows (fake site files, no database)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.site = fake_site.build(Path(self.tmp.name))
        fake_site.add_hsn(self.site, same_person=False)

    def load(self, cange_case, hsn_case='retire'):
        csv = self.site.csv_path
        csv.write_text(csv.read_text().replace('rjeanty,2,,,', 'rjeanty,%s,%s,,'
                                               % (cange_case, 'rjeanty-cange' if cange_case == '1' else '')))
        hsn = self.site.settings_path.parent / 'hsn.csv'
        hsn.write_text(hsn.read_text().replace('rjeanty,2,,', 'rjeanty,%s,,' % hsn_case))
        self.st = inputs.load_settings(self.site.settings_path)
        rows = [r for s in self.st.sites.values() for r in inputs.load_rows(s)]
        self.assertEqual(inputs.offline_problems(rows, self.st), [])
        self.assertEqual(checks.provider_set_problems(rows, self.st), [])
        self.groups = inputs.build_groups(rows, self.st)
        self.selected = inputs.select_site(self.groups, None)
        self.entries = actions.collect_by_site(self.st, actions.entry_sources(self.selected, self.st))

    def plans(self, retired=True, selected=None):
        states = {g.owner.site_user_uuid: checks.TargetState(**dict(STATE, retired_before_merge=retired))
                  for g in self.groups}
        return actions.build_plans(selected or self.selected, states, self.st, schema(), self.entries, 4,
                                   all_groups=self.groups)

    def test_retire_only_retires_and_wipes(self):
        self.load('manual')
        [plan] = self.plans()
        S = fake_site.FakeSite
        self.assertEqual(plan.key, S.hsn_user_uuid)
        self.assertEqual(plan.sql, actions.retire_and_wipe_sql(3, 'admin', actions.REACTIVATED_REASON, plan.key,
                                                               changelog.ChangeLog(schema())))
        self.assertEqual(unlogged(plan.sql), [])
        self.assertEqual((plan.entries, plan.passwords), ([], []))
        for s in ('INSERT INTO users', 'fix_entry', 'provider'):
            self.assertNotIn(s, plan.sql)
        # safe to run again: X already retired with the reason and wiped is left as it is
        self.assertIn('NOT (retired = 1 AND retire_reason <=> ', plan.sql)

    def test_retire_needs_a_reactivated_x(self):
        self.load('manual')
        with self.assertRaises(ValueError):
            self.plans(retired=False)

    def test_retire_beside_a_case_1_group_that_retires_x_adds_nothing(self):
        self.load('1')
        case1, retire = self.plans()
        once = actions.retire_and_wipe_sql(3, 'admin', actions.REACTIVATED_REASON, case1.key,
                                           changelog.ChangeLog(schema()))
        self.assertEqual(case1.sql.count(actions.REACTIVATED_REASON), once.count(actions.REACTIVATED_REASON))
        self.assertEqual(retire.sql, '')
        self.assertEqual(retire.rows[0].case, 'retire')
        # the retire group alone (another site's run): it retires X itself
        [alone] = self.plans(selected=inputs.select_site(self.groups, 'hsn'))
        self.assertIn(actions.REACTIVATED_REASON, alone.sql)

    def test_retire_beside_a_case_2_group_adds_nothing(self):
        self.load('2')
        plans = self.plans()
        self.assertEqual(plans[1].sql, '')
        self.assertEqual(self.plans(selected=inputs.select_site(self.groups, 'hsn'))[0].sql, '')

    def test_two_retire_groups_on_x_retire_once(self):
        self.load('retire')
        first, second = self.plans()
        self.assertIn(actions.REACTIVATED_REASON, first.sql)
        self.assertEqual(second.sql, '')

    def test_record_counts(self):
        """The entries the moves would collect: HSN's export has one encounter (its creator, and its encounter
        provider's provider and creator)."""
        self.load('retire')
        S = fake_site.FakeSite
        counts = actions.row_record_counts(self.selected, self.entries)
        self.assertEqual(counts[('hsn', S.hsn_user_uuid)], 3)
        self.assertGreater(counts[('cange', S.site_user_uuid)], 10)
        self.assertEqual(actions.row_record_counts([(g, [r for r in g.rows if r.case != 'retire'])
                                                    for g in self.groups], self.entries), {})


DATA = re.compile(r'^(UPDATE|DELETE(?: \w+)? FROM|INSERT INTO|INSERT IGNORE INTO) (\w+)')
LOG_ROW = re.compile(r"SELECT DISTINCT @fix_run, '[^']*', '(\w+)', '(\w+)'")


def statements(sql):
    return [l for l in sql.split('\n') if l and not l.startswith('--')]


def _change(line):
    """(action, table) of a data statement, or None (log rows, fix_entry and other statements)."""
    m = DATA.match(line)
    if not m or m.group(2) in ('fix_user_mappings_log', 'fix_entry') and not line.startswith('UPDATE fix_entry'):
        return None
    table = re.findall(r'STRAIGHT_JOIN (\w+) t ON', line)[0] if line.startswith('UPDATE fix_entry') else m.group(2)
    return {'UPDATE': 'update', 'INSERT INTO': 'insert', 'INSERT IGNORE INTO': 'insert'}.get(m.group(1), 'delete'), table


def unlogged(sql):
    """Data statements of `sql` without their log rows: an UPDATE / DELETE needs a log statement of its table
    between it and the previous data statement, an INSERT one between it and the next (or, for the role copy, just
    before it)."""
    lines = statements(sql)
    bad = []
    for i, line in enumerate(lines):
        change = _change(line)
        if not change:
            continue
        step = 1 if change[0] == 'insert' else -1
        j, found = i + step, False
        while 0 <= j < len(lines) and not _change(lines[j]):
            m = LOG_ROW.search(lines[j])
            found = found or bool(m and m.groups() == change)
            j += step
        if not found and change[0] == 'insert':
            m = LOG_ROW.search(lines[i - 1])
            found = bool(m and m.groups() == change)
        if not found:
            bad.append(line[:80])
    return bad


class ChangeLogSqlTest(unittest.TestCase):
    """Every data statement gets its log rows, from the same FROM / WHERE; NOW() is @fix_now."""

    def setUp(self):
        self.log = changelog.ChangeLog(schema())

    def test_export_moves_log_before_each_update(self):
        entries = [entry('obs', ('o1',)), entry('orders', ('o1',), 'orderer', SP)]
        sql = actions.export_moves_sql(GRP, schema(), 3, 7, entries, MERGE_AT, log=self.log)
        lines = statements(sql)
        self.assertTrue(lines[0].startswith('INSERT INTO fix_user_mappings_log'), lines[0])
        update = lines[1]
        self.assertTrue(update.startswith('UPDATE fix_entry e STRAIGHT_JOIN obs t ON t.uuid = e.k1 SET t.creator = '
                                          '@new_user WHERE '), update)
        where = update.split(' WHERE ', 1)[1].rstrip(';')
        self.assertIn("'update', 'obs', 'obs_id', t.obs_id, NULL, NULL, t.uuid, 'creator', t.creator, @new_user, "
                      "@fix_now FROM fix_entry e STRAIGHT_JOIN obs t ON t.uuid = e.k1 WHERE %s AND NOT " % where,
                      lines[0])
        self.assertEqual(unlogged(sql), [])
        self.assertEqual(actions.export_moves_sql(GRP, schema(), 3, 7, entries, MERGE_AT).count('fix_user_mappings_log'), 0)

    def test_since_merge_moves_logged(self):
        sql = actions.since_merge_moves_sql(GRP, account_schema(), 3, 7, MERGE, EXCL, log=self.log)
        update = [l for l in statements(sql) if l.startswith('UPDATE encounter t SET t.creator')][0]
        where = update.split(' WHERE ', 1)[1].rstrip(';')
        self.assertIn("'creator', t.creator, @new_user, @fix_now FROM encounter t WHERE %s AND NOT" % where, sql)
        self.assertEqual(unlogged(sql), [])

    def test_retire_and_wipe_logged(self):
        sql = actions.retire_and_wipe_sql(3, 'admin', actions.REACTIVATED_REASON, GRP, log=self.log)
        self.assertEqual(unlogged(sql), [])
        logged = re.findall(r"'update', 'users', 'user_id', t\.user_id, NULL, NULL, t\.uuid, '(\w+)'", sql)
        self.assertEqual(logged, ['retired', 'retired_by', 'date_retired', 'retire_reason', 'password', 'salt',
                                  'secret_question', 'secret_answer', 'changed_by', 'date_changed'])
        self.assertIn("'delete', 'user_property', 'user_id', t.user_id, 'property', t.property, NULL, "
                      "'property_value', t.property_value", sql)
        self.assertNotIn('NOW()', sql.replace('IFNULL(@fix_now, NOW())', ''))
        self.assertIn('date_retired = @fix_now', sql)

    def test_swap_logged(self):
        for retired, reset in ((True, None), (False, ('HASH', 'SALT'))):
            sql = actions.swap_sql(3, 'rjeanty', 'rjeanty-central', 'admin', retired, reset, GRP, log=self.log)
            self.assertEqual(unlogged(sql), [], retired)
            self.assertNotIn('NOW()', sql.replace('IFNULL(@fix_now, NOW())', ''))
            self.assertNotIn('INSERT IGNORE', sql)
        # the roles: logged (keys that do not exist yet) just before a plain insert of exactly those
        lines = statements(sql)
        i = [n for n, l in enumerate(lines) if l.startswith('INSERT INTO user_role')][0]
        self.assertIn("'insert', 'user_role', 'user_id', @new_user, 'role', x.role", lines[i - 1])
        cond = 'x.user_id = 3 AND NOT EXISTS (SELECT 1 FROM user_role n WHERE n.user_id = @new_user AND n.role = x.role)'
        self.assertIn('FROM user_role x WHERE %s;' % cond, lines[i - 1])
        self.assertEqual(lines[i], 'INSERT INTO user_role (user_id, role) SELECT @new_user, x.role FROM user_role x '
                                   'WHERE %s;' % cond)
        # the username renames and X's login log each changed column
        for col in ('username', 'password', 'salt', 'secret_question', 'secret_answer', 'changed_by', 'date_changed'):
            self.assertIn("'%s', t.%s" % (col, col), sql)
        self.assertIn("'x_force'", sql)

    def test_create_account_logged_after_each_insert(self):
        row = Row('cange', 'rjeanty', '1', 'rjeanty-cange', '', '', 'c', 'cp', SU, 'sp', SP)
        site = Site('cange', None, [], None, 'loc', None)
        user = {'person': {'gender': 'F', 'names': [{'givenName': 'Rosaline', 'uuid': 'n1'}, {'givenName': 'R'}],
                           'attributes': [{'value': '37123456', 'uuid': 'a1', 'attributeType': {'uuid': 't1'}}]},
                'roles': [{'uuid': 'r1'}]}
        sql = actions.create_account_sql(row, site, user, 'admin', 'n', 'pw', 'salt', '5-9', group_key=GRP,
                                         export_provider={'providerRole': 'pr'}, log=self.log)
        self.assertEqual(unlogged(sql), [])
        self.assertNotIn('NOW()', sql.replace('IFNULL(@fix_now, NOW())', ''))
        lines = statements(sql)
        # each id is taken from LAST_INSERT_ID() before a log INSERT changes it
        for var, table in (('@new_person', 'person'), ('@new_user', 'users'), ('@new_provider', 'provider')):
            i = lines.index('SET %s = LAST_INSERT_ID();' % var)
            self.assertIn("'insert', '%s'" % table, lines[i + 1])
            self.assertIn('WHERE t.%s_id = %s;' % ({'users': 'user'}.get(table, table), var), lines[i + 1])
        self.assertIn("FROM person_name t WHERE t.person_id = @new_person AND t.uuid = 'n1';", sql)
        self.assertIn("SET @fix_uuid = UUID();", sql)
        self.assertIn("FROM person_name t WHERE t.person_id = @new_person AND t.uuid = @fix_uuid;", sql)
        self.assertIn("FROM person_attribute t WHERE t.person_id = @new_person AND t.uuid = 'a1';", sql)
        self.assertIn("FROM user_role t WHERE t.user_id = @new_user;", sql)
        self.assertIn("'property_value', NULL, t.property_value, @fix_now FROM user_property t WHERE t.user_id = "
                      "@new_user;", sql)

    def test_reuse_logs_the_provider_only_if_it_inserts_one(self):
        row = Row('cange', 'rjeanty', '1', 'rjeanty-cange', '', '', 'c', 'cp', SU, 'sp', SP)
        site = Site('cange', None, [], None, 'loc', None)
        sql = actions.reuse_account_sql(row, 'r', site, 'admin', group_key=GRP, log=self.log)
        self.assertEqual(unlogged(sql), [])
        lines = statements(sql)
        i = [n for n, l in enumerate(lines) if l.startswith('INSERT INTO provider')][0]
        self.assertEqual(lines[i - 1], 'SET @fix_insert = (@new_provider IS NULL);')
        self.assertIn("FROM provider t WHERE t.uuid = '%s' AND @fix_insert = 1;" % SP, sql)

    def test_on_update_timestamps_kept(self):
        """A column with ON UPDATE CURRENT_TIMESTAMP is set to itself in every UPDATE of its table, so MySQL does
        not change it behind the log."""
        s = account_schema()
        s.on_update_columns = {'obs': ['ts'], 'encounter': ['ts1', 'ts2'], 'users': ['ts']}
        log = changelog.ChangeLog(s)
        sql = actions.export_moves_sql(GRP, s, 3, 7, [entry('obs', ('o1',))], MERGE_AT, log=log)
        self.assertIn('SET t.creator = @new_user, t.ts = t.ts WHERE', sql)
        sql = actions.since_merge_moves_sql(GRP, s, 3, 7, MERGE, EXCL, log=log)
        self.assertIn('UPDATE encounter t SET t.creator = @new_user, t.ts1 = t.ts1, t.ts2 = t.ts2 WHERE', sql)
        self.assertIn('UPDATE obs t SET t.voided_by = @new_user, t.ts = t.ts WHERE', sql)
        sql = actions.retire_and_wipe_sql(3, 'admin', actions.REACTIVATED_REASON, GRP, log=log)
        self.assertIn('date_changed = @fix_now, ts = ts WHERE user_id = 3', sql)
        sql = actions.swap_sql(3, 'rjeanty', 'rjeanty-central', 'admin', True, None, GRP, log=log)
        self.assertIn('n.date_changed = @fix_now, n.ts = n.ts WHERE n.user_id = @new_user', sql)
        self.assertEqual(sql.count('ts = ts WHERE user_id'), 3)     # X's rename and login, the new account's rename
        self.assertIn("SET username = 'rjeanty', ts = ts WHERE user_id = @new_user", sql)
        self.assertNotIn('ts = ts', actions.export_moves_sql(GRP, s, 3, 7, [entry('concept', ('c1',))], MERGE_AT,
                                                             log=log))

    def test_move_of_a_primary_key_column_refused(self):
        s = schema()
        s.primary_keys['obs'] = ['obs_id', 'creator']
        with self.assertRaisesRegex(ValueError, 'obs.creator is part of the primary key'):
            actions.export_moves_sql(GRP, s, 3, 7, [entry('obs', ('o1',))], MERGE_AT, log=changelog.ChangeLog(s))

    def test_wide_primary_key_refused_at_plan_time(self):
        s = schema()
        s.primary_keys['obs'] = ['a', 'b', 'c']
        with self.assertRaisesRegex(ValueError, 'obs: primary key has 3 columns'):
            actions.export_moves_sql(GRP, s, 3, 7, [entry('obs', ('o1',))], MERGE_AT, log=changelog.ChangeLog(s))


class RunScriptTest(unittest.TestCase):
    def plans(self):
        e = entry('obs', ('o1',))
        return [actions.GroupPlan('k1', None, [], "SELECT 'COUNT', 'k1', 'obs', 'creator', 'export', 3;\n",
                                  entries=[('k1', e), ('k1:exclude', e)]),
                actions.GroupPlan('k2', None, [], 'SELECT 2;\n')]

    def test_transactions(self):
        sql = actions.run_script(self.plans(), apply=True)
        self.assertTrue(sql.startswith('SET autocommit=0;\n'))
        self.assertEqual(sql.count('START TRANSACTION;'), 2)
        self.assertEqual(sql.count('COMMIT;'), 2)
        self.assertNotIn('ROLLBACK', sql)
        k1 = sql[:sql.index("SELECT 'DONE', 'k1';")]
        self.assertLess(k1.index('INSERT INTO fix_entry'), k1.index("SELECT 'COUNT'"))
        self.assertIn("DELETE FROM fix_entry WHERE grp IN ('k1', 'k1:exclude');", k1)
        self.assertLess(k1.index('DELETE FROM fix_entry'), k1.rindex('COMMIT;'))
        # every group creates fix_entry, even without entries
        k2 = sql[sql.index("SELECT 'DONE', 'k1';"):]
        self.assertIn('CREATE TEMPORARY TABLE IF NOT EXISTS fix_entry', k2)
        self.assertIn("SELECT 'DONE', 'k2';", k2)

    def test_dry_run_rolls_back(self):
        sql = actions.run_script(self.plans(), apply=False)
        self.assertEqual(sql.count('ROLLBACK;'), 2)
        self.assertNotIn('COMMIT', sql)

    def test_change_log_table_run_id_time_and_counts(self):
        apply = actions.run_script(self.plans(), apply=True, run_id='20261230-101500-cange')
        dry = actions.run_script(self.plans(), apply=False, run_id='20261230-101500-cange')
        # --apply: the real table before the first transaction (DDL commits); dry run: a temporary one
        self.assertLess(apply.index("'CREATE TABLE IF NOT EXISTS fix_user_mappings_log"),
                        apply.index('START TRANSACTION;'))
        self.assertNotIn('CREATE TEMPORARY TABLE IF NOT EXISTS fix_user_mappings_log', apply)
        self.assertIn("'CREATE TEMPORARY TABLE IF NOT EXISTS fix_user_mappings_log", dry)
        self.assertNotIn("'CREATE TABLE IF NOT EXISTS fix_user_mappings_log", dry)
        for sql in (apply, dry):
            self.assertIn("SET @fix_run = '20261230-101500-cange';", sql)
            self.assertIn('SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ;', sql)
            self.assertEqual(sql.count('START TRANSACTION;\nSET @fix_now = NOW();\nSET @fix_log_from = (SELECT '
                                       'IFNULL(MAX(log_id), 0) FROM fix_user_mappings_log);\n'), 2)
            k1 = sql[:sql.index("SELECT 'DONE', 'k1';")]
            logrows = k1.index("SELECT 'LOGROWS', grp, COUNT(*) FROM fix_user_mappings_log WHERE log_id > "
                               "@fix_log_from AND run_id = @fix_run GROUP BY grp;")
            self.assertLess(logrows, k1.rindex('COMMIT;' if sql is apply else 'ROLLBACK;'))
        self.assertEqual(actions.run_script(self.plans(), apply=True).count('SET @fix_run'), 1)

    def test_parse_log_rows(self):
        d = actions.parse_details([['LOGROWS', 'k1', '12'], ['LOGROWS', 'k1:hsn', '3']])
        self.assertEqual(d.log_rows, {'k1': 12, 'k1:hsn': 3})

    def test_entries_note(self):
        sql = actions.run_script(self.plans(), apply=False, entries_note='plan-entries.tsv')
        self.assertNotIn('INSERT INTO fix_entry', sql)
        self.assertIn("-- entries: see plan-entries.tsv (group k1: 1 rows)", sql)

    def test_parse(self):
        rows = [['COUNT', 'k1', 'obs', 'creator', 'export', '3'], ['SKIP', 'k1', 'visit', 'creator', '2'],
                ['ENCLOC', 'k1', 'Test Clinic', '4'], ['ENCLOC', 'k1', '(none)', '1'], ['LATER', 'k1', 'hsn', '3'],
                ['NODATE', 'k1', 'orders', 'orderer', '0'], ['DONE', 'k1'], ['COUNT', 'k2', 'obs', 'creator',
                                                                            'export', '0']]
        rows += [['COUNT', 'k1:hsn', 'obs', 'creator', 'export', '1'], ['ENCLOC', 'k1', None, '2']]
        counts, done = actions.parse_counts(rows)
        # k2 has no DONE line (its transaction was rolled back): its counts are dropped
        self.assertEqual(counts, {'k1': [('obs', 'creator', 'export', 3)], 'k1:hsn': [('obs', 'creator', 'export', 1)]})
        self.assertEqual(done, ['k1'])
        d = actions.parse_details(rows)
        self.assertEqual(d.encounter_locations, {'k1': [('Test Clinic', 4), ('(none)', 1), ('(none)', 2)]})
        self.assertEqual(d.later_sites, {'k1': [('hsn', 3)]})
        self.assertEqual(d.reports, {'k1': [('SKIP', 'visit', 'creator', 2), ('NODATE', 'orders', 'orderer', 0)]})

    def test_parse_clinical_left(self):
        rows = [['CLINLEFT', 'k1', 'encounter_provider', 'provider_id', '0'], ['CLINLEFT', 'k1', 'orders',
                                                                             'orderer', '2'],
                ['CLINLEFT', 'k1:hsn', 'medication_dispense', 'dispenser', '1'], ['DONE', 'k1']]
        self.assertEqual(actions.parse_details(rows).clinical_left,
                         {'k1': [('encounter_provider', 'provider_id', 0), ('orders', 'orderer', 2)],
                          'k1:hsn': [('medication_dispense', 'dispenser', 1)]})

    def test_parse_encounter_provider_reports(self):
        d = actions.parse_details([['EPCHANGED', 'k1', '2'], ['EPAMBIG', 'k1', '0'], ['EPCHANGED', 'k1:hsn', '1'],
                                   ['EPLATE', 'k1', '3']])
        self.assertEqual(d.ep_changed, {'k1': 2, 'k1:hsn': 1})
        self.assertEqual(d.ep_ambiguous, {'k1': 0})
        self.assertEqual(d.ep_late, {'k1': 3})


if __name__ == '__main__':
    unittest.main()
