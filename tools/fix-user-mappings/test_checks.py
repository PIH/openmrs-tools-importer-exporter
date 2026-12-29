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


if __name__ == '__main__':
    unittest.main()
