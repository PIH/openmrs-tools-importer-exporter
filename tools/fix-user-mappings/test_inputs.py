"""Tests for inputs.py: settings, reviewed CSVs, offline checks, grouping."""
import csv
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import inputs
from inputs import Row

U = ['11111111-1111-1111-1111-1111111111%02d' % i for i in range(20)]
COLUMNS = ['username', 'case', 'new_username', 'reuse_account_uuid', 'same_person_as',
           'central_user_uuid', 'central_provider_uuid', 'site_user_uuid',
           'site_person_uuid', 'site_provider_uuid']


def row(site='cange', username='rjeanty', case='1', new_username='rjeanty2', reuse='',
        same='', central='t1', **kw):
    return Row(site=site, username=username, case=case, new_username=new_username,
               reuse_account_uuid=reuse, same_person_as=same, central_user_uuid=central,
               central_provider_uuid=kw.get('cp', ''), site_user_uuid=kw.get('su', ''),
               site_person_uuid=kw.get('sp', ''), site_provider_uuid=kw.get('spr', ''))


def valid(**kw):
    """A row whose ids are all valid uuids."""
    kw.setdefault('central', U[0])
    for k, v in (('cp', U[1]), ('su', U[2]), ('sp', U[3]), ('spr', U[4])):
        kw.setdefault(k, v)
    return row(**kw)


class SettingsTest(unittest.TestCase):
    def test_settings_sites_ordered_by_merge_time(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'settings.ini'
            p.write_text(
                '[general]\nserver_timezone = America/New_York\n\n'
                '[sspe]\ncsv = sspe.csv\nexports = a.json, b.json\n'
                'merge_time = 2026-12-21T23:54Z\nfacility = F3\nprovider_mappings = p.csv\nretired_log = none\n\n'
                '[cange]\ncsv = cange.csv\nexports = c.json\n'
                'merge_time = 2026-10-22T21:47Z\nfacility = F1\nprovider_mappings = p.csv\nretired_log = r.log\n\n'
                '[hsn]\ncsv = hsn.csv\nexports = h.json\n'
                'merge_time = 2026-12-10T02:18Z\nfacility = F2\nprovider_mappings = p.csv\nretired_log = none\n')
            s = inputs.load_settings(p)
            self.assertEqual(list(s.sites), ['cange', 'hsn', 'sspe'])
            self.assertEqual(s.sites['hsn'].merge_time,
                             datetime(2026, 12, 10, 2, 18, tzinfo=timezone.utc))
            self.assertEqual(s.sites['hsn'].csv, Path(d) / 'hsn.csv')
            self.assertEqual(s.sites['sspe'].exports, [Path(d) / 'a.json', Path(d) / 'b.json'])
            self.assertEqual(s.sites['cange'].retired_log, Path(d) / 'r.log')
            self.assertIsNone(s.sites['hsn'].retired_log)
            self.assertEqual(s.server_timezone.key, 'America/New_York')
            self.assertEqual(s.acting_user, 'admin')

    def test_user_mappings_setting_and_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 's.ini'
            p.write_text('[cange]\ncsv = c.csv\nexports = c.json\nmerge_time = 2026-10-22T21:47Z\nfacility = F1\n'
                         'user_mappings = maps/user_mappings.csv\nprovider_mappings = maps/p.csv\nretired_log = none\n\n'
                         '[hsn]\ncsv = h.csv\nexports = h.json\nmerge_time = 2026-12-10T02:18Z\nfacility = F2\nprovider_mappings = p.csv\nretired_log = none\n')
            s = inputs.load_settings(p)
            self.assertEqual(s.sites['cange'].user_mappings, Path(d) / 'maps' / 'user_mappings.csv')
            self.assertIsNone(s.sites['hsn'].user_mappings)
            self.assertEqual(s.sites['cange'].provider_mappings, Path(d) / 'maps' / 'p.csv')
            self.assertEqual(s.sites['hsn'].provider_mappings, Path(d) / 'p.csv')
            m = Path(d) / 'm.csv'
            m.write_text('# comment\n\n%s rjeanty,%s\n%s,%s extra\nno comma\n' % (U[1], U[2].upper(), U[3], U[4]))
            self.assertEqual(inputs.load_mapping_file(m), [(U[1], U[2]), (U[3], U[4])])

    def test_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 's.ini'
            p.write_text('[cange]\ncsv = c.csv\nexports = c.json\n'
                         'merge_time = 2026-10-22T21:47Z\nfacility = F1\nprovider_mappings = p.csv\nretired_log = none\n')
            s = inputs.load_settings(p)
            self.assertEqual(s.server_timezone.key, 'America/New_York')
            self.assertEqual(s.acting_user, 'admin')
            self.assertEqual(s.merges, [])

    def test_merges(self):
        site = '[%s]\ncsv = c.csv\nexports = c.json\nmerge_time = %s\nfacility = F1\nprovider_mappings = p.csv\nretired_log = none\n\n'
        body = site % ('cange', '2026-10-22T21:47Z') + site % ('sspe', '2026-12-21T23:54Z')
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 's.ini'
            p.write_text('[general]\nmerges = Cange, hsn ,sspe\n\n' + body)
            self.assertEqual(inputs.load_settings(p).merges, ['cange', 'hsn', 'sspe'])
            # a section missing from the list, or the list out of merge order
            for merges in ('cange,hsn', 'sspe,hsn,cange'):
                p.write_text('[general]\nmerges = %s\n\n' % merges + body)
                with self.assertRaises(SystemExit):
                    inputs.load_settings(p)

    def test_unknown_general_key_is_an_error(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 's.ini'
            p.write_text('[general]\nmerge = cange\n\n[cange]\ncsv = c.csv\nexports = c.json\n'
                         'merge_time = 2026-10-22T21:47Z\nfacility = F1\nprovider_mappings = p.csv\nretired_log = none\n')
            with self.assertRaises(SystemExit) as cm:
                inputs.load_settings(p)
            self.assertIn('[general] has unknown key(s): merge', str(cm.exception))

    def test_unknown_timezone_exits(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 's.ini'
            p.write_text('[general]\nserver_timezone = Mars/Olympus\n\n[cange]\ncsv = c.csv\nexports = c.json\n'
                         'merge_time = 2026-10-22T21:47Z\nfacility = F1\nprovider_mappings = p.csv\nretired_log = none\n')
            with self.assertRaises(SystemExit):
                inputs.load_settings(p)

    def test_provider_mappings_required_for_every_site(self):
        """Every site needs its provider_mappings: the fix finds each row's other site providers mapped onto P."""
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 's.ini'
            p.write_text('[cange]\ncsv = c.csv\nexports = c.json\nmerge_time = 2026-10-22T21:47Z\nfacility = F1\n')
            with self.assertRaises(SystemExit) as cm:
                inputs.load_settings(p)
            self.assertIn('section [cange] is missing provider_mappings', str(cm.exception))

    def test_retired_log_required_none_allowed(self):
        """Every site names its retired_log, or says none (a merge that reactivated no accounts, like Cange)."""
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 's.ini'
            base = '[hsn]\ncsv = c.csv\nexports = c.json\nmerge_time = 2026-12-10T02:18Z\nfacility = F1\n' \
                   'provider_mappings = p.csv\n'
            p.write_text(base)
            with self.assertRaises(SystemExit) as cm:
                inputs.load_settings(p)
            self.assertIn('section [hsn] is missing retired_log', str(cm.exception))
            p.write_text(base + 'retired_log = None\n')
            self.assertIsNone(inputs.load_settings(p).sites['hsn'].retired_log)

    def test_unknown_key_is_an_error(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 's.ini'
            p.write_text('[cange]\ncsv = c.csv\nexports = c.json\nbogus = 1\n'
                         'merge_time = 2026-10-22T21:47Z\nfacility = F1\nprovider_mappings = p.csv\nretired_log = none\n')
            with self.assertRaises(SystemExit):
                inputs.load_settings(p)


class CsvTest(unittest.TestCase):
    def site(self, d):
        return inputs.Site('cange', Path(d) / 'c.csv', [], datetime(2026, 10, 22, tzinfo=timezone.utc),
                           'F1', None)

    def write(self, d, columns, rows):
        with open(Path(d) / 'c.csv', 'w', encoding='utf-8-sig', newline='') as f:
            w = csv.writer(f, lineterminator='\r\n')
            w.writerow(columns)
            w.writerows(rows)

    def test_excel_csv(self):
        with tempfile.TemporaryDirectory() as d:
            cols = [' case ' if c == 'case' else c for c in COLUMNS] + ['verdict']
            def r(username, case):
                return [username, case, '', '', '', 'T', '', '', '', '', 'x']
            self.write(d, cols, [r('a', '1.0'), r('b', ' 2 '), r('c', 'Manual'), [''] * len(cols)])
            rows = inputs.load_rows(self.site(d))
            self.assertEqual([x.case for x in rows], ['1', '2', 'manual'])
            self.assertEqual(rows[0].site, 'cange')
            self.assertEqual(rows[0].central_user_uuid, 't')  # lower-cased

    def test_missing_column_is_an_error(self):
        with tempfile.TemporaryDirectory() as d:
            self.write(d, [c for c in COLUMNS if c != 'site_person_uuid'], [])
            with self.assertRaises(SystemExit) as cm:
                inputs.load_rows(self.site(d))
            self.assertIn('site_person_uuid', str(cm.exception))


class OfflineProblemsTest(unittest.TestCase):
    def settings(self):
        t = datetime(2026, 1, 1, tzinfo=timezone.utc)
        sites = {n: inputs.Site(n, Path(n), [], t.replace(month=i), 'F', None)
                 for i, n in enumerate(['cange', 'hsn', 'sspe'], 1)}
        return inputs.Settings(sites, -5.0, 'admin')

    def problems(self, rows):
        return inputs.offline_problems(rows, self.settings())

    def one(self, rows, reason):
        p = self.problems(rows)
        self.assertEqual(len(p), 1, p)
        self.assertIn(reason, p[0])
        return p[0]

    def test_valid_rows_have_no_problems(self):
        self.assertEqual(self.problems([valid(case='2', new_username='')]), [])

    def test_offline_problems(self):
        p = self.one([valid(case='')], 'case is empty')
        self.assertTrue(p.startswith('cange rjeanty: '))
        self.one([valid(case='3')], 'case must be 1, 2, retire or manual')
        self.one([valid(case='2', new_username='', cp='nope')], 'not a uuid')
        self.one([valid(case='2', reuse=U[5])], 'reuse only for case 1')
        self.one([valid(same='hsn')], 'same_person_as')
        self.one([valid(case='1'), valid(site='hsn', case='2', username='wdorvil', same='cange')],
                 'rows linked by same_person_as must have the same case')
        self.one([valid(new_username='')], 'new_username')

    def test_offline_problems_empty_ids(self):
        self.one([valid(central='')], 'central_user_uuid is empty')
        self.one([valid(spr='')], 'site_provider_uuid is empty')
        p = self.problems([valid(case='2', new_username='', central='', su='', sp='', cp='', spr='')])
        self.assertEqual(len(p), 5, p)
        self.assertEqual(self.problems([row(case='manual', new_username='', central='')]), [])

    def test_retire_rows(self):
        """retire needs X, the site user and the site person (provider uuids optional) and creates no account."""
        self.assertEqual(self.problems([valid(case='retire', new_username='')]), [])
        self.assertEqual(self.problems([valid(case='retire', new_username='', cp='', spr='')]), [])
        p = self.problems([valid(case='retire', new_username='', central='', su='', sp='', cp='', spr='')])
        self.assertEqual(sorted(p), ['cange rjeanty: central_user_uuid is empty',
                                     'cange rjeanty: site_person_uuid is empty',
                                     'cange rjeanty: site_user_uuid is empty'])
        self.one([valid(case='retire', new_username='', cp='nope')], 'central_provider_uuid is not a uuid')
        self.assertEqual(self.problems([valid(case='retire')]), ['cange rjeanty: ' + inputs.RETIRE_NO_ACCOUNT])
        self.assertEqual(self.problems([valid(case='retire', new_username='', reuse=U[5])]),
                         ['cange rjeanty: ' + inputs.RETIRE_NO_ACCOUNT])
        # linked rows have one case
        self.one([valid(case='retire', new_username=''), valid(site='hsn', su=U[6], sp=U[7], same='cange')],
                 'rows linked by same_person_as must have the same case')
        self.assertEqual(self.problems([valid(case='retire', new_username=''),
                                        valid(case='retire', new_username='', site='hsn', su=U[6], sp=U[7],
                                              same='cange')]), [])

    def test_reuse_satisfies_new_username(self):
        self.assertEqual(self.problems([valid(new_username='', reuse=U[5])]), [])

    def test_reuse_of_a_central_account_of_any_row_is_refused(self):
        """reuse_account_uuid equal to a row's central_user_uuid (its own, or another row's, manual rows too) would
        retire and wipe the account meant for the site person: refused before any change."""
        self.one([valid(new_username='', reuse=U[0])], 'reuse_account_uuid is a ZL Central account of a CSV row')
        other = row(site='hsn', username='wdorvil', case='manual', new_username='', central=U[6])
        p = self.problems([valid(new_username='', reuse=U[6]), other])
        self.assertEqual(p, ['cange rjeanty: reuse_account_uuid is a ZL Central account of a CSV row (X); '
                             'check the uuid'])

    def test_case_1_and_case_2_groups_on_one_account(self):
        # unlinked: a case 2 group and case 1 groups may share the ZL Central account (checks refuse two case 2)
        self.assertEqual(self.problems([valid(case='2', new_username=''), valid(site='hsn', su=U[6], sp=U[7]),
                                        valid(site='sspe', su=U[8], sp=U[9], new_username='rjeanty3')]), [])

    def test_duplicate_new_username(self):
        # two people (unlinked rows, any sites) may not get the same login, whatever the letter case
        rows = [valid(), valid(site='hsn', username='wdorvil', su=U[6], sp=U[7], new_username='RJeanty2')]
        self.assertEqual(self.problems(rows),
                         ['cange rjeanty: new_username is also on another row (hsn)',
                          'hsn wdorvil: new_username is also on another row (cange)'])
        # rows linked by same_person_as are one person: the name is used once
        self.assertEqual(self.problems([valid(), valid(site='hsn', same='cange', new_username='RJEANTY2')]), [])

    def test_same_person_as_own_site(self):
        p = self.problems([valid(), valid(username='wdorvil', su=U[6], sp=U[7], same='cange',
                                          new_username='rjeanty3')])
        self.assertIn('cange wdorvil: same_person_as names the row\'s own site', p)

    def test_group_with_two_rows_of_one_site(self):
        rows = [valid(), valid(username='wdorvil', su=U[6], sp=U[7], new_username='rjeanty3'),
                valid(site='hsn', su=U[8], sp=U[9], same='cange')]
        p = self.problems(rows)
        self.assertIn('cange rjeanty: rows linked by same_person_as include two rows of cange', p)
        self.assertIn('cange wdorvil: rows linked by same_person_as include two rows of cange', p)

    def test_same_person_as_with_row_is_fine(self):
        self.assertEqual(self.problems([valid(), valid(site='hsn', same='cange')]), [])


class GroupTest(unittest.TestCase):
    def settings(self):
        t = datetime(2026, 1, 1, tzinfo=timezone.utc)
        sites = {n: inputs.Site(n, Path(n), [], t.replace(month=i), 'F', None)
                 for i, n in enumerate(['cange', 'hsn', 'sspe'], 1)}
        return inputs.Settings(sites, -5.0, 'admin')

    def test_build_groups_same_person(self):
        g = inputs.build_groups([row(site='hsn', same='cange'), row(site='cange')], self.settings())
        self.assertEqual(len(g), 1)
        self.assertEqual(g[0].owner.site, 'cange')
        self.assertEqual([r.site for r in g[0].rows], ['cange', 'hsn'])
        self.assertEqual(g[0].central_user_uuid, 't1')

    def test_build_groups_different_people(self):
        g = inputs.build_groups([row(site='hsn'), row(site='cange')], self.settings())
        self.assertEqual(len(g), 2)
        self.assertEqual([x.owner.site for x in g], ['cange', 'hsn'])

    def test_manual_rows_not_grouped(self):
        g = inputs.build_groups([row(case='manual'), row(site='hsn', username='wdorvil', central='t2')],
                                self.settings())
        self.assertEqual(len(g), 1)
        self.assertEqual(g[0].owner.site, 'hsn')

    def test_retire_rows_grouped(self):
        g = inputs.build_groups([row(case='retire', new_username=''), row(site='hsn', case='manual')],
                                self.settings())
        self.assertEqual([(x.owner.site, x.owner.case) for x in g], [('cange', 'retire')])

    def test_select_site(self):
        groups = inputs.build_groups(
            [row(site='cange'), row(site='hsn', same='cange'),
             row(site='sspe', username='wdorvil', central='t2')], self.settings())
        sel = inputs.select_site(groups, 'hsn')
        self.assertEqual(len(sel), 1)
        self.assertEqual([r.site for r in sel[0][1]], ['hsn'])
        self.assertEqual(sel[0][0].owner.site, 'cange')
        allsel = inputs.select_site(groups, None)
        self.assertEqual(len(allsel), 2)
        self.assertEqual([len(rs) for _, rs in allsel], [2, 1])


if __name__ == '__main__':
    unittest.main()
