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
        return inputs.Settings(sites, None, 'admin')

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


if __name__ == '__main__':
    unittest.main()
