"""Integration tests against a throwaway MySQL 5.6 (run with tests/run-integration.sh).

FIX_TEST_MYSQL is a mysql command ending in the database name, e.g.
  docker exec -i hai1309-test-mysql env MYSQL_PWD=pw-9f3k mysql -uroot fixum_db
setUp recreates that database through the same command minus its last word (no database selected).
"""
import os
import shlex
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent / 'tests'))

import checks
import db
import exports
import fake_site
import inputs

COMMAND = os.environ.get('FIX_TEST_MYSQL', '')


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

    def test_case2_central_name_taken(self):
        self.db.run("insert into users (system_id, username, creator, date_created, person_id, uuid) "
                    "values ('9-1', 'RJeanty-Central', 1, now(), 1, 'other-uuid');")
        self.assertEqual(self.problems(), ['cange rjeanty: the -central username is already taken on the target'])

    def test_reuse_missing(self):
        self.site.csv_path.write_text(self.site.csv_path.read_text().replace(
            'rjeanty,2,,,', 'rjeanty,1,,%s,' % fake_site.uid('no-such-account')))
        self.assertEqual(self.problems(), ['cange rjeanty: reuse_account_uuid not found on the target'])

    def test_reuse_state(self):
        self.site.csv_path.write_text(self.site.csv_path.read_text().replace(
            'rjeanty,2,,,', 'rjeanty,1,,%s,' % self.site.wilner_uuid))
        self.assertEqual(self.problems(), [])
        st, groups = self.load()
        s = checks.load_state(groups, st, self.db)[0][self.site.site_user_uuid]
        self.assertEqual(s.reuse_user_id, 4)
        self.assertIsNone(s.reuse_provider_id)

    def test_retired_log_missing_or_malformed(self):
        ini = self.site.settings_path
        ini.write_text(ini.read_text().replace('[cange]\n', '[cange]\nretired_log = retired.csv\n'))
        self.assertEqual(self.problems(), ['cange: retired_log not found'])
        (ini.parent / 'retired.csv').write_text('uuid,name\n')
        self.assertEqual(self.problems(), ['cange: retired_log has no target_uuid column'])
        (ini.parent / 'retired.csv').write_text('target_uuid,target_username,retire_reason\n%s,x,y\n'
                                                % self.site.central_user_uuid)
        self.assertEqual(self.problems(), [])
        st, groups = self.load()
        self.assertTrue(checks.load_state(groups, st, self.db)[0][self.site.site_user_uuid].retired_before_merge)

    def test_retired_in_later_site_log(self):
        fake_site.add_hsn(self.site)
        ini = self.site.settings_path
        ini.write_text(ini.read_text().replace('[hsn]\n', '[hsn]\nretired_log = retired-hsn.csv\n'))
        (ini.parent / 'retired-hsn.csv').write_text('target_uuid,target_username,retire_reason\n%s,x,y\n'
                                                    % self.site.central_user_uuid)
        st, groups = self.load()
        s = checks.load_state(groups, st, self.db)[0][self.site.site_user_uuid]
        self.assertTrue(s.retired_before_merge)


if __name__ == '__main__':
    unittest.main()
