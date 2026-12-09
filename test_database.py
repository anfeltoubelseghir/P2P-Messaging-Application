import importlib
from multiprocessing import connection
import os
import tempfile
import unittest


class DatabaseTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["P2P_DB_PATH"] = os.path.join(self.tmp.name, "test.db")
        import database
        self.db = importlib.reload(database)

    def tearDown(self):
        os.environ.pop("P2P_DB_PATH", None)
        self.tmp.cleanup()

    def test_register_and_login(self):
        self.assertTrue(self.db.register_user("Test@Example.com", "TestPass123")[0])
        self.assertTrue(self.db.login_user("test@example.com", "TestPass123"))
        self.assertFalse(self.db.login_user("test@example.com", "WrongPassword"))
        self.assertFalse(self.db.login_user("nobody@example.com", "TestPass123"))

    def test_duplicate_email(self):
        self.db.register_user("a@example.com", "TestPass123")
        ok, message = self.db.register_user("A@example.com", "OtherPass123")
        self.assertFalse(ok)
        self.assertIn("already", message)

    def test_validation(self):
        self.assertFalse(self.db.register_user("not-an-email", "TestPass123")[0])
        self.assertFalse(self.db.register_user("a@example.com", "short")[0])
        self.assertFalse(self.db.register_user("a@example.com", "x" * 73)[0])   # bcrypt limit
        self.assertFalse(self.db.register_user("", "")[0])
        self.assertFalse(self.db.login_user("a@example.com", "x" * 100))        # no crash

    def test_password_is_hashed(self):
     import sqlite3

     self.db.register_user("a@example.com", "TestPass123")

     connection = sqlite3.connect(self.db.DATABASE)

     try:
        row = connection.execute(
            "SELECT password_hash FROM users"
        ).fetchone()
     finally:
        connection.close()

     self.assertNotIn(b"TestPass123", row[0])
     self.assertTrue(row[0].startswith(b"$2"))

    def test_unicode_password(self):
        self.assertTrue(self.db.register_user("a@example.com", "كلمة-سر-قوية-123")[0])
        self.assertTrue(self.db.login_user("a@example.com", "كلمة-سر-قوية-123"))


if __name__ == "__main__":
    unittest.main()
