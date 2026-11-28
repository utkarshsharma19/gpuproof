"""SQLite store: users, sessions, rentals, GPU policies, rule changes, SLAs, audit log.

Security notes:
- Passwords: scrypt with a random 16-byte salt per user. Never stored or logged in plain text.
- Sessions: random 32-byte token in an HttpOnly, SameSite=Strict cookie. Only its SHA-256
  hash is stored, so a leaked database does not leak live sessions. 12-hour expiry.
- Every state change is written to an append-only audit table.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path

SESSION_TTL = 12 * 3600
USERNAME_RE = re.compile(r"^[a-z0-9_.-]{3,32}$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, role TEXT NOT NULL,
  owner_ref TEXT, pw_salt BLOB NOT NULL, pw_hash BLOB NOT NULL, created REAL NOT NULL,
  accepted_terms_at REAL);
CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS rentals (
  id TEXT PRIMARY KEY, gpu_id TEXT NOT NULL, owner_ref TEXT NOT NULL, renter_id INTEGER NOT NULL,
  hours INTEGER NOT NULL, rate REAL NOT NULL, total REAL NOT NULL, created REAL NOT NULL,
  renter_rules TEXT NOT NULL DEFAULT '[]', renter_text TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS orders (
  id TEXT PRIMARY KEY, gpu_id TEXT NOT NULL, buyer_id INTEGER NOT NULL, price REAL NOT NULL,
  created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS gpu_policy (
  gpu_id TEXT PRIMARY KEY, owner_rules TEXT NOT NULL DEFAULT '[]',
  owner_text TEXT NOT NULL DEFAULT '', scope TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
  updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS rule_changes (
  id INTEGER PRIMARY KEY, time REAL NOT NULL, gpu_id TEXT NOT NULL, rental_id TEXT,
  actor_id INTEGER NOT NULL, party TEXT NOT NULL, text TEXT NOT NULL, result TEXT NOT NULL,
  detail TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS slas (
  id TEXT PRIMARY KEY, rental_id TEXT UNIQUE NOT NULL, gpu_id TEXT NOT NULL,
  owner_ref TEXT NOT NULL, renter_id INTEGER NOT NULL, terms TEXT NOT NULL,
  terms_hash TEXT NOT NULL, owner_signed REAL, renter_signed REAL, status TEXT NOT NULL,
  created REAL NOT NULL, last_check TEXT);
CREATE TABLE IF NOT EXISTS agents (
  agent_id TEXT PRIMARY KEY, owner_ref TEXT NOT NULL, public_key TEXT NOT NULL, label TEXT NOT NULL,
  meta TEXT NOT NULL, created REAL NOT NULL, last_seq INTEGER NOT NULL DEFAULT 0,
  last_hash TEXT NOT NULL, challenge TEXT, gpu_ids TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS deals (
  id TEXT PRIMARY KEY, seller_ref TEXT NOT NULL, buyer_id INTEGER NOT NULL, status TEXT NOT NULL,
  body TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS incidents (
  id TEXT PRIMARY KEY, rental_id TEXT NOT NULL, opened_by INTEGER NOT NULL, opened REAL NOT NULL,
  text TEXT NOT NULL, acknowledged REAL, resolved REAL, owner_note TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS ownership (
  gpu_id TEXT PRIMARY KEY, owner_ref TEXT NOT NULL, since REAL NOT NULL, deal_id TEXT);
CREATE TABLE IF NOT EXISTS pools (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, manager_ref TEXT NOT NULL, terms TEXT NOT NULL, status TEXT NOT NULL,
  created REAL NOT NULL, listing TEXT NOT NULL DEFAULT '{"for_rent": true, "for_sale": false}');
CREATE TABLE IF NOT EXISTS pool_members (
  pool_id TEXT NOT NULL, owner_ref TEXT NOT NULL, gpu_ids TEXT NOT NULL DEFAULT '[]', signed_hash TEXT,
  signed REAL, invited REAL NOT NULL, PRIMARY KEY (pool_id, owner_ref));
CREATE TABLE IF NOT EXISTS ledger (
  id INTEGER PRIMARY KEY, time REAL NOT NULL, ref TEXT NOT NULL, owner_ref TEXT NOT NULL, amount REAL NOT NULL,
  kind TEXT NOT NULL, note TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS readiness (
  id INTEGER PRIMARY KEY, time REAL NOT NULL, target TEXT NOT NULL, intent TEXT NOT NULL, verdict TEXT NOT NULL,
  fingerprint TEXT NOT NULL, body TEXT NOT NULL, trigger TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY, time REAL NOT NULL, user_id INTEGER, action TEXT NOT NULL,
  detail TEXT NOT NULL);
"""


def hash_password(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)


def _th(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)
        self._migrate()
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def _migrate(self):
        """Add columns introduced after the first schema. Safe to run every start."""
        have = {r[1] for r in self.db.execute("PRAGMA table_info(rentals)")}
        for col, ddl in (("gpu_ids", "TEXT NOT NULL DEFAULT '[]'"), ("cluster_id", "TEXT"),
                         ("status", "TEXT NOT NULL DEFAULT 'awaiting_sla'"), ("activated", "REAL"),
                         ("ended", "REAL"), ("end_reason", "TEXT"), ("ssh_keys", "TEXT NOT NULL DEFAULT '[]'"),
                         ("network_test", "TEXT"), ("pool_id", "TEXT")):
            if col not in have:
                self.db.execute(f"ALTER TABLE rentals ADD COLUMN {col} {ddl}")
        self.db.commit()

    def ensure_owner_ref(self, uid: int) -> str:
        """Give a buyer an owner id the first time they own hardware, so they can relist it."""
        u = self.q("SELECT owner_ref FROM users WHERE id=?", (uid,), one=True)
        if u and u["owner_ref"]:
            return u["owner_ref"]
        ref = "owner-u" + secrets.token_hex(3)
        self.q("UPDATE users SET owner_ref=? WHERE id=?", (ref, uid))
        return ref

    def q(self, sql: str, args=(), one=False):
        with self._lock:
            cur = self.db.execute(sql, args)
            rows = cur.fetchall()
            self.db.commit()
        rows = [dict(r) for r in rows]
        return (rows[0] if rows else None) if one else rows

    def audit(self, user_id, action: str, **detail):
        self.q("INSERT INTO audit(time,user_id,action,detail) VALUES(?,?,?,?)",
               (time.time(), user_id, action, json.dumps(detail)[:4000]))

    # ----- users -----
    def create_user(self, username: str, password: str, role: str, owner_ref: str | None = None):
        username = username.strip().lower()
        if not USERNAME_RE.match(username):
            raise ValueError("Username must be 3-32 characters: letters, numbers, . _ -")
        if len(password) < 10 or len(password) > 200:
            raise ValueError("Password must be 10 to 200 characters")
        if role not in ("owner", "renter", "admin"):
            raise ValueError("bad role")
        if self.q("SELECT 1 FROM users WHERE username=?", (username,), one=True):
            raise ValueError("That username is taken")
        salt = secrets.token_bytes(16)
        if role == "owner" and not owner_ref:
            owner_ref = "owner-u" + secrets.token_hex(3)
        self.q("INSERT INTO users(username,role,owner_ref,pw_salt,pw_hash,created,accepted_terms_at)"
               " VALUES(?,?,?,?,?,?,?)",
               (username, role, owner_ref, salt, hash_password(password, salt), time.time(), time.time()))
        u = self.get_user_by_name(username)
        self.audit(u["id"], "signup", role=role)
        return u

    def get_user_by_name(self, username: str):
        return self.q("SELECT id,username,role,owner_ref,created FROM users WHERE username=?",
                      (username.strip().lower(),), one=True)

    def get_user(self, uid: int):
        return self.q("SELECT id,username,role,owner_ref,created FROM users WHERE id=?", (uid,), one=True)

    def check_password(self, username: str, password: str):
        row = self.q("SELECT * FROM users WHERE username=?", (username.strip().lower(),), one=True)
        # Hash even when the user is missing so timing does not reveal which usernames exist.
        salt = row["pw_salt"] if row else b"\0" * 16
        h = hash_password(password, salt)
        if row and hmac.compare_digest(h, row["pw_hash"]):
            return self.get_user(row["id"])
        return None

    # ----- sessions -----
    def new_session(self, uid: int) -> str:
        token = secrets.token_urlsafe(32)
        self.q("DELETE FROM sessions WHERE expires < ?", (time.time(),))
        self.q("INSERT INTO sessions VALUES(?,?,?)", (_th(token), uid, time.time() + SESSION_TTL))
        return token

    def session_user(self, token: str | None):
        if not token:
            return None
        row = self.q("SELECT user_id, expires FROM sessions WHERE token_hash=?", (_th(token),), one=True)
        if not row or row["expires"] < time.time():
            return None
        return self.get_user(row["user_id"])

    def end_session(self, token: str | None):
        if token:
            self.q("DELETE FROM sessions WHERE token_hash=?", (_th(token),))


class LoginLimiter:
    """At most 5 failed logins per username+ip per 15 minutes."""

    def __init__(self, limit=5, window=900):
        self.limit, self.window = limit, window
        self.fails: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def blocked(self, key: str) -> bool:
        now = time.time()
        with self._lock:
            xs = [t for t in self.fails.get(key, []) if now - t < self.window]
            self.fails[key] = xs
            return len(xs) >= self.limit

    def fail(self, key: str):
        with self._lock:
            self.fails.setdefault(key, []).append(time.time())

    def clear(self, key: str):
        with self._lock:
            self.fails.pop(key, None)
