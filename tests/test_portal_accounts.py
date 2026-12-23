"""People, passwords, sessions and one-time codes for the portal (docs/decisions/0003-portal-access.md)."""
import contextlib
import os
import sqlite3
import stat
import tempfile
import unittest
from unittest import mock

from smpldoc.portal.accounts import AccountError, Accounts

PASSWORD = "correct horse battery"


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


class AccountsTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.clock = Clock()
        self.acc = Accounts(os.path.join(self.dir, "accounts.db"), clock=self.clock, cost=2**10)
        self.addCleanup(self.acc.close)

    def admin(self):
        code = self.acc.new_setup_code()
        return self.acc.finish_setup(code, "ada@example.com", "Ada", PASSWORD)

    # ---- first run
    def test_setup_code_creates_the_first_admin_once(self):
        self.assertFalse(self.acc.has_admin())
        self.assertFalse(self.acc.setup_pending())
        code = self.acc.new_setup_code()
        self.assertRegex(code, r"^[A-Z2-7]{4}(-[A-Z2-7]{4}){5}$")  # 120 bits, easy to read out
        self.assertTrue(self.acc.setup_pending())
        user = self.acc.finish_setup(code, "Ada@Example.com", "Ada", PASSWORD)
        self.assertEqual((user.email, user.role), ("ada@example.com", "admin"))
        self.assertTrue(self.acc.has_admin())
        self.assertFalse(self.acc.setup_pending())
        with self.assertRaises(AccountError):
            self.acc.finish_setup(code, "eve@example.com", "Eve", PASSWORD)

    def test_a_waiting_setup_code_makes_no_second_admin(self):
        code = self.acc.new_setup_code()
        self.acc.invite("ada@example.com", "Ada", "admin")  # an admin arrives another way while the code still waits
        self.assertTrue(self.acc.setup_pending())
        with self.assertRaises(AccountError) as e:
            self.acc.finish_setup(code, "eve@example.com", "Eve", PASSWORD)
        self.assertIn("already done", str(e.exception))
        self.assertEqual([u.email for u in self.acc.list_users()], ["ada@example.com"])

    def test_the_accounts_file_is_private_before_anything_is_written_to_it(self):
        path, modes, connect = os.path.join(self.dir, "new.db"), [], sqlite3.connect

        def opened(*args, **kw):
            modes.append(stat.S_IMODE(os.stat(path).st_mode) if os.path.exists(path) else None)
            return connect(*args, **kw)
        with mock.patch("sqlite3.connect", opened):
            Accounts(path, cost=2**10).close()
        self.assertEqual(modes, [0o600])

    def test_accounts_in_memory_leave_no_file(self):
        with contextlib.chdir(self.dir):
            before = sorted(os.listdir())
            Accounts(":memory:", cost=2**10).close()
            self.assertEqual(sorted(os.listdir()), before)

    def test_setup_code_is_stored_only_as_a_hash(self):
        code = self.acc.new_setup_code()
        dump = "\n".join(sqlite3.connect(os.path.join(self.dir, "accounts.db")).iterdump())
        self.assertNotIn(code, dump)
        self.assertNotIn(code.replace("-", ""), dump)

    def test_setup_code_expires_after_30_minutes(self):
        code = self.acc.new_setup_code()
        self.clock.now += 30 * 60 + 1
        self.assertFalse(self.acc.setup_pending())
        with self.assertRaises(AccountError):
            self.acc.finish_setup(code, "ada@example.com", "Ada", PASSWORD)

    def test_five_wrong_setup_codes_cancel_it(self):
        code = self.acc.new_setup_code()
        for _ in range(5):
            with self.assertRaises(AccountError):
                self.acc.finish_setup("AAAA-AAAA-AAAA-AAAA-AAAA-AAAA", "e@example.com", "E", PASSWORD)
        self.assertFalse(self.acc.setup_pending())
        with self.assertRaises(AccountError):
            self.acc.finish_setup(code, "ada@example.com", "Ada", PASSWORD)

    def test_codes_are_read_forgivingly(self):
        code = self.acc.new_setup_code()
        self.acc.finish_setup(" " + code.lower().replace("-", " ") + " ", "ada@example.com", "Ada", PASSWORD)

    def test_short_or_huge_passwords_and_bad_emails_are_refused(self):
        code = self.acc.new_setup_code()
        for email, password in (("ada@example.com", "short"), ("ada@example.com", "x" * 300), ("not-an-email", PASSWORD)):
            with self.assertRaises(AccountError):
                self.acc.finish_setup(code, email, "Ada", password)
        self.acc.finish_setup(code, "ada@example.com", "Ada", PASSWORD)  # the code survives a form mistake

    # ---- passwords
    def test_password_is_hashed_with_scrypt(self):
        self.admin()
        row = sqlite3.connect(os.path.join(self.dir, "accounts.db")).execute("SELECT password FROM user").fetchone()[0]
        self.assertTrue(row.startswith("scrypt$"))
        self.assertNotIn(PASSWORD, row)

    def test_sign_in_returns_a_session_and_never_says_which_part_was_wrong(self):
        self.admin()
        token, user = self.acc.sign_in("ADA@example.com", PASSWORD)
        self.assertEqual(user.role, "admin")
        self.assertEqual(self.acc.session(token).user.email, "ada@example.com")
        with self.assertRaises(AccountError) as wrong_password:
            self.acc.sign_in("ada@example.com", "wrong password here")
        with self.assertRaises(AccountError) as no_user:
            self.acc.sign_in("nobody@example.com", "wrong password here")
        self.assertEqual(str(wrong_password.exception), str(no_user.exception))

    def test_five_wrong_passwords_lock_the_email_for_15_minutes(self):
        self.admin()
        for _ in range(5):
            with self.assertRaises(AccountError):
                self.acc.sign_in("ada@example.com", "wrong password here")
        with self.assertRaises(AccountError):
            self.acc.sign_in("ada@example.com", PASSWORD)  # locked, even with the right one
        self.clock.now += 15 * 60 + 1
        self.acc.sign_in("ada@example.com", PASSWORD)

    # ---- sessions
    def test_sessions_are_stored_as_hashes_and_expire_after_12_hours(self):
        self.admin()
        token, _ = self.acc.sign_in("ada@example.com", PASSWORD)
        dump = "\n".join(sqlite3.connect(os.path.join(self.dir, "accounts.db")).iterdump())
        self.assertNotIn(token, dump)
        self.clock.now += 12 * 3600 + 1
        self.assertIsNone(self.acc.session(token))

    def test_sign_out_and_revoke_all_end_sessions(self):
        self.admin()
        a, _ = self.acc.sign_in("ada@example.com", PASSWORD)
        b, _ = self.acc.sign_in("ada@example.com", PASSWORD)
        self.acc.sign_out(a)
        self.assertIsNone(self.acc.session(a))
        self.assertIsNotNone(self.acc.session(b))
        self.assertEqual(self.acc.revoke_all(), 1)
        self.assertIsNone(self.acc.session(b))

    def test_each_session_has_its_own_form_token(self):
        self.admin()
        a, _ = self.acc.sign_in("ada@example.com", PASSWORD)
        b, _ = self.acc.sign_in("ada@example.com", PASSWORD)
        sa, sb = self.acc.session(a), self.acc.session(b)
        self.assertGreaterEqual(len(sa.csrf), 32)
        self.assertNotEqual(sa.csrf, sb.csrf)

    # ---- people
    def test_an_invited_person_sets_their_own_password_with_a_one_time_code(self):
        self.admin()
        code = self.acc.invite("bo@example.com", "Bo", "member")
        with self.assertRaises(AccountError):
            self.acc.sign_in("bo@example.com", PASSWORD)  # no password yet
        user = self.acc.set_password_with_code(code, PASSWORD)
        self.assertEqual((user.email, user.role), ("bo@example.com", "member"))
        self.acc.sign_in("bo@example.com", PASSWORD)
        with self.assertRaises(AccountError):
            self.acc.set_password_with_code(code, "another long password")

    def test_reset_code_replaces_the_password_and_ends_their_sessions(self):
        self.admin()
        token, _ = self.acc.sign_in("ada@example.com", PASSWORD)
        code = self.acc.reset_code("ada@example.com")
        self.acc.set_password_with_code(code, "a brand new password")
        self.assertIsNone(self.acc.session(token))
        self.acc.sign_in("ada@example.com", "a brand new password")

    def test_disabled_people_cannot_sign_in_and_lose_their_sessions(self):
        self.admin()
        code = self.acc.invite("bo@example.com", "Bo", "member")
        self.acc.set_password_with_code(code, PASSWORD)
        token, _ = self.acc.sign_in("bo@example.com", PASSWORD)
        self.acc.set_disabled("bo@example.com", True)
        self.assertIsNone(self.acc.session(token))
        with self.assertRaises(AccountError):
            self.acc.sign_in("bo@example.com", PASSWORD)
        self.acc.set_disabled("bo@example.com", False)
        self.acc.sign_in("bo@example.com", PASSWORD)

    def test_the_last_admin_cannot_be_disabled_or_made_a_member(self):
        self.admin()
        with self.assertRaises(AccountError):
            self.acc.set_disabled("ada@example.com", True)
        with self.assertRaises(AccountError):
            self.acc.set_role("ada@example.com", "member")

    def test_roles_are_admin_or_member_and_emails_are_unique(self):
        self.admin()
        with self.assertRaises(AccountError):
            self.acc.invite("bo@example.com", "Bo", "owner")
        self.acc.invite("bo@example.com", "Bo", "member")
        with self.assertRaises(AccountError):
            self.acc.invite("BO@example.com", "Bo again", "member")
        self.assertEqual([u.email for u in self.acc.list_users()], ["ada@example.com", "bo@example.com"])

    def test_the_database_is_private_to_the_container_user(self):
        self.admin()
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.dir, "accounts.db")).st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
