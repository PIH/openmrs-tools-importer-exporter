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
        self.assertEqual(self.t('R.', 'Raymond'), 'initial')
        self.assertEqual(self.t('Ray', 'Raymond'), 'initial')
        self.assertEqual(self.t('Rosaline', 'Raymond'), 'different')
        self.assertEqual(self.t('Jean Robert', 'Jean Claude'), 'different')
        self.assertIsNone(self.t('', 'Raymond'))

    def test_html_entities_decoded(self):
        self.assertEqual(self.t('Ren&eacute;', 'René'), 'same')


class ClassifyTest(unittest.TestCase):
    def test_same_family_same_initial_is_mismatch(self):
        src = rec(names=[name('Rosaline', 'Jeanty')], gender='F')
        tgt = rec(uuid='t1', person='p2', names=[name('Raymond', 'Jeanty')], gender='M')
        self.assertEqual(c.classify(src, tgt)[0], 'MISMATCH')

    def test_family_name_changed_is_check(self):
        src = rec(names=[name('Nadege', 'Pierre')])
        tgt = rec(uuid='t1', person='p2', names=[name('Nadege', 'Fleurimond')])
        self.assertEqual(c.classify(src, tgt), ('CHECK', ['names family-changed', 'email missing',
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
                'P\ttp1\tPRV9\tNULL\t0\ttu2-p\tM',
                'N\ttu1-p\tRaymond\tNULL\tJeanty\tNULL',
                'N\ttu2-p\tWilner\\tX\tNULL\tDorvil\tNULL',  # escaped tab inside a value
                'N\ttu2-p\tWilner\tNULL\tDorvil\tNULL',
            ]) + '\n'
            (d / 'target.tsv').write_text(target)

            out = d / 'review.csv'
            c.main(['--site', 'test', '--user-mappings', str(d / 'user_mappings.csv'),
                    '--provider-mappings', str(d / 'provider_mappings.csv'),
                    '--exports', str(d / 'exports'), '--target', str(d / 'target.tsv'), '--out', str(out)])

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
                'P\ttpr1\tA\tNULL\t0\ttp1\tM',
                'P\ttpr3a\tB\tNULL\t0\ttp3\tM',
                'P\ttpr3b\tC\tNULL\t0\ttp3\tM',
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
