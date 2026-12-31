"""Unit tests for lock.py that need no database."""
import unittest
from unittest import mock

import db
import lock


def schema_with_stamp():
    s = db.Schema([], [], {}, set(), 'openmrs')
    s.on_update_columns = {'users': ['ts']}
    return s


class LockUnitTest(unittest.TestCase):
    def test_lock_keeps_on_update_timestamps(self):
        m = mock.Mock()
        m.run.return_value = [['acting', '1'], ['retired', '2'], ['left', '0']]
        self.assertEqual(lock.lock_users(m, 'admin', [], schema_with_stamp()), (2, 0))
        self.assertIn('date_retired = NOW(), ts = ts WHERE', m.run.call_args[0][0])

    def test_unlock_keeps_on_update_timestamps(self):
        m = mock.Mock()
        m.run.return_value = [['unlocked', '3']]
        self.assertEqual(lock.unlock_users(m, schema_with_stamp()), 3)
        self.assertIn('retire_reason = NULL, ts = ts WHERE', m.run.call_args[0][0])

    def test_without_schema_nothing_added(self):
        m = mock.Mock()
        m.run.return_value = [['unlocked', '0']]
        lock.unlock_users(m)
        self.assertIn('retire_reason = NULL WHERE', m.run.call_args[0][0])


if __name__ == '__main__':
    unittest.main()
