"""Integration tests against a throwaway MySQL 5.6 (run with tests/run-integration.sh).

FIX_TEST_MYSQL is a mysql command ending in the database name, e.g.
  docker exec -i hai1309-test-mysql env MYSQL_PWD=pw-9f3k mysql -uroot fixum_test
setUp recreates that database through the same command minus its last word (no database selected).
"""
import json
import os
import shlex
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent / 'tests'))

import actions
import checks
import db
import exports
import fake_site
import inputs
import passwords

COMMAND = os.environ.get('FIX_TEST_MYSQL', '')
REACTIVATED = ("%s rjeanty: case 2 but the ZL Central account was reactivated by the %s merge, which copied that "
               "person's password; mark manual")


def admin_command(command: str) -> str:
    """The command without its trailing database name: lets us drop and create that database."""
    return ' '.join(shlex.quote(w) for w in shlex.split(command)[:-1])


@unittest.skipUnless(COMMAND, 'set FIX_TEST_MYSQL to run the integration tests (tests/run-integration.sh)')
class IntegrationBase(unittest.TestCase):
    def setUp(self):
        self.database = shlex.split(COMMAND)[-1]
        db.Mysql(admin_command(COMMAND)).run(
            'drop database if exists %s; create database %s character set utf8;' % (self.database, self.database))
        self.db = db.Mysql(COMMAND)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.site = fake_site.build(Path(self.tmp.name))
        self.db.run((Path(__file__).parent / 'tests' / 'schema.sql').read_text())
        self.db.run(self.site.seed_sql)


class DbTest(IntegrationBase):
    def test_discover_schema(self):
        s = db.discover_schema(self.db)
        self.assertIn(('encounter', 'creator'), s.user_columns)
        self.assertIn(('encounter_provider', 'provider_id'), s.provider_columns)
        self.assertIn(('orders', 'orderer'), s.provider_columns)
        self.assertIn(('medication_dispense', 'dispenser'), s.provider_columns)
        self.assertEqual(s.date_pairs[('obs', 'voided_by')], 'date_voided')
        self.assertEqual(s.date_pairs[('encounter', 'changed_by')], 'date_changed')
        self.assertEqual(s.date_pairs[('concept', 'retired_by')], 'date_retired')
        self.assertNotIn(('obs', 'changed_by'), s.date_pairs)
        self.assertNotIn(('users', 'person_id'), s.user_columns)
        self.assertIn('encounter', s.has_date_created)
        self.assertEqual(s.database, self.database)
        self.assertEqual(s.primary_keys['user_property'], ['user_id', 'property'])
        self.assertEqual(s.primary_keys['obs'], ['obs_id'])
        self.assertIn('users', s.uuid_tables)
        self.assertNotIn('user_role', s.uuid_tables)

    def test_unkeyed_audit_columns(self):
        self.db.run('create table mod_thing (id int primary key, creator int not null, '
                    'date_created datetime not null, changed_by int null) engine=InnoDB;')
        s = db.discover_schema(self.db)
        self.assertEqual(s.unkeyed_audit_columns, [('mod_thing', 'changed_by'), ('mod_thing', 'creator')])
        self.assertNotIn(('mod_thing', 'creator'), s.user_columns)

    def test_error_hides_values(self):
        with self.assertRaises(db.MysqlError) as cm:
            self.db.run("insert into users (system_id, username, creator, date_created, person_id, uuid) "
                        "values ('secretname', 'rjeanty', 1, now(), 1, 'u-dup');")
        self.assertIn('Duplicate entry', cm.exception.message)
        self.assertNotIn('rjeanty', cm.exception.message)

    def test_seed_matches_export_dates(self):
        """Each uuid-keyed creator entry of the site user matches a seeded row (also the July, UTC-4 visit)."""
        st = inputs.load_settings(self.site.settings_path)
        fs = fake_site.FakeSite
        entries = exports.collect_entries(st.sites['cange'].exports, {fs.site_user_uuid}, set(), st.server_timezone)
        checked = 0
        for e in entries:
            if e.column != 'creator' or len(e.key) != 1 or e.table in ('users', 'patient'):
                continue
            n = self.db.run("select 'n', count(*) from %s where uuid = '%s' and creator = %d and date_created = '%s';"
                            % (e.table, e.key[0], fs.central_user_id, e.date))[0][1]
            self.assertEqual(n, '1', (e.table, e.key, e.date))
            checked += 1
        self.assertGreaterEqual(checked, 6)
        self.assertIn(fake_site.LOCAL_JULY, [e.date for e in entries])

    def test_mysql_error(self):
        with self.assertRaises(db.MysqlError) as cm:
            self.db.run('select * from no_such_table;')
        self.assertIn('1146', cm.exception.message)

    def test_rows_and_tagged(self):
        rows = self.db.run("select 'a', system_id, date_changed from users order by user_id;")
        self.assertEqual(db.tagged(rows, 'a')[0], ['admin', None])

    def test_escapes_and_empty_string(self):
        rows = self.db.run("select 'x\\ty\\\\z', null, ''; select '';")
        self.assertEqual(rows, [['x\ty\\z', None, ''], ['']])


class ChecksTest(IntegrationBase):
    def load(self):
        st = inputs.load_settings(self.site.settings_path)
        rows = [r for s in st.sites.values() for r in inputs.load_rows(s)]
        return st, inputs.build_groups(rows, st)

    def problems(self, site=None):
        st, groups = self.load()
        return checks.db_problems(groups, st, self.db, site=site)

    def create_new_account(self, uuid, person_uuid, provider_uuid, username, person_id=50, user_id=50):
        """An account (with its person and provider) as an earlier --apply would have created it."""
        self.db.run(
            "insert into person (person_id, gender, creator, date_created, uuid) values (%d, 'F', 1, now(), '%s');"
            "insert into users (user_id, system_id, username, password, salt, creator, date_created, person_id, uuid) "
            "values (%d, '%d-1', '%s', 'x', 'x', 1, now(), %d, '%s');"
            "insert into provider (provider_id, person_id, identifier, provider_role_id, creator, date_created, uuid) "
            "values (%d, %d, '%s', 1, 1, now(), '%s');"
            % (person_id, person_uuid, user_id, user_id, username, person_id, uuid, user_id, person_id,
               username, provider_uuid))

    def test_checks_pass_on_fake_site(self):
        self.assertEqual(self.problems(), [])
        st, groups = self.load()
        states, max_id = checks.load_state(groups, st, self.db)
        s = states[self.site.site_user_uuid]
        self.assertEqual((s.central_user_id, s.central_provider_id, s.central_person_id), (3, 1, 3))
        self.assertTrue(s.logged_in_since_merge)
        self.assertFalse(s.retired_before_merge)
        self.assertIsNone(s.existing_new_account_id)
        self.assertFalse(s.swap_done)
        self.assertEqual(s.x_username, 'rjeanty')
        self.assertIsNone(s.reuse_user_id)
        self.assertEqual(max_id, 4)

    def test_later_site_first_fails(self):
        fake_site.add_hsn(self.site)
        self.assertEqual(self.problems(), [])
        self.assertEqual(self.problems('cange'), [])
        self.assertEqual(self.problems('hsn'), ['hsn rjeanty: run cange first'])
        self.create_new_account(self.site.site_user_uuid, self.site.site_person_uuid,
                                self.site.site_provider_uuid, 'rjeanty-new')
        self.assertEqual(self.problems('hsn'), [])

    def test_case2_needs_later_site_inputs(self):
        fake_site.add_hsn(self.site)
        self.assertEqual(self.problems(), [])
        ini = self.site.settings_path
        ini.write_text(ini.read_text().replace('user_mappings = hsn_user_mappings.csv\n', ''))
        self.assertEqual(self.problems(), ['cange rjeanty: case 2 needs user_mappings, provider_mappings and '
                                           'exports for later site hsn'])

    def test_two_unlinked_groups_same_central_account(self):
        fake_site.add_hsn(self.site, same_person=False)
        self.create_new_account(self.site.hsn_user_uuid, self.site.hsn_person_uuid,
                                self.site.hsn_provider_uuid, 'rjeanty-hsn')
        st, groups = self.load()
        self.assertEqual(len(groups), 2)
        states, _ = checks.load_state(groups, st, self.db)
        cange, hsn = states[self.site.site_user_uuid], states[self.site.hsn_user_uuid]
        self.assertIsNone(cange.existing_new_account_id)
        self.assertEqual(hsn.existing_new_account_id, 50)
        self.assertTrue(cange.logged_in_since_merge)
        self.assertFalse(hsn.logged_in_since_merge)   # last login 2026-11-05, HSN merge 2026-12-10
        self.assertEqual(cange.central_user_id, hsn.central_user_id)

    def test_username_taken_case_insensitive(self):
        self.site.csv_path.write_text(self.site.csv_path.read_text().replace(
            'rjeanty,2,,,', 'rjeanty,1,RJeanty-hsn,,'))
        self.assertEqual(self.problems(), [])
        self.db.run("insert into users (system_id, username, creator, date_created, person_id, uuid) "
                    "values ('9-1', 'rjeanty-hsn', 1, now(), 1, 'other-uuid');")
        self.assertEqual(self.problems(), ['cange rjeanty: new_username is already taken on the target'])

    def test_bad_characters_reported(self):
        self.site.csv_path.write_text(self.site.csv_path.read_text().replace(
            'rjeanty,2,,,', "rjeanty,1,x'y,,"))
        self.assertEqual(self.problems(), ['cange rjeanty: new_username has unexpected characters'])

    def test_central_provider_other_person(self):
        self.db.run("update provider set person_id = 4 where provider_id = 1;")
        self.assertEqual(self.problems(), ['cange rjeanty: ZL Central provider belongs to another person than the user'])

    def test_site_person_already_on_target(self):
        self.db.run("update person set uuid = '%s' where person_id = 4;" % self.site.site_person_uuid)
        self.assertEqual(self.problems(), ['cange rjeanty: site_person_uuid already exists on the target'])

    def test_site_user_uuid_on_other_person_is_a_collision(self):
        self.db.run("insert into users (system_id, username, creator, date_created, person_id, uuid) "
                    "values ('9-1', 'someone', 1, now(), 1, '%s');" % self.site.site_user_uuid)
        self.assertEqual(self.problems(), ['cange rjeanty: site_user_uuid already exists on the target'])
        st, groups = self.load()
        states, _ = checks.load_state(groups, st, self.db)
        self.assertIsNone(states[self.site.site_user_uuid].existing_new_account_id)

    def test_case2_without_login(self):
        self.db.run("delete from user_property where property = 'lastLoginTimestamp';")
        self.assertEqual(self.problems(),
                         ['cange rjeanty: case 2 but the ZL Central account has not logged in since the merge'])

    def test_case2_rerun_after_swap(self):
        self.db.run("update users set username = 'rjeanty-central' where user_id = 3;")
        self.create_new_account(self.site.site_user_uuid, self.site.site_person_uuid,
                                self.site.site_provider_uuid, 'rjeanty')
        self.assertEqual(self.problems(), [])
        st, groups = self.load()
        s = checks.load_state(groups, st, self.db)[0][self.site.site_user_uuid]
        self.assertTrue(s.swap_done)
        self.assertEqual(s.existing_new_account_id, 50)
        self.assertEqual(s.x_username, 'rjeanty-central')

    def test_case2_central_account_wiped(self):
        self.db.run("update users set password = NULL where user_id = 3;")
        problem = ['cange rjeanty: case 2 but the ZL Central account has no password (already wiped?); fix by hand '
                   'or mark manual']
        self.assertEqual(self.problems(), problem)
        self.db.run("update users set password = 'x', salt = NULL where user_id = 3;")
        self.assertEqual(self.problems(), problem)
        # after the swap X has no password by design: no problem on a rerun
        self.db.run("update users set username = 'rjeanty-central', salt = NULL, password = NULL where user_id = 3;")
        self.create_new_account(self.site.site_user_uuid, self.site.site_person_uuid,
                                self.site.site_provider_uuid, 'rjeanty')
        self.assertEqual(self.problems(), [])

    def test_case2_central_name_taken(self):
        self.db.run("insert into users (system_id, username, creator, date_created, person_id, uuid) "
                    "values ('9-1', 'RJeanty-Central', 1, now(), 1, 'other-uuid');")
        self.assertEqual(self.problems(), ['cange rjeanty: the -central username is already taken on the target'])

    def test_reuse_missing(self):
        self.site.csv_path.write_text(self.site.csv_path.read_text().replace(
            'rjeanty,2,,,', 'rjeanty,1,,%s,' % fake_site.uid('no-such-account')))
        self.assertEqual(self.problems(), ['cange rjeanty: reuse_account_uuid not found on the target'])

    def test_reuse_username_not_similar(self):
        # the reused account (wdorvil) does not look like the row's login (rjeanty): probably the wrong uuid
        self.site.csv_path.write_text(self.site.csv_path.read_text().replace(
            'rjeanty,2,,,', 'rjeanty,1,,%s,' % self.site.wilner_uuid))
        self.assertEqual(len(self.problems()), 1)
        self.assertIn("reuse_account_uuid's username does not look like", self.problems()[0])

    def test_reuse_state(self):
        self.db.run("update users set username = 'rjeanty2' where user_id = 4;")  # a login like the row's
        self.site.csv_path.write_text(self.site.csv_path.read_text().replace(
            'rjeanty,2,,,', 'rjeanty,1,,%s,' % self.site.wilner_uuid))
        self.assertEqual(self.problems(), [])
        st, groups = self.load()
        s = checks.load_state(groups, st, self.db)[0][self.site.site_user_uuid]
        self.assertEqual(s.reuse_user_id, 4)
        self.assertIsNone(s.reuse_provider_id)

    def test_retired_log_missing_or_malformed(self):
        ini = self.site.settings_path
        ini.write_text(ini.read_text().replace('[cange]\nretired_log = none\n', '[cange]\nretired_log = retired.csv\n'))
        self.assertEqual(self.problems(), ['cange: retired_log not found'])
        (ini.parent / 'retired.csv').write_text('uuid,name\n')
        self.assertEqual(self.problems(), ['cange: retired_log has no target_uuid column'])
        (ini.parent / 'retired.csv').write_text('target_uuid,target_username,retire_reason\n%s,x,y\n'
                                                % self.site.central_user_uuid)
        self.assertEqual(self.problems(), [])
        st, groups = self.load()
        self.assertTrue(checks.load_state(groups, st, self.db)[0][self.site.site_user_uuid].retired_before_merge)

    def test_case2_reactivated_by_another_site_is_refused(self):
        """Case 2: X in the retired log of another site (here SSPE, with no row for it): that merge copied its own
        site person's password onto X, so the row is refused (mark manual), and X does not count as retired before
        the Cange merge. A case 1 group looks at its own sites' logs only and is not refused."""
        self.db.run(fake_site.add_sspe(self.site))
        ini = self.site.settings_path
        ini.write_text(ini.read_text().replace('[sspe]\nretired_log = none\n', '[sspe]\nretired_log = retired-sspe.csv\n'))
        (ini.parent / 'retired-sspe.csv').write_text('target_uuid,target_username,retire_reason\n%s,x,y\n'
                                                     % self.site.central_user_uuid)
        self.assertEqual(self.problems(), [REACTIVATED % ('cange', 'sspe')])
        self.assertEqual(self.problems('sspe'), [])
        st, groups = self.load()
        self.assertFalse(checks.load_state(groups, st, self.db)[0][self.site.site_user_uuid].retired_before_merge)
        self.site.csv_path.write_text(self.site.csv_path.read_text().replace('rjeanty,2,,,', 'rjeanty,1,rj-c,,'))
        self.assertEqual(self.problems(), [])
        st, groups = self.load()
        self.assertFalse(checks.load_state(groups, st, self.db)[0][self.site.site_user_uuid].retired_before_merge)

    def test_retired_in_later_site_log(self):
        """X in HSN's log: fine for Cange and HSN rows of one person (HSN copied that same person's password; the
        swap retires X), refused for a Cange row of another person (unlinked HSN row)."""
        fake_site.add_hsn(self.site)
        ini = self.site.settings_path
        ini.write_text(ini.read_text().replace('[hsn]\nretired_log = none\n', '[hsn]\nretired_log = retired-hsn.csv\n'))
        (ini.parent / 'retired-hsn.csv').write_text('target_uuid,target_username,retire_reason\n%s,x,y\n'
                                                    % self.site.central_user_uuid)
        self.assertEqual(self.problems(), [])
        st, groups = self.load()
        s = checks.load_state(groups, st, self.db)[0][self.site.site_user_uuid]
        self.assertTrue(s.retired_before_merge)
        hsn_csv = self.site.settings_path.parent / 'hsn.csv'
        hsn_csv.write_text(hsn_csv.read_text().replace('rjeanty,2,,,cange,', 'rjeanty,1,rjeanty-hsn,,,'))
        self.assertEqual(self.problems(), [REACTIVATED % ('cange', 'hsn')])
        st, groups = self.load()
        self.assertFalse(checks.load_state(groups, st, self.db)[0][self.site.site_user_uuid].retired_before_merge)


class CaseBase(IntegrationBase):
    """The fake site's settings, row, schema, export entries and helpers for the case SQL tests."""

    def setUp(self):
        super().setUp()
        self.st = inputs.load_settings(self.site.settings_path)
        self.cange = self.st.sites['cange']
        self.row = inputs.load_rows(self.cange)[0]
        self.schema = db.discover_schema(self.db)
        self.entries = exports.collect_entries(self.cange.exports, {self.row.site_user_uuid},
                                               {self.row.site_provider_uuid}, self.st.server_timezone)
        self.key = self.row.site_user_uuid
        self.merge_at = actions.merge_local(self.cange.merge_time, self.st.server_timezone)   # 2026-10-22 17:47:00
        mapped = self.site.export_dir / 'mapped_to_existing'
        self.export_user = json.loads((mapped / (self.row.site_user_uuid + '_user.json')).read_text())
        self.export_provider = json.loads((mapped / (self.row.site_provider_uuid + '_provider.json')).read_text())

    def one(self, sql):
        return self.db.run(sql)[0][0]

    def counts(self, out):
        return {(t, c): int(n) for t, c, src, n in [r[1:] for r in db.tagged(out, 'COUNT')]}

    def moves(self):
        return (actions.load_entries_sql(self.entries, self.key)
                + actions.export_moves_sql(self.key, self.schema, 3, 1, self.entries, self.merge_at))

    def clinical_left(self, out):
        return {(t, c): int(n) for t, c, n in [r[1:] for r in db.tagged(out, 'CLINLEFT')]}

    def create(self, username='rjeanty-cange', lock_reason=None):
        self.password, self.salt = passwords.random_password(), passwords.new_salt()
        return actions.create_account_sql(self.row, self.cange, self.export_user, 'admin', username, self.password,
                                          self.salt, passwords.luhn_system_id(5), lock_reason=lock_reason,
                                          export_provider=self.export_provider)



class Case1Test(CaseBase):
    """Case 1 SQL on the fake site: create the site person's account, move what the export says."""

    def test_case1_apply(self):
        out = self.db.run(self.create() + self.moves())
        u = self.db.run("select user_id, username, password, salt, person_id, system_id, retired from users "
                        "where uuid = '%s';" % self.site.site_user_uuid)[0]
        new_id = int(u[0])
        self.assertEqual(u[1], 'rjeanty-cange')
        self.assertEqual(u[2], passwords.openmrs_hash(self.password, self.salt))
        self.assertEqual((u[5], u[6]), (passwords.luhn_system_id(5), '0'))
        props = dict(self.db.run("select property, property_value from user_property where user_id = %d;" % new_id))
        self.assertEqual(props, {'forcePassword': 'true', 'allowedVisitLocations': 'Test Clinic',
                                 'defaultLocale': 'fr'})
        self.assertEqual(self.db.run("select role from user_role where user_id = %d;" % new_id), [['Provider']])
        person = self.db.run("select p.uuid, p.gender, n.uuid, n.given_name, a.uuid, a.value from person p "
                             "join person_name n on n.person_id = p.person_id "
                             "join person_attribute a on a.person_id = p.person_id where p.person_id = %s;" % u[4])
        self.assertEqual(person, [[self.site.site_person_uuid, 'F', self.site.site_name_uuid, 'Rosa',
                                   self.site.site_phone_uuid, '37123456']])
        prov = self.db.run("select provider_id, person_id, identifier, provider_role_id from provider "
                           "where uuid = '%s';" % self.site.site_provider_uuid)[0]
        self.assertEqual(prov[1:], [u[4], None, '1'])   # identifier 'rjeanty' is taken by Central's provider
        new_prov = int(prov[0])
        S = fake_site.FakeSite
        creator = lambda table, uuid: int(self.one("select creator from %s where uuid = '%s';" % (table, uuid)))
        for table, uuid in [('encounter', S.enc1_uuid), ('encounter', S.enc2_uuid), ('obs', S.obs1_uuid),
                            ('obs', S.obs3_uuid), ('person_name', fake_site.uid('name-1')),
                            ('person', S.patient_uuid), ('visit', S.visit_uuid), ('visit', S.visit2_uuid),
                            ('orders', S.order_uuid), ('medication_dispense', S.dispense_uuid),
                            ('users', S.wilner_uuid), ('encounter_provider', fake_site.uid('ep-1')),
                            ('encounter_provider', S.other_ep_uuid), ('person_address', S.address_uuid)]:
            self.assertEqual(creator(table, uuid), new_id, (table, uuid))
        self.assertEqual(int(self.one("select creator from patient where patient_id = 5;")), new_id)
        self.assertEqual(creator('obs', S.obs2_uuid), 4)                     # Wilner's
        self.assertEqual(self.one("select changed_by from encounter where uuid = '%s';" % S.enc2_uuid), '3')
        self.assertEqual(self.one("select voided_by from obs where uuid = '%s';" % S.obs3_uuid), '3')
        self.assertEqual(creator('concept', S.concept_uuid), 3)
        self.assertEqual(creator('encounter', S.other_site_enc_uuid), 3)
        self.assertEqual(creator('person_address', S.late_address_uuid), 3)
        ep = dict(self.db.run("select uuid, concat(provider_id, '/', creator) from encounter_provider;"))
        self.assertEqual(ep[fake_site.uid('ep-1')], '%d/%d' % (new_prov, new_id))
        self.assertEqual(ep[S.late_ep_uuid], '1/3')
        self.assertEqual(ep[S.other_ep_uuid], '2/%d' % new_id)
        self.assertEqual(int(self.one("select orderer from orders where uuid = '%s';" % S.order_uuid)), new_prov)
        self.assertEqual(int(self.one("select dispenser from medication_dispense where uuid = '%s';"
                                      % S.dispense_uuid)), new_prov)
        c = self.counts(out)
        self.assertEqual(c[('encounter_provider', 'provider_id')], 1)
        self.assertEqual(c[('encounter', 'changed_by')], 0)
        # a rerun finds the account and changes nothing
        again = self.db.run(actions.reuse_account_sql(self.row, self.site.site_user_uuid, self.cange, 'admin',
                                                      self.export_provider) + self.moves())
        self.assertEqual(set(self.counts(again).values()), {0})
        self.assertEqual(self.one("select count(*) from provider;"), '3')

    def test_creator_moves_when_its_date_drifted(self):
        """A creator entry moves by its record key even when the target's date_created is off by more than a
        second (an import date bug); a changed_by whose date differs (a later change on Central) stays."""
        S = fake_site.FakeSite
        self.db.run("update obs set date_created = date_add(date_created, interval 1 hour) where uuid = '%s';"
                    "update patient set date_created = date_add(date_created, interval 1 hour) where patient_id = 5;"
                    % S.obs1_uuid)
        self.db.run(self.create() + self.moves())
        new_id = self.one("select user_id from users where uuid = '%s';" % S.site_user_uuid)
        self.assertEqual(self.one("select creator from obs where uuid = '%s';" % S.obs1_uuid), new_id)
        self.assertEqual(self.one("select creator from patient where patient_id = 5;"), new_id)
        self.assertEqual(self.one("select changed_by from encounter where uuid = '%s';" % S.enc2_uuid), '3')

    def test_encounter_provider_moves_when_its_date_shifted(self):
        """The clinical provider of an imported encounter moves even when the import shifted its date_created by
        an hour (DST): encounter providers match by encounter, role and the merge window, not the export's date."""
        S = fake_site.FakeSite
        ep1 = fake_site.uid('ep-1')
        self.db.run("update encounter_provider set date_created = date_add(date_created, interval 1 hour) "
                    "where uuid = '%s';" % ep1)
        out = self.db.run(self.create() + self.moves() + actions.clinical_left_sql(self.key, self.schema, 1,
                                                                                  self.merge_at))
        new_id = int(self.one("select user_id from users where uuid = '%s';" % S.site_user_uuid))
        new_prov = int(self.one("select provider_id from provider where uuid = '%s';" % S.site_provider_uuid))
        self.assertEqual(self.db.run("select provider_id, creator from encounter_provider where uuid = '%s';" % ep1),
                         [[str(new_prov), str(new_id)]])
        self.assertEqual(self.counts(out)[('encounter_provider', 'provider_id')], 1)
        self.assertEqual(self.clinical_left(out), {('encounter_provider', 'provider_id'): 0, ('orders', 'orderer'): 0,
                                                   ('medication_dispense', 'dispenser'): 0})

    def test_encounter_provider_added_after_the_window_stays(self):
        """A provider someone added on ZL Central to the same imported encounter and role after the window
        (merge + 10 hours) is the Central person's: it stays on P and is not counted as left behind."""
        added = fake_site.uid('ep-added-on-central')
        self.db.run("insert into encounter_provider (encounter_id, provider_id, encounter_role_id, creator, "
                    "date_created, uuid) values (1, 1, 1, 3, date_add('%s', interval 49 hour), '%s');"
                    % (self.merge_at, added))
        out = self.db.run(self.create() + self.moves() + actions.clinical_left_sql(self.key, self.schema, 1,
                                                                                  self.merge_at))
        self.assertEqual(self.db.run("select provider_id, creator from encounter_provider where uuid = '%s';"
                                     % added), [['1', '3']])
        self.assertEqual(self.counts(out)[('encounter_provider', 'provider_id')], 1)   # ep-1 only
        self.assertEqual(set(self.clinical_left(out).values()), {0})

    def test_encounter_provider_only_after_the_window_is_reported(self):
        """An export encounter provider whose only row on P was created after the window (e.g. an import stamped
        later than merge_time + 10 hours) stays on P, and EPLATE counts it (report only)."""
        ep1 = fake_site.uid('ep-1')
        self.db.run("update encounter_provider set date_created = date_add('%s', interval 3 day) where uuid = '%s';"
                    % (self.merge_at, ep1))
        out = self.db.run(self.create() + self.moves()
                          + actions.clinical_left_sql(self.key, self.schema, 1, self.merge_at)
                          + actions.ep_late_sql(self.key, self.schema, 1, self.merge_at))
        self.assertEqual(self.one("select provider_id from encounter_provider where uuid = '%s';" % ep1), '1')
        self.assertEqual(db.tagged(out, 'EPLATE'), [[self.key, '1']])
        self.assertEqual(set(self.clinical_left(out).values()), {0})

    def test_case1_locked(self):
        self.db.run(self.create(lock_reason='Temp - HAI-1349 user fix'))
        self.assertEqual(self.db.run("select retired, retire_reason, retired_by from users where uuid = '%s';"
                                     % self.site.site_user_uuid), [['1', 'Temp - HAI-1349 user fix', '1']])

    def test_case1_reactivated_retired_and_wiped(self):
        self.db.run("update users set password = 'h', salt = 's', secret_question = 'q', secret_answer = 'a' "
                    "where user_id = 3;"
                    "insert into user_property values (3, 'authentication.secondaryType', 'totp'), "
                    "(3, 'authentication.totp.secret', 'abc'), (3, 'allowedVisitLocations', 'Test Clinic');")
        self.db.run(self.create() + self.moves() + actions.retire_and_wipe_sql(3, 'admin', actions.REACTIVATED_REASON))
        self.assertEqual(self.db.run("select retired, retired_by, retire_reason, password, salt, secret_question, "
                                     "secret_answer, date_retired is not null, changed_by, date_changed is not null "
                                     "from users where user_id = 3;"),
                         [['1', '1', actions.REACTIVATED_REASON, None, None, None, None, '1', '1', '1']])
        props = sorted(p for (p,) in self.db.run("select property from user_property where user_id = 3;"))
        self.assertEqual(props, ['allowedVisitLocations', 'defaultLocale', 'lastLoginTimestamp'])

    def test_reuse_with_and_without_provider(self):
        S = fake_site.FakeSite
        # Wilner's account has no provider: one is made on his person with the site provider uuid
        self.db.run(actions.reuse_account_sql(self.row, S.wilner_uuid, self.cange, 'admin', self.export_provider)
                    + self.moves())
        prov = self.db.run("select provider_id, person_id, provider_role_id from provider where uuid = '%s';"
                           % S.site_provider_uuid)
        self.assertEqual([p[1:] for p in prov], [['4', '1']])
        self.assertEqual(self.one("select creator from encounter where uuid = '%s';" % S.enc1_uuid), '4')
        self.assertEqual(self.one("select orderer from orders where uuid = '%s';" % S.order_uuid), prov[0][0])
        self.assertEqual(self.one("select count(*) from users where uuid = '%s';" % S.site_user_uuid), '0')

    def test_reuse_missing_account_fails_and_changes_nothing(self):
        before = self.db.run("select count(*) from provider; select count(*) from encounter where creator = 3;")
        with self.assertRaises(db.MysqlError) as cm:
            self.db.run(actions.reuse_account_sql(self.row, fake_site.uid('no-such-account'), self.cange, 'admin',
                                                  self.export_provider) + self.moves())
        self.assertIn('1242', cm.exception.message)
        self.assertEqual(self.db.run("select count(*) from provider; select count(*) from encounter where creator = 3;"),
                         before)

    def test_moves_use_the_uuid_key(self):
        obs = [e for e in self.entries if e.table == 'obs' and e.column == 'creator']
        update = actions.export_moves_sql(self.key, self.schema, 3, 1, obs, self.merge_at).split(';\n')[0]
        out = self.db.run('set @new_user = 1;' + actions.load_entries_sql(obs, self.key) + 'EXPLAIN ' + update + ';')
        plan = {r[2]: r[3] for r in out if len(r) > 3}
        self.assertIn(plan['t'], ('eq_ref', 'const', 'ref'), plan)

    def test_entry_table_follows_users_uuid_collation(self):
        self.db.run("alter table users modify uuid char(38) character set utf8 collate utf8_bin not null;")
        ddl = self.db.run(actions.load_entries_sql([], self.key) + 'show create table fix_entry;')[0][1]
        self.assertIn('utf8_bin', ddl)

    def test_reuse_existing_provider(self):
        S = fake_site.FakeSite
        self.db.run("insert into provider (provider_id, person_id, identifier, creator, date_created, uuid) "
                    "values (9, 4, 'wdorvil', 1, now(), '%s');" % fake_site.uid('wilner-prov'))
        self.db.run(actions.reuse_account_sql(self.row, S.wilner_uuid, self.cange, 'admin', self.export_provider)
                    + self.moves())
        self.assertEqual(self.one("select count(*) from provider where uuid = '%s';" % S.site_provider_uuid), '0')
        self.assertEqual(self.one("select orderer from orders where uuid = '%s';" % S.order_uuid), '9')
        self.assertEqual(self.one("select provider_id from encounter_provider where uuid = '%s';"
                                  % fake_site.uid('ep-1')), '9')



class Case2Test(CaseBase):
    """Case 2 SQL on the fake site: create under a temporary name, move per export and since the merge, swap."""

    def setUp(self):
        super().setUp()
        self.db.run(fake_site.case2_seed_sql() + fake_site.add_sspe(self.site))
        self.st = inputs.load_settings(self.site.settings_path)
        self.cange = self.st.sites['cange']

    def state(self, retired_before):
        if retired_before:
            ini = self.site.settings_path
            ini.write_text(ini.read_text().replace('[cange]\nretired_log = none\n', '[cange]\nretired_log = retired.csv\n'))
            (ini.parent / 'retired.csv').write_text('target_uuid,target_username,retire_reason\n%s,x,y\n'
                                                    % self.site.central_user_uuid)
            self.st = inputs.load_settings(self.site.settings_path)
            self.cange = self.st.sites['cange']
        groups = inputs.build_groups(inputs.load_rows(self.cange), self.st)
        self.assertEqual(checks.db_problems(groups, self.st, self.db), [])
        return checks.load_state(groups, self.st, self.db)[0][self.key]

    def since(self):
        S = fake_site.FakeSite
        excluded = actions.later_site_entries(self.st, 'cange', S.central_user_uuid, S.central_provider_uuid)
        # the SSPE encounter's creator, its encounter provider's creator and provider
        self.assertEqual(sorted((e.table, e.column) for e in excluded),
                         [('encounter', 'creator'), ('encounter_provider', 'creator'),
                          ('encounter_provider', 'provider_id')])
        return (actions.load_entries_sql(excluded, actions.exclude_key(self.key))
                + actions.since_merge_moves_sql(self.key, self.schema, 3, 1,
                                                actions.merge_local(self.cange.merge_time, self.st.server_timezone),
                                                actions.exclude_key(self.key)))

    def apply(self, retired_before):
        s = self.state(retired_before)
        self.assertEqual(s.retired_before_merge, retired_before)
        self.reset = None
        if not retired_before:
            self.reset_password, reset_salt = passwords.random_password(), passwords.new_salt()
            self.reset = (passwords.openmrs_hash(self.reset_password, reset_salt), reset_salt)
        return self.db.run(self.create(s.x_username + '-fixtmp') + self.moves() + self.since()
                           + actions.swap_sql(3, s.x_username, s.x_username + '-central', 'admin', retired_before,
                                              self.reset, self.key))

    def full_counts(self, out):
        return {(t, c, src): int(n) for t, c, src, n in [r[1:] for r in db.tagged(out, 'COUNT')]}

    def test_case2_apply(self):
        out = self.apply(True)
        S = fake_site.FakeSite
        u = self.db.run("select user_id, username, password, salt, secret_question, secret_answer, retired "
                        "from users where uuid = '%s';" % S.site_user_uuid)[0]
        new_id = int(u[0])
        self.assertEqual(u[1:], ['rjeanty', fake_site.SITE_PASSWORD_HASH, fake_site.SITE_PASSWORD_SALT, 'q', 'a',
                                 '0'])
        props = dict(self.db.run("select property, property_value from user_property where user_id = %d;" % new_id))
        self.assertEqual(props, {'authentication.secondaryType': 'totp',
                                 'authentication.totp.secret': 'made-up-secret',
                                 'allowedVisitLocations': fake_site.X_LOCATIONS, 'defaultLocale': 'fr'})
        self.assertEqual(sorted(r for (r,) in self.db.run("select role from user_role where user_id = %d;" % new_id)),
                         ['Data Clerk', 'Provider'])
        x = self.db.run("select username, password, salt, secret_question, secret_answer, retired, retired_by, "
                        "retire_reason from users where user_id = 3;")[0]
        self.assertEqual(x, ['rjeanty-central', None, None, None, None, '1', '1', actions.REACTIVATED_REASON])
        self.assertEqual(sorted(p for (p,) in self.db.run("select property from user_property where user_id = 3;")),
                         ['allowedVisitLocations', 'defaultLocale', 'lastLoginTimestamp'])
        new_prov = int(self.one("select provider_id from provider where uuid = '%s';" % S.site_provider_uuid))
        col = lambda c, table, uuid: int(self.one("select %s from %s where uuid = '%s';" % (c, table, uuid)))
        # per export, as case 1
        for table, uuid in [('encounter', S.enc1_uuid), ('obs', S.obs1_uuid), ('visit', S.visit2_uuid),
                            ('person_address', S.address_uuid)]:
            self.assertEqual(col('creator', table, uuid), new_id, (table, uuid))
        self.assertEqual(col('orderer', 'orders', S.order_uuid), new_prov)
        # since the merge: everything X / P did after it
        self.assertEqual(col('changed_by', 'encounter', S.enc2_uuid), new_id)
        self.assertEqual(col('voided_by', 'obs', S.obs3_uuid), new_id)
        for table, uuid in [('encounter', S.late_enc_uuid), ('obs', S.late_obs_uuid),
                            ('person_address', S.late_address_uuid), ('encounter_provider', S.late_ep_uuid),
                            ('encounter_provider', S.late_enc_ep_uuid)]:
            self.assertEqual(col('creator', table, uuid), new_id, (table, uuid))
        self.assertEqual(col('provider_id', 'encounter_provider', S.late_ep_uuid), new_prov)
        self.assertEqual(col('provider_id', 'encounter_provider', S.late_enc_ep_uuid), new_prov)
        # before the merge and not the site's: stays on X
        self.assertEqual(col('creator', 'encounter', S.central_enc_uuid), 3)
        self.assertEqual(col('creator', 'encounter', S.other_site_enc_uuid), 3)
        self.assertEqual(col('creator', 'concept', S.concept_uuid), 3)
        self.assertEqual(col('creator', 'obs', S.obs2_uuid), 4)
        # imported by later site SSPE under X / P (another person): stays
        self.assertEqual(col('creator', 'encounter', S.sspe_enc_uuid), 3)
        self.assertEqual(col('creator', 'encounter_provider', S.sspe_ep_uuid), 3)
        self.assertEqual(col('provider_id', 'encounter_provider', S.sspe_ep_uuid), 1)
        c = self.full_counts(out)
        self.assertEqual(c[('encounter', 'creator', 'export')], 2)
        self.assertEqual(c[('encounter', 'creator', 'since-merge')], 1)   # enc-late only: no double counting
        self.assertEqual(c[('encounter_provider', 'provider_id', 'since-merge')], 2)
        self.assertEqual(c[('users', 'username_x', 'swap')], 1)
        self.assertEqual(c[('users', 'username_new', 'swap')], 1)
        self.assertNotIn(('users', 'creator', 'since-merge'), c)
        # a rerun: swap done, so (as Task 8 plans it) no since-merge moves and no swap; the export moves find
        # the account and move nothing, and X's work after the swap stays on X
        self.assertTrue(self.state(False).swap_done)
        self.db.run("insert into encounter (encounter_id, patient_id, visit_id, encounter_datetime, creator, "
                    "date_created, uuid) values (6, 5, 1, now(), 3, now(), '%s');" % fake_site.uid('enc-after-swap'))
        again = self.db.run(actions.reuse_account_sql(self.row, S.site_user_uuid, self.cange, 'admin',
                                                      self.export_provider) + self.moves())
        self.assertEqual(set(self.full_counts(again).values()), {0})
        self.assertEqual(col('creator', 'encounter', fake_site.uid('enc-after-swap')), 3)

    def test_appointments_booked_since_the_merge_move(self):
        """Case 2: appointments (Bahmni patient_appointment and its providers) booked for P after the merge are the
        site person's and move; one booked before the merge stays on P."""
        S = fake_site.FakeSite
        self.db.run("insert into patient_appointment (patient_appointment_id, provider_id, appointment_number, "
                    "patient_id, start_date_time, status, appointment_kind, creator, date_created, uuid) values "
                    "(1, 1, '0001', 5, '%(later)s', 'Scheduled', 'Scheduled', 3, '%(later)s', '%(a1)s'), "
                    "(2, 1, '0002', 5, '%(t)s', 'Completed', 'Scheduled', 1, '%(t)s', '%(a2)s');"
                    "insert into patient_appointment_provider (patient_appointment_id, provider_id, response, "
                    "creator, date_created, uuid) values (1, 1, 'ACCEPTED', 3, '%(later)s', '%(p1)s'), "
                    "(2, 1, 'ACCEPTED', 1, '%(t)s', '%(p2)s');"
                    % dict(later=fake_site.LATER, t=fake_site.LOCAL_T, a1=fake_site.uid('appt-late'),
                           a2=fake_site.uid('appt-before'), p1=fake_site.uid('appt-prov-late'),
                           p2=fake_site.uid('appt-prov-before')))
        out = self.apply(True)
        new_prov = int(self.one("select provider_id from provider where uuid = '%s';" % S.site_provider_uuid))
        self.assertEqual(self.db.run("select patient_appointment_id, provider_id from patient_appointment "
                                     "order by 1;"), [['1', str(new_prov)], ['2', '1']])
        self.assertEqual(self.db.run("select patient_appointment_id, provider_id from patient_appointment_provider "
                                     "order by 1;"), [['1', str(new_prov)], ['2', '1']])
        c = self.full_counts(out)
        self.assertEqual(c[('patient_appointment', 'provider_id', 'since-merge')], 1)
        self.assertEqual(c[('patient_appointment_provider', 'provider_id', 'since-merge')], 1)

    def test_later_site_record_excluded_when_its_date_drifted(self):
        """The SSPE import's encounter stays on X even when its date_created drifted (still after the merge): the
        exclusion matches a creator by uuid alone."""
        S = fake_site.FakeSite
        self.db.run("update encounter set date_created = date_add(date_created, interval 1 hour) where uuid = '%s';"
                    % S.sspe_enc_uuid)
        self.apply(False)
        self.assertEqual(self.one("select creator from encounter where uuid = '%s';" % S.sspe_enc_uuid), '3')
        new_id = self.one("select user_id from users where uuid = '%s';" % S.site_user_uuid)
        self.assertEqual(self.one("select creator from encounter where uuid = '%s';" % S.late_enc_uuid), new_id)

    def test_later_site_encounter_provider_excluded_when_its_date_shifted(self):
        """The SSPE import's encounter provider (created after the Cange merge, under P) stays on P even when the
        import shifted its date_created by an hour: the exclusion matches it by encounter, role and SSPE's own
        cutoff (SSPE merge + 10 hours), not the export's date. P's own post-merge provider rows still move."""
        S = fake_site.FakeSite
        self.db.run("update encounter_provider set date_created = date_add(date_created, interval 1 hour) "
                    "where uuid = '%s';" % S.sspe_ep_uuid)
        self.apply(False)
        self.assertEqual(self.db.run("select provider_id, creator from encounter_provider where uuid = '%s';"
                                     % S.sspe_ep_uuid), [['1', '3']])
        new_prov = self.one("select provider_id from provider where uuid = '%s';" % S.site_provider_uuid)
        self.assertEqual(self.one("select provider_id from encounter_provider where uuid = '%s';"
                                  % S.late_enc_ep_uuid), new_prov)

    def test_case2_central_active_gets_reset(self):
        self.db.run("insert into user_property values (3, 'loginAttempts', '4'), (3, 'lockoutTimestamp', '1');")
        self.apply(False)
        x = self.db.run("select username, password, salt, secret_question, secret_answer, retired from users "
                        "where user_id = 3;")[0]
        self.assertEqual(x, ['rjeanty-central', passwords.openmrs_hash(self.reset_password, self.reset[1]),
                             self.reset[1], None, None, '0'])
        props = dict(self.db.run("select property, property_value from user_property where user_id = 3;"))
        self.assertEqual(props['forcePassword'], 'true')
        self.assertNotIn('authentication.totp.secret', props)
        self.assertNotIn('authentication.secondaryType', props)
        self.assertNotIn('loginAttempts', props)
        self.assertNotIn('lockoutTimestamp', props)
        self.assertEqual(self.one("select password from users where uuid = '%s';" % self.site.site_user_uuid),
                         fake_site.SITE_PASSWORD_HASH)

    def test_swap_with_wiped_central_account_fails_and_changes_nothing(self):
        self.db.run(self.create('rjeanty-fixtmp') + "update users set password = NULL, salt = NULL where user_id = 3;")
        before = self.db.run("select user_id, username, password, salt from users order by user_id;")
        with self.assertRaises(db.MysqlError) as cm:
            self.db.run("SET @new_user = (SELECT user_id FROM users WHERE uuid = '%s');" % self.site.site_user_uuid
                        + actions.swap_sql(3, 'rjeanty', 'rjeanty-central', 'admin', True, None, self.key))
        self.assertIn('1242', cm.exception.message)
        self.assertEqual(self.db.run("select user_id, username, password, salt from users order by user_id;"), before)

    def test_swap_without_account_fails_and_changes_nothing(self):
        with self.assertRaises(db.MysqlError) as cm:
            self.db.run('SET @new_user = NULL;' + actions.swap_sql(3, 'rjeanty', 'rjeanty-central', 'admin', True,
                                                                     None, self.key))
        self.assertIn('1242', cm.exception.message)
        self.assertEqual(self.one("select username from users where user_id = 3;"), 'rjeanty')


class TransactionTest(IntegrationBase):
    """Whole groups as the CLI runs them: plan_group per group, one transaction each (run_script)."""

    def load(self):
        st = inputs.load_settings(self.site.settings_path)
        rows = [r for s in st.sites.values() for r in inputs.load_rows(s)]
        self.assertEqual(checks.provider_set_problems(rows, st), [])
        return st, inputs.build_groups(rows, st)

    def fix(self, site=None, apply=True, fault=None):
        """Checks, state, entries, plans and the script for `site` (all sites if None); returns (plans, rows).
        fault: index of a plan whose SQL gets a failing statement at its end."""
        st, groups = self.load()
        self.assertEqual(checks.db_problems(groups, st, self.db, site=site), [])
        states, max_id = checks.load_state(groups, st, self.db)
        selected = inputs.select_site(groups, site)
        entries = actions.collect_by_site(st, actions.entry_sources(selected, st, states))
        plans = actions.build_plans(selected, states, st, db.discover_schema(self.db), entries, max_id,
                                    all_groups=groups)
        if fault is not None:
            plans[fault].sql += 'SELECT * FROM no_such_table;\n'
        return plans, self.db.run(actions.run_script(plans, apply))

    def one(self, sql):
        return self.db.run(sql)[0][0]

    def user_id(self, uuid):
        rows = self.db.run("select user_id from users where uuid = '%s';" % uuid)
        return int(rows[0][0]) if rows else None

    def col(self, column, table, uuid):
        return int(self.one("select %s from %s where uuid = '%s';" % (column, table, uuid)))

    def provider_id(self, uuid):
        return int(self.one("select provider_id from provider where uuid = '%s';" % uuid))

    def snapshot(self):
        tables = [t for (t,) in self.db.run('show tables;')]
        counts = self.db.run(''.join("select '%s', count(*) from %s;" % (t, t) for t in tables))
        sums = self.db.run('checksum table %s;' % ', '.join(tables))
        return counts, sums

    def as_case1(self, hsn=None):
        """Make the Cange row case 1 (new_username rjeanty-cange); hsn: the HSN row's new_username, case 1."""
        csv = self.site.csv_path
        csv.write_text(csv.read_text().replace('rjeanty,2,,,', 'rjeanty,1,rjeanty-cange,,'))
        if hsn is not None:
            p = self.site.settings_path.parent / 'hsn.csv'
            p.write_text(p.read_text().replace('rjeanty,2,,', 'rjeanty,1,%s,' % hsn))

    def test_site_by_site_same_person(self):
        S = fake_site.FakeSite
        self.db.run(fake_site.case2_seed_sql() + fake_site.add_hsn(self.site))
        plans, out = self.fix('cange')
        key = S.site_user_uuid
        self.assertEqual([p.key for p in plans], [key])
        counts, done = actions.parse_counts(out)
        self.assertEqual(done, [key])
        details = actions.parse_details(out)
        self.assertEqual(details.later_sites, {key: [('hsn', 3)]})
        self.assertEqual(details.encounter_locations, {key: [('Test Clinic', 1)]})   # enc-late
        self.assertEqual([u for u, _ in plans[0].passwords], ['rjeanty-central'])
        # the Cange run: swap done, Cange records moved, the HSN records untouched
        new_id = self.user_id(S.site_user_uuid)
        new_prov = self.provider_id(S.site_provider_uuid)
        self.assertEqual(self.one("select username from users where user_id = %d;" % new_id), 'rjeanty')
        self.assertEqual(self.one("select username from users where user_id = 3;"), 'rjeanty-central')
        self.assertEqual(self.col('creator', 'encounter', S.enc1_uuid), new_id)
        self.assertEqual(self.col('creator', 'encounter', S.late_enc_uuid), new_id)
        self.assertEqual(self.col('creator', 'encounter', S.hsn_enc_uuid), 3)
        self.assertEqual(self.col('creator', 'encounter_provider', S.hsn_ep_uuid), 3)
        self.assertEqual(self.col('provider_id', 'encounter_provider', S.hsn_ep_uuid), 1)
        # the HSN run moves the HSN records onto the same account
        plans, out = self.fix('hsn')
        counts, done = actions.parse_counts(out)
        self.assertEqual(done, [key])
        self.assertEqual(plans[0].passwords, [])
        label = key + ':hsn'
        moved = {(t, c): n for t, c, src, n in counts[label]}
        self.assertEqual(moved[('encounter', 'creator')], 1)
        self.assertEqual(moved[('encounter_provider', 'provider_id')], 1)
        self.assertEqual(self.col('creator', 'encounter', S.hsn_enc_uuid), new_id)
        self.assertEqual(self.col('creator', 'encounter_provider', S.hsn_ep_uuid), new_id)
        self.assertEqual(self.col('provider_id', 'encounter_provider', S.hsn_ep_uuid), new_prov)
        self.assertIsNone(self.user_id(S.hsn_user_uuid))
        self.assertEqual(self.one("select count(*) from users;"), '5')
        self.assertEqual(self.col('creator', 'encounter', S.central_enc_uuid), 3)

    def test_dry_run_changes_nothing(self):
        self.db.run(fake_site.case2_seed_sql() + fake_site.add_sspe(self.site))
        before = self.snapshot()
        plans, out = self.fix(apply=False)
        self.assertEqual(self.snapshot(), before)
        key = self.site.site_user_uuid
        counts, done = actions.parse_counts(out)
        self.assertEqual(done, [key])
        self.assertGreater(sum(n for _, _, _, n in counts[key]), 10)
        details = actions.parse_details(out)
        self.assertEqual(details.later_sites, {key: [('sspe', 3)]})
        self.assertEqual(details.encounter_locations, {key: [('Test Clinic', 1)]})   # not the SSPE encounter
        # the same plan applied gives the same counts
        rows = self.db.run(actions.run_script(plans, True))
        self.assertEqual(actions.parse_counts(rows)[0], counts)

    def test_failure_part_way_then_rerun(self):
        S = fake_site.FakeSite
        self.db.run(fake_site.add_hsn(self.site, same_person=False))
        self.as_case1(hsn='rjeanty-hsn')
        ini = self.site.settings_path
        ini.write_text(ini.read_text().replace('[cange]\nretired_log = none\n', '[cange]\nretired_log = retired.csv\n'))
        (ini.parent / 'retired.csv').write_text('target_uuid,target_username,retire_reason\n%s,x,y\n'
                                                % S.central_user_uuid)
        with self.assertRaises(db.MysqlError) as cm:
            self.fix(fault=1)
        self.assertIn('1146', cm.exception.message)
        self.assertEqual(actions.parse_counts(cm.exception.rows)[1], [S.site_user_uuid])
        cange_id = self.user_id(S.site_user_uuid)
        self.assertIsNotNone(cange_id)
        self.assertIsNone(self.user_id(S.hsn_user_uuid))
        self.assertEqual(self.col('creator', 'encounter', S.enc1_uuid), cange_id)
        self.assertEqual(self.col('creator', 'encounter', S.hsn_enc_uuid), 3)
        x_before = self.db.run("select * from users where user_id = 3;")
        # the rerun completes HSN and changes nothing for Cange
        plans, out = self.fix()
        counts, done = actions.parse_counts(out)
        self.assertEqual(done, [S.site_user_uuid, S.hsn_user_uuid])
        self.assertEqual({n for _, _, _, n in counts[S.site_user_uuid]}, {0})
        self.assertEqual([p.passwords for p in plans][0], [])
        self.assertEqual([u for u, _ in plans[1].passwords], ['rjeanty-hsn'])
        self.assertEqual(self.db.run("select * from users where user_id = 3;"), x_before)
        hsn_id = self.user_id(S.hsn_user_uuid)
        self.assertEqual(self.col('creator', 'encounter', S.hsn_enc_uuid), hsn_id)
        self.assertEqual(self.col('creator', 'encounter', S.enc1_uuid), cange_id)
        self.assertEqual(self.one("select retired from users where user_id = 3;"), '1')

    def test_same_person_two_sites(self):
        S = fake_site.FakeSite
        self.db.run(fake_site.add_hsn(self.site))
        self.as_case1(hsn='rjeanty-hsn')   # a later row's new_username is not used
        plans, out = self.fix()
        self.assertEqual(len(plans), 1)
        self.assertEqual([u for u, _ in plans[0].passwords], ['rjeanty-cange'])
        self.assertEqual(actions.parse_counts(out)[1], [S.site_user_uuid])
        new_id = self.user_id(S.site_user_uuid)
        new_prov = self.provider_id(S.site_provider_uuid)
        self.assertIsNone(self.user_id(S.hsn_user_uuid))
        self.assertEqual(self.one("select count(*) from users where person_id = (select person_id from users "
                                  "where user_id = %d);" % new_id), '1')
        self.assertEqual(self.col('creator', 'encounter', S.enc1_uuid), new_id)
        self.assertEqual(self.col('creator', 'encounter', S.hsn_enc_uuid), new_id)
        self.assertEqual(self.col('provider_id', 'encounter_provider', S.hsn_ep_uuid), new_prov)
        self.assertEqual(self.col('orderer', 'orders', S.order_uuid), new_prov)
        self.assertEqual(self.one("select username from users where user_id = 3;"), 'rjeanty')

    def test_same_person_two_sites_different_central_providers(self):
        S = fake_site.FakeSite
        prov2 = fake_site.uid('central-rjeanty-prov2')
        self.db.run(fake_site.add_hsn(self.site)
                    + "insert into provider (provider_id, person_id, identifier, creator, date_created, uuid) "
                      "values (3, 3, 'rjeanty2', 1, '2020-01-01 00:00:00', '%s');"
                      "update encounter_provider set provider_id = 3 where uuid = '%s';" % (prov2, S.hsn_ep_uuid))
        self.as_case1(hsn='rjeanty-hsn')
        hsn_csv = self.site.settings_path.parent / 'hsn.csv'
        hsn_csv.write_text(hsn_csv.read_text().replace(',%s,%s,' % (S.central_user_uuid, S.central_provider_uuid),
                                                       ',%s,%s,' % (S.central_user_uuid, prov2)))
        maps = self.site.settings_path.parent / 'hsn_provider_mappings.csv'
        maps.write_text(maps.read_text().replace(S.central_provider_uuid, prov2))
        plans, out = self.fix()
        self.assertEqual(len(plans), 1)
        new_id = self.user_id(S.site_user_uuid)
        new_prov = self.provider_id(S.site_provider_uuid)
        self.assertEqual(self.col('provider_id', 'encounter_provider', S.hsn_ep_uuid), new_prov)   # from provider 3
        self.assertEqual(self.col('creator', 'encounter', S.hsn_enc_uuid), new_id)
        self.assertEqual(self.col('orderer', 'orders', S.order_uuid), new_prov)                    # Cange, from P
        moved = {(t, c): n for t, c, src, n in actions.parse_counts(out)[0][S.site_user_uuid + ':hsn']}
        self.assertEqual(moved[('encounter_provider', 'provider_id')], 1)

    def mixed(self, order):
        """Cange case 2 and an unlinked HSN case 1 row on the same X (the Cange merge's retired log lists X), applied
        one site at a time in `order`."""
        S = fake_site.FakeSite
        self.db.run(fake_site.case2_seed_sql() + fake_site.add_hsn(self.site, same_person=False))
        hsn_csv = self.site.settings_path.parent / 'hsn.csv'
        hsn_csv.write_text(hsn_csv.read_text().replace('rjeanty,2,,', 'rjeanty,1,rjeanty-hsn,'))
        ini = self.site.settings_path
        ini.write_text(ini.read_text().replace('[cange]\nretired_log = none\n', '[cange]\nretired_log = retired.csv\n'))
        (ini.parent / 'retired.csv').write_text('target_uuid,target_username,retire_reason\n%s,x,y\n'
                                                % S.central_user_uuid)
        passwords = {}
        for site in order:
            plans, out = self.fix(site)
            self.assertEqual(len(plans), 1)
            passwords[site] = [u for u, _ in plans[0].passwords]
            self.assertEqual(actions.parse_counts(out)[1], [plans[0].key])
        self.assertEqual(passwords, {'cange': [], 'hsn': ['rjeanty-hsn']})   # X is retired, not reset
        cange_id, hsn_id = self.user_id(S.site_user_uuid), self.user_id(S.hsn_user_uuid)
        # the site person logs in as before (X's hash copied, not wiped by the HSN case 1 group)
        self.assertEqual(self.db.run("select username, password, salt, retired from users where user_id = %d;"
                                     % cange_id),
                         [['rjeanty', fake_site.SITE_PASSWORD_HASH, fake_site.SITE_PASSWORD_SALT, '0']])
        # X's final state comes from the swap: renamed and retired (Cange's log lists X, as retired before a merge)
        self.assertEqual(self.db.run("select username, password, salt, retired, retire_reason from users "
                                     "where user_id = 3;"),
                         [['rjeanty-central', None, None, '1', actions.REACTIVATED_REASON]])
        self.assertEqual(self.one("select username from users where user_id = %d;" % hsn_id), 'rjeanty-hsn')
        self.assertEqual(self.col('creator', 'encounter', S.enc1_uuid), cange_id)
        self.assertEqual(self.col('creator', 'encounter', S.late_enc_uuid), cange_id)
        self.assertEqual(self.col('creator', 'encounter', S.hsn_enc_uuid), hsn_id)
        self.assertEqual(self.col('creator', 'encounter', S.central_enc_uuid), 3)

    def test_case2_and_case1_on_one_account_cange_first(self):
        self.mixed(['cange', 'hsn'])

    def test_case2_and_case1_on_one_account_hsn_first(self):
        self.mixed(['hsn', 'cange'])

    def test_case2_rerun_through_plans(self):
        S = fake_site.FakeSite
        self.db.run(fake_site.case2_seed_sql() + fake_site.add_sspe(self.site))
        first, _ = self.fix('cange')
        self.assertEqual([u for u, _ in first[0].passwords], ['rjeanty-central'])
        x_before = self.db.run("select * from users where user_id = 3;")
        self.db.run("insert into encounter (encounter_id, patient_id, visit_id, encounter_datetime, creator, "
                    "date_created, uuid) values (9, 5, 1, now(), 3, now(), '%s');" % fake_site.uid('enc-after-run'))
        plans, out = self.fix('cange')
        self.assertEqual(plans[0].passwords, [])
        counts, done = actions.parse_counts(out)
        self.assertEqual(done, [S.site_user_uuid])
        self.assertEqual({src for _, _, src, _ in counts[S.site_user_uuid]}, {'account', 'export'})
        self.assertEqual({n for _, _, _, n in counts[S.site_user_uuid]}, {0})
        details = actions.parse_details(out)
        self.assertEqual((details.later_sites, details.encounter_locations), ({}, {}))
        self.assertEqual(self.db.run("select * from users where user_id = 3;"), x_before)
        self.assertEqual(self.col('creator', 'encounter', fake_site.uid('enc-after-run')), 3)


if __name__ == '__main__':
    unittest.main()


class CliBase(IntegrationBase):
    """fix_user_mappings.main() against the fake site (the case 2 row rjeanty, optionally more)."""

    def setUp(self):
        super().setUp()
        self.db.run(fake_site.case2_seed_sql())
        self.out = Path(self.tmp.name) / 'out'
        self.out.mkdir()

    def run_cli(self, *args, apply=False, confirm=None, include_case2=False):
        import contextlib
        import io
        import fix_user_mappings
        argv = ['--settings', str(self.site.settings_path), '--mysql', COMMAND, '--out', str(self.out)]
        if apply:
            argv.append('--apply')
        if confirm is not None:
            argv += ['--confirm-db', confirm]
        if include_case2:
            argv.append('--include-case2')
        argv += list(args)
        buf, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            try:
                code = fix_user_mappings.main(argv)
            except SystemExit as e:
                code = e.code
        self.stdout = buf.getvalue() + err.getvalue()
        return code

    def files(self, prefix):
        return sorted(self.out.glob(prefix + '*'))

    def read_csv(self, path):
        import csv
        with open(path, newline='', encoding='utf-8-sig') as f:
            return list(csv.DictReader(f))

    def assertNoSecrets(self, *extra):
        for word in ('rjeanty', 'Rosaline', 'Jeanty', 'wdorvil', 'Wilner') + extra:
            self.assertNotIn(word, self.stdout)

    def as_case1_with_hsn(self):
        S = fake_site.FakeSite
        self.db.run(fake_site.add_hsn(self.site, same_person=False))
        csv = self.site.csv_path
        csv.write_text(csv.read_text().replace('rjeanty,2,,,', 'rjeanty,1,rjeanty-cange,,'))
        p = self.site.settings_path.parent / 'hsn.csv'
        p.write_text(p.read_text().replace('rjeanty,2,,', 'rjeanty,1,rjeanty-hsn,'))
        ini = self.site.settings_path
        ini.write_text(ini.read_text().replace('[cange]\nretired_log = none\n', '[cange]\nretired_log = retired.csv\n'))
        (ini.parent / 'retired.csv').write_text('target_uuid,target_username,retire_reason\n%s,x,y\n'
                                                % S.central_user_uuid)


class CliTest(CliBase):
    def test_cli_dry_run_files(self):
        before = self.db.run("select count(*) from users;")
        self.assertEqual(self.run_cli(), 0, self.stdout)
        self.assertEqual(self.db.run("select count(*) from users;"), before)
        for prefix in ('fix-plan-', 'fix-summary-', 'fix-case2-'):
            for path in self.files(prefix):
                self.assertEqual(path.stat().st_mode & 0o777, 0o600, path)
        self.assertEqual(len(self.files('fix-plan-')), 3)   # csv, sql, entries tsv
        self.assertEqual(self.files('fix-changes-'), [])
        self.assertEqual(self.files('new-passwords-'), [])
        summary = self.read_csv(self.files('fix-summary-')[0])
        self.assertEqual(len(summary), 1)
        self.assertEqual((summary[0]['site'], summary[0]['username'], summary[0]['case']), ('cange', 'rjeanty', '2'))
        self.assertGreater(int(summary[0]['encounters_since_merge']), 0)
        self.assertGreater(int(summary[0]['encounters_export']), 0)
        plan = self.read_csv([p for p in self.files('fix-plan-') if p.suffix == '.csv'][0])
        self.assertIn('since-merge', {r['source'] for r in plan})
        sql = [p for p in self.files('fix-plan-') if p.suffix == '.sql'][0].read_text()
        self.assertIn('-- entries: see fix-plan-', sql)
        self.assertNotIn('INSERT INTO fix_entry', sql)
        self.assertNoSecrets()

    def test_cli_clinical_left(self):
        """CLINLEFT is 0 after a normal run. It is a safety net for clinical references the moves miss; with the
        current SQL every export entry still on P is moved, so the test stands in a bug: the orders.orderer move
        is dropped from export_moves_sql. The order's orderer then stays on P: the summary counts it, the screen
        warns (counts only) and the run exits 1 (dry run and --apply), after finishing every group."""
        from unittest import mock
        self.assertEqual(self.run_cli(), 0, self.stdout)
        summary = self.read_csv(self.files('fix-summary-')[0])[0]
        self.assertEqual([summary[c] for c in ('clinical_left_encounter_provider', 'clinical_left_orderer',
                                               'clinical_left_dispenser')], ['0', '0', '0'])
        self.assertNotIn('WARNING', self.stdout)
        real = actions.export_moves_sql

        def without_orderer(*args, **kw):
            return ''.join(l for l in real(*args, **kw).splitlines(True) if 'SET t.orderer' not in l)

        for f in self.out.iterdir():
            f.unlink()
        with mock.patch('actions.export_moves_sql', without_orderer):
            self.assertEqual(self.run_cli(), 1, self.stdout)
            self.assertIn('WARNING: 1 clinical provider reference(s) from the site exports are still on the wrong '
                          'provider', self.stdout)
            self.assertIn('dry run: 1 group(s) rolled back', self.stdout)
            summary = self.read_csv(self.files('fix-summary-')[0])[0]
            self.assertEqual([summary[c] for c in ('clinical_left_encounter_provider', 'clinical_left_orderer',
                                                   'clinical_left_dispenser')], ['0', '1', '0'])
            for f in self.out.iterdir():
                f.unlink()
            self.assertEqual(self.run_cli(apply=True, confirm=self.database, include_case2=True), 1, self.stdout)
            self.assertIn('WARNING: 1 clinical', self.stdout)
            self.assertIn('applied: 1 group(s) committed', self.stdout)
        self.assertEqual(self.db.run("select orderer from orders where uuid = '%s';" % fake_site.FakeSite.order_uuid),
                         [['1']])
        self.assertNoSecrets()

    def test_cli_encounter_provider_changed_on_central(self):
        """Case 1: Central changed an imported encounter's provider after the merge (OpenMRS voids the old row and
        adds a new one). The voided imported row is the site person's history and moves to the new provider; the
        new row (made after the window) stays on P. EPCHANGED counts the voided row; a second non-voided row of the
        same role on P inside the window shows in EPAMBIG. Counts only on screen; not an error."""
        S = fake_site.FakeSite
        csv = self.site.csv_path
        csv.write_text(csv.read_text().replace('rjeanty,2,,,', 'rjeanty,1,rjeanty-cange,,'))
        ep1, replacement = fake_site.uid('ep-1'), fake_site.uid('ep-replacement')
        self.db.run("update encounter_provider set voided = 1, voided_by = 1, date_voided = '%(later)s', "
                    "void_reason = 'changed', changed_by = 1, date_changed = '%(later)s' where uuid = '%(ep1)s';"
                    "insert into encounter_provider (encounter_id, provider_id, encounter_role_id, creator, "
                    "date_created, uuid) values (1, 1, 1, 1, '%(later)s', '%(new)s');"
                    % dict(later=fake_site.LATER, ep1=ep1, new=replacement))
        self.assertEqual(self.run_cli(apply=True, confirm=self.database), 0, self.stdout)
        new_prov = self.db.run("select provider_id from provider where uuid = '%s';" % S.site_provider_uuid)[0][0]
        ep = dict(self.db.run("select uuid, provider_id from encounter_provider;"))
        self.assertEqual(ep[ep1], new_prov)
        self.assertEqual(ep[replacement], '1')
        self.assertEqual(ep[S.late_ep_uuid], '1')
        summary = self.read_csv(self.files('fix-summary-')[0])[0]
        self.assertEqual((summary['encounter_providers_voided_since_merge'],
                          summary['encounters_with_several_provider_rows']), ('1', '0'))
        self.assertIn('encounter providers: 1 voided on ZL Central since the merge (moved with their history), '
                      '0 encounter(s) with more than one matching provider row', self.stdout)
        self.assertEqual(summary['encounter_providers_after_window'], '0')   # ep-1 was in the window
        self.assertNotIn('WARNING', self.stdout)
        self.assertNoSecrets()
        # EPAMBIG: two non-voided imported rows of the same role on P (the report SQL alone)
        self.db.run("update encounter_provider set provider_id = 1, voided = 0 where uuid = '%s';"
                    "insert into encounter_provider (encounter_id, provider_id, encounter_role_id, creator, "
                    "date_created, uuid) values (1, 1, 1, 3, '%s', '%s');"
                    % (ep1, fake_site.LOCAL_T, fake_site.uid('ep-twin')))
        st = inputs.load_settings(self.site.settings_path)
        entries = exports.collect_entries(st.sites['cange'].exports, {S.site_user_uuid}, {S.site_provider_uuid},
                                          st.server_timezone)
        out = self.db.run(actions.load_entries_sql(entries, 'k')
                          + actions.ep_report_sql('k', db.discover_schema(self.db), 1, '2026-10-22 17:47:00'))
        self.assertEqual(db.tagged(out, 'EPAMBIG'), [['k', '1']])
        self.assertEqual(db.tagged(out, 'EPCHANGED'), [['k', '0']])

    def test_cli_encounter_provider_after_window_warning(self):
        """Case 1 dry run: the imported encounter provider's row was created 3 days after the merge (outside the
        window): it is left on P, EPLATE goes to the summary and a WARNING to the screen (after the clinical one),
        and the run exits 1 like CLINLEFT."""
        csv = self.site.csv_path
        csv.write_text(csv.read_text().replace('rjeanty,2,,,', 'rjeanty,1,rjeanty-cange,,'))
        self.db.run("update encounter_provider set date_created = '2026-10-25 18:00:00' where uuid = '%s';"
                    % fake_site.uid('ep-1'))
        self.assertEqual(self.run_cli(), 1, self.stdout)
        self.assertEqual(self.read_csv(self.files('fix-summary-')[0])[0]['encounter_providers_after_window'], '1')
        self.assertIn('WARNING: 1 encounter provider(s) from the site exports are still on the wrong provider because '
                      'their row was created after the merge window; check merge_time for cange and whether its '
                      'import finished within 10 hours of it (see README)', self.stdout)
        self.assertNotIn('NOTE:', self.stdout)
        self.assertIn('dry run: 1 group(s) rolled back', self.stdout)
        self.assertNoSecrets()

    def test_cli_case2_file(self):
        self.db.run(fake_site.add_sspe(self.site))
        self.assertEqual(self.run_cli(), 0, self.stdout)
        path = self.files('fix-case2-')[0]
        rows = self.read_csv(path)
        self.assertEqual(list(rows[0]), ['site', 'username', 'item', 'name', 'count'])
        by_item = {}
        for r in rows:
            by_item.setdefault(r['item'], []).append((r['name'], r['count']))
        self.assertIn(by_item['end_state'][0][0], ('retired', 'reset'))
        self.assertEqual(by_item['later_site'], [('sspe', '3')])   # entries excluded from the since-merge moves
        self.assertEqual(by_item['encounter_location'], [('Test Clinic', '1')])
        self.assertEqual({r['site'] for r in rows}, {'cange'})
        self.assertNoSecrets()

    def test_cli_apply_requires_confirm_db(self):
        snap = self.db.run("select count(*) from users; select count(*) from encounter;")
        for confirm in (None, 'wrong_db'):
            self.assertEqual(self.run_cli(apply=True, confirm=confirm, include_case2=True), 2)
            self.assertEqual(self.db.run("select count(*) from users; select count(*) from encounter;"), snap)
        self.assertEqual(self.files('fix-changes-'), [])
        self.assertEqual(self.files('new-passwords-'), [])

    def test_cli_problems_stop_everything(self):
        csv = self.site.csv_path
        csv.write_text(csv.read_text().replace('rjeanty,2,,,', 'rjeanty,1,,,'))   # case 1 without new_username
        before = self.db.run("select count(*) from users;")
        self.assertEqual(self.run_cli(), 1)
        self.assertEqual(self.db.run("select count(*) from users;"), before)
        problems = self.files('fix-problems-')
        self.assertEqual(len(problems), 1)
        self.assertEqual(problems[0].stat().st_mode & 0o777, 0o600)
        self.assertIn('cange rjeanty: new_username is empty', problems[0].read_text())
        self.assertEqual(self.files('fix-plan-'), [])
        self.assertNoSecrets()

    def test_cli_other_persons_provider_mapped_onto_p_stops_the_row(self):
        """Another person's site provider mapped onto P (not a CSV row of the site): the row is a problem, and
        nothing runs (dry run and --apply)."""
        fake_site.add_other_person_provider(self.site)
        tables = [t for (t,) in self.db.run('show tables;')]
        before = self.db.run('checksum table %s;' % ', '.join(tables))
        for kw in ({}, dict(apply=True, confirm=self.database, include_case2=True)):
            self.assertEqual(self.run_cli(**kw), 1, self.stdout)
            self.assertEqual(self.db.run('checksum table %s;' % ', '.join(tables)), before)
            problems = self.files('fix-problems-')
            self.assertEqual([f.read_text() for f in problems], ['cange rjeanty: %s\n' % checks.OTHER_PROVIDER_MAPPED])
            self.assertEqual(self.files('fix-plan-'), [])
            self.assertNoSecrets()
            problems[0].unlink()

    def test_cli_non_row_problem_written_as_is(self):
        ini = self.site.settings_path
        ini.write_text(ini.read_text().replace('acting_user = admin', 'acting_user = nobody'))
        self.assertEqual(self.run_cli(), 1)
        self.assertIn('acting user not found on the target', self.files('fix-problems-')[0].read_text())
        self.assertNoSecrets('nobody')

    def test_cli_apply_skips_case2_without_flag(self):
        S = fake_site.FakeSite
        before = self.db.run("select * from users order by user_id;")
        self.assertEqual(self.run_cli(apply=True, confirm=self.database), 0, self.stdout)
        self.assertEqual(self.db.run("select * from users order by user_id;"), before)
        self.assertEqual(self.db.run("select count(*) from users where uuid = '%s';" % S.site_user_uuid), [['0']])
        self.assertIn('1 case 2 group(s) skipped', self.stdout)
        self.assertEqual(self.read_csv(self.files('fix-summary-')[0]), [])
        notes = [r for r in self.read_csv(self.files('fix-case2-')[0]) if r['item'] == 'note']
        self.assertEqual(len(notes), 1)
        self.assertIn('reactivated', notes[0]['name'])
        self.assertEqual(self.read_csv(self.files('new-passwords-')[0]), [])
        self.assertNoSecrets()

    def test_cli_apply_with_case2(self):
        S = fake_site.FakeSite
        self.assertEqual(self.run_cli(apply=True, confirm=self.database, include_case2=True), 0, self.stdout)
        self.assertEqual(self.db.run("select username from users where uuid = '%s';" % S.site_user_uuid),
                         [['rjeanty']])
        for prefix in ('fix-changes-', 'new-passwords-', 'fix-summary-'):
            files = self.files(prefix)
            self.assertEqual(len(files), 1)
            self.assertEqual(files[0].stat().st_mode & 0o777, 0o600)
        pw = self.read_csv(self.files('new-passwords-')[0])
        self.assertEqual(list(pw[0]), ['username', 'temporary_password', 'status'])
        self.assertEqual({r['status'] for r in pw}, {'committed'})
        self.assertNoSecrets(*[r['temporary_password'] for r in pw])

    def test_cli_site_in_file_names(self):
        self.assertEqual(self.run_cli('--site', 'cange'), 0, self.stdout)
        self.assertTrue(self.files('fix-summary-cange-'))
        self.assertTrue(self.files('fix-case2-cange-'))

    def test_cli_mysql_error_part_way(self):
        from unittest import mock
        S = fake_site.FakeSite
        self.as_case1_with_hsn()
        real = actions.build_plans

        def faulty(*a, **kw):
            plans = real(*a, **kw)
            plans[1].sql += 'SELECT * FROM no_such_table;\n'
            return plans

        with mock.patch.object(actions, 'build_plans', faulty):
            self.assertEqual(self.run_cli(apply=True, confirm=self.database), 3, self.stdout)
        self.assertIn('1 group(s) committed, 1 not', self.stdout)
        self.assertIsNotNone(self.db.run("select user_id from users where uuid = '%s';" % S.site_user_uuid)[0])
        self.assertEqual(self.db.run("select count(*) from users where uuid = '%s';" % S.hsn_user_uuid), [['0']])
        changes = self.read_csv(self.files('fix-changes-')[0])
        self.assertTrue(changes)
        self.assertEqual({r['site'] for r in changes}, {'cange'})
        pw = self.read_csv(self.files('new-passwords-')[0])
        self.assertEqual([(r['username'], r['status']) for r in pw], [('rjeanty-cange', 'committed'),
                                                                       ('rjeanty-hsn', 'not committed')])
        problems = self.files('fix-problems-')[0]
        self.assertEqual(problems.stat().st_mode & 0o777, 0o600)
        self.assertIn('1146', problems.read_text())
        self.assertNoSecrets(*[r['temporary_password'] for r in pw])
        # the change log of the committed group only, and its undo
        log = self.read_csv(self.files('fix-log-')[0])
        self.assertTrue(log)
        self.assertEqual({r['grp'] for r in log}, {S.site_user_uuid})
        self.assertIn('-- fix-user-mappings: undo of run', self.files('fix-undo-')[0].read_text())
        self.assertIn('change log: %d row(s) in fix_user_mappings_log' % len(log), self.stdout)
        self.assertIn('Check again later and write the change log and undo script again from the database: '
                      '--write-undo ', self.stdout)

    def test_cli_locked_users(self):
        import fix_user_mappings
        self.db.run("update users set retired = 1, retire_reason = '%s' where user_id = 4;"
                    % fix_user_mappings.LOCK_REASON)
        self.assertEqual(self.run_cli(), 0, self.stdout)
        self.assertIn('users are locked', self.stdout)

    def test_cli_timings(self):
        self.assertEqual(self.run_cli(), 0, self.stdout)
        for phase in ('reading exports', 'checks', 'running the script', 'writing files'):
            self.assertRegex(self.stdout, r'%s: [0-9.]+ s' % phase)

    def test_cli_mysql_unavailable(self):
        import subprocess
        for command in ('false', '/nonexistent/mysql-binary'):
            self.out = Path(self.tmp.name) / ('out-' + command.strip('/').replace('/', '_'))
            self.out.mkdir()
            argv = ['--settings', str(self.site.settings_path), '--mysql', command, '--out', str(self.out)]
            proc = subprocess.run([sys.executable, str(Path(__file__).parent / 'fix_user_mappings.py')] + argv,
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 4, proc.stdout + proc.stderr)
            self.assertNotIn('Traceback', proc.stdout + proc.stderr)
            err = self.files('fix-error-')
            self.assertEqual(len(err), 1)
            self.assertEqual(err[0].stat().st_mode & 0o777, 0o600)
            self.assertIn('Traceback', err[0].read_text())

    def test_cli_interrupted_run_rechecks_accounts(self):
        """Ctrl-C during the run: the passwords file is rewritten from what the database holds afterwards."""
        from unittest import mock
        with mock.patch.object(db.Mysql, 'run', autospec=True, side_effect=lambda self_, sql, real=db.Mysql.run:
                               (_ for _ in ()).throw(KeyboardInterrupt()) if 'START TRANSACTION' in sql
                               else real(self_, sql)):
            self.assertEqual(self.run_cli(apply=True, confirm=self.database, include_case2=True), 3, self.stdout)
        pw = self.read_csv(self.files('new-passwords-')[0])
        self.assertEqual({r['status'] for r in pw}, {'not committed'})
        self.assertEqual(self.files('fix-changes-'), [])
        self.assertIn('--write-undo ', self.stdout)
        self.assertNoSecrets(*[r['temporary_password'] for r in pw])

    def test_cli_commit_without_done_line_is_committed(self):
        """The connection drops after a COMMIT but before its DONE line arrives: the account exists, so its
        password is 'committed', not 'not committed'."""
        from unittest import mock
        real = db.Mysql.run

        def lost(self_, sql):
            rows = real(self_, sql)
            if 'START TRANSACTION' in sql:
                raise db.MysqlError('Lost connection to MySQL server', [r for r in rows if r[0] != 'DONE'])
            return rows

        with mock.patch.object(db.Mysql, 'run', autospec=True, side_effect=lost):
            self.assertEqual(self.run_cli(apply=True, confirm=self.database, include_case2=True), 3, self.stdout)
        pw = self.read_csv(self.files('new-passwords-')[0])
        self.assertEqual([r['status'] for r in pw], ['committed'])
        self.assertNoSecrets(*[r['temporary_password'] for r in pw])

    def test_cli_recheck_fails_not_confirmed(self):
        """The run fails and the database cannot be asked afterwards either: 'not confirmed'."""
        from unittest import mock
        state = {'failed': False}
        real = db.Mysql.run

        def down(self_, sql):
            if 'START TRANSACTION' in sql:
                state['failed'] = True
            if state['failed']:
                raise db.MysqlError('Lost connection to MySQL server', [])
            return real(self_, sql)

        with mock.patch.object(db.Mysql, 'run', autospec=True, side_effect=down):
            self.assertEqual(self.run_cli(apply=True, confirm=self.database, include_case2=True), 3, self.stdout)
        pw = self.read_csv(self.files('new-passwords-')[0])
        self.assertEqual({r['status'] for r in pw}, {'not confirmed'})

    def test_cli_prints_database(self):
        self.assertEqual(self.run_cli(), 0, self.stdout)
        self.assertIn('connected database: %s' % self.database, self.stdout)

    def test_cli_existing_file_not_overwritten(self):
        import fix_user_mappings
        from unittest import mock
        with mock.patch('fix_user_mappings.datetime') as dt:
            dt.now.return_value.strftime.return_value = 'fixed'
            self.assertEqual(self.run_cli(), 0, self.stdout)
            self.assertEqual(self.run_cli(), 4, self.stdout)
        self.assertIn('exists already', self.stdout)

    def test_cli_confirm_db_checked_in_dry_run(self):
        self.assertEqual(self.run_cli(confirm='wrong_db'), 2)
        self.assertEqual(self.files('fix-plan-'), [])

    def test_cli_files_listed_once(self):
        self.assertEqual(self.run_cli(), 0, self.stdout)
        line = [l for l in self.stdout.split('\n') if l.startswith('files:')][0]
        self.assertEqual(line.count('-entries.tsv'), 1)
        self.assertIn('group(s)', self.stdout)

    def test_cli_failed_rewrite_keeps_pending_file(self):
        from unittest import mock
        with mock.patch('fix_user_mappings.os.replace', side_effect=OSError('disk full')):
            self.assertEqual(self.run_cli(apply=True, confirm=self.database, include_case2=True), 4, self.stdout)
        pw = self.files('new-passwords-')
        self.assertEqual([p.name for p in pw if p.suffix == '.tmp'], [])
        rows = self.read_csv([p for p in pw if p.suffix == '.csv'][0])
        self.assertEqual({r['status'] for r in rows}, {'pending'})
        self.assertTrue(rows[0]['temporary_password'])
        self.assertIn('OSError', self.stdout)
        self.assertNoSecrets(*[r['temporary_password'] for r in rows])

    def test_cli_interrupt_outside_run_after_pending(self):
        from unittest import mock
        with mock.patch('fix_user_mappings.actions.parse_counts', side_effect=KeyboardInterrupt):
            self.assertEqual(self.run_cli(apply=True, confirm=self.database, include_case2=True), 3, self.stdout)
        self.assertNotIn('Traceback', self.stdout)
        self.assertEqual({r['status'] for r in self.read_csv(self.files('new-passwords-')[0])}, {'pending'})

    def test_cli_interrupt_before_pending_exits_130(self):
        from unittest import mock
        with mock.patch('fix_user_mappings.checks.db_problems', side_effect=KeyboardInterrupt):
            self.assertEqual(self.run_cli(), 130, self.stdout)
        self.assertNotIn('Traceback', self.stdout)


class VerifyTest(CliBase):
    """--verify after --apply: read-only checks per row, written to fix-verify-<time>.csv."""

    def verify_rows(self, *args, code=0, include_case2=True):
        """Run --verify; check the exit code and the file; return {(site, check): (ok, detail)}."""
        for old in self.files('fix-verify-'):
            old.unlink()
        self.assertEqual(self.run_cli('--verify', *args, include_case2=include_case2), code, self.stdout)
        files = self.files('fix-verify-')
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].stat().st_mode & 0o777, 0o600)
        rows = self.read_csv(files[0])
        self.assertTrue(rows)
        self.assertEqual(list(rows[0]), ['site', 'username', 'check', 'ok', 'detail'])
        self.assertNoSecrets()
        return {(r['site'], r['check']): (r['ok'], r['detail']) for r in rows}

    def apply(self, *args, include_case2=True):
        self.assertEqual(self.run_cli(*args, apply=True, confirm=self.database, include_case2=include_case2), 0,
                         self.stdout)

    def test_verify_passes_after_apply(self):
        self.db.run(fake_site.add_sspe(self.site))   # a later site's import under X / P stays on X
        self.apply()
        checks_ = self.verify_rows()
        self.assertEqual({k: v for k, v in checks_.items() if v[0] != 'yes'}, {})
        self.assertEqual({c for _, c in checks_},
                         {'account_exists', 'provider_exists', 'usernames', 'force_password', 'export_entries_moved',
                          'nothing_left_on_x', 'clinical_left_on_p', 'since_merge_moved', 'retired_and_wiped'})
        self.assertEqual(checks_[('cange', 'clinical_left_on_p')],
                         ('yes', 'encounter_provider=0 orders=0 medication_dispense=0'))
        self.assertIn('reset', checks_[('cange', 'retired_and_wiped')][1])
        self.assertIn('passed', self.stdout)

    def test_second_provider_of_the_site_person_moves_and_verifies(self):
        """The site person had two providers, both mapped onto P (only one in the CSV). Case 2 apply: the second
        provider's encounter provider and order (dated before the merge, so the since-merge moves would miss them)
        move to the new provider with the first one's; CLINLEFT is 0 and every verify check passes. Put back on P,
        verify's clinical_left_on_p sees the second provider's order."""
        S = fake_site.FakeSite
        self.db.run(fake_site.add_second_provider(self.site))
        self.apply()
        new_prov = self.db.run("select provider_id from provider where uuid = '%s';" % S.site_provider_uuid)[0][0]
        self.assertEqual(self.db.run("select provider_id from encounter_provider where uuid in ('%s', '%s');"
                                     % (S.second_ep_uuid, fake_site.uid('ep-1'))), [[new_prov], [new_prov]])
        self.assertEqual(self.db.run("select orderer from orders where uuid in ('%s', '%s');"
                                     % (S.second_order_uuid, S.order_uuid)), [[new_prov], [new_prov]])
        summary = self.read_csv(self.files('fix-summary-')[0])[0]
        self.assertEqual([summary[c] for c in ('clinical_left_encounter_provider', 'clinical_left_orderer',
                                               'clinical_left_dispenser', 'encounter_providers_after_window')],
                         ['0', '0', '0', '0'])
        checks_ = self.verify_rows()
        self.assertEqual({k: v for k, v in checks_.items() if v[0] != 'yes'}, {})
        self.db.run("update orders set orderer = 1 where uuid = '%s';" % S.second_order_uuid)
        checks_ = self.verify_rows(code=1)
        self.assertEqual(checks_[('cange', 'clinical_left_on_p')],
                         ('no', 'encounter_provider=0 orders=1 medication_dispense=0'))

    def test_verify_later_site_encounter_provider_shifted(self):
        """verify's since_merge_moved uses the same exclusion: a later site's encounter provider whose date the
        import shifted stays on P and is not counted as left on P."""
        self.db.run(fake_site.add_sspe(self.site))
        self.db.run("update encounter_provider set date_created = date_add(date_created, interval 1 hour) "
                    "where uuid = '%s';" % fake_site.FakeSite.sspe_ep_uuid)
        self.apply()
        checks_ = self.verify_rows()
        self.assertEqual(checks_[('cange', 'since_merge_moved')], ('yes', 'left_on_x=0'))
        self.assertEqual(self.db.run("select provider_id from encounter_provider where uuid = '%s';"
                                     % fake_site.FakeSite.sspe_ep_uuid), [['1']])

    def test_verify_clinical_after_shifted_encounter_provider(self):
        """An encounter provider whose date the import shifted by an hour is moved by --apply and verify agrees;
        an order put back on P fails clinical_left_on_p."""
        self.db.run("update encounter_provider set date_created = date_add(date_created, interval 1 hour) "
                    "where uuid = '%s';" % fake_site.uid('ep-1'))
        self.apply()
        checks_ = self.verify_rows()
        self.assertEqual(checks_[('cange', 'clinical_left_on_p')][0], 'yes')
        self.assertEqual(checks_[('cange', 'export_entries_moved')][0], 'yes')
        self.db.run("update orders set orderer = 1 where uuid = '%s';" % fake_site.FakeSite.order_uuid)
        checks_ = self.verify_rows(code=1)
        self.assertEqual(checks_[('cange', 'clinical_left_on_p')],
                         ('no', 'encounter_provider=0 orders=1 medication_dispense=0'))

    def test_verify_fails_on_broken_state(self):
        self.apply()
        self.db.run("update obs set creator = 3 where uuid = '%s';" % fake_site.FakeSite.obs1_uuid)
        checks_ = self.verify_rows(code=1)
        self.assertEqual(checks_[('cange', 'nothing_left_on_x')][0], 'no')
        self.assertIn('still_x=1', checks_[('cange', 'nothing_left_on_x')][1])
        self.assertEqual(checks_[('cange', 'export_entries_moved')][0], 'no')
        self.assertEqual(checks_[('cange', 'account_exists')][0], 'yes')

    def test_verify_creator_left_on_x_with_drifted_date_fails(self):
        """A creator entry still on X is 'still on X' whatever its date: a move apply missed is never passed as
        'changed after the merge'."""
        self.apply()
        self.db.run("update obs set creator = 3, date_created = date_add(date_created, interval 1 hour) "
                    "where uuid = '%s';" % fake_site.FakeSite.obs1_uuid)
        checks_ = self.verify_rows(code=1)
        self.assertEqual(checks_[('cange', 'export_entries_moved')][0], 'no')
        self.assertIn('still_x=1', checks_[('cange', 'export_entries_moved')][1])
        self.assertEqual(checks_[('cange', 'nothing_left_on_x')], ('no', 'still_x=1'))

    def test_verify_refuses_case2_reactivated_by_another_site(self):
        """verify refuses the input --apply refuses: a case 2 row whose X another site's merge reactivated."""
        self.db.run(fake_site.add_sspe(self.site))
        ini = self.site.settings_path
        ini.write_text(ini.read_text().replace('[sspe]\nretired_log = none\n', '[sspe]\nretired_log = retired-sspe.csv\n'))
        (ini.parent / 'retired-sspe.csv').write_text('target_uuid,target_username,retire_reason\n%s,x,y\n'
                                                     % fake_site.FakeSite.central_user_uuid)
        self.assertEqual(self.run_cli('--verify'), 1, self.stdout)
        self.assertEqual(self.files('fix-verify-'), [])
        self.assertIn(REACTIVATED % ('cange', 'sspe'), self.files('fix-problems-')[0].read_text())

    def test_verify_before_apply_fails(self):
        """Before any apply: the HSN case 1 row fails; the untouched Cange case 2 row is 'case 2 not applied yet'."""
        self.db.run(fake_site.add_hsn(self.site, same_person=False))
        hsn_csv = self.site.settings_path.parent / 'hsn.csv'
        hsn_csv.write_text(hsn_csv.read_text().replace('rjeanty,2,,', 'rjeanty,1,rjeanty-hsn,'))
        checks_ = self.verify_rows(code=1)
        self.assertEqual(checks_[('hsn', 'account_exists')][0], 'no')
        self.assertEqual(checks_[('hsn', 'nothing_left_on_x')][0], 'no')
        cange = {c: v for (site, c), v in checks_.items() if site == 'cange'}
        self.assertEqual(set(cange.values()), {('yes', 'case 2 not applied yet')})
        self.assertIn('since_merge_moved', cange)

    def test_verify_is_read_only(self):
        self.db.run(fake_site.add_sspe(self.site))
        self.apply()
        snapshot = TransactionTest.snapshot
        before = snapshot(self)
        scripts = []
        real = db.Mysql.run

        def record(self_, sql):
            scripts.append(sql)
            return real(self_, sql)

        from unittest import mock
        with mock.patch.object(db.Mysql, 'run', autospec=True, side_effect=record):
            self.verify_rows()
        self.assertEqual(snapshot(self), before)
        import re
        allowed = ('SELECT', 'SET', 'PREPARE', 'EXECUTE', 'DEALLOCATE', 'START', 'ROLLBACK')
        for script in scripts:
            self.assertIsNone(re.search(r'\b(UPDATE|DELETE|REPLACE|DROP|ALTER|TRUNCATE|COMMIT|GRANT|RENAME)\b',
                                        script, re.I))
            for stmt in [s.strip() for s in script.split(';\n') if s.strip()]:
                if stmt.upper().startswith('INSERT'):
                    self.assertTrue(stmt.startswith('INSERT INTO fix_entry '), stmt[:60])
                else:
                    self.assertIn(stmt.split()[0].upper(), allowed, stmt[:60])
            for m in re.finditer(r'\bCREATE\b', script, re.I):
                self.assertEqual(script[m.start():m.start() + 37], 'CREATE TEMPORARY TABLE IF NOT EXISTS ')
        self.assertTrue(any('fix_entry' in s for s in scripts))
        self.assertTrue(any('START TRANSACTION READ ONLY;\n' in s for s in scripts))
        for stmt in [s.strip() for script in scripts for s in script.split(';\n')]:
            if stmt.upper().startswith('START'):
                self.assertEqual(stmt, 'START TRANSACTION READ ONLY')

    def test_verify_case2_later_central_work_is_not_a_failure(self):
        """After the swap X is the ZL Central person's again: their new work stays on X and passes; something X
        did between the merge and the swap that is still on X fails since_merge_moved."""
        S = fake_site.FakeSite
        self.apply()
        self.db.run("insert into encounter (encounter_id, patient_id, visit_id, encounter_datetime, creator, "
                    "date_created, uuid) values (20, 5, 1, now(), 3, date_add(now(), interval 1 hour), '%s');"
                    % fake_site.uid('enc-central-after-fix'))
        checks_ = self.verify_rows()
        self.assertEqual(checks_[('cange', 'since_merge_moved')][0], 'yes')
        self.db.run("update encounter set creator = 3 where uuid = '%s';" % S.late_enc_uuid)
        checks_ = self.verify_rows(code=1)
        self.assertEqual(checks_[('cange', 'since_merge_moved')], ('no', 'left_on_x=1'))
        self.assertEqual(checks_[('cange', 'nothing_left_on_x')][0], 'yes')

    def test_verify_case1_pending_then_decided_by_case2(self):
        """An HSN case 1 group on an X whose Cange case 2 group has not run: retired_and_wiped is 'pending case 2'
        (ok); after the case 2 run, 'decided by case 2', and the case 2 row checks X retired."""
        S = fake_site.FakeSite
        self.db.run(fake_site.add_hsn(self.site, same_person=False))
        hsn_csv = self.site.settings_path.parent / 'hsn.csv'
        hsn_csv.write_text(hsn_csv.read_text().replace('rjeanty,2,,', 'rjeanty,1,rjeanty-hsn,'))
        ini = self.site.settings_path
        ini.write_text(ini.read_text().replace('[cange]\nretired_log = none\n', '[cange]\nretired_log = retired.csv\n'))
        (ini.parent / 'retired.csv').write_text('target_uuid,target_username,retire_reason\n%s,x,y\n'
                                                % S.central_user_uuid)
        self.apply('--site', 'hsn', include_case2=False)
        checks_ = self.verify_rows('--site', 'hsn', include_case2=False)
        self.assertEqual(checks_[('hsn', 'retired_and_wiped')], ('yes', 'pending case 2'))
        self.assertEqual({s for s, _ in checks_}, {'hsn'})
        self.assertTrue(self.files('fix-verify-hsn-'))
        self.apply('--site', 'cange')
        checks_ = self.verify_rows()
        self.assertEqual({k: v for k, v in checks_.items() if v[0] != 'yes'}, {})
        self.assertEqual(checks_[('hsn', 'retired_and_wiped')], ('yes', 'decided by case 2'))
        self.assertIn('retired', checks_[('cange', 'retired_and_wiped')][1])

    def test_verify_case1_retired_and_wiped(self):
        self.as_case1_with_hsn()
        self.apply(include_case2=False)
        checks_ = self.verify_rows(include_case2=False)
        self.assertEqual({k: v for k, v in checks_.items() if v[0] != 'yes'}, {})
        self.assertIn(('cange', 'retired_and_wiped'), checks_)
        self.assertIn(('hsn', 'force_password'), checks_)
        self.db.run("update users set password = 'x' where user_id = 3;")
        checks_ = self.verify_rows(code=1, include_case2=False)
        self.assertEqual(checks_[('cange', 'retired_and_wiped')][0], 'no')

    def test_verify_case2_not_applied_yet_without_flag(self):
        checks_ = self.verify_rows(include_case2=False)
        self.assertEqual(set(checks_.values()), {('yes', 'case 2 not applied yet')})
        self.assertEqual({c for _, c in checks_},
                         {'account_exists', 'provider_exists', 'usernames', 'force_password', 'export_entries_moved',
                          'nothing_left_on_x', 'clinical_left_on_p', 'since_merge_moved', 'retired_and_wiped'})
        self.assertIn('1 row(s): case 2 not applied yet', self.stdout)

    def test_verify_case2_partly_applied_fails(self):
        """Half states are not 'not applied yet': the new account without the rename, or the rename alone."""
        S = fake_site.FakeSite
        self.db.run("insert into person (person_id, gender, creator, date_created, uuid) values "
                    "(50, 'F', 1, now(), '%s');"
                    "insert into users (user_id, system_id, username, creator, date_created, person_id, uuid) "
                    "values (50, '50-1', 'rjeanty-fixtmp', 1, now(), 50, '%s');"
                    % (S.site_person_uuid, S.site_user_uuid))
        checks_ = self.verify_rows(code=1)
        self.assertEqual(checks_[('cange', 'since_merge_moved')], ('no', 'case 2 partly applied'))
        self.assertEqual(checks_[('cange', 'retired_and_wiped')], ('no', 'case 2 partly applied'))
        self.db.run("delete from users where user_id = 50; update users set username = 'rjeanty-central' "
                    "where user_id = 3;")
        checks_ = self.verify_rows(code=1)
        self.assertEqual(checks_[('cange', 'since_merge_moved')], ('no', 'case 2 partly applied'))

    def test_verify_swap_time_unknown_fails(self):
        self.apply()
        self.db.run("update users set date_changed = NULL where user_id = 3;")
        checks_ = self.verify_rows(code=1)
        self.assertEqual(checks_[('cange', 'since_merge_moved')], ('no', 'swap time unknown'))

    def test_verify_reset_needs_a_new_login_and_no_lockout(self):
        S = fake_site.FakeSite
        self.apply()
        x = self.db.run("select password, salt from users where user_id = 3;")[0]
        self.db.run("update users x join users n on n.uuid = '%s' set x.password = n.password, x.salt = n.salt "
                    "where x.user_id = 3;" % S.site_user_uuid)
        checks_ = self.verify_rows(code=1)
        self.assertEqual(checks_[('cange', 'retired_and_wiped')], ('no', 'not reset'))
        self.db.run("update users set password = '%s', salt = '%s' where user_id = 3;"
                    "insert into user_property values (3, 'lockoutTimestamp', '1');" % tuple(x))
        checks_ = self.verify_rows(code=1)
        self.assertEqual(checks_[('cange', 'retired_and_wiped')], ('no', 'not reset'))

    def test_verify_case2_retired_needs_lockout_and_force_gone(self):
        S = fake_site.FakeSite
        self.db.run(fake_site.add_hsn(self.site))
        ini = self.site.settings_path
        ini.write_text(ini.read_text().replace('[cange]\nretired_log = none\n', '[cange]\nretired_log = retired.csv\n'))
        (ini.parent / 'retired.csv').write_text('target_uuid,target_username,retire_reason\n%s,x,y\n'
                                                % S.central_user_uuid)
        self.apply()
        self.assertEqual(self.verify_rows()[('cange', 'retired_and_wiped')], ('yes', 'retired and wiped'))
        for prop in ('loginAttempts', 'forcePassword'):
            self.db.run("insert into user_property values (3, '%s', 'true');" % prop)
            checks_ = self.verify_rows(code=1)
            self.assertEqual(checks_[('cange', 'retired_and_wiped')], ('no', 'not retired and wiped'), prop)
            self.db.run("delete from user_property where user_id = 3 and property = '%s';" % prop)

    def test_verify_read_only_with_autocommit_off(self):
        """A client with autocommit off: the queries still run in a read-only transaction (a write is refused)."""
        import verify as verify_mod
        from unittest import mock
        self.apply()
        words = shlex.split(COMMAND)
        command = ' '.join(shlex.quote(w) for w in words[:-1] + ['--init-command=SET autocommit=0', words[-1]])
        self.assertEqual(db.Mysql(command).run('select @@autocommit;'), [['0']])
        st = inputs.load_settings(self.site.settings_path)
        all_rows = [r for s_ in st.sites.values() for r in inputs.load_rows(s_)]
        self.assertEqual(checks.provider_set_problems(all_rows, st), [])
        groups = inputs.build_groups(all_rows, st)
        selected = inputs.select_site(groups, None)
        entries = actions.collect_by_site(st, actions.entry_sources(selected, st))
        real = verify_mod._group_sql

        def with_write(*a, **kw):
            load, query = real(*a, **kw)
            return load, query + 'UPDATE users SET retired = retired WHERE user_id = 1;\n'

        with mock.patch.object(verify_mod, '_group_sql', with_write):
            with self.assertRaises(db.MysqlError) as cm:
                verify_mod.verify(selected, st, db.discover_schema(self.db), entries, db.Mysql(command),
                                  all_groups=groups)
        self.assertIn('1792', cm.exception.message)
        # unpatched, the same command passes
        results = verify_mod.verify(selected, st, db.discover_schema(self.db), entries, db.Mysql(command),
                                    all_groups=groups)
        self.assertEqual([c for c in results if not c.ok], [])

    def test_verify_no_export_entries_is_visible(self):
        self.apply()
        empty = self.site.settings_path.parent / 'empty-export'
        empty.mkdir()
        ini = self.site.settings_path
        ini.write_text(ini.read_text().replace('exports = export\n', 'exports = empty-export\n'))
        checks_ = self.verify_rows()
        self.assertEqual(checks_[('cange', 'export_entries_moved')], ('yes', 'no export entries'))
        self.assertIn('1 row(s) with no export entries', self.stdout)

    def test_verify_later_site_settings_problem(self):
        self.db.run(fake_site.add_hsn(self.site))
        ini = self.site.settings_path
        ini.write_text(ini.read_text().replace('user_mappings = hsn_user_mappings.csv\n', ''))
        self.assertEqual(self.run_cli('--verify'), 1, self.stdout)
        self.assertIn('case 2 needs user_mappings, provider_mappings and exports for later site hsn',
                      self.files('fix-problems-')[0].read_text())
        self.assertEqual(self.files('fix-verify-'), [])

    def test_verify_later_row_central_missing_fails(self):
        S = fake_site.FakeSite
        self.db.run(fake_site.add_hsn(self.site))
        self.site.csv_path.write_text(self.site.csv_path.read_text().replace('rjeanty,2,,,', 'rjeanty,1,rjeanty-cange,,'))
        hsn_csv = self.site.settings_path.parent / 'hsn.csv'
        hsn_csv.write_text(hsn_csv.read_text().replace('rjeanty,2,,', 'rjeanty,1,rjeanty-hsn,'))
        self.apply(include_case2=False)
        self.assertEqual({k: v for k, v in self.verify_rows().items() if v[0] != 'yes'}, {})
        # a CSV Central provider that provider_mappings does not map the site provider onto: --verify refuses the input
        hsn_csv.write_text(hsn_csv.read_text().replace(S.central_provider_uuid, fake_site.uid('no-such-provider')))
        for old in self.files('fix-verify-') + self.files('fix-problems-'):
            old.unlink()
        self.assertEqual(self.run_cli('--verify'), 1, self.stdout)
        self.assertIn('hsn rjeanty: ' + checks.PROVIDER_NOT_MAPPED, self.files('fix-problems-')[0].read_text())
        self.assertEqual(self.files('fix-verify-'), [])

    def test_verify_with_apply_is_usage_error(self):
        self.assertEqual(self.run_cli('--verify', apply=True, confirm=self.database), 2)

    def test_verify_db_error_exit_4(self):
        import subprocess
        argv = ['--settings', str(self.site.settings_path), '--mysql', 'false', '--out', str(self.out), '--verify']
        proc = subprocess.run([sys.executable, str(Path(__file__).parent / 'fix_user_mappings.py')] + argv,
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 4, proc.stdout + proc.stderr)
        self.assertNotIn('Traceback', proc.stdout + proc.stderr)


class LockTest(CliBase):
    """--lock-users / --unlock-users: retire everyone but the acting user, then bring back exactly those."""

    def lock(self, *args):
        return self.run_cli('--lock-users', *args, confirm=self.database)

    def unlock(self):
        return self.run_cli('--unlock-users', confirm=self.database)

    def users(self):
        return {r[0]: r[1:] for r in self.db.run(
            "select username, retired, retire_reason, retired_by from users "
            "order by user_id;")}

    def test_lock_then_unlock(self):
        import lock
        self.db.run("update users set retired = 1, retire_reason = 'Temp - migrating data' where user_id = 4;")
        self.assertEqual(self.lock(), 0, self.stdout)
        u = self.users()
        self.assertEqual(u['admin'], ['0', None, None])
        self.assertEqual(u['ccIntegrationUser'], ['0', None, None])
        self.assertEqual(u['rjeanty'], ['1', lock.LOCK_REASON, '1'])
        self.assertEqual(u['wdorvil'][1], 'Temp - migrating data')   # already retired: untouched
        self.assertIn('1 user(s) locked', self.stdout)
        self.assertIn('connected database: %s' % self.database, self.stdout)
        self.assertIn('restart', self.stdout.lower())
        self.assertEqual(self.db.run("select count(*) from users where retire_reason = '%s' and "
                                     "date_retired is not null;" % lock.LOCK_REASON), [['1']])
        self.assertNoSecrets()
        self.assertEqual(self.lock(), 0, self.stdout)   # safe to re-run
        self.assertIn('0 user(s) locked', self.stdout)
        self.assertEqual(self.unlock(), 0, self.stdout)
        u = self.users()
        self.assertEqual(u['rjeanty'], ['0', None, None])
        self.assertEqual(u['wdorvil'][:2], ['1', 'Temp - migrating data'])
        self.assertEqual(self.db.run("select count(*) from users where date_retired is not null and retired = 0;"),
                         [['0']])
        self.assertIn('1 user(s) unlocked', self.stdout)
        self.assertNoSecrets()

    def test_lock_keep(self):
        self.assertEqual(self.lock('--keep', 'wdorvil'), 0, self.stdout)
        u = self.users()
        self.assertEqual((u['wdorvil'][0], u['rjeanty'][0]), ('0', '1'))
        self.assertEqual(self.lock('--keep', "bad'name"), 1, self.stdout)
        self.assertNotIn("bad'name", self.stdout)

    def test_lock_unknown_acting_user(self):
        ini = self.site.settings_path
        ini.write_text(ini.read_text().replace('acting_user = admin', 'acting_user = nobody'))
        self.assertEqual(self.lock(), 1, self.stdout)
        self.assertEqual(self.db.run("select count(*) from users where retired = 1;"), [['0']])

    def test_lock_requires_confirm_db(self):
        for flag in ('--lock-users', '--unlock-users'):
            self.assertEqual(self.run_cli(flag), 2)
            self.assertEqual(self.run_cli(flag, confirm='wrongdb'), 2)
            self.assertIn('does not match', self.stdout)
        self.assertEqual(self.db.run("select count(*) from users where retired = 1;"), [['0']])
        self.assertEqual(self.run_cli('--lock-users', '--apply', confirm=self.database), 2)
        self.assertEqual(self.run_cli('--lock-users', '--verify', confirm=self.database), 2)
        self.assertEqual(self.run_cli('--lock-users', '--unlock-users', confirm=self.database), 2)
        self.assertEqual(self.run_cli('--keep', 'x', confirm=self.database), 2)

    def test_lock_failure_rolls_back(self):
        """A mysql failure part way leaves nothing locked."""
        self.db.run("create trigger t_fail before update on users for each row "
                    "set new.user_id = if(new.user_id = 4, 1, new.user_id);")
        self.assertEqual(self.lock(), 4, self.stdout)
        self.assertEqual(self.db.run("select count(*) from users where retired = 1;"), [['0']])

    def test_fix_while_locked(self):
        import lock
        self.db.run(fake_site.add_hsn(self.site, same_person=False))
        self.site.csv_path.write_text(self.site.csv_path.read_text().replace('rjeanty,2,,,', 'rjeanty,1,rjeanty-cange,,'))
        hsn_csv = self.site.settings_path.parent / 'hsn.csv'
        hsn_csv.write_text(hsn_csv.read_text().replace('rjeanty,2,,', 'rjeanty,1,rjeanty-hsn,'))
        ini = self.site.settings_path
        ini.write_text(ini.read_text().replace('[cange]\nretired_log = none\n', '[cange]\nretired_log = retired.csv\n'))
        (ini.parent / 'retired.csv').write_text('target_uuid,target_username,retire_reason\n%s,x,y\n'
                                                % fake_site.FakeSite.central_user_uuid)
        self.assertEqual(self.lock(), 0, self.stdout)
        self.assertEqual(self.run_cli(apply=True, confirm=self.database, include_case2=True), 0, self.stdout)
        u = self.users()
        self.assertEqual(u['rjeanty-cange'][:2], ['1', lock.LOCK_REASON])   # created locked
        self.assertEqual(u['rjeanty-hsn'][:2], ['1', lock.LOCK_REASON])
        self.assertEqual(u['rjeanty'][0], '1')
        self.assertEqual(self.unlock(), 0, self.stdout)
        u = self.users()
        self.assertEqual(u['rjeanty-cange'][0], '0')
        self.assertEqual(u['rjeanty-hsn'][0], '0')
        self.assertEqual(u['wdorvil'][0], '0')
        self.assertEqual(u['rjeanty'][:2], ['1', actions.REACTIVATED_REASON])   # the fix's retire survives unlock
        self.assertFalse([k for k, v in u.items() if v[1] == lock.LOCK_REASON])

    def test_fix_while_locked_case2(self):
        import lock
        self.assertEqual(self.lock(), 0, self.stdout)
        self.assertEqual(self.run_cli(apply=True, confirm=self.database, include_case2=True), 0, self.stdout)
        self.assertEqual(self.unlock(), 0, self.stdout)
        u = self.users()
        # the new Central account (created locked) and the old one are active again, none still locked
        self.assertEqual({k: v[0] for k, v in u.items()}, {k: '0' for k in u})
        self.assertEqual(len(u), 5)
        self.assertFalse([k for k, v in u.items() if v[1] == lock.LOCK_REASON])


class ChangeLogTest(CliBase):
    """The per-row change log and undo (Task 14), through the CLI: the log holds exactly the changed rows, the undo
    restores them, skips rows changed since, and a dry run leaves nothing behind."""

    def snapshot(self):
        """Every base table but the log, as {table: {primary key: {column: value}}} (values as mysql prints them)."""
        import changelog
        schema = db.discover_schema(self.db)
        tables = [t for (t,) in self.db.run("select table_name from information_schema.tables where table_schema = "
                                            "database() and table_type = 'BASE TABLE' order by table_name;")
                  if t != changelog.LOG_TABLE]
        out = {}
        for t in tables:
            cols = [c for (c,) in self.db.run("select column_name from information_schema.columns where table_schema "
                                              "= database() and table_name = '%s' order by ordinal_position;" % t)]
            pk = schema.primary_keys[t]
            out[t] = {}
            for r in self.db.run('select * from %s;' % t):
                d = dict(zip(cols, r))
                out[t][tuple(d[c] for c in pk)] = d
        return out

    def apply(self, include_case2=False):
        code = self.run_cli(apply=True, confirm=self.database, include_case2=include_case2)
        self.assertEqual(code, 0, self.stdout)
        import re
        self.run_id = re.search(r'^run id: (\S+)$', self.stdout, re.M).group(1)
        import changelog
        return changelog.read_log(self.db, self.run_id)

    def replay(self, before, rows, after):
        """Apply the log forward to `before`: each old value must be what the row held, and the end must be
        `after` exactly (so every change was logged, and nothing else)."""
        import copy
        state = copy.deepcopy(before)
        text = lambda v: None if v is None else v.decode('utf-8')
        key_of = lambda r: (text(r.pk1_val),) + ((text(r.pk2_val),) if r.pk2_col else ())
        for i, r in enumerate(rows):
            key = key_of(r)
            table = state[r.tbl]
            if r.action == 'update':
                self.assertEqual(table[key][r.col], text(r.old), (r.log_id, r.tbl, key, r.col))
                table[key][r.col] = text(r.new)
            elif r.action == 'delete':
                self.assertEqual(table.pop(key)[r.col], text(r.old), (r.log_id, r.tbl, key))
            else:
                self.assertNotIn(key, table, (r.log_id, r.tbl))
                if r.col:   # key and value (user_property): built from the log, it may change again later
                    table[key] = dict(zip([r.pk1_col, r.pk2_col, r.col], key + (text(r.new),)))
                else:       # a whole row: as it is after the run, with the run's later updates of it undone
                    table[key] = dict(after[r.tbl][key])
                    for later in reversed(rows[i + 1:]):
                        if later.action == 'update' and later.tbl == r.tbl and key_of(later) == key:
                            table[key][later.col] = text(later.old)
                if r.row_uuid is not None:
                    self.assertEqual(table[key]['uuid'], text(r.row_uuid))
        self.assertEqual(state, after)

    def undo(self, commit=True):
        """Run the undo file written by the apply (its last line switched to COMMIT); return the UNDO lines and the
        UNDO-TOTAL line (self.kept: the KEPT lines)."""
        files = self.files('fix-undo-')
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].stat().st_mode & 0o777, 0o600)
        text = files[0].read_text()
        self.assertTrue(text.endswith('ROLLBACK;\n'))
        if commit:
            text = text[:-len('ROLLBACK;\n')] + 'COMMIT;\n'
        out = self.db.run(text)
        self.kept = db.tagged(out, 'KEPT')
        return db.tagged(out, 'UNDO'), db.tagged(out, 'UNDO-TOTAL')[0]

    def check_run(self, include_case2=False, actions_expected=()):
        before = self.snapshot()
        rows = self.apply(include_case2)
        after = self.snapshot()
        self.assertGreater(len(rows), 20)
        self.assertEqual({r.run_id for r in rows}, {self.run_id})
        for action in actions_expected:
            self.assertIn(action, {(r.action, r.tbl) for r in rows})
        self.replay(before, rows, after)                         # (a)
        self.assertIn('change log: %d row(s) in fix_user_mappings_log' % len(rows), self.stdout)
        lines, total = self.undo()                               # (b)
        self.assertEqual(total, [str(len(rows)), str(len(rows))])
        self.assertTrue(all(l[-2] == l[-1] for l in lines), [l for l in lines if l[-2] != l[-1]])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.undo_log_rows(), len(rows))        # the undo logged each row it changed back
        return rows

    def undo_log_rows(self):
        n = self.db.run("select count(*), count(distinct run_id) from fix_user_mappings_log where run_id like '%s-undo-%%';"
                        % self.run_id)[0]
        if n[0] != '0':
            self.assertEqual(n[1], '1')
        return int(n[0])

    def as_case1(self):
        csv = self.site.csv_path
        csv.write_text(csv.read_text().replace('rjeanty,2,,,', 'rjeanty,1,rjeanty-cange,,'))

    def test_case1_log_matches_and_undo_restores(self):
        self.as_case1()
        rows = self.check_run(actions_expected=[('update', 'encounter'), ('update', 'encounter_provider'),
                                                ('insert', 'users'), ('insert', 'person'), ('insert', 'provider'),
                                                ('insert', 'user_property'), ('insert', 'person_name')])
        self.assertNotIn('retired', {r.col for r in rows if r.tbl == 'users'})   # X not reactivated: not retired

    def test_case2_with_swap_log_matches_and_undo_restores(self):
        """Also an appointment booked since the merge and an encounter provider whose date the import shifted:
        both move, are logged, replay exactly and are undone."""
        self.db.run(fake_site.add_sspe(self.site) + fake_site.since_merge_extras_sql()
                    + "insert into user_property values (3, 'loginAttempts', '4');")
        rows = self.check_run(include_case2=True,
                              actions_expected=[('update', 'users'), ('delete', 'user_property'),
                                                ('insert', 'user_role'), ('insert', 'user_property'),
                                                ('update', 'encounter'), ('update', 'patient_appointment'),
                                                ('update', 'patient_appointment_provider')])
        logged = {(r.tbl, r.col, (r.row_uuid or b'').decode()) for r in rows}
        self.assertIn(('patient_appointment', 'provider_id', fake_site.uid('appt-since-merge')), logged)
        self.assertIn(('patient_appointment_provider', 'provider_id', fake_site.uid('appt-prov-since-merge')), logged)
        self.assertIn(('encounter_provider', 'provider_id', fake_site.uid('ep-1')), logged)
        self.assertTrue({'username', 'password', 'salt', 'secret_answer'} <= {r.col for r in rows if r.tbl == 'users'})
        self.assertIn('since-merge', self.files('fix-changes-')[0].read_text(encoding='utf-8-sig'))

    def test_reactivated_case1_log_matches_undo_restores_and_csv_redacts(self):
        self.as_case1_with_hsn()
        rows = self.check_run(actions_expected=[('update', 'users'), ('delete', 'user_property')])
        self.assertTrue({'retired', 'password', 'salt', 'retire_reason'}
                        <= {r.col for r in rows if r.tbl == 'users' and r.pk1_val == b'3'})
        # (e) the CSV: secrets redacted, everything else as logged
        path = self.files('fix-log-')[0]
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        text = path.read_bytes()
        self.assertTrue(text.startswith(b'\xef\xbb\xbf'))
        for secret in (fake_site.SITE_PASSWORD_HASH, fake_site.SITE_PASSWORD_SALT, 'made-up-secret'):
            self.assertNotIn(secret.encode(), text)
        log = self.read_csv(path)
        self.assertEqual(list(log[0]), changelog_columns())
        self.assertEqual(len(log), len(rows))
        pw = [r for r in log if r['tbl'] == 'users' and r['col'] == 'password' and r['pk1_val'] == '3']
        self.assertEqual([(r['old_value'], r['new_value']) for r in pw], [('(secret)', '(secret)')])
        totp = [r for r in log if r['pk2_val'] == 'authentication.totp.secret']
        self.assertEqual([(r['action'], r['old_value']) for r in totp], [('delete', '(secret)')])
        reason = [r for r in log if r['col'] == 'retire_reason']
        self.assertEqual(reason[0]['new_value'], actions.REACTIVATED_REASON)
        # the database keeps the real values (for the undo)
        self.assertEqual(self.db.run("select old_value from fix_user_mappings_log where tbl = 'users' and col = "
                                     "'password' and pk1_val = '3' and run_id = '%s';" % self.run_id),
                         [[fake_site.SITE_PASSWORD_HASH]])

    def test_undo_skips_a_row_changed_since_and_reports_it(self):
        self.as_case1()
        S = fake_site.FakeSite
        before = self.snapshot()
        self.apply()
        self.db.run("update encounter set creator = 4 where uuid = '%s';" % S.enc1_uuid)   # changed after the run
        lines, total = self.undo()
        skipped = [l for l in lines if l[-2] != l[-1]]
        self.assertEqual(len(skipped), 1)
        self.assertEqual(skipped[0][2:5], ['update', 'encounter', 'creator'])
        self.assertEqual(int(skipped[0][-2]) - int(skipped[0][-1]), 1)
        self.assertEqual(int(total[0]) - int(total[1]), 1)
        after = self.snapshot()
        self.assertEqual(after['encounter'][('1',)]['creator'], '4')
        after['encounter'][('1',)]['creator'] = before['encounter'][('1',)]['creator']
        self.assertEqual(after, before)

    def test_undo_file_rolls_back_by_default(self):
        self.as_case1()
        self.apply()
        after = self.snapshot()
        lines, total = self.undo(commit=False)
        self.assertEqual(total[0], total[1])
        self.assertEqual(self.snapshot(), after)

    def test_dry_run_leaves_no_log_and_counts_what_apply_writes(self):
        self.as_case1()
        self.assertEqual(self.run_cli(), 0, self.stdout)          # (d)
        import re
        n = int(re.search(r'^change log: (\d+) row\(s\) would be written', self.stdout, re.M).group(1))
        self.assertGreater(n, 20)
        self.assertEqual(self.db.run("select count(*) from information_schema.tables where table_schema = database() "
                                     "and table_name = 'fix_user_mappings_log';"), [['0']])
        summary = self.read_csv(self.files('fix-summary-')[0])
        self.assertEqual(sum(int(r['log_rows']) for r in summary), n)
        import time
        time.sleep(1.1)   # a new time stamp for the apply's file names
        self.assertEqual(len(self.apply()), n)

    def test_write_undo_again_is_read_only(self):
        self.as_case1()
        self.apply()
        first = self.files('fix-undo-')[0].read_text()
        before = self.snapshot()
        self.assertEqual(self.run_cli('--write-undo', self.run_id), 0, self.stdout)
        self.assertEqual(self.snapshot(), before)
        again = self.files('fix-undo-of-%s-' % self.run_id)
        self.assertEqual(len(again), 1)
        self.assertEqual(again[0].read_text(), first)
        self.assertEqual(again[0].stat().st_mode & 0o777, 0o600)
        self.assertEqual(len(self.files('fix-log-of-%s-' % self.run_id)), 1)
        self.assertEqual(self.run_cli('--write-undo', '20000101-000000'), 1, self.stdout)
        self.assertIn('no change log rows', self.stdout)
        self.assertEqual(self.run_cli('--write-undo', self.run_id, apply=True, confirm=self.database), 2)
        self.assertNoSecrets()

    def test_undo_keeps_a_used_account_and_retires_it(self):
        """Months later the new account has recorded an encounter: the undo still puts every moved record back on
        X / P, deletes what the run inserted that nothing uses (provider, roles, properties), keeps the account (and
        its person, names and phone), retires it, reports it as KEPT and logs all of it."""
        self.as_case1()
        S = fake_site.FakeSite
        before = self.snapshot()
        self.apply()
        new_id = self.db.run("select user_id, person_id from users where uuid = '%s';" % S.site_user_uuid)[0]
        self.db.run("insert into encounter (encounter_id, patient_id, visit_id, encounter_datetime, creator, "
                    "date_created, uuid) values (60, 5, 1, now(), %s, now(), '%s');" % (new_id[0], fake_site.uid('enc-new')))
        lines, total = self.undo()
        self.assertEqual([k[0] for k in self.kept], ['users', 'person_attribute', 'person_name', 'person'])
        self.assertEqual(self.kept[0][1:], [new_id[0], 'still referenced: encounter.creator'])
        self.assertEqual(self.kept[1][2], 'still referenced: person: users.person_id')
        self.assertEqual(int(total[0]) - int(total[1]), 4)
        after = self.snapshot()
        self.assertEqual(after['users'][(new_id[0],)]['retired'], '1')
        self.assertEqual(after['users'][(new_id[0],)]['retire_reason'], 'HAI-1349 undo: account kept, still referenced')
        self.assertEqual(after['users'][(new_id[0],)]['retired_by'], '1')
        # nothing else differs from before: drop the new encounter and the kept rows
        del after['encounter'][('60',)]
        del after['users'][(new_id[0],)]
        del after['person'][(new_id[1],)]
        for t in ('person_name', 'person_attribute'):
            after[t] = {k: v for k, v in after[t].items() if v['person_id'] != new_id[1]}
        self.assertEqual(after, before)
        self.assertEqual(self.undo_log_rows(), int(total[1]) + 4)   # changed rows plus the retire's 4 columns

    def test_on_update_timestamps_unchanged(self):
        """A TIMESTAMP ... ON UPDATE CURRENT_TIMESTAMP column on tables the fix and the undo update (encounter,
        users) keeps its value: the log holds every change, and the undo restores the exact before state."""
        self.db.run(fake_site.add_sspe(self.site))
        for t in ('encounter', 'users'):
            self.db.run("alter table %s add column ts timestamp not null default current_timestamp on update "
                        "current_timestamp; update %s set ts = '2020-01-01 00:00:00';" % (t, t))
        self.check_run(include_case2=True)
        self.assertEqual(self.db.run("select distinct ts from encounter;"), [['2020-01-01 00:00:00']])

    def test_dry_run_after_an_apply_adds_nothing_to_the_log(self):
        self.as_case1_with_hsn()
        self.assertEqual(self.run_cli('--site', 'cange', apply=True, confirm=self.database), 0, self.stdout)
        state = lambda: self.db.run("select count(*), max(log_id) from fix_user_mappings_log; select auto_increment "
                                    "from information_schema.tables where table_schema = database() and table_name = "
                                    "'fix_user_mappings_log';")
        before = state()
        self.assertNotEqual(before[0][0], '0')
        self.assertEqual(self.run_cli('--site', 'hsn'), 0, self.stdout)
        import re
        self.assertGreater(int(re.search(r'^change log: (\d+) row\(s\) would be written', self.stdout, re.M).group(1)),
                           0)
        self.assertEqual(state(), before)



class TrialCheckTest(CliBase):
    """trial_check.py (Task 15): snapshot before, apply, snapshot after, compare-log; undo, snapshot undone,
    compare-undo; drop. Through both CLIs, as on the trial copy."""

    def tc(self, *args, run=True):
        import contextlib
        import io
        import trial_check
        argv = list(args[:1]) + (list(args[1:2]) if args[0] == 'snapshot' else []) + [str(self.site.settings_path)]
        argv += list(args[2:] if args[0] == 'snapshot' else args[1:])
        argv += ['--mysql', COMMAND, '--confirm-db', self.database, '--out', str(self.out)]
        if run and (args[0] != 'snapshot' or args[1] != 'before') and args[0] != 'drop':
            argv += ['--run', self.run_id]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            try:
                code = trial_check.main(argv)
            except SystemExit as e:
                code = e.code
        self.tc_out = buf.getvalue()
        return code

    def apply(self, include_case2=False):
        import re
        self.assertEqual(self.run_cli(apply=True, confirm=self.database, include_case2=include_case2), 0, self.stdout)
        self.run_id = re.search(r'^run id: (\S+)$', self.stdout, re.M).group(1)

    def undo(self):
        files = self.files('fix-undo-')
        self.assertEqual(len(files), 1)
        text = files[0].read_text()
        out = self.db.run(text[:-len('ROLLBACK;\n')] + 'COMMIT;\n')
        return db.tagged(out, 'KEPT')

    def total(self):
        """The TOTAL line of a compare, as numbers."""
        import re
        return [int(v) for v in re.search(r'^TOTAL\t(.*)$', self.tc_out, re.M).group(1).split('\t')]

    def details(self, kind):
        files = sorted(self.out.glob('trial-check-%s-*.csv' % kind))
        if not files:
            return []
        self.assertEqual(files[-1].stat().st_mode & 0o777, 0o600)
        rows = self.read_csv(files[-1])
        files[-1].unlink()
        return rows

    def assertNoValues(self):
        """Screen and detail files: table names and counts / keys only."""
        texts = [self.tc_out] + [f.read_text(encoding='utf-8-sig') for f in self.out.glob('trial-check-*.csv')]
        for text in texts:
            for word in ('rjeanty', 'Rosaline', 'Jeanty', 'wdorvil', 'Wilner', fake_site.SITE_PASSWORD_HASH,
                         fake_site.SITE_PASSWORD_SALT, '2026-'):
                self.assertNotIn(word, text)

    def fixcheck_tables(self):
        return [t for (t,) in self.db.run("select table_name from information_schema.tables where table_schema = "
                                          "database() and table_name like 'fixcheck%';")]

    def cycle(self, include_case2=False, keep_ts=''):
        """before, apply, after, compare-log (0); a moved row tampered with: 1 unexplained difference (1); put
        back; undo with COMMIT, undone, compare-undo (0)."""
        S = fake_site.FakeSite
        import re
        # estimate: read-only counts of what `before` copies (no fixcheck_ table), the same total as `before`
        self.assertEqual(self.tc('snapshot', 'estimate', run=False), 0, self.tc_out)
        self.assertEqual(self.fixcheck_tables(), [])
        self.assertNoValues()
        estimated = int(re.search(r'^TOTAL\t(\d+)\t', self.tc_out, re.M).group(1))
        self.assertGreater(estimated, 10)
        self.assertIn('nothing was written', self.tc_out)
        self.assertEqual(self.tc('snapshot', 'before'), 0, self.tc_out)
        self.assertIn('snapshot before:', self.tc_out)
        self.assertEqual(int(re.search(r'table\(s\), (\d+) row\(s\)', self.tc_out).group(1)), estimated)
        self.apply(include_case2)
        self.assertEqual(self.tc('snapshot', 'after'), 0, self.tc_out)
        self.assertEqual(self.tc('compare-log'), 0, self.tc_out)
        rows, log_rows, diffs, explained, bad_diff, bad_log = self.total()
        self.assertGreater(log_rows, 20)
        self.assertGreater(diffs, 10)
        self.assertEqual((explained, bad_diff, bad_log), (diffs, 0, 0))
        self.assertEqual(log_rows, int(self.db.run("select count(*) from fix_user_mappings_log where run_id = '%s';"
                                                   % self.run_id)[0][0]))
        self.assertEqual(self.details('compare-log'), [])
        self.assertNoValues()
        # tamper with one moved row by hand
        old = self.db.run("select creator from encounter where uuid = '%s';" % S.enc1_uuid)[0][0]
        self.db.run("update encounter set creator = 4%s where uuid = '%s';" % (keep_ts, S.enc1_uuid))
        self.assertEqual(self.tc('snapshot', 'after'), 0, self.tc_out)
        self.assertEqual(self.tc('compare-log'), 1, self.tc_out)
        self.assertEqual(self.total()[4:], [1, 0])
        self.assertIn('1 unexplained difference(s), 0 unexplained log row(s)', self.tc_out)
        self.assertNoValues()
        self.assertEqual([(d['check'], d['table'], d['column'], d['problem']) for d in self.details('compare-log')],
                         [('compare-log', 'encounter', 'creator', 'value changed, log does not match')])
        self.db.run("update encounter set creator = %s%s where uuid = '%s';" % (old, keep_ts, S.enc1_uuid))
        self.assertEqual(self.tc('snapshot', 'after'), 0, self.tc_out)
        self.assertEqual(self.tc('compare-log'), 0, self.tc_out)
        # undo
        self.assertEqual(self.tc('compare-undo'), 1, self.tc_out)          # not undone yet
        self.assertIn('no undo log rows', self.tc_out)
        self.assertEqual(self.undo(), [])
        self.assertEqual(self.tc('snapshot', 'undone'), 0, self.tc_out)
        self.assertEqual(self.tc('compare-undo'), 0, self.tc_out)
        self.assertIn('undone equals before; 0 kept row(s)', self.tc_out)
        self.assertNoValues()
        self.assertEqual(self.details('compare-undo'), [])

    def drop_all(self):
        self.assertTrue(self.fixcheck_tables())
        self.assertEqual(self.tc('drop', run=False), 0, self.tc_out)
        self.assertEqual(self.fixcheck_tables(), [])
        self.assertIn('fix_user_mappings_log', [t for (t,) in self.db.run('show tables;')])

    def test_case1(self):
        self.site.csv_path.write_text(self.site.csv_path.read_text().replace('rjeanty,2,,,', 'rjeanty,1,rjeanty-cange,,'))
        self.cycle()
        self.drop_all()

    def test_case2_with_swap(self):
        """With an appointment booked since the merge and an encounter provider whose date the import shifted."""
        self.db.run(fake_site.add_sspe(self.site) + fake_site.since_merge_extras_sql()
                    + "insert into user_property values (3, 'loginAttempts', '4');")
        self.cycle(include_case2=True)
        self.drop_all()

    def test_reactivated_case1(self):
        self.as_case1_with_hsn()
        self.cycle()
        self.drop_all()

    def test_kept_account(self):
        """The new account records an encounter before the undo: the undo keeps it (and its person, name, phone);
        compare-undo passes and lists the kept rows."""
        S = fake_site.FakeSite
        self.site.csv_path.write_text(self.site.csv_path.read_text().replace('rjeanty,2,,,', 'rjeanty,1,rjeanty-cange,,'))
        self.assertEqual(self.tc('snapshot', 'before'), 0, self.tc_out)
        self.apply()
        self.assertEqual(self.tc('snapshot', 'after'), 0, self.tc_out)
        self.assertEqual(self.tc('compare-log'), 0, self.tc_out)
        new_id = self.db.run("select user_id from users where uuid = '%s';" % S.site_user_uuid)[0][0]
        self.db.run("insert into encounter (encounter_id, patient_id, visit_id, encounter_datetime, creator, "
                    "date_created, uuid) values (60, 5, 1, now(), %s, now(), '%s');" % (new_id, fake_site.uid('enc-new')))
        self.assertEqual([k[0] for k in self.undo()], ['users', 'person_attribute', 'person_name', 'person'])
        self.assertEqual(self.tc('snapshot', 'undone'), 0, self.tc_out)
        self.assertEqual(self.tc('compare-undo'), 0, self.tc_out)
        self.assertIn('undone equals before; 4 kept row(s)', self.tc_out)
        self.assertNoValues()
        kept = self.details('compare-undo')
        self.assertEqual(sorted(d['table'] for d in kept), ['person', 'person_attribute', 'person_name', 'users'])
        self.assertTrue(all(d['problem'].startswith('kept:') for d in kept))
        self.assertIn([new_id], [[d['key']] for d in kept if d['table'] == 'users'])
        # a kept account changed in another column than its retire columns is a difference
        self.db.run("update users set username = 'other-name' where user_id = %s;" % new_id)
        self.assertEqual(self.tc('snapshot', 'undone'), 0, self.tc_out)
        self.assertEqual(self.tc('compare-undo'), 1, self.tc_out)
        bad = [d for d in self.details('compare-undo') if not d['problem'].startswith('kept:')]
        self.assertEqual([(d['table'], d['column'], d['problem']) for d in bad],
                         [('users', 'username', 'kept row changed since the apply')])
        self.drop_all()

    def test_undo_leaving_a_row_of_a_non_kept_account_found(self):
        """An undo that does not delete an inserted person_name (and so keeps its person) of an account it did not
        keep: those rows are differences, not kept rows."""
        self.site.csv_path.write_text(self.site.csv_path.read_text().replace('rjeanty,2,,,', 'rjeanty,1,rjeanty-cange,,'))
        self.assertEqual(self.tc('snapshot', 'before'), 0, self.tc_out)
        self.apply()
        self.assertEqual(self.tc('snapshot', 'after'), 0, self.tc_out)
        path = self.files('fix-undo-')[0]
        lines = path.read_text().split('\n')
        kept = [l for l in lines if not ('DELETE FROM `person_name`' in l or (
            l.startswith('INSERT INTO fix_user_mappings_log') and "'delete', 'person_name'" in l))]
        self.assertEqual(len(lines) - len(kept), 2)
        out = self.db.run('\n'.join(kept).replace('ROLLBACK;', 'COMMIT;'))
        self.assertEqual([k[0] for k in db.tagged(out, 'KEPT')], ['person'])   # held by the name left behind
        self.assertEqual(self.tc('snapshot', 'undone'), 0, self.tc_out)
        self.assertEqual(self.tc('compare-undo'), 1, self.tc_out)
        self.assertIn('0 kept row(s)', self.tc_out)
        self.assertEqual(sorted((d['table'], d['problem']) for d in self.details('compare-undo')),
                         [('person', 'row left after the undo'), ('person_name', 'row left after the undo')])

    def test_reinserted_property_value_checked(self):
        """The swap deletes and re-inserts the new account's properties: a copied value changed by hand after the
        apply is found."""
        self.db.run(fake_site.add_sspe(self.site) + "insert into user_property values (3, 'loginAttempts', '4');")
        self.assertEqual(self.tc('snapshot', 'before'), 0, self.tc_out)
        self.apply(include_case2=True)
        inserted = self.db.run("select pk1_val, pk2_val from fix_user_mappings_log where run_id = '%s' and tbl = "
                               "'user_property' and action = 'insert' and pk1_val <> '3' order by log_id;" % self.run_id)
        self.assertTrue(inserted)
        uid, prop = inserted[0]
        self.db.run("update user_property set property_value = 'changed-by-hand' where user_id = %s and property = "
                    "'%s';" % (uid, prop))
        self.assertEqual(self.tc('snapshot', 'after'), 0, self.tc_out)
        self.assertEqual(self.tc('compare-log'), 1, self.tc_out)
        found = [(d['table'], d['key'], d['column'], d['problem']) for d in self.details('compare-log')]
        self.assertEqual(len(found), 1, found)
        self.assertEqual(found[0][:3], ('user_property', '%s,%s' % (uid, prop), 'property_value'))
        self.assertIn(found[0][3], ('value changed, log does not match', 'log: last value is not the after value'))
        self.assertNoValues()

    def test_undo_difference_found(self):
        """A row changed after the undo (or not restored) makes compare-undo fail."""
        self.site.csv_path.write_text(self.site.csv_path.read_text().replace('rjeanty,2,,,', 'rjeanty,1,rjeanty-cange,,'))
        self.assertEqual(self.tc('snapshot', 'before'), 0, self.tc_out)
        self.apply()
        self.assertEqual(self.tc('snapshot', 'after'), 0, self.tc_out)
        self.undo()
        self.db.run("update encounter set creator = 4 where uuid = '%s';" % fake_site.FakeSite.enc1_uuid)
        self.assertEqual(self.tc('snapshot', 'undone'), 0, self.tc_out)
        self.assertEqual(self.tc('compare-undo'), 1, self.tc_out)
        self.assertIn('1 difference(s) from before', self.tc_out)
        self.assertEqual([(d['table'], d['column'], d['problem']) for d in self.details('compare-undo')],
                         [('encounter', 'creator', 'value differs from before')])

    def test_unlogged_change_found(self):
        """A change the log does not hold (a row deleted, a value changed, a row inserted) is found."""
        self.site.csv_path.write_text(self.site.csv_path.read_text().replace('rjeanty,2,,,', 'rjeanty,1,rjeanty-cange,,'))
        self.assertEqual(self.tc('snapshot', 'before'), 0, self.tc_out)
        self.apply()
        self.db.run("delete from user_property where user_id = 3 limit 1; update users set changed_by = 4 "
                    "where user_id = 3; delete from fix_user_mappings_log where run_id = '%s' and tbl = 'users' "
                    "and action = 'insert';" % self.run_id)
        self.assertEqual(self.tc('snapshot', 'after'), 0, self.tc_out)
        self.assertEqual(self.tc('compare-log'), 1, self.tc_out)
        problems = sorted((d['table'], d['column'], d['problem']) for d in self.details('compare-log'))
        self.assertIn(('user_property', '', 'row deleted, not in the log'), problems)
        self.assertIn(('users', 'changed_by', 'value changed, not in the log'), problems)
        self.assertIn(('users', '', 'row inserted, not in the log'), problems)

    def test_log_errors_found(self):
        """A log row with a wrong old value, and a logged row the before snapshot lacks, are unexplained log rows."""
        S = fake_site.FakeSite
        self.site.csv_path.write_text(self.site.csv_path.read_text().replace('rjeanty,2,,,', 'rjeanty,1,rjeanty-cange,,'))
        self.assertEqual(self.tc('snapshot', 'before'), 0, self.tc_out)
        self.apply()
        enc2 = self.db.run("select encounter_id from encounter where uuid = '%s';" % S.enc2_uuid)[0][0]
        self.db.run("update fix_user_mappings_log set old_value = '999' where run_id = '%s' and tbl = 'encounter' "
                    "and col = 'creator' and pk1_val = '1'; delete from fixcheck_before_encounter where encounter_id "
                    "= %s;" % (self.run_id, enc2))
        self.assertEqual(self.tc('snapshot', 'after'), 0, self.tc_out)
        self.assertEqual(self.tc('compare-log'), 1, self.tc_out)
        problems = sorted({(d['table'], d['key'], d['column'], d['problem']) for d in self.details('compare-log')})
        self.assertIn(('encounter', '1', 'creator', 'log: old value does not match'), problems)
        self.assertIn(('encounter', enc2, 'creator', 'log: row not in the before snapshot'), problems)
        self.assertNoValues()

    def test_on_update_timestamps(self):
        """TIMESTAMP ... ON UPDATE CURRENT_TIMESTAMP columns kept by the fix and the undo show no difference."""
        self.db.run(fake_site.add_sspe(self.site))
        for t in ('encounter', 'users'):
            self.db.run("alter table %s add column ts timestamp not null default current_timestamp on update "
                        "current_timestamp; update %s set ts = '2020-01-01 00:00:00';" % (t, t))
        self.cycle(include_case2=True, keep_ts=', ts = ts')

    def test_refusals(self):
        self.run_id = '20260101-000000'
        self.assertEqual(self.tc('compare-log'), 2, self.tc_out)            # no snapshots
        self.assertIn('before snapshot first', self.tc_out)
        self.assertEqual(self.tc('snapshot', 'before'), 0, self.tc_out)
        self.assertEqual(self.tc('snapshot', 'before'), 2, self.tc_out)     # never overwritten
        self.assertIn('drop', self.tc_out)
        import contextlib
        import io
        import trial_check
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            code = trial_check.main(['drop', '--mysql', COMMAND, '--confirm-db', 'zl_fix_trial'])
        self.assertEqual(code, 2)
        self.assertIn('does not match', buf.getvalue())
        self.assertTrue(self.fixcheck_tables())
        # the fix does not see the snapshots' creator columns as audit columns
        self.assertFalse([t for t, c in db.discover_schema(self.db).unkeyed_audit_columns if t.startswith('fixcheck')])


class RetireTest(CliBase):
    """Case retire (Task 16): X retired again and wiped, nothing created or moved; logged, undone, verified; refused
    when the export has records to move, X was not reactivated by the row's merge, or X logged in since it."""
    snapshot = ChangeLogTest.snapshot
    apply = ChangeLogTest.apply
    replay = ChangeLogTest.replay
    undo = ChangeLogTest.undo
    verify_rows = VerifyTest.verify_rows

    def x(self):
        return self.db.run("select retired, retire_reason, password is null, salt is null, secret_question is null, "
                           "secret_answer is null from users where user_id = 3;")[0]

    def x_properties(self):
        return sorted(p for (p,) in self.db.run('select property from user_property where user_id = 3;'))

    def refused(self, reason):
        """A dry run and --verify both stop with exactly this problem; nothing changes."""
        before = self.snapshot()
        self.assertEqual(self.run_cli(), 1, self.stdout)
        self.assertIn('1 problem(s) found; nothing was changed', self.stdout)
        self.assertEqual(self.files('fix-problems-')[0].read_text(), 'hsn rjeanty: %s\n' % reason)
        self.files('fix-problems-')[0].unlink()
        self.assertEqual(self.run_cli('--verify'), 1, self.stdout)
        self.assertIn('1 problem(s) found in the input; nothing was checked', self.stdout)
        self.assertEqual(self.files('fix-problems-')[0].read_text(), 'hsn rjeanty: %s\n' % reason)
        self.assertNoSecrets()
        self.assertEqual(self.snapshot(), before)

    def test_retire_applies_logs_undoes_and_verifies(self):
        S = fake_site.FakeSite
        fake_site.add_retire_hsn(self.site)
        before = self.snapshot()
        users = self.db.run('select count(*) from users;')[0][0]
        rows = self.apply()
        after = self.snapshot()
        self.assertEqual(self.x(), ['1', actions.REACTIVATED_REASON, '1', '1', '1', '1'])
        self.assertEqual(self.x_properties(), ['allowedVisitLocations', 'defaultLocale', 'lastLoginTimestamp'])
        self.assertEqual(self.db.run('select count(*) from users;')[0][0], users)   # no account created
        self.assertEqual(self.db.run("select count(*) from users where uuid = '%s';" % S.hsn_user_uuid), [['0']])
        # only X's users row and properties changed, all under the retire row's group
        self.assertEqual({(r.tbl, r.action, r.pk1_val) for r in rows},
                         {('users', 'update', b'3'), ('user_property', 'delete', b'3')})
        self.assertEqual({r.grp for r in rows}, {S.hsn_user_uuid})
        self.replay(before, rows, after)
        self.assertIn('retire rows (X retired and wiped only, nothing moved): 1', self.stdout)
        self.assertIn('manual rows (not touched): 1', self.stdout)
        self.assertNotIn('hsn case retire', self.stdout)
        summary = self.read_csv(self.files('fix-summary-')[0])
        self.assertEqual([(r['site'], r['case'], r['encounters_export'], r['log_rows']) for r in summary],
                         [('hsn', 'retire', '0', str(len(rows)))])
        self.assertNoSecrets()
        checks_ = self.verify_rows()
        self.assertEqual(checks_, {('hsn', 'no_site_account'): ('yes', 'none'),
                                   ('hsn', 'retired_and_wiped'): ('yes', 'retired and wiped')})
        lines, total = self.undo()
        self.assertEqual(total, [str(len(rows)), str(len(rows))])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.verify_rows(code=1)[('hsn', 'retired_and_wiped')], ('no', 'not retired and wiped'))

    def test_retire_again_changes_nothing(self):
        fake_site.add_retire_hsn(self.site)
        self.assertGreater(len(self.apply()), 5)
        after = self.snapshot()
        self.assertEqual(self.apply(), [])
        self.assertEqual(self.snapshot(), after)
        self.assertIn('retire rows (X retired and wiped only, nothing moved): 1', self.stdout)

    def test_refused_when_the_export_has_records(self):
        self.db.run(fake_site.add_retire_hsn(self.site, records=True))
        self.refused('has 3 export record(s) to move; use case 1 or 2')

    def test_refused_when_x_not_in_the_retired_log(self):
        fake_site.add_retire_hsn(self.site, in_log=False)
        self.refused('X was not reactivated by this merge; nothing to retire (mark manual)')

    def test_refused_when_x_logged_in_since_the_merge(self):
        fake_site.add_retire_hsn(self.site)
        self.db.run("update user_property set property_value = '%d' where user_id = 3 and property = "
                    "'lastLoginTimestamp';" % fake_site.HSN_LOGIN_MS)
        self.refused('X has logged in since the merge; retiring it would lock that person out (decide case 2 or '
                     'manual)')

    def test_retire_without_provider_uuids(self):
        """A retire row with no provider uuids (the site person had no provider record): dry run, apply and verify
        run (no provider checks), X retired and wiped."""
        fake_site.add_retire_hsn(self.site, no_provider=True)
        self.assertEqual(self.run_cli(), 0, self.stdout)
        self.assertIn('retire rows (X retired and wiped only, nothing moved): 1', self.stdout)
        import time
        time.sleep(1.1)   # output files carry the second; never overwritten
        self.assertGreater(len(self.apply()), 5)
        self.assertEqual(self.x(), ['1', actions.REACTIVATED_REASON, '1', '1', '1', '1'])
        checks_ = self.verify_rows()
        self.assertEqual(checks_, {('hsn', 'no_site_account'): ('yes', 'none'),
                                   ('hsn', 'retired_and_wiped'): ('yes', 'retired and wiped')})

    def test_refused_without_provider_uuids_when_the_site_person_has_a_provider(self):
        S = fake_site.FakeSite
        fake_site.add_retire_hsn(self.site, no_provider=True)
        path = self.site.export_dir.parent / 'export-hsn' / 'mapped_to_existing' / (S.hsn_provider_uuid
                                                                                   + '_provider.json')
        path.write_text(json.dumps({'uuid': S.hsn_provider_uuid, 'person': {'uuid': S.hsn_person_uuid}}))
        exports.mapped_index.cache_clear()
        self.refused('the site person has a provider in provider_mappings; fill site_provider_uuid / '
                     'central_provider_uuid')

    def test_case1_on_the_same_x_retires_it_once(self):
        """Cange case 1 (its merge reactivated X too) and the HSN retire row on X: the case 1 group retires and
        wipes X; the retire group adds nothing (no log rows) and still counts as a retire row."""
        S = fake_site.FakeSite
        fake_site.add_retire_hsn(self.site, cange_case='1')
        ini = self.site.settings_path
        ini.write_text(ini.read_text().replace('[cange]\nretired_log = none\n', '[cange]\nretired_log = hsn_retired.csv\n'))
        rows = self.apply()
        self.assertEqual(self.x(), ['1', actions.REACTIVATED_REASON, '1', '1', '1', '1'])
        retires = [r for r in rows if r.tbl == 'users' and r.pk1_val == b'3' and r.col == 'retired']
        self.assertEqual([r.grp for r in retires], [S.site_user_uuid])
        self.assertEqual([r for r in rows if r.grp == S.hsn_user_uuid], [])
        self.assertIn('retire rows (X retired and wiped only, nothing moved): 1', self.stdout)
        checks_ = self.verify_rows()
        self.assertEqual({k: v for k, v in checks_.items() if v[0] != 'yes'}, {})
        self.assertEqual(checks_[('hsn', 'retired_and_wiped')], ('yes', 'retired and wiped'))
        self.assertEqual(checks_[('cange', 'retired_and_wiped')], ('yes', 'retired and wiped'))


class RetireTrialCheckTest(CliBase):
    """trial_check explains a retire run (compare-log) and its undo (compare-undo) without exceptions."""
    tc = TrialCheckTest.tc
    total = TrialCheckTest.total
    details = TrialCheckTest.details
    assertNoValues = TrialCheckTest.assertNoValues
    apply = TrialCheckTest.apply
    undo = TrialCheckTest.undo

    def test_retire(self):
        fake_site.add_retire_hsn(self.site)
        self.assertEqual(self.tc('snapshot', 'before'), 0, self.tc_out)
        self.apply()
        self.assertEqual(self.tc('snapshot', 'after'), 0, self.tc_out)
        self.assertEqual(self.tc('compare-log'), 0, self.tc_out)
        rows, log_rows, diffs, explained, bad_diff, bad_log = self.total()
        self.assertGreater(log_rows, 5)
        self.assertEqual((explained, bad_diff, bad_log), (diffs, 0, 0))
        self.assertEqual(self.details('compare-log'), [])
        self.assertEqual(self.undo(), [])
        self.assertEqual(self.tc('snapshot', 'undone'), 0, self.tc_out)
        self.assertEqual(self.tc('compare-undo'), 0, self.tc_out)
        self.assertIn('undone equals before; 0 kept row(s)', self.tc_out)
        self.assertEqual(self.details('compare-undo'), [])
        self.assertNoValues()


def changelog_columns():
    import changelog
    return changelog.LOG_COLUMNS
