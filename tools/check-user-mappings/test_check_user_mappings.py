#!/usr/bin/env python3
"""Tests for check_user_mappings.py. Every person here is made up."""
import csv
import json
import os
import tempfile
import unittest
from pathlib import Path

import check_user_mappings as c


def name(given, family, middle=None):
    return {'given': given, 'middle': middle, 'family': family, 'family2': None}


def rec(uuid='s1', person='p1', names=(), emails=(), gender='F', pids=(), username='u'):
    return {'uuid': uuid, 'person_uuid': person, 'names': list(names), 'emails': list(emails),
            'gender': gender, 'provider_ids': list(pids), 'username': username}


class ComparePartTest(unittest.TestCase):
    def t(self, a, b):
        return c.compare_part(c.norm_tokens(a), c.norm_tokens(b))

    def test_results(self):
        self.assertEqual(self.t('Marie-Carmèle', 'marie carmele'), 'same')
        self.assertEqual(self.t('Marie Carmele', 'Carmele'), 'partial')
        self.assertEqual(self.t('Fabiola', 'Fabiolla'), 'close')
        self.assertEqual(self.t('R.', 'Raynaldfake'), 'initial')
        self.assertEqual(self.t('Ray', 'Raynaldfake'), 'initial')
        self.assertEqual(self.t('Rosaline', 'Raynaldfake'), 'different')
        self.assertEqual(self.t('Jean Robert', 'Jean Claude'), 'different')
        self.assertIsNone(self.t('', 'Raynaldfake'))

    def test_html_entities_decoded(self):
        self.assertEqual(self.t('Ren&eacute;', 'René'), 'same')


class ClassifyTest(unittest.TestCase):
    def test_same_family_same_initial_is_mismatch(self):
        src = rec(names=[name('Rosaline', 'Jeanty')], gender='F')
        tgt = rec(uuid='t1', person='p2', names=[name('Raynaldfake', 'Jeanty')], gender='M')
        self.assertEqual(c.classify(src, tgt)[0], 'MISMATCH')

    def test_family_name_changed_is_check(self):
        src = rec(names=[name('Nadege', 'Pierre')])
        tgt = rec(uuid='t1', person='p2', names=[name('Nadege', 'Fleurimond')])
        self.assertEqual(c.classify(src, tgt), ('CHECK', ['names family-changed', 'email missing', 'phone missing',
                                                           'gender same', 'provider id missing']))
        src = rec(names=[name('Nadege Marie', 'Pierre')])
        self.assertEqual(c.classify(src, tgt)[0], 'CHECK')

    def test_given_changed_family_same_stays_mismatch(self):
        src = rec(names=[name('Nadege', 'Pierre')])
        tgt = rec(uuid='t1', person='p2', names=[name('Rosemene', 'Pierre')])
        self.assertEqual(c.classify(src, tgt)[0], 'MISMATCH')

    def test_same_names(self):
        src = rec(names=[name('Wilner', 'Dorvil')])
        tgt = rec(uuid='t1', person='p2', names=[name('wilner', 'DORVIL')])
        self.assertEqual(c.classify(src, tgt)[0], 'OK')

    def test_same_uuid_or_person_uuid_is_ok_whatever_the_names(self):
        self.assertEqual(c.classify(rec(names=[name('A', 'B')]), rec(person='p9', names=[name('C', 'D')]))[0], 'OK')
        self.assertEqual(c.classify(rec(names=[name('A', 'B')]), rec(uuid='t1', names=[name('C', 'D')]))[0], 'OK')

    def test_same_names_different_email_needs_check(self):
        src = rec(names=[name('Wilner', 'Dorvil')], emails=['wd@example.org'])
        tgt = rec(uuid='t1', person='p2', names=[name('Wilner', 'Dorvil')], emails=['other@example.org'])
        self.assertEqual(c.classify(src, tgt)[0], 'CHECK')

    def test_email_case_ignored(self):
        src = rec(names=[name('W', 'Dorvil')], emails=[' WD@Example.org'])
        tgt = rec(uuid='t1', person='p2', names=[name('Wilner', 'Dorvil')], emails=['wd@example.org'])
        self.assertEqual(c.classify(src, tgt)[0], 'LIKELY')

    def test_initial_without_email_needs_check(self):
        src = rec(names=[name('W.', 'Dorvil')])
        tgt = rec(uuid='t1', person='p2', names=[name('Wilner', 'Dorvil')])
        self.assertEqual(c.classify(src, tgt)[0], 'CHECK')

    def test_partial_and_typo_is_likely(self):
        src = rec(names=[name('Marie Carmele', 'Fleurimon')])
        tgt = rec(uuid='t1', person='p2', names=[name('Carmele', 'Fleurimond')])
        self.assertEqual(c.classify(src, tgt)[0], 'LIKELY')

    def test_swapped_given_and_family(self):
        src = rec(names=[name('Dorvil', 'Wilner')])
        tgt = rec(uuid='t1', person='p2', names=[name('Wilner', 'Dorvil')])
        self.assertEqual(c.classify(src, tgt)[0], 'OK')

    def test_any_name_pair_can_match(self):
        src = rec(names=[name('Nadege', 'Pierre'), name('Nadege', 'Louis')])
        tgt = rec(uuid='t1', person='p2', names=[name('Nadege', 'Louis')])
        self.assertEqual(c.classify(src, tgt)[0], 'OK')

    def test_no_names_falls_back_on_email(self):
        tgt = rec(uuid='t1', person='p2', emails=['a@example.org'])
        self.assertEqual(c.classify(rec(emails=['a@example.org']), tgt)[0], 'LIKELY')
        self.assertEqual(c.classify(rec(emails=['b@example.org']), tgt)[0], 'MISMATCH')
        self.assertEqual(c.classify(rec(), tgt)[0], 'UNKNOWN')

    def test_system_accounts(self):
        src = rec(names=[name('Super', 'User')], username='admin')
        tgt = rec(uuid='t1', person='p2', names=[name('Other', 'Person')], username='admin')
        self.assertEqual(c.classify(src, tgt)[0], 'SYSTEM')


class PhoneAndRoleTest(unittest.TestCase):
    def test_norm_phone(self):
        self.assertEqual(c.norm_phone('+509 3712-3456'), '37123456')
        self.assertEqual(c.norm_phone('00509 37 12 34 56'), '37123456')
        self.assertEqual(c.norm_phone('37123456'), '37123456')
        self.assertEqual(c.norm_phone('123'), '')
        self.assertEqual(c.norm_phone(None), '')

    def test_same_phone_turns_different_names_into_check(self):
        src = rec(names=[name('Rosaline', 'Jeanty')], gender='F')
        src['phones'] = ['+509 3712 3456']
        tgt = rec(uuid='t1', person='p2', names=[name('Raynaldfake', 'Jeanty')], gender='M')
        tgt['phones'] = ['37123456']
        self.assertEqual(c.classify(src, tgt)[0], 'CHECK')

    def test_different_phone_turns_same_names_into_check_not_mismatch(self):
        src = rec(names=[name('Wilner', 'Dorvil')])
        src['phones'] = ['37123456']
        tgt = rec(uuid='t1', person='p2', names=[name('Wilner', 'Dorvil')])
        tgt['phones'] = ['48765432']
        self.assertEqual(c.classify(src, tgt)[0], 'CHECK')

    def test_same_phone_upgrades_similar_names(self):
        src = rec(names=[name('Marie Carmele', 'Fleurimon')])
        src['phones'] = ['37123456']
        tgt = rec(uuid='t1', person='p2', names=[name('Carmele', 'Fleurimond')])
        tgt['phones'] = ['509-3712-3456']
        self.assertEqual(c.classify(src, tgt)[0], 'OK')

    def test_provider_role_reported_but_never_decides(self):
        src = rec(names=[name('Wilner', 'Dorvil')])
        src['role'] = 'Nurse'
        tgt = rec(uuid='t1', person='p2', names=[name('Wilner', 'Dorvil')])
        tgt['role'] = 'Data clerk'
        verdict, reasons = c.classify(src, tgt)
        self.assertEqual(verdict, 'OK')
        self.assertIn('provider role different', reasons)

    def test_load_target_phones_and_roles(self):
        with tempfile.NamedTemporaryFile('w', suffix='.tsv', delete=False, encoding='utf-8') as f:
            f.write('\n'.join([
                'U\ttu1\twdorvil\tNULL\t0\ttp1\tM',
                'P\ttpr1\tPRV1\tNULL\t0\ttp1\tM\trole-n',
                'A\ttp1\t' + c.TELEPHONE_ATTRIBUTE_TYPE + '\tTelephone Number\t3712 3456',
                'A\ttp1\tmobile-type\tNuméro de téléphone mobile\t4876 5432',
                'A\ttp1\tother-type\tMother\x27s Name\tSomeone',
                'R\trole-n\tNurse',
            ]) + '\n')
        try:
            users, providers, meta = c.load_target(f.name)
        finally:
            os.unlink(f.name)
        self.assertEqual(users['tu1']['phones'], ['3712 3456', '4876 5432'])
        self.assertEqual(providers['tpr1']['phones'], ['3712 3456', '4876 5432'])
        self.assertEqual(providers['tpr1']['role'], 'Nurse')
        self.assertIn('mobile-type', meta['phone_types'])
        self.assertNotIn('other-type', meta['phone_types'])
        src = c.source_record('provider', {'uuid': 's', 'identifier': 'X', 'providerRole': {'uuid': 'role-n'},
                                           'person': {'uuid': 'sp', 'attributes': [
                                               {'value': '37123456', 'attributeType': {'uuid': 'mobile-type'}},
                                               {'value': 'Someone', 'attributeType': {'uuid': 'other-type'}}]}},
                              meta)
        self.assertEqual((src['role'], src['phones']), ('Nurse', ['37123456']))


class LastLoginTest(unittest.TestCase):
    def test_parse_ts(self):
        self.assertEqual(c.fmt_ts('1797353403357'), '2026-12-15 16:50')   # epoch milliseconds
        self.assertEqual(c.fmt_ts('1797353403'), '2026-12-15 16:50')      # epoch seconds
        self.assertEqual(c.fmt_ts('2026-12-15T19:30:00Z'), '2026-12-15 19:30')
        self.assertEqual(c.fmt_ts('garbage'), '')
        self.assertEqual(c.fmt_ts(None), '')

    def test_reactivated_and_logged_in(self):
        merge = c.parse_ts('2026-12-10T02:18Z')
        after = {'uuid': 't1', 'last_login': '2026-12-15T19:30:00Z'}
        before = {'uuid': 't1', 'last_login': '2026-12-01T10:00:00Z'}
        col = 'reactivated_and_logged_in'
        self.assertEqual(c.merge_columns('user', after, merge, {'t1'})[col], 'yes')
        got = c.merge_columns('user', before, merge, {'t1'})
        self.assertEqual((got['target_retired_before_merge'], got['target_login_after_merge'], got[col]), ('yes', 'no', ''))
        self.assertEqual(c.merge_columns('user', after, merge, {'other'})[col], '')
        got = c.merge_columns('user', after, None, None)
        self.assertEqual((got['target_retired_before_merge'], got['target_login_after_merge'], got[col]), ('', '', ''))
        self.assertEqual(c.merge_columns('provider', after, merge, {'t1'}), {})

    def test_changed_since_merge(self):
        merge = c.parse_ts('2026-12-10T02:18Z')  # 2026-12-09 21:18 server time (UTC-5)
        by_admin = {'uuid': 't1', 'date_changed': '2026-12-12 09:00:00', 'changed_by': 'admin-uuid'}
        by_self = {'uuid': 't1', 'date_changed': '2026-12-12 09:00:00', 'changed_by': 't1'}
        just_before = {'uuid': 't1', 'date_changed': '2026-12-09 21:00:00', 'changed_by': 'admin-uuid'}
        col = 'target_changed_since_merge'
        self.assertEqual(c.merge_columns('user', by_admin, merge, None)[col],
                         'by another user 2026-12-12 09:00 (server time)')
        self.assertTrue(c.merge_columns('user', by_self, merge, None)[col].startswith('by itself'))
        self.assertEqual(c.merge_columns('user', just_before, merge, None)[col], '')
        during = {'uuid': 't1', 'date_changed': '2026-12-09 22:30:00', 'changed_by': 'admin-uuid'}
        self.assertTrue(c.merge_columns('user', during, merge, None)[col].startswith('by this merge'))
        later = {'uuid': 't1', 'date_changed': '2026-12-21 20:00:00', 'changed_by': 'admin-uuid'}
        self.assertTrue(c.merge_columns('user', later, merge, None, other_merge_times=[c.parse_ts('2026-12-21T23:54Z')])
                        [col].startswith('by a later merge'))
        self.assertEqual(c.merge_columns('user', {'uuid': 't1', 'force_password': 'true'}, merge, None)
                         ['target_force_password'], 'true')

    def test_site_encounters(self):
        merge = c.parse_ts('2026-12-10T02:18Z')  # merge day 2026-12-09 (server time); 12-10 is left out too
        enc = {'t1': [('site-a', '2026-11-01', 5), ('mire', '2026-11-02', 40), ('site-a', '2026-12-09', 900),
                      ('site-a', '2026-12-10', 800), ('site-b', '2026-12-11', 7), ('mire', '2026-12-12', 1)]}
        got = c.merge_columns('user', {'uuid': 't1'}, merge, None, {'site-a', 'site-b'}, enc)
        self.assertEqual([got[k] for k in ('target_site_encounters_before', 'target_other_encounters_before',
                                           'target_site_encounters_after', 'target_other_encounters_after')],
                         [5, 40, 7, 1])
        got = c.merge_columns('user', {'uuid': 't2'}, merge, None, {'site-a'}, enc)
        self.assertEqual(got['target_site_encounters_after'], 0)

    def test_site_location_set(self):
        locs = {'top': ('Hopital Saint Nicolas', None), 'ward': ('Ward', 'top'), 'bed': ('Bed 1', 'ward'),
                'other': ('Mirebalais', None)}
        self.assertEqual(c.site_location_set(locs, ['top']), {'top', 'ward', 'bed'})
        self.assertEqual(c.site_location_set(locs, ['hopital saint nicolas']), {'top', 'ward', 'bed'})
        with self.assertRaises(SystemExit):
            c.site_location_set(locs, ['nowhere'])

    def test_load_target_new_rows(self):
        with tempfile.NamedTemporaryFile('w', suffix='.tsv', delete=False, encoding='utf-8') as f:
            f.write('\n'.join([
                'U\ttu1\twdorvil\tNULL\t0\ttp1\tM\t2026-12-12 09:00:00\tadmin-uuid',
                'U\ttu2\tolder\tNULL\t0\ttp2\tF',                     # older 7-column form still loads
                'L\ttu1\tlastLoginTimestamp\t1797353403357',
                'L\ttu1\tforcePassword\ttrue',
                'O\tloc-1\tWard\tloc-0',
                'E\ttu1\tloc-1\t2026-12-11\t7',
            ]) + '\n')
        try:
            users, _, meta = c.load_target(f.name)
        finally:
            os.unlink(f.name)
        self.assertEqual((users['tu1']['changed_by'], users['tu1']['force_password']), ('admin-uuid', 'true'))
        self.assertIsNone(users['tu2']['date_changed'])
        self.assertEqual(meta['locations']['loc-1'], ('Ward', 'loc-0'))
        self.assertEqual(meta['encounters']['tu1'], [('loc-1', '2026-12-11', 7)])

    def test_new_accounts_since_merge(self):
        merge = c.parse_ts('2026-12-10T02:18Z')  # 2026-12-09 21:18 server time (UTC-5)
        other_merge = c.parse_ts('2026-12-21T23:54Z')
        src = {**rec(uuid='s1', names=[name('Rosaline', 'Jeanty')], username='rjeanty'), 'phones': ['37123456']}
        def user(uuid, username, names=(), created='2026-12-14 10:00:00', phones=(), email=None, retired='0'):
            return {'uuid': uuid, 'username': username, 'names': list(names), 'phones': list(phones),
                    'email': email, 'retired': retired, 'date_created': created, 'last_login': None}
        users = {u['uuid']: u for u in [
            user('t-mapped', 'rjeanty', [name('Raynaldfake', 'Jeanty')], created='2019-03-01 08:00:00'),
            user('n-name', 'rosaline.j', [name('Rosaline', 'Jeanty')]),                 # names same
            user('n-phone', 'rjhsn', [name('Rosa', 'Pierre')], phones=['+509 3712-3456']),  # phone same
            user('n-variant', 'rjeanty2'),                                               # no names: username only
            user('n-other', 'rjeanty3', [name('Wilner', 'Dorvil')]),                     # username but other names
            user('n-before', 'rosaline', [name('Rosaline', 'Jeanty')], created='2026-12-09 20:00:00'),
            user('n-merged', 'rjeanty-sspe', [name('Rosaline', 'Jeanty')], created='2026-12-21 19:10:00'),
            user('s1', 'rjeanty-imported', [name('Rosaline', 'Jeanty')]),               # the source uuid itself
            user('imported', 'rosaline2', [name('Rosaline', 'Jeanty')]),               # imported by the merge
        ]}
        enc = {'n-name': [('site-a', '2026-12-15', 4), ('mire', '2026-12-16', 2), ('site-a', '2026-12-01', 99)]}
        text = c.new_accounts_since_merge(src, users, merge, {'imported'}, [other_merge], {'site-a'}, enc)
        got = {g.split(' ')[0]: g for g in text.split(' | ')}
        self.assertEqual(list(got)[-1], 'rjeanty-sspe')  # oldest first
        self.assertEqual(set(got), {'rosaline.j', 'rjhsn', 'rjeanty2', 'rjeanty-sspe'})
        self.assertIn('names same', got['rosaline.j'])
        self.assertIn('encounters 6 (4 at the site)', got['rosaline.j'])
        self.assertIn('phone same', got['rjhsn'])
        self.assertIn('username variant', got['rjeanty2'])
        self.assertIn('created during another merge', got['rjeanty-sspe'])
        self.assertEqual(c.new_accounts_since_merge(src, users, None), '')

    def test_load_target_date_created(self):
        with tempfile.NamedTemporaryFile('w', suffix='.tsv', delete=False, encoding='utf-8') as f:
            f.write('U\ttu1\twdorvil\tNULL\t0\ttp1\tM\tNULL\tNULL\t2026-12-14 10:00:00\n')
        try:
            users, _, _ = c.load_target(f.name)
        finally:
            os.unlink(f.name)
        self.assertEqual(users['tu1']['date_created'], '2026-12-14 10:00:00')
        self.assertIsNone(users['tu1']['date_changed'])

    def test_load_other_mappings(self):
        with tempfile.NamedTemporaryFile('w', suffix='.csv', delete=False, encoding='utf-8') as f:
            f.write('s9 rjeanty,t-shared\ns8 UnknownProvider,t-unknown\n')
        try:
            got = c.load_other_mappings([f'sspe={f.name}'], 'user')
            with self.assertRaises(SystemExit):
                c.load_other_mappings([f.name], 'user')
        finally:
            os.unlink(f.name)
        self.assertEqual(got, {'t-shared': ['sspe: rjeanty']})

    def test_load_target_last_login(self):
        with tempfile.NamedTemporaryFile('w', suffix='.tsv', delete=False, encoding='utf-8') as f:
            f.write('\n'.join(['U\ttu1\twdorvil\tNULL\t0\ttp1\tM', 'P\ttpr1\tPRV1\tNULL\t0\ttp1\tM\tNULL',
                                'L\ttu1\t1797353403357']) + '\n')
        try:
            users, providers, _ = c.load_target(f.name)
        finally:
            os.unlink(f.name)
        self.assertEqual(users['tu1']['last_login'], '1797353403357')
        self.assertEqual(providers['tpr1']['last_login'], '1797353403357')

class LoadTargetTest(unittest.TestCase):
    def test_bad_line_exits(self):
        with tempfile.NamedTemporaryFile('w', suffix='.tsv', delete=False) as f:
            f.write('{"kind": "user"}\n')
        try:
            with self.assertRaises(SystemExit):
                c.load_target(f.name)
        finally:
            os.unlink(f.name)

    def test_unbatch(self):
        self.assertIsNone(c._unbatch('NULL'))
        self.assertEqual(c._unbatch('a\\tb\\\\c\\nd'), 'a\tb\\c\nd')


class EndToEndTest(unittest.TestCase):
    def test_run(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            mte = d / 'exports' / 'mapped_to_existing'
            mte.mkdir(parents=True)
            (d / 'exports' / 'successful').mkdir()

            def user_json(uuid, given, family, gender, email=None):
                return {'uuid': uuid, 'username': 'x', 'email': email,
                        'person': {'uuid': uuid + '-p', 'gender': gender,
                                   'names': [{'givenName': given, 'familyName': family}]}}
            (mte / 'su1_user.json').write_text(json.dumps(user_json('su1', 'Rosaline', 'Jeanty', 'F')))
            (mte / 'su2_user.json').write_text(json.dumps(user_json('su2', 'Wilner', 'Dorvil', 'M')))
            # a stale copy elsewhere must not win over mapped_to_existing
            (d / 'exports' / 'successful' / 'su2_user.json').write_text(
                json.dumps(user_json('su2', 'Someone', 'Else', 'F')))
            (mte / 'sp1_provider.json').write_text(json.dumps(
                {'uuid': 'sp1', 'identifier': 'PRV1',
                 'person': {'uuid': 'su2-p', 'gender': 'M', 'names': [{'givenName': 'Wilner', 'familyName': 'Dorvil'}]}}))

            (d / 'user_mappings.csv').write_text(
                'su1 rjeanty,tu1\nsu2 wdorvil,tu2\nsu3 gone,tu3\nsu4 x,tu-missing\n')
            (d / 'provider_mappings.csv').write_text(
                'sp1 wdorvil,tp1\nunknown-uuid UnknownProvider,unknown-uuid\n')
            (mte / 'su4_user.json').write_text(json.dumps(user_json('su4', 'A', 'B', 'F')))

            # mysql -N -B output of target-users.sql
            target = '\n'.join([
                'U\ttu1\trjeanty\tNULL\t0\ttu1-p\tM',
                'U\ttu2\twdorvil\tNULL\t0\ttu2-p\tM',
                'P\ttp1\tPRV9\tNULL\t0\ttu2-p\tM\tNULL',
                'N\ttu1-p\tRaynaldfake\tNULL\tJeanty\tNULL',
                'N\ttu2-p\tWilner\\tX\tNULL\tDorvil\tNULL',  # escaped tab inside a value
                'N\ttu2-p\tWilner\tNULL\tDorvil\tNULL',
                'L\ttu1\t2026-12-15T19:30:00Z',
            ]) + '\n'
            (d / 'target.tsv').write_text(target)

            (d / 'retired.csv').write_text('target_uuid,target_username,retire_reason\ntu1,rjeanty,left\n')
            out = d / 'review.csv'
            c.main(['--site', 'test', '--user-mappings', str(d / 'user_mappings.csv'),
                    '--provider-mappings', str(d / 'provider_mappings.csv'),
                    '--exports', str(d / 'exports'), '--target', str(d / 'target.tsv'), '--out', str(out),
                    '--merge-time', '2026-12-10T02:18Z', '--retired-log', str(d / 'retired.csv')])

            self.assertEqual(os.stat(out).st_mode & 0o777, 0o600)
            with open(out, encoding='utf-8') as f:
                rows = list(csv.DictReader(f))
            got = {(r['kind'], r['source_uuid']): r['verdict'] for r in rows}
            self.assertEqual(got, {
                ('user', 'su1'): 'MISMATCH',
                ('user', 'su2'): 'OK',
                ('user', 'su3'): 'NO_SOURCE_FILE',
                ('user', 'su4'): 'NO_TARGET',
                ('provider', 'sp1'): 'OK',
                ('provider', 'unknown-uuid'): 'SYSTEM',
            })
            self.assertEqual(rows[0]['verdict'], 'MISMATCH')  # most severe first
            su2 = next(r for r in rows if r['source_uuid'] == 'su2')
            self.assertIn('mapped_to_existing', su2['source_file'])
            su1 = next(r for r in rows if r['source_uuid'] == 'su1')
            self.assertEqual((su1['target_last_login'], su1['reactivated_and_logged_in']), ('2026-12-15 19:30', 'yes'))
            self.assertEqual((su2['target_retired_before_merge'], su2['reactivated_and_logged_in']), ('no', ''))


class ExportRecordsTest(unittest.TestCase):
    """site_export_records: the export entries fix-user-mappings would collect for the site user and every site
    provider of the same person (its own exports module does the walk)."""
    T = '2026-03-01T15:00:00.000+0000'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = self.d = Path(self.tmp.name)
        mte = d / 'exports' / 'mapped_to_existing'
        mte.mkdir(parents=True)
        for user, given, family in (('su1', 'Rosaline', 'Jeanty'), ('su2', 'Wilner', 'Dorvil')):
            (mte / f'{user}_user.json').write_text(json.dumps(
                {'uuid': user, 'username': 'x', 'person': {'uuid': user + '-p', 'gender': 'F',
                                                           'names': [{'givenName': given, 'familyName': family}]}}))
        # su2's person has a provider; another person's provider too
        (mte / 'sp1_provider.json').write_text(json.dumps({'uuid': 'sp1', 'person': {'uuid': 'su2-p'}}))
        (mte / 'sp9_provider.json').write_text(json.dumps({'uuid': 'sp9', 'person': {'uuid': 'other-p'}}))
        ref = lambda u: {'uuid': u}  # noqa: E731
        # su1 created the patient and an encounter; sp1 (su2's person) is that encounter's provider, entered by
        # someone else; sp9 (another person) is on it too
        (d / 'exports' / 'p1_patient.json').write_text(json.dumps({
            'patient': {'uuid': 'pt1', 'creator': ref('su1'), 'dateCreated': self.T, 'person': {'uuid': 'pt1'}},
            'encounters': [{'uuid': 'e1', 'creator': ref('su1'), 'dateCreated': self.T, 'obs': [],
                            'encounterProviders': [
                                {'provider': ref('sp1'), 'encounterRole': ref('r1'), 'creator': ref('other'),
                                 'dateCreated': self.T},
                                {'provider': ref('sp9'), 'encounterRole': ref('r1'), 'creator': ref('other'),
                                 'dateCreated': self.T}]}]}))
        (d / 'user_mappings.csv').write_text('su1 rjeanty,tu1\nsu2 wdorvil,tu2\nsu3 nobody,tu3\n')
        (d / 'provider_mappings.csv').write_text(
            'sp1 wdorvil,tp1\nsp9 other,tp9\nunknown-uuid UnknownProvider,unknown-uuid\n')
        (d / 'target.tsv').write_text('U\ttu1\trjeanty\tNULL\t0\ttu1-p\tM\nU\ttu2\twdorvil\tNULL\t0\ttu2-p\tM\n'
                                      'N\ttu1-p\tRaynaldfake\tNULL\tJeanty\tNULL\n')

    def run_main(self, provider_mappings=True):
        import contextlib
        import io
        out = self.d / 'review.csv'
        if out.exists():
            out.unlink()
        argv = ['--site', 'test', '--user-mappings', str(self.d / 'user_mappings.csv'), '--exports',
                str(self.d / 'exports'), '--target', str(self.d / 'target.tsv'), '--out', str(out)]
        if provider_mappings:
            argv += ['--provider-mappings', str(self.d / 'provider_mappings.csv')]
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            c.main(argv)
        self.stdout = buf.getvalue()
        with open(out, encoding='utf-8') as f:
            return {(r['kind'], r['source_uuid']): r['site_export_records'] for r in csv.DictReader(f)}

    def test_user_with_records_one_without_and_a_provider_of_the_same_person(self):
        got = self.run_main()
        # su1: the patient and the encounter it created; su2: nothing of its own, but its person's provider sp1 is on
        # the encounter (sp9 is another person's: not counted); su3: no export file, nothing found
        self.assertEqual(got[('user', 'su1')], '2')
        self.assertEqual(got[('user', 'su2')], '1')
        self.assertEqual(got[('user', 'su3')], '0')
        self.assertEqual({v for (kind, _), v in got.items() if kind == 'provider'}, {''})   # users only
        self.assertIn('no export records (nothing to move; no fix needed unless reactivated), users by verdict: '
                      'NO_SOURCE_FILE 1', self.stdout)
        for word in ('rjeanty', 'Rosaline', 'wdorvil', 'Wilner'):
            self.assertNotIn(word, self.stdout)

    def test_without_provider_mappings_the_user_alone(self):
        got = self.run_main(provider_mappings=False)
        self.assertEqual((got[('user', 'su1')], got[('user', 'su2')]), ('2', '0'))

    def test_counts_match_the_fix_tools_row_entries(self):
        """The same number fix-user-mappings' moves would load for a row of su2 with provider set {sp1}."""
        from zoneinfo import ZoneInfo
        ex = c.fix_exports()
        tz = ZoneInfo('America/New_York')
        entries = ex.collect_entries([self.d / 'exports'], {'su1', 'su2'}, {'sp1', 'sp9'}, tz)
        counts = c.export_record_counts([self.d / 'exports'], {'su1': 'su1-p', 'su2': 'su2-p'},
                                        {'sp1': 'su2-p', 'sp9': 'other-p'}, tz)
        self.assertEqual(counts['su2'], len(ex.pick_entries(entries, {'su2'}, {'sp1'})))
        self.assertEqual(counts['su1'], len(ex.pick_entries(entries, {'su1'}, set())))
        self.assertEqual(c.FIX_EXPORTS.parent.name, 'fix-user-mappings')

    def test_upper_case_uuids_in_the_mapping_files(self):
        """Mapping files are read case-insensitively for the count, as fix-user-mappings reads them."""
        (self.d / 'user_mappings.csv').write_text('su1 rjeanty,tu1\nSU2 wdorvil,tu2\n')
        (self.d / 'provider_mappings.csv').write_text('SP1 wdorvil,tp1\n')
        mte = self.d / 'exports' / 'mapped_to_existing'
        (mte / 'SU2_user.json').write_text((mte / 'su2_user.json').read_text().replace('"su2-p"', '"SU2-P"'))
        (mte / 'SP1_provider.json').write_text((mte / 'sp1_provider.json').read_text())
        self.assertEqual(self.run_main()[('user', 'SU2')], '1')

    def test_missing_fix_tool_exits_with_a_message(self):
        from unittest import mock
        with mock.patch.object(c, 'FIX_EXPORTS', self.d / 'nowhere' / 'exports.py'):
            with self.assertRaises(SystemExit) as e:
                c.fix_exports()
        self.assertIn('fix-user-mappings', str(e.exception.code))

    def test_bad_server_timezone(self):
        with self.assertRaises(SystemExit), contextlib_quiet():
            c.main(['--site', 'test', '--user-mappings', str(self.d / 'user_mappings.csv'), '--exports',
                    str(self.d / 'exports'), '--target', str(self.d / 'target.tsv'), '--out',
                    str(self.d / 'r.csv'), '--server-timezone', 'Nowhere/Here'])


def contextlib_quiet():
    import contextlib
    import io
    return contextlib.redirect_stderr(io.StringIO())


class RebuildMappingsTest(unittest.TestCase):
    def test_rebuild(self):
        import rebuild_mappings as rb
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            mte = d / 'mapped_to_existing'
            mte.mkdir()

            def user(uuid, username, person):
                (mte / f'{uuid}_user.json').write_text(json.dumps(
                    {'uuid': uuid, 'username': username, 'person': {'uuid': person}}))

            def provider(uuid, person):
                (mte / f'{uuid}_provider.json').write_text(json.dumps(
                    {'uuid': uuid, 'identifier': 'X', 'person': {'uuid': person}}))
            user('su1', 'RJeanty ', 'sp1')   # case and trailing space ignored, like MySQL
            user('su2', 'nobody', 'sp2')
            user('su3', 'wdorvil', 'sp3')
            provider('spr1', 'sp1')
            provider('spr2', 'sp2')          # its user was not rebuilt
            provider('spr3', 'sp3')          # target user has two providers
            (d / 't.tsv').write_text('\n'.join([
                'U\ttu1\trjeanty\tNULL\t0\ttp1\tM',
                'U\ttu3\twdorvil\tNULL\t0\ttp3\tM',
                'P\ttpr1\tA\tNULL\t0\ttp1\tM\tNULL',
                'P\ttpr3a\tB\tNULL\t0\ttp3\tM\tNULL',
                'P\ttpr3b\tC\tNULL\t0\ttp3\tM\tNULL',
            ]) + '\n')
            rb.main(['--mapped-dir', str(mte), '--target', str(d / 't.tsv'), '--out-dir', str(d / 'out')])

            self.assertEqual(c.load_mapping_file(d / 'out' / 'user_mappings.csv'),
                             [('su1', 'RJeanty', 'tu1'), ('su3', 'wdorvil', 'tu3')])
            self.assertEqual(c.load_mapping_file(d / 'out' / 'provider_mappings.csv'),
                             [('spr1', 'RJeanty', 'tpr1')])
            with open(d / 'out' / 'rebuild-problems.csv', encoding='utf-8') as f:
                problems = {(r['kind'], r['source_uuid']): r['problem'] for r in csv.DictReader(f)}
            self.assertEqual(problems, {
                ('user', 'su2'): 'no target user with this username',
                ('provider', 'spr2'): 'its person has no rebuilt user mapping',
                ('provider', 'spr3'): 'target user has 2 providers',
            })
            self.assertEqual(os.stat(d / 'out' / 'user_mappings.csv').st_mode & 0o777, 0o600)


if __name__ == '__main__':
    unittest.main()
