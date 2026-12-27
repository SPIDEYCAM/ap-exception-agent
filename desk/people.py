"""The people who may sign in. Only a salted scrypt hash of each password is kept."""

import hashlib
import hmac
import secrets
import threading

from desk import db

SHORTEST, LONGEST = 10, 200
HASHING = threading.BoundedSemaphore(4)  # each hash takes 16 MB, so many at once could fill memory


def _hash(password, salt):
    with HASHING:
        return hashlib.scrypt(password.encode(errors="replace"), salt=bytes.fromhex(salt),
                              n=2**14, r=8, p=1).hex()


def _stored(password):
    if not SHORTEST <= len(password) <= LONGEST:
        raise ValueError(f"A password needs {SHORTEST} to {LONGEST} characters.")
    salt = secrets.token_hex(16)
    return f"{salt}:{_hash(password, salt)}"


NOBODY = f"{'00' * 16}:{'00' * 64}"  # hashed against for an unknown name, so both take as long


def add(conn, name, password):
    """Save one person. The caller commits."""
    name = " ".join(name.split())
    if not name or len(name) > 100:
        raise ValueError("Enter a name of up to 100 characters.")
    if conn.execute("SELECT 1 FROM users WHERE name_key = ?", (db.tidy(name),)).fetchone():
        raise ValueError(f"There is already a {name}.")
    db.insert(conn, "users", name=name, name_key=db.tidy(name), password=_stored(password))
    return name


def find(conn, name, password):
    """The person's name as saved, or None if the name or password is wrong."""
    row = conn.execute("SELECT name, password FROM users WHERE name_key = ?",
                       (db.tidy(name),)).fetchone()
    salt, known = (row["password"] if row else NOBODY).split(":")
    right = hmac.compare_digest(_hash(password[:LONGEST + 1], salt), known)
    return row["name"] if row and right else None


def change(conn, name, old, new):
    """Replace a password. The caller commits."""
    if find(conn, name, old) is None:
        raise ValueError("The old password is not right.")
    conn.execute("UPDATE users SET password = ? WHERE name_key = ?", (_stored(new), db.tidy(name)))


def everyone(conn):
    """Names, oldest first. The first one may add others."""
    return [row["name"] for row in conn.execute("SELECT name FROM users ORDER BY id")]
