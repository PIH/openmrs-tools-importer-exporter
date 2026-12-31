import hashlib
import re
import unittest

import passwords


class PasswordsTest(unittest.TestCase):
    def test_hash_known_vector(self):
        h = passwords.openmrs_hash('Test1234', 'abc')
        self.assertEqual(h, hashlib.sha512(b'Test1234abc').hexdigest())
        self.assertEqual(len(h), 128)
        self.assertRegex(h, r'^[0-9a-f]{128}$')

    def test_new_salt(self):
        s = passwords.new_salt()
        self.assertRegex(s, r'^[0-9a-f]{128}$')
        self.assertNotEqual(s, passwords.new_salt())

    def test_random_password_rules(self):
        seen = set()
        for _ in range(200):
            p = passwords.random_password()
            self.assertEqual(len(p), 16)
            self.assertTrue(re.search(r'[A-Z]', p))
            self.assertTrue(re.search(r'[a-z]', p))
            self.assertTrue(re.search(r'[0-9]', p))
            seen.add(p)
        self.assertEqual(len(seen), 200)

    def test_luhn(self):
        self.assertEqual(passwords.luhn_system_id(1), '1-8')
        self.assertEqual(passwords.luhn_system_id(79927398713 // 10), '7992739871-3')


if __name__ == '__main__':
    unittest.main()
