"""Unit tests for checks.py parts that need no database: what a case 2 row needs from later sites."""
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import checks
import inputs
from inputs import Row

X = '33333333-0000-0000-0000-000000000001'
SITE_CANGE = '33333333-0000-0000-0000-000000000002'
NEEDS = 'cange rjeanty: case 2 needs user_mappings, provider_mappings and exports for later site %s'


def row(site, case='2'):
    return Row(site, 'rjeanty', case, 'rjeanty-x' if case == '1' else '', '', '', X, 'cp', SITE_CANGE, 'sp', 'spr')


class LaterSiteInputsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def settings(self):
        """cange < hsn < sspe, each with mapping files and an export dir on disk."""
        sites = {}
        for month, name in ((10, 'cange'), (11, 'hsn'), (12, 'sspe')):
            paths = []
            for f in ('user_mappings.csv', 'provider_mappings.csv'):
                paths.append(self.dir / ('%s_%s' % (name, f)))
                paths[-1].write_text('')
            exp = self.dir / ('export-' + name)
            exp.mkdir()
            sites[name] = inputs.Site(name, Path(name), [exp], datetime(2026, month, 1, tzinfo=timezone.utc), 'F',
                                      None, paths[0], paths[1])
        return inputs.Settings(sites, None, 'admin', ['cange', 'hsn', 'sspe'])

    def problems(self, rows, st, site=None):
        return checks.later_site_problems(inputs.build_groups(rows, st), st, site)

    def test_clean(self):
        self.assertEqual(self.problems([row('cange')], self.settings()), [])

    def test_missing_inputs(self):
        st = self.settings()
        st.sites['hsn'].user_mappings = None
        st.sites['sspe'].provider_mappings = self.dir / 'nope.csv'
        self.assertEqual(self.problems([row('cange')], st), [NEEDS % 'hsn', NEEDS % 'sspe'])

    def test_missing_exports(self):
        st = self.settings()
        st.sites['sspe'].exports = [self.dir / 'no-such-export']
        self.assertEqual(self.problems([row('cange')], st), [NEEDS % 'sspe'])

    def test_only_later_sites_and_case_2(self):
        st = self.settings()
        st.sites['cange'].user_mappings = None
        st.sites['hsn'].user_mappings = None
        self.assertEqual(self.problems([row('sspe')], st), [])
        self.assertEqual(self.problems([row('cange', case='1')], st), [])
        self.assertEqual(self.problems([row('cange')], st, site='sspe'), [])

    def test_merges_needed_for_case_2(self):
        st = self.settings()
        st.merges = []
        self.assertEqual(self.problems([row('cange')], st),
                         ['cange rjeanty: case 2 needs [general] merges (every merge into ZL Central, in order)'])
        self.assertEqual(self.problems([row('cange', case='1')], st), [])

    def test_later_merge_without_section(self):
        st = self.settings()
        st.merges = ['cange', 'hsn', 'sspe', 'next']
        del st.sites['sspe']
        st.merges.remove('sspe')
        self.assertEqual(self.problems([row('cange')], st),
                         ['cange rjeanty: case 2 needs a settings section for later merge next'])
        self.assertEqual(self.problems([row('hsn')], st),
                         ['hsn rjeanty: case 2 needs a settings section for later merge next'])

    def test_site_missing_from_merges(self):
        st = self.settings()
        st.merges = ['hsn', 'sspe']
        self.assertEqual(self.problems([row('cange')], st),
                         ['cange rjeanty: case 2 needs cange in [general] merges'])


class ReactivatedTest(unittest.TestCase):
    """A case 2 row whose ZL Central account another site's merge reactivated (copying that site person's
    password onto it) is refused; the row's own site's log is fine (the swap retires X)."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.st = LaterSiteInputsTest.settings(self)

    def log(self, site):
        path = self.dir / ('retired-%s.csv' % site)
        path.write_text('target_uuid,target_username,retire_reason\n%s,x,y\n' % X.upper())
        self.st.sites[site].retired_log = path

    def problems(self, rows, site=None):
        return checks.reactivated_problems(inputs.build_groups(rows, self.st), self.st, site)

    def test_own_site_log_is_fine(self):
        self.log('cange')
        self.assertEqual(self.problems([row('cange')]), [])

    def test_other_site_log_refuses_case_2(self):
        msg = ("cange rjeanty: case 2 but the ZL Central account was reactivated by the %s merge, which copied "
               "that person's password; mark manual")
        self.log('hsn')
        self.assertEqual(self.problems([row('cange')]), [msg % 'hsn'])
        self.log('sspe')
        self.assertEqual(self.problems([row('cange')]), [msg % 'hsn', msg % 'sspe'])
        # an earlier site's log too
        self.assertEqual(self.problems([row('sspe')]),
                         [msg.replace('cange rjeanty', 'sspe rjeanty') % 'hsn'])
        self.assertEqual(self.problems([row('cange', case='1')]), [])
        self.assertEqual(self.problems([row('cange')], site='hsn'), [])

    def test_log_of_a_linked_site_is_fine(self):
        # the Cange and HSN rows are one person: HSN copied that same person's password onto X
        self.log('hsn')
        hsn = Row('hsn', 'rjeanty', '2', '', '', 'cange', X, 'cp', '33333333-0000-0000-0000-000000000009', 'sp2',
                  'spr2')
        self.assertEqual(self.problems([row('cange'), hsn]), [])


class RetireTest(unittest.TestCase):
    """retire_problems: a case retire row runs only when the export has nothing of its site user / provider set to
    move, the row's own site's retired_log lists X, and X has not logged in since the merge."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__('shutil').rmtree(self.dir))
        self.st = LaterSiteInputsTest.settings(self)

    def log(self, site):
        path = self.dir / ('retired-%s.csv' % site)
        path.write_text('target_uuid,target_username,retire_reason\n%s,x,y\n' % X.upper())
        self.st.sites[site].retired_log = path

    def problems(self, rows, records=0, logged_in=False, site=None):
        groups = inputs.build_groups(rows, self.st)
        states = {g.owner.site_user_uuid: checks.TargetState(3, 3, 1, True, logged_in, None, False) for g in groups}
        counts = {(r.site, r.site_user_uuid): records for r in rows}
        return checks.retire_problems(inputs.select_site(groups, site), self.st, states, counts)

    def test_clean_retire_row(self):
        self.log('hsn')
        self.assertEqual(self.problems([row('hsn', case='retire')]), [])

    def test_export_records_refuse(self):
        self.log('hsn')
        self.assertEqual(self.problems([row('hsn', case='retire')], records=3),
                         ['hsn rjeanty: has 3 export record(s) to move; use case 1 or 2'])

    def test_not_in_own_site_log_refuses(self):
        msg = 'hsn rjeanty: X was not reactivated by this merge; nothing to retire (mark manual)'
        self.assertEqual(self.problems([row('hsn', case='retire')]), [msg])   # retired_log = none
        self.log('cange')   # another site's log does not count
        self.assertEqual(self.problems([row('hsn', case='retire')]), [msg])

    def test_logged_in_since_merge_refuses(self):
        self.log('hsn')
        self.assertEqual(self.problems([row('hsn', case='retire')], logged_in=True),
                         ['hsn rjeanty: X has logged in since the merge; retiring it would lock that person out '
                          '(decide case 2 or manual)'])

    def test_all_reasons_and_other_cases_and_sites(self):
        self.assertEqual(len(self.problems([row('hsn', case='retire')], records=1, logged_in=True)), 3)
        self.assertEqual(self.problems([row('hsn', case='1'), row('sspe')], records=1, logged_in=True), [])
        self.assertEqual(self.problems([row('hsn', case='retire')], records=1, site='cange'), [])

    def test_uncounted_row_is_an_error(self):
        groups = inputs.build_groups([row('hsn', case='retire')], self.st)
        with self.assertRaises(ValueError):
            checks.retire_problems(inputs.select_site(groups, None), self.st, {}, {})


class MappedIndexTest(unittest.TestCase):
    """db_problems finds each row's site user file through the cached export index: one walk per export dir,
    not two per row."""

    class FakeDb:
        def run(self, script):
            return [['m', '0']]

    def test_one_walk_per_export_dir(self):
        from unittest import mock
        import exports
        d = Path(tempfile.mkdtemp())
        (d / 'mapped_to_existing').mkdir()
        rows = []
        for i in range(5):
            su = '33333333-0000-0000-0000-00000000010%d' % i
            sp = '33333333-0000-0000-0000-00000000020%d' % i
            (d / 'mapped_to_existing' / ('%s_user.json' % su)).write_text('{"person": {"uuid": "%s"}}' % sp)
            rows.append(Row('cange', 'u%d' % i, '1', 'n%d' % i, '', '', X, X, su, sp, X))
        site = inputs.Site('cange', Path('c.csv'), [d], datetime(2026, 10, 1, tzinfo=timezone.utc), 'F', None)
        st = inputs.Settings({'cange': site}, None, 'admin', ['cange'])
        exports.mapped_index.cache_clear()
        real = Path.rglob
        calls = []
        with mock.patch.object(Path, 'rglob', autospec=True,
                               side_effect=lambda self_, pattern: calls.append(pattern) or real(self_, pattern)):
            problems = checks.db_problems(inputs.build_groups(rows, st), st, self.FakeDb())
        self.assertEqual(len(calls), 1, calls)
        self.assertFalse([p for p in problems if 'export file' in p], problems)
        rows[0].site_person_uuid = X
        exports.mapped_index.cache_clear()
        problems = checks.db_problems(inputs.build_groups(rows, st), st, self.FakeDb())
        self.assertIn('cange u0: site user export file has another person than site_person_uuid', problems)


class CaseTwoGroupsTest(unittest.TestCase):
    def test_two_case_2_groups_on_one_account(self):
        st = LaterSiteInputsTest.settings(type('T', (), {'dir': Path(tempfile.mkdtemp())})())
        other = Row('hsn', 'rjeanty', '2', '', '', '', X, 'cp', '33333333-0000-0000-0000-000000000009', 'sp2', 'spr2')
        groups = inputs.build_groups([row('cange'), other], st)
        self.assertEqual(len(groups), 2)
        self.assertEqual(checks.case2_group_problems(groups),
                         ['cange rjeanty: case 2 but another unlinked row maps the same ZL Central account',
                          'hsn rjeanty: case 2 but another unlinked row maps the same ZL Central account'])
        self.assertEqual(checks.case2_group_problems(groups, 'hsn'),
                         ['hsn rjeanty: case 2 but another unlinked row maps the same ZL Central account'])

    def test_case_1_group_beside_a_case_2_group_is_fine(self):
        st = LaterSiteInputsTest.settings(type('T', (), {'dir': Path(tempfile.mkdtemp())})())
        other = Row('hsn', 'rjeanty', '1', 'rjeanty-hsn', '', '', X, 'cp', '33333333-0000-0000-0000-000000000009',
                    'sp2', 'spr2')
        self.assertEqual(checks.case2_group_problems(inputs.build_groups([row('cange'), other], st)), [])




class ProviderSetTest(unittest.TestCase):
    """provider_set_problems: every site provider mapped onto a row's Central provider (the row's own site's
    provider_mappings) is the row's (same person, from its _provider.json) or makes the row a problem."""
    P = '44444444-0000-0000-0000-00000000000a'
    S1 = '44444444-0000-0000-0000-000000000001'    # the row's site_provider_uuid
    S2 = '44444444-0000-0000-0000-000000000002'    # a second provider mapped onto P
    PERSON = '44444444-0000-0000-0000-000000000003'
    OTHER = '44444444-0000-0000-0000-000000000004'

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__('shutil').rmtree(self.dir))
        (self.dir / 'export' / 'mapped_to_existing').mkdir(parents=True)
        self.maps = self.dir / 'provider_mappings.csv'
        self.maps.write_text('%s a,%s\n%s b,%s\n%s c,%s\n' % (self.S1, self.P, self.S2, self.P.upper(), 'z' * 36,
                                                              '55555555-0000-0000-0000-000000000000'))
        import exports
        exports.mapped_index.cache_clear()
        site = inputs.Site('cange', Path('c.csv'), [self.dir / 'export'], datetime(2026, 10, 1, tzinfo=timezone.utc),
                           'F', None, provider_mappings=self.maps)
        hsn = inputs.Site('hsn', Path('h.csv'), [self.dir / 'export'], datetime(2026, 11, 1, tzinfo=timezone.utc),
                          'F', None, provider_mappings=self.dir / 'missing.csv')
        self.st = inputs.Settings({'cange': site, 'hsn': hsn}, None, 'admin', ['cange', 'hsn'])
        self.row = Row('cange', 'rjeanty', '1', 'rjeanty-x', '', '', X, self.P, SITE_CANGE, self.PERSON, self.S1)

    def provider_file(self, person):
        import exports
        (self.dir / 'export' / 'mapped_to_existing' / ('%s_provider.json' % self.S2)).write_text(
            '{"uuid": "%s", "person": {"uuid": "%s"}}' % (self.S2, person))
        exports.mapped_index.cache_clear()

    def test_second_provider_of_the_same_person_joins_the_set(self):
        self.provider_file(self.PERSON.upper())
        self.assertEqual(checks.provider_set_problems([self.row], self.st), [])
        self.assertEqual(self.row.other_providers, (self.S2,))
        self.assertEqual(checks.row_providers(self.row), {self.S1, self.S2})

    def test_single_provider_is_the_whole_set(self):
        self.maps.write_text('%s a,%s\n' % (self.S1, self.P))
        self.assertEqual(checks.provider_set_problems([self.row], self.st), [])
        self.assertEqual(checks.row_providers(self.row), {self.S1})

    def test_site_provider_not_mapped_onto_its_central_provider_is_a_problem(self):
        """The CSV pairs S1 with a Central provider that provider_mappings maps another site provider onto."""
        row = Row('cange', 'rjeanty', '1', 'rjeanty-x', '', '', X, '55555555-0000-0000-0000-000000000000',
                  SITE_CANGE, self.PERSON, self.S1)
        self.assertEqual(checks.provider_set_problems([row], self.st),
                         ['cange rjeanty: ' + checks.PROVIDER_NOT_MAPPED])

    def test_provider_of_another_person_is_a_problem(self):
        self.provider_file(self.OTHER)
        self.assertEqual(checks.provider_set_problems([self.row], self.st),
                         ['cange rjeanty: ' + checks.OTHER_PROVIDER_MAPPED])
        self.assertEqual(self.row.other_providers, ())

    def test_provider_without_export_file_is_a_problem(self):
        self.assertEqual(checks.provider_set_problems([self.row], self.st),
                         ['cange rjeanty: ' + checks.OTHER_PROVIDER_MAPPED])

    def test_provider_of_another_csv_row_of_the_site_is_left_to_that_row(self):
        self.provider_file(self.OTHER)
        other = Row('cange', 'wdorvil', 'manual', '', '', '', X, self.P, '44444444-0000-0000-0000-000000000005',
                    self.OTHER, self.S2)
        self.assertEqual(checks.provider_set_problems([self.row, other], self.st), [])
        self.assertEqual(self.row.other_providers, ())
        self.assertIsNone(other.other_providers)   # manual rows are not planned

    def test_missing_mapping_file_and_site_filter(self):
        hsn = Row('hsn', 'rjeanty', '1', 'rjeanty-h', '', '', X, self.P, '44444444-0000-0000-0000-000000000006',
                  self.PERSON, '44444444-0000-0000-0000-000000000007')
        self.provider_file(self.PERSON)
        self.assertEqual(checks.provider_set_problems([self.row, hsn], self.st), ['hsn: provider_mappings not found'])
        self.assertEqual(checks.provider_set_problems([self.row, hsn], self.st, site='cange'), [])
        self.st.sites['cange'].provider_mappings = None
        self.assertEqual(checks.provider_set_problems([self.row], self.st, site='cange'),
                         ['cange: provider_mappings not found'])

    def test_retire_rows_get_their_provider_set(self):
        """retire rows need the full set (their export records refuse them); the pair check runs too."""
        self.provider_file(self.PERSON)
        retire = Row('cange', 'rjeanty', 'retire', '', '', '', X, self.P, SITE_CANGE, self.PERSON, self.S1)
        self.assertEqual(checks.provider_set_problems([retire], self.st), [])
        self.assertEqual(checks.row_providers(retire), {self.S1, self.S2})
        wrong = Row('cange', 'rjeanty', 'retire', '', '', '', X, '55555555-0000-0000-0000-000000000000', SITE_CANGE,
                    self.PERSON, self.S1)
        self.assertEqual(checks.provider_set_problems([wrong], self.st),
                         ['cange rjeanty: ' + checks.PROVIDER_NOT_MAPPED])
        # without provider uuids: refused while the site person has a provider in provider_mappings (S2 here)
        bare = Row('cange', 'rjeanty', 'retire', '', '', '', X, '', SITE_CANGE, self.PERSON, '')
        self.assertEqual(checks.provider_set_problems([bare], self.st),
                         ['cange rjeanty: ' + checks.RETIRE_PROVIDER_MISSING])
        self.assertEqual(checks.provider_set_problems([bare], self.st, site='hsn'), [])
        # a central_provider_uuid alone does not help: site_provider_uuid is what names the person's provider
        half = Row('cange', 'rjeanty', 'retire', '', '', '', X, self.P, SITE_CANGE, self.PERSON, '')
        # (S1, mapped onto P with no _provider.json, is the usual other-provider problem too)
        self.assertEqual(checks.provider_set_problems([half], self.st),
                         ['cange rjeanty: ' + checks.RETIRE_PROVIDER_MISSING,
                          'cange rjeanty: ' + checks.OTHER_PROVIDER_MAPPED])
        # no provider of the site person (S2 another person's, S1 without a file): an empty set, no problem
        self.provider_file(self.OTHER)
        self.assertEqual(checks.provider_set_problems([bare], self.st), [])
        self.assertEqual(checks.row_providers(bare), set())

    def test_row_providers_needs_the_lookup(self):
        with self.assertRaises(ValueError):
            checks.row_providers(self.row)


class UsernameSimilarityTest(unittest.TestCase):
    def test_similar_usernames(self):
        from checks import SIMILAR_USERNAME, username_similarity
        self.assertGreaterEqual(username_similarity('rjeanty', 'rojeanty'), SIMILAR_USERNAME)
        self.assertEqual(username_similarity('RJeanty', 'rjeanty2'), 1.0)
        self.assertEqual(username_similarity('w.dorvil', 'wdorvil'), 1.0)

    def test_different_usernames(self):
        from checks import SIMILAR_USERNAME, username_similarity
        self.assertLess(username_similarity('rjeanty', 'wdorvil'), SIMILAR_USERNAME)
        self.assertEqual(username_similarity('rjeanty', ''), 0.0)


if __name__ == '__main__':
    unittest.main()
