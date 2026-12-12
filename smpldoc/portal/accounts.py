"""People, passwords, sessions and one-time codes (docs/decisions/0003-portal-access.md).

Kept in <data dir>/accounts.db, readable by the container's user only. Nothing secret is stored as
itself: passwords as scrypt hashes, session tokens and one-time codes as sha256 hashes (they are
random, so a fast hash is enough). Every answer to a failed sign-in is the same, so it never says
whether an email exists."""
import base64
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Optional

ROLES = ("admin", "member")
SETUP_SECONDS = 30 * 60
CODE_SECONDS = 3 * 24 * 3600          # an invite or a password reset
SESSION_SECONDS = 12 * 3600
LOCK_AFTER, LOCK_SECONDS = 5, 15 * 60
SETUP_TRIES = 5
MIN_PASSWORD, MAX_PASSWORD = 12, 256
EMAIL = re.compile(r"^[^@\s]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,63}$")
CODE = re.compile(r"^[A-Z2-7]{24}$")
SIGN_IN_FAILED = "That email and password do not match. After 5 tries, sign-in waits 15 minutes."


class AccountError(Exception):
    pass


@dataclass(frozen=True)
class User:
    id: str
    email: str
    name: str
    role: str
    disabled: bool
    has_password: bool


@dataclass(frozen=True)
class Session:
    user: User
    csrf: str
    expires: float


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _normal_code(code: str) -> str:
    return re.sub(r"[\s-]", "", str(code)).upper()


def _new_code() -> str:
    raw = base64.b32encode(secrets.token_bytes(15)).decode()  # 120 bits, 24 characters, no padding
    return "-".join(raw[i:i + 4] for i in range(0, 24, 4))


def _email(email: str) -> str:
    email = str(email).strip().lower()
    if not EMAIL.match(email):
        raise AccountError("Enter an email address like name@example.com.")
    return email


def _name(name: str) -> str:
    name = " ".join(str(name).split())[:80]
    if not name or any(ord(c) < 32 for c in name):
        raise AccountError("Enter a name.")
    return name


def _check_password(password: str):
    if not isinstance(password, str) or not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise AccountError(f"Use a password of {MIN_PASSWORD} to {MAX_PASSWORD} characters.")


class Accounts:
    def __init__(self, path, *, clock=time.time, cost=2**14):
        self.clock, self.cost = clock, cost
        if path != ":memory:" and not os.path.exists(path):
            os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
        self._sql = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        if path != ":memory:":
            os.chmod(path, 0o600)
        self.lock = threading.RLock()
        self._sql.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS user (id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
                role TEXT NOT NULL, password TEXT, disabled INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS session (hash TEXT PRIMARY KEY, user_id TEXT NOT NULL, csrf TEXT NOT NULL,
                expires REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS code (hash TEXT PRIMARY KEY, purpose TEXT NOT NULL, user_id TEXT,
                expires REAL NOT NULL, tries INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS failure (email TEXT NOT NULL, at REAL NOT NULL);
        """)
        self._dummy = self._hash_password(secrets.token_urlsafe(16))

    def close(self):
        self._sql.close()

    # ---- passwords
    def _hash_password(self, password: str) -> str:
        salt = secrets.token_bytes(16)
        key = hashlib.scrypt(password.encode(), salt=salt, n=self.cost, r=8, p=1, maxmem=64 * 2**20, dklen=32)
        return f"scrypt${self.cost}$8$1${salt.hex()}${key.hex()}"

    @staticmethod
    def _verify(stored: str, password: str) -> bool:
        try:
            _, n, r, p, salt, key = stored.split("$")
            got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p),
                                 maxmem=64 * 2**20, dklen=len(key) // 2)
        except (ValueError, TypeError):
            return False
        return hmac.compare_digest(got.hex(), key)

    # ---- reading
    def _user(self, where, arg) -> Optional[User]:
        row = self._sql.execute(f"SELECT id, email, name, role, disabled, password IS NOT NULL FROM user WHERE {where}", (arg,)).fetchone()
        return User(row[0], row[1], row[2], row[3], bool(row[4]), bool(row[5])) if row else None

    def get_user(self, email) -> Optional[User]:
        return self._user("email = ?", str(email).strip().lower())

    def list_users(self):
        rows = self._sql.execute("SELECT email FROM user ORDER BY email").fetchall()
        return [self.get_user(r[0]) for r in rows]

    def _active_admins(self, excluding=None) -> int:
        return self._sql.execute("SELECT COUNT(*) FROM user WHERE role = 'admin' AND disabled = 0 AND id IS NOT ?",
                               (excluding,)).fetchone()[0]

    def has_admin(self) -> bool:
        return self._active_admins() > 0

    def setup_pending(self) -> bool:
        return self._sql.execute("SELECT 1 FROM code WHERE purpose = 'setup' AND expires > ?", (self.clock(),)).fetchone() is not None

    # ---- first run
    def new_setup_code(self) -> str:
        with self.lock:
            if self.has_admin():
                raise AccountError("an admin already exists: use user-reset to get a new password code")
            code = _new_code()
            self._sql.execute("DELETE FROM code WHERE purpose = 'setup'")
            self._sql.execute("INSERT INTO code (hash, purpose, expires) VALUES (?, 'setup', ?)",
                            (_digest(_normal_code(code)), self.clock() + SETUP_SECONDS))
            return code

    def finish_setup(self, code, email, name, password) -> User:
        email, name = _email(email), _name(name)
        _check_password(password)
        with self.lock:
            if self.has_admin():
                raise AccountError("Setup is already done. Sign in instead.")
            row = self._sql.execute("SELECT hash, tries FROM code WHERE purpose = 'setup' AND expires > ?", (self.clock(),)).fetchone()
            if row is None:
                raise AccountError("No setup code is waiting. Run the setup command on the machine for a new one.")
            if not hmac.compare_digest(row[0], _digest(_normal_code(code))):
                if row[1] + 1 >= SETUP_TRIES:
                    self._sql.execute("DELETE FROM code WHERE hash = ?", (row[0],))
                else:
                    self._sql.execute("UPDATE code SET tries = tries + 1 WHERE hash = ?", (row[0],))
                raise AccountError("That setup code is not right. Five wrong tries cancel it.")
            self._sql.execute("DELETE FROM code WHERE purpose = 'setup'")
            return self._insert(email, name, "admin", self._hash_password(password))

    def _insert(self, email, name, role, password_hash) -> User:
        if role not in ROLES:
            raise AccountError("A role is admin or member.")
        try:
            self._sql.execute("INSERT INTO user (id, email, name, role, password, created) VALUES (?,?,?,?,?,?)",
                            (secrets.token_hex(8), email, name, role, password_hash, self.clock()))
        except sqlite3.IntegrityError:
            raise AccountError("Someone with that email is already here.") from None
        return self.get_user(email)

    # ---- people
    def invite(self, email, name, role) -> str:
        email, name = _email(email), _name(name)
        with self.lock:
            user = self._insert(email, name, role, None)
            return self._password_code(user.id)

    def reset_code(self, email) -> str:
        user = self.get_user(email)
        if user is None:
            raise AccountError("No one with that email.")
        return self._password_code(user.id)

    def _password_code(self, user_id) -> str:
        code = _new_code()
        with self.lock:
            self._sql.execute("DELETE FROM code WHERE purpose = 'password' AND user_id = ?", (user_id,))
            self._sql.execute("INSERT INTO code (hash, purpose, user_id, expires) VALUES (?, 'password', ?, ?)",
                            (_digest(_normal_code(code)), user_id, self.clock() + CODE_SECONDS))
        return code

    def set_password_with_code(self, code, password) -> User:
        _check_password(password)
        with self.lock:
            row = self._sql.execute("SELECT hash, user_id FROM code WHERE purpose = 'password' AND hash = ? AND expires > ?",
                                  (_digest(_normal_code(code)), self.clock())).fetchone()
            if row is None:
                raise AccountError("That code is not right or has expired. Ask an admin for a new one.")
            self._sql.execute("DELETE FROM code WHERE hash = ?", (row[0],))
            self._sql.execute("UPDATE user SET password = ? WHERE id = ?", (self._hash_password(password), row[1]))
            self._sql.execute("DELETE FROM session WHERE user_id = ?", (row[1],))
            return self._user("id = ?", row[1])

    def set_disabled(self, email, disabled: bool) -> User:
        with self.lock:
            user = self.get_user(email)
            if user is None:
                raise AccountError("No one with that email.")
            if disabled and user.role == "admin" and self._active_admins(excluding=user.id) == 0:
                raise AccountError("This is the last admin. Make someone else an admin first.")
            self._sql.execute("UPDATE user SET disabled = ? WHERE id = ?", (int(disabled), user.id))
            if disabled:
                self._sql.execute("DELETE FROM session WHERE user_id = ?", (user.id,))
            return self.get_user(email)

    def set_role(self, email, role) -> User:
        if role not in ROLES:
            raise AccountError("A role is admin or member.")
        with self.lock:
            user = self.get_user(email)
            if user is None:
                raise AccountError("No one with that email.")
            if role != "admin" and user.role == "admin" and self._active_admins(excluding=user.id) == 0:
                raise AccountError("This is the last admin. Make someone else an admin first.")
            self._sql.execute("UPDATE user SET role = ? WHERE id = ?", (role, user.id))
            return self.get_user(email)

    # ---- sign-in
    def sign_in(self, email, password):
        email = str(email).strip().lower()
        now = self.clock()
        with self.lock:
            self._sql.execute("DELETE FROM failure WHERE at <= ?", (now - LOCK_SECONDS,))
            locked = self._sql.execute("SELECT COUNT(*) FROM failure WHERE email = ?", (email,)).fetchone()[0] >= LOCK_AFTER
            row = self._sql.execute("SELECT id, password, disabled FROM user WHERE email = ?", (email,)).fetchone()
        stored = row[1] if row and row[1] else self._dummy
        ok = self._verify(stored, str(password)) and row is not None and row[1] is not None and not row[2] and not locked
        with self.lock:
            if not ok:
                if not locked:
                    self._sql.execute("INSERT INTO failure VALUES (?, ?)", (email[:320], now))
                raise AccountError(SIGN_IN_FAILED)
            self._sql.execute("DELETE FROM failure WHERE email = ?", (email,))
            self._sql.execute("DELETE FROM session WHERE expires <= ?", (now,))
            token = secrets.token_urlsafe(32)
            self._sql.execute("INSERT INTO session VALUES (?, ?, ?, ?)",
                            (_digest(token), row[0], secrets.token_urlsafe(32), now + SESSION_SECONDS))
            return token, self._user("id = ?", row[0])

    def session(self, token) -> Optional[Session]:
        if not token:
            return None
        row = self._sql.execute("SELECT user_id, csrf, expires FROM session WHERE hash = ? AND expires > ?",
                              (_digest(str(token)), self.clock())).fetchone()
        if row is None:
            return None
        user = self._user("id = ?", row[0])
        if user is None or user.disabled:
            return None
        return Session(user, row[1], row[2])

    def sign_out(self, token):
        with self.lock:
            self._sql.execute("DELETE FROM session WHERE hash = ?", (_digest(str(token)),))

    def revoke_all(self) -> int:
        with self.lock:
            return self._sql.execute("DELETE FROM session").rowcount
