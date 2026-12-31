"""Tests for changelog.py: the per-row change log SQL, the redacted CSV rows and the undo script (no database)."""
import re
import unittest
from unittest import mock

import changelog
from changelog import ChangeLog, LogRow
from db import Schema

GRP = '11111111-2222-3333-4444-555555555555'


def schema(**pks):
    keys = {'obs': ['obs_id'], 'users': ['user_id'], 'user_property': ['user_id', 'property'],
            'user_role': ['user_id', 'role'], 'person': ['person_id'], 'provider': ['provider_id']}
    keys.update(pks)
    return Schema([], [], {}, set(), 'db', primary_keys=keys, uuid_tables={'obs', 'users', 'person', 'provider'})


def row(log_id, action, tbl, pk1, col=None, old=None, new=None, pk2=None, uuid=None, pk1_col=None, pk2_col=None):
    enc = lambda v: None if v is None else v.encode('utf-8')
    return LogRow(log_id, 'r1', GRP, action, tbl, pk1_col or {'obs': 'obs_id', 'users': 'user_id', 'person': 'person_id',
                                                           'user_property': 'user_id'}.get(tbl, 'id'),
                  enc(pk1), pk2_col or ('property' if pk2 is not None else None), enc(pk2), enc(uuid), col, enc(old),
                  enc(new), '2026-12-30 10:00:00')


def hx(text):
    return "_utf8mb4 X'%s'" % text.encode('utf-8').hex().upper()


class TableTest(unittest.TestCase):
    def test_apply_creates_a_real_table_dry_run_a_temporary_one(self):
        real, temp = changelog.table_sql(False), changelog.table_sql(True)
        self.assertIn("'CREATE TABLE IF NOT EXISTS fix_user_mappings_log (", real)
        self.assertIn("'CREATE TEMPORARY TABLE IF NOT EXISTS fix_user_mappings_log (", temp)
        for sql in (real, temp):
            for part in ('log_id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY', 'run_id VARCHAR(64) NOT NULL',
                         'grp VARCHAR(80) NOT NULL', 'action VARCHAR(8) NOT NULL', 'tbl VARCHAR(64)',
                         'pk2_col VARCHAR(64) NULL', 'row_uuid CHAR(38) NULL', 'col VARCHAR(64) NULL',
                         'old_value TEXT CHARACTER SET utf8mb4 NULL', 'logged_at DATETIME NOT NULL',
                         'KEY (run_id)', 'KEY (tbl, pk1_val(191))', 'ENGINE=InnoDB'):
                self.assertIn(part, sql)
            # the table's default character set follows users.uuid, as fix_entry's
            self.assertIn("table_name = 'users' AND column_name = 'uuid'", sql)


class LogSqlTest(unittest.TestCase):
    def test_update_logs_each_changed_column_with_the_same_from_and_where(self):
        log = ChangeLog(schema())
        sql = log.update(GRP, 'users', 't', 'users t', 't.user_id = 3 AND NOT (t.retired = 1)',
                         [('retired', '1'), ('date_retired', '@fix_now')])
        lines = [l for l in sql.split('\n') if l]
        self.assertEqual(len(lines), 2)
        retired, date = lines
        self.assertTrue(retired.startswith(
            'INSERT INTO fix_user_mappings_log (run_id, grp, action, tbl, pk1_col, pk1_val, pk2_col, pk2_val, '
            'row_uuid, col, old_value, new_value, logged_at) SELECT DISTINCT @fix_run, '), retired)
        self.assertIn("'%s', 'update', 'users', 'user_id', t.user_id, NULL, NULL, t.uuid, 'retired', t.retired, 1, "
                      "@fix_now FROM users t WHERE t.user_id = 3 AND NOT (t.retired = 1) AND NOT "
                      "(BINARY CONVERT(t.retired USING utf8mb4) <=> BINARY CONVERT(1 USING utf8mb4));" % GRP, retired)
        self.assertIn("'date_retired', t.date_retired, @fix_now, @fix_now FROM users t", date)

    def test_update_of_a_table_without_uuid_logs_null(self):
        sql = ChangeLog(schema(patient=['patient_id'])).update(GRP, 'patient', 't', 'fix_entry e STRAIGHT_JOIN '
                                                               'patient t ON 1', 'e.grp = 1', [('creator', '@new_user')])
        self.assertIn("'patient_id', t.patient_id, NULL, NULL, NULL, 'creator', t.creator, @new_user, @fix_now FROM "
                      "fix_entry e STRAIGHT_JOIN patient t ON 1 WHERE e.grp = 1 AND NOT", sql)

    def test_delete_logs_key_and_old_value(self):
        sql = ChangeLog(schema()).delete(GRP, 'user_property', 'n', 'user_property n LEFT JOIN user_property x ON 1',
                                         'n.user_id = @new_user', 'property_value')
        self.assertIn("'delete', 'user_property', 'user_id', n.user_id, 'property', n.property, NULL, "
                      "'property_value', n.property_value, NULL, @fix_now FROM user_property n LEFT JOIN "
                      "user_property x ON 1 WHERE n.user_id = @new_user;", sql)

    def test_insert_logs_key_and_optionally_the_value(self):
        log = ChangeLog(schema())
        sql = log.insert(GRP, 'person', 't', 'person t', 't.person_id = @new_person')
        self.assertIn("'insert', 'person', 'person_id', t.person_id, NULL, NULL, t.uuid, NULL, NULL, NULL, @fix_now "
                      "FROM person t WHERE t.person_id = @new_person;", sql)
        sql = log.insert(GRP, 'user_property', 't', 'user_property t', 't.user_id = @new_user', 'property_value')
        self.assertIn("'user_id', t.user_id, 'property', t.property, NULL, 'property_value', NULL, "
                      "t.property_value, @fix_now", sql)
        sql = log.insert(GRP, 'user_role', 'x', 'user_role x', 'x.user_id = 3',
                         keys={'user_id': '@new_user', 'role': 'x.role'})
        self.assertIn("'user_id', @new_user, 'role', x.role, NULL, NULL, NULL, NULL", sql)

    def test_primary_keys_are_needed_and_at_most_two_columns(self):
        log = ChangeLog(schema(wide=['a', 'b', 'c']))
        with self.assertRaisesRegex(ValueError, 'wide: primary key has 3 columns'):
            log.update(GRP, 'wide', 't', 'wide t', '1', [('creator', '1')])
        with self.assertRaisesRegex(ValueError, 'nokey: no primary key'):
            log.update(GRP, 'nokey', 't', 'nokey t', '1', [('creator', '1')])
        with self.assertRaisesRegex(ValueError, 'keys'):
            log.insert(GRP, 'user_role', 'x', 'user_role x', '1', keys={'user_id': '1'})


class RedactTest(unittest.TestCase):
    def test_secrets_are_redacted_in_the_csv_rows_only(self):
        rows = [row(1, 'update', 'users', '3', 'password', 'HASH', None),
                row(2, 'update', 'users', '3', 'username', 'rjeanty', 'rjeanty-central'),
                row(3, 'delete', 'user_property', '3', 'property_value', 'made-up-secret', pk2='authentication.totp.secret'),
                row(4, 'delete', 'user_property', '3', 'property_value', 'fr', pk2='defaultLocale'),
                row(5, 'update', 'users', '3', 'secret_answer', None, 'a'),
                row(6, 'update', 'users', '3', 'salt', 'S', 'T')]
        out = changelog.csv_rows(rows)
        self.assertEqual(changelog.LOG_COLUMNS[11:13], ['old_value', 'new_value'])
        self.assertEqual([r[11:13] for r in out], [['(secret)', '(secret)'], ['rjeanty', 'rjeanty-central'],
                                                   ['(secret)', '(secret)'], ['fr', ''], ['(secret)', '(secret)'],
                                                   ['(secret)', '(secret)']])
        self.assertEqual(out[2][:9], [3, 'r1', GRP, 'delete', 'user_property', 'user_id', '3', 'property',
                                      'authentication.totp.secret'])
        self.assertEqual(rows[0].old, b'HASH')   # the rows themselves keep the values (for the undo)


def undo_schema():
    s = schema(user_role=['user_id', 'role'], person_name=['person_name_id'])
    s.references = {'users': [('user_property', ('user_id',), ('user_id',)), ('obs', ('creator',), ('user_id',))],
                    'person': [('users', ('person_id',), ('person_id',)), ('person_name', ('person_id',), ('person_id',)),
                               ('obs', ('person_id',), ('person_id',))]}
    s.uuid_tables |= {'person_name'}
    s.on_update_columns = {'obs': ['ts']}
    return s


def undo(rows, **kw):
    return changelog.undo_sql(rows, 'r1', undo_schema(), 'admin', **kw)


def changes(sql):
    """The undo's data statements (not its own log rows, variables or report lines)."""
    return [l for l in sql.split('\n') if l and not l.startswith(('--', 'SET', 'SELECT', 'START', 'ROLLBACK',
                                                                  'INSERT INTO fix_user_mappings_log'))]


class UndoTest(unittest.TestCase):
    def test_reverse_order_hex_values_and_guards(self):
        rows = [row(1, 'insert', 'person', '50', uuid='p-uuid'),
                row(2, 'insert', 'user_property', '50', 'property_value', None, 'true', pk2='forcePassword'),
                row(3, 'update', 'obs', '7', 'creator', '3', '50'),
                row(4, 'delete', 'user_property', '3', 'property_value', "it's", pk2='authentication.totp.secret')]
        sql = undo(rows)
        body = [l for l in sql.split('\n') if l and not l.startswith('--')]
        self.assertEqual(body[:3], ['SET autocommit=0;', 'SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ;',
                                    'START TRANSACTION;'])
        self.assertEqual(body[-1], 'ROLLBACK;')
        self.assertTrue(sql.endswith('ROLLBACK;\n'))
        self.assertIn('change the last line to COMMIT;', sql)
        self.assertEqual(changes(sql), [
            'INSERT INTO `user_property` (`user_id`, `property`, `property_value`) SELECT %s, %s, %s FROM DUAL '
            'WHERE NOT EXISTS (SELECT 1 FROM `user_property` WHERE `user_id` = %s AND `property` = %s);'
            % (hx('3'), hx('authentication.totp.secret'), hx("it's"), hx('3'), hx('authentication.totp.secret')),
            'UPDATE `obs` SET `creator` = %s, `ts` = `ts` WHERE BINARY CONVERT(`creator` USING utf8mb4) <=> %s AND '
            '`obs_id` IN (%s);' % (hx('3'), hx('50'), hx('7')),
            "DELETE FROM `user_property` WHERE `user_id` = %s AND `property` = %s AND BINARY CONVERT(`property_value` "
            "USING utf8mb4) <=> %s AND @undo_ref = '';" % (hx('50'), hx('forcePassword'), hx('true')),
            "DELETE FROM `person` WHERE `person_id` = %s AND BINARY CONVERT(`uuid` USING utf8mb4) <=> %s AND "
            "@undo_ref = '';" % (hx('50'), hx('p-uuid'))])
        # a count line after each statement: first and last log_id, action, table, column, rows expected, changed
        self.assertIn("SELECT 'UNDO', 4, 4, 'delete', 'user_property', 'property_value', 1, @undo_rc;", body)
        self.assertIn("SELECT 'UNDO', 1, 1, 'insert', 'person', '', 1, @undo_rc;", body)
        self.assertIn("SELECT 'UNDO-TOTAL', 4, @undo_done;", body)
        self.assertEqual(body.count('SET @undo_rc = ROW_COUNT();'), 4)
        self.assertNotIn("it's", sql)

    def test_inserted_rows_are_deleted_only_when_nothing_references_them(self):
        rows = [row(1, 'insert', 'person', '50', uuid='p-uuid'),
                row(2, 'insert', 'person_name', '60', uuid='n-uuid', pk1_col='person_name_id'),
                row(3, 'insert', 'users', '57', uuid='u-uuid')]
        lines = undo(rows).split('\n')
        # users: one check per foreign key into users, from the row itself
        ref = [l for l in lines if l.startswith('SET @undo_ref')]
        self.assertEqual(ref[0], "SET @undo_ref = IFNULL((SELECT CONCAT_WS(',', NULL, IF(EXISTS(SELECT 1 FROM "
                                 "`user_property` c WHERE c.`user_id` = p.`user_id`), 'user_property.user_id', NULL), "
                                 "IF(EXISTS(SELECT 1 FROM `obs` c WHERE c.`creator` = p.`user_id`), 'obs.creator', "
                                 "NULL)) FROM `users` p WHERE `user_id` = %s), '');" % hx('57'))
        # a name (only describes its person) is kept while its person is used by anything but names / attributes
        self.assertIn("IF(EXISTS(SELECT 1 FROM `users` c JOIN `person` q ON c.`person_id` = q.`person_id` WHERE "
                      "q.`person_id` = p.`person_id`), 'person: users.person_id', NULL)", ref[1])
        self.assertIn("'person: obs.person_id'", ref[1])
        self.assertNotIn("'person: person_name", ref[1])
        self.assertIn("'person_name.person_id'", ref[2])   # the person itself
        # a kept row is reported, a kept user is retired (and the undo logs that)
        self.assertIn("SELECT 'KEPT', 'users', CONCAT_WS(',', %s), CONCAT('still referenced: ', @undo_ref) FROM DUAL "
                      "WHERE @undo_ref <> '';" % hx('57'), lines)
        retire = [l for l in lines if l.startswith('UPDATE `users`')]
        self.assertEqual(retire, ["UPDATE `users` SET `retired` = 1, `retired_by` = @undo_acting, `date_retired` = "
                                  "@undo_now, `retire_reason` = 'HAI-1349 undo: account kept, still referenced' WHERE "
                                  "`user_id` = %s AND @undo_ref <> '' AND NOT (`retired` = 1 AND `retire_reason` <=> "
                                  "'HAI-1349 undo: account kept, still referenced');" % hx('57')])
        self.assertIn("SET @undo_acting = (SELECT user_id FROM users WHERE username = 'admin');", lines)

    def test_the_undo_logs_itself(self):
        rows = [row(1, 'insert', 'users', '57', uuid='u-uuid'), row(2, 'update', 'obs', '7', 'creator', '3', '57'),
                row(3, 'delete', 'user_property', '3', 'property_value', 'fr', pk2='defaultLocale')]
        sql = undo(rows)
        lines = sql.split('\n')
        self.assertIn("SET @undo_run = CONCAT('r1', '-undo-', DATE_FORMAT(NOW(), '%Y%m%d-%H%i%s'));", lines)
        self.assertIn("SELECT 'UNDO-RUN', @undo_run;", lines)
        logs = [l for l in lines if l.startswith('INSERT INTO fix_user_mappings_log')]
        head = 'SELECT DISTINCT @undo_run, %r, ' % GRP
        # the re-inserted property: after, only if it was inserted
        self.assertIn(head + "'insert', 'user_property', 'user_id', t.`user_id`, 'property', t.`property`, NULL, "
                      "'property_value', NULL, t.`property_value`, @undo_now FROM `user_property` t WHERE `user_id` = "
                      "%s AND `property` = %s AND @undo_rc > 0;" % (hx('3'), hx('defaultLocale')), logs[0])
        # the moved row: before, with the same WHERE
        self.assertIn(head + "'update', 'obs', 'obs_id', t.`obs_id`, NULL, NULL, t.`uuid`, 'creator', t.`creator`, "
                      "%s, @undo_now FROM `obs` t WHERE BINARY CONVERT(`creator` USING utf8mb4) <=> %s AND `obs_id` IN "
                      "(%s);" % (hx('3'), hx('57'), hx('7')), logs[1])
        # the deleted account row: before; the kept account's retire: before, per column
        self.assertIn(head + "'delete', 'users', 'user_id', t.`user_id`, NULL, NULL, t.`uuid`, NULL, NULL, NULL, "
                      "@undo_now FROM `users` t WHERE `user_id` = %s" % hx('57'), logs[2])
        self.assertEqual([re.search(r"'update', 'users', .*?, '(\w+)', t\.", l).group(1) for l in logs[3:]],
                         ['retired', 'retired_by', 'date_retired', 'retire_reason'])
        order = [sql.index(s) for s in (logs[1], 'UPDATE `obs`', logs[2], 'DELETE FROM `users`')]
        self.assertEqual(order, sorted(order))

    def test_null_values_and_batched_updates(self):
        rows = [row(i, 'update', 'obs', str(i), 'creator', '3', '50') for i in range(1, 4)]
        rows += [row(4, 'update', 'users', '3', 'password', 'H', None), row(5, 'update', 'obs', '9', 'creator', '3', '50')]
        sql = undo(rows, batch=2)
        stmts = [l for l in changes(sql) if l.startswith('UPDATE')]
        self.assertEqual(stmts[0], 'UPDATE `obs` SET `creator` = %s, `ts` = `ts` WHERE BINARY CONVERT(`creator` USING '
                                   'utf8mb4) <=> %s AND `obs_id` IN (%s);' % (hx('3'), hx('50'), hx('9')))
        self.assertEqual(stmts[1], 'UPDATE `users` SET `password` = %s WHERE BINARY CONVERT(`password` USING utf8mb4) '
                                   '<=> NULL AND `user_id` IN (%s);' % (hx('H'), hx('3')))
        self.assertIn('IN (%s, %s);' % (hx('3'), hx('2')), stmts[2])
        self.assertIn('IN (%s);' % hx('1'), stmts[3])
        self.assertEqual(len(stmts), 4)
        self.assertIn("SELECT 'UNDO', 2, 3, 'update', 'obs', 'creator', 2, @undo_rc;", sql)
        self.assertIn("SELECT 'UNDO-TOTAL', 5, @undo_done;", sql)

    def test_empty_value_and_composite_update(self):
        rows = [row(1, 'update', 'user_property', '3', 'property_value', '', 'x', pk2='defaultLocale')]
        sql = undo(rows)
        self.assertIn("UPDATE `user_property` SET `property_value` = _utf8mb4 X'' WHERE BINARY CONVERT("
                      "`property_value` USING utf8mb4) <=> %s AND `user_id` = %s AND `property` = %s;"
                      % (hx('x'), hx('3'), hx('defaultLocale')), sql)

    def test_bad_identifier_refused(self):
        with self.assertRaises(ValueError):
            undo([row(1, 'update', 'obs; drop', '1', 'creator', '1', '2')])
        with self.assertRaises(ValueError):
            undo([row(1, 'frob', 'obs', '1', 'creator', '1', '2')])


class ReadTest(unittest.TestCase):
    def test_read_log_decodes_hex(self):
        db = mock.Mock()
        db.run.side_effect = [[['1']], [['5', 'r1', GRP, 'update', 'users', 'user_id', '33', None, None,
                                          '7575', 'username', '726A65616E7479', None, '2026-12-30 10:00:00']]]
        rows = changelog.read_log(db, 'r1')
        self.assertEqual(rows, [LogRow(5, 'r1', GRP, 'update', 'users', 'user_id', b'3', None, None, b'uu', 'username',
                                       b'rjeanty', None, '2026-12-30 10:00:00')])
        self.assertIn("WHERE run_id = 'r1' ORDER BY log_id", db.run.call_args[0][0])
        self.assertIn('HEX(old_value)', db.run.call_args[0][0])

    def test_read_log_without_table(self):
        db = mock.Mock()
        db.run.return_value = [['0']]
        self.assertEqual(changelog.read_log(db, 'r1'), [])
        self.assertEqual(db.run.call_count, 1)

    def test_run_id_checked(self):
        self.assertTrue(changelog.valid_run_id('20261230-101500-cange'))
        self.assertTrue(changelog.valid_run_id('a' * 40))
        # at most 40: the undo adds '-undo-<time>' (21 characters) and run_id is VARCHAR(64)
        for bad in ("x'y", '', 'a' * 41, 'a b', '20261230-101500-cange-undo-20261231-090000'):
            self.assertFalse(changelog.valid_run_id(bad))

    def test_write_undo_refuses_an_undo_run_id(self):
        import contextlib
        import io
        import fix_user_mappings
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as cm:
            fix_user_mappings.main(['--settings', 'x.ini', '--mysql', 'false', '--write-undo', '20261230-101500-undo-x'])
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("an undo's own run", err.getvalue())
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as cm:
            fix_user_mappings.main(['--settings', 'x.ini', '--mysql', 'false', '--write-undo', 'a' * 41])
        self.assertEqual(cm.exception.code, 2)


if __name__ == '__main__':
    unittest.main()
