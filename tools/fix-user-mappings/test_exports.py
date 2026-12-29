"""Tests for exports.py: which export-file columns held a given site user or provider."""
import json
import tempfile
import unittest
from pathlib import Path

from zoneinfo import ZoneInfo

import exports
from exports import Entry


def uid(name):
    """A made-up uuid-shaped id from a short name."""
    digits = ''.join('%02x' % ord(c) for c in name)[:32].ljust(32, '0')
    return '-'.join([digits[:8], digits[8:12], digits[12:16], digits[16:20], digits[20:32]])


SU = uid('site-user-1')
OTHER = uid('other-user')
SP = uid('site-prov-1')
PERSON = uid('person-1')
OFFSET = ZoneInfo('America/Port-au-Prince')
T = '2026-03-01T15:00:00.000+0000'   # 10:00 local
L = '2026-03-01 10:00:00'


def ref(u):
    return {'uuid': u}


def audit(creator=SU, changed_by=None, date=T, changed=None):
    rec = {'creator': ref(creator), 'dateCreated': date}
    if changed_by:
        rec['changedBy'] = ref(changed_by)
        rec['dateChanged'] = changed or date
    return rec


class ExportsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def write(self, name, data, sub=''):
        d = self.dir / sub if sub else self.dir
        d.mkdir(parents=True, exist_ok=True)
        (d / name).write_text(json.dumps(data))

    def collect(self, users=(SU,), providers=(SP,)):
        return exports.collect_entries([self.dir], set(users), set(providers), OFFSET)

    def test_to_server_local(self):
        f = exports.to_server_local
        self.assertEqual(f('2026-03-01T15:00:00.000+0000', OFFSET), '2026-03-01 10:00:00')  # winter
        self.assertEqual(f('2026-01-15T15:00:00.000+0000', OFFSET), '2026-01-15 10:00:00')
        self.assertEqual(f('2026-07-01T16:00:00.000+0000', OFFSET), '2026-07-01 12:00:00')  # summer (DST)
        self.assertEqual(f('2026-07-01T12:00:00.000-0400', OFFSET), '2026-07-01 12:00:00')
        self.assertEqual(f('2026-03-01T10:00:00.000-05:00', OFFSET), L)
        self.assertEqual(f('2026-03-01T15:00:00Z', OFFSET), L)
        self.assertEqual(f('2026-03-01', OFFSET), '2026-03-01 00:00:00')
        self.assertEqual(f('2026-03-01T00:00:00', OFFSET), '2026-03-01 00:00:00')
        self.assertEqual(f('2026-03-01T23:59:59', OFFSET), '2026-03-01 23:59:59')

    def test_patient_candidates_from_patient_and_person(self):
        d1, d2 = '2026-03-01T15:00:00.000+0000', '2026-03-02T15:00:00.000+0000'
        # patient by another user, person by the site user: one entry with the person's date
        self.write('a_patient.json', {'patient': {'uuid': PERSON, **audit(OTHER, date=d1), 'person': {
            'uuid': PERSON, **audit(SU, date=d2)}}})
        got = [e for e in self.collect() if e.table == 'patient']
        self.assertEqual(got, [Entry('patient', ('person', PERSON), 'creator', SU, '2026-03-02 10:00:00')])

    def test_patient_both_pairs_and_changed_by(self):
        d1, d2 = '2026-03-01T15:00:00.000+0000', '2026-03-02T15:00:00.000+0000'
        self.write('a_patient.json', {'patient': {'uuid': PERSON, **audit(SU, SU, d1), 'person': {
            'uuid': PERSON, **audit(SU, SU, d2)}}})
        got = [e for e in self.collect() if e.table == 'patient']
        self.assertEqual(sorted((e.column, e.date) for e in got), [
            ('changed_by', '2026-03-01 10:00:00'), ('changed_by', '2026-03-02 10:00:00'),
            ('creator', '2026-03-01 10:00:00'), ('creator', '2026-03-02 10:00:00')])

    def test_encounter_and_obs(self):
        enc, grp, m1, m2 = uid('enc'), uid('grp'), uid('m1'), uid('m2')
        self.write('p_patient.json', {'patient': {'uuid': PERSON, 'person': {'uuid': PERSON}},
            'encounters': [{'uuid': enc, **audit(), 'obs': [
                {'uuid': grp, **audit(), 'groupMembers': [
                    {'uuid': m1, **audit(), 'groupMembers': []},
                    {'uuid': m2, **audit(OTHER), 'groupMembers': []}]}]}]})
        got = self.collect()
        self.assertIn(Entry('encounter', (enc,), 'creator', SU, L), got)
        self.assertIn(Entry('obs', (grp,), 'creator', SU, L), got)
        self.assertIn(Entry('obs', (m1,), 'creator', SU, L), got)
        self.assertEqual(len(got), 3)

    def test_encounter_provider_and_orders(self):
        enc, role, ord_, disp = uid('enc'), uid('role'), uid('ord'), uid('disp')
        self.write('p_patient.json', {'patient': {'uuid': PERSON, 'person': {'uuid': PERSON}},
            'encounters': [{'uuid': enc, **audit(OTHER), 'encounterProviders': [
                {'provider': ref(SP), 'encounterRole': ref(role), **audit(OTHER)}]}],
            'drugOrders': [{'uuid': ord_, 'orderer': ref(SP), **audit(OTHER)}],
            'medicationDispenses': [{'uuid': disp, 'dispenser': ref(SP), **audit(OTHER)}]})
        got = self.collect()
        self.assertEqual(sorted(got, key=lambda e: e.table), [
            Entry('encounter_provider', ('encounter', enc, SP, role), 'provider_id', SP, L),
            Entry('medication_dispense', (disp,), 'dispenser', SP, L),
            Entry('orders', (ord_,), 'orderer', SP, L)])

    def test_address_keyed_by_person_and_date(self):
        self.write('p_patient.json', {'patient': {'uuid': PERSON, 'person': {
            'uuid': PERSON, 'addresses': [{**audit()}]}}})
        self.assertEqual(self.collect(), [
            Entry('person_address', ('person', PERSON, L), 'creator', SU, L)])

    def test_changed_by_only_when_site_user(self):
        enc = uid('enc')
        self.write('p_patient.json', {'patient': {'uuid': PERSON, 'person': {'uuid': PERSON}},
            'visits': [{'uuid': enc, **audit(SU, OTHER, T, '2026-03-02T15:00:00.000+0000')}]})
        self.assertEqual(self.collect(), [Entry('visit', (enc,), 'creator', SU, L)])
        got = self.collect(users=(OTHER,))
        self.assertEqual(got, [Entry('visit', (enc,), 'changed_by', OTHER, '2026-03-02 10:00:00')])

    def test_mapped_to_existing_skipped(self):
        self.write(SU + '_user.json', {'uuid': SU, **audit()}, 'mapped_to_existing')
        self.write('p_patient.json', {'patient': {'uuid': PERSON, 'person': {'uuid': PERSON}}},
                   'mapped_to_existing')
        self.assertEqual(self.collect(), [])
        self.assertEqual(exports.site_user_file([self.dir], SU),
                         self.dir / 'mapped_to_existing' / (SU + '_user.json'))
        self.assertIsNone(exports.site_user_file([self.dir], uid('nobody')))

    def test_metadata_uuid_never_an_entry(self):
        enc = uid('enc')
        self.write('p_patient.json', {'patient': {'uuid': PERSON, 'person': {'uuid': PERSON}},
            'encounters': [{'uuid': enc, **audit(OTHER), 'location': ref(SU),
                            'encounterType': ref(SP), 'form': ref(SU)}]})
        self.assertEqual(self.collect(), [])

    def test_imported_user_and_provider_files(self):
        user, prov, pers = uid('user-x'), uid('prov-x'), uid('person-x')
        self.write(user + '_user.json', {'uuid': user, **audit(),
                                          'person': {'uuid': pers, **audit()}})
        self.write(prov + '_provider.json', {'uuid': prov, **audit(SU, SU), 'person': {'uuid': pers}})
        got = self.collect()
        self.assertIn(Entry('users', (user,), 'creator', SU, L), got)
        self.assertIn(Entry('person', (pers,), 'creator', SU, L), got)
        self.assertIn(Entry('provider', (prov,), 'creator', SU, L), got)
        self.assertIn(Entry('provider', (prov,), 'changed_by', SU, L), got)

    def test_voided_records_and_relationship(self):
        enc, ordr, rel = uid('enc'), uid('ord'), uid('rel')
        self.write('p_patient.json', {'patient': {'uuid': PERSON, 'person': {'uuid': PERSON}},
            'voidedRecordsForDispenses': {'encounters': [{'uuid': enc, **audit()}],
                                          'drugOrders': [{'uuid': ordr, **audit()}]}})
        self.write(rel + '_relationship.json', {'uuid': rel, **audit()})
        got = self.collect()
        self.assertIn(Entry('encounter', (enc,), 'creator', SU, L), got)
        self.assertIn(Entry('orders', (ordr,), 'creator', SU, L), got)
        self.assertIn(Entry('relationship', (rel,), 'creator', SU, L), got)



class LayoutColumnsTest(unittest.TestCase):
    def test_layout_columns(self):
        cols = exports.layout_columns()
        for c in [('encounter', 'creator'), ('encounter', 'changed_by'), ('obs', 'creator'), ('patient', 'creator'),
                  ('person_address', 'changed_by'), ('encounter_provider', 'provider_id'), ('orders', 'orderer'),
                  ('medication_dispense', 'dispenser'), ('users', 'creator')]:
            self.assertIn(c, cols)
        self.assertNotIn(('obs', 'changed_by'), cols)
        self.assertNotIn(('obs', 'voided_by'), cols)
        self.assertNotIn(('concept', 'creator'), cols)

if __name__ == '__main__':
    unittest.main()
