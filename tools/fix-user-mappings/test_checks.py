"""Unit tests for checks.py parts that need no database: the case 2 later-site user_mappings check."""
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import checks
import inputs
from inputs import Row

X = '33333333-0000-0000-0000-000000000001'
SITE_CANGE = '33333333-0000-0000-0000-000000000002'
SITE_HSN = '33333333-0000-0000-0000-000000000003'
OTHER_HSN = '33333333-0000-0000-0000-000000000004'
OTHER_TARGET = '33333333-0000-0000-0000-000000000005'


def row(site, su, same=''):
    return Row(site, 'rjeanty', '2', '', '', same, X, 'cp', su, 'sp', 'spr')


class LaterMappingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def settings(self, hsn_lines=None, sspe_lines=None):
        """cange < hsn < sspe; a site's user_mappings file is written when its lines are given."""
        sites = {}
        for month, name, lines in ((10, 'cange', None), (11, 'hsn', hsn_lines), (12, 'sspe', sspe_lines)):
            path = None
            if lines is not None:
                path = self.dir / ('%s_user_mappings.csv' % name)
                path.write_text(''.join(l + '\n' for l in lines))
            sites[name] = inputs.Site(name, Path(name), [], datetime(2026, month, 1, tzinfo=timezone.utc), 'F',
                                      None, path)
        return inputs.Settings(sites, None, 'admin')

    def problems(self, rows, settings, site=None):
        return checks.later_mapping_problems(inputs.build_groups(rows, settings), settings, site)

    def test_clean(self):
        st = self.settings(['%s rjeanty,%s' % (OTHER_HSN, OTHER_TARGET)], [])
        self.assertEqual(self.problems([row('cange', SITE_CANGE)], st), [])

    def test_later_site_maps_onto_x(self):
        st = self.settings(['%s someone,%s' % (OTHER_HSN, X.upper())], [])
        self.assertEqual(self.problems([row('cange', SITE_CANGE)], st),
                         ['cange rjeanty: case 2 but the Central account was also mapped from later site hsn; '
                          'mark manual'])

    def test_same_person_row_of_later_site_is_fine(self):
        st = self.settings(['%s rjeanty,%s' % (SITE_HSN, X)], [])
        rows = [row('cange', SITE_CANGE), row('hsn', SITE_HSN, same='cange')]
        self.assertEqual(self.problems(rows, st), [])
        # not linked: another person from HSN on X
        rows = [row('cange', SITE_CANGE), row('hsn', SITE_HSN)]
        self.assertEqual(self.problems(rows, st),
                         ['cange rjeanty: case 2 but the Central account was also mapped from later site hsn; '
                          'mark manual'])

    def test_later_site_without_user_mappings(self):
        st = self.settings(['%s rjeanty,%s' % (OTHER_HSN, OTHER_TARGET)], None)
        self.assertEqual(self.problems([row('cange', SITE_CANGE)], st),
                         ['cange rjeanty: case 2 needs user_mappings for later site sspe'])
        # earlier sites need none; case 1 rows need none
        self.assertEqual(self.problems([row('sspe', SITE_HSN)], st), [])
        case1 = row('cange', SITE_CANGE)
        case1.case, case1.new_username = '1', 'rjeanty-cange'
        self.assertEqual(self.problems([case1], st), [])

    def test_missing_file_and_site_filter(self):
        st = self.settings([], [])
        st.sites['hsn'].user_mappings = self.dir / 'nope.csv'
        self.assertEqual(self.problems([row('cange', SITE_CANGE)], st), ['hsn: user_mappings not found'])
        self.assertEqual(self.problems([row('cange', SITE_CANGE)], st, site='sspe'), [])


if __name__ == '__main__':
    unittest.main()
