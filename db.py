"""
Database layer.

- In production (Render), DATABASE_URL points to a PostgreSQL database and we use psycopg2.
- Locally, if DATABASE_URL is not set, we fall back to a SQLite file (studyquiz.db).

All SQL in the app is written with "?" placeholders; for PostgreSQL they are
converted to "%s" automatically so the same queries work on both engines.
"""
import os
import sqlite3
from datetime import datetime, timezone

from flask import g
from werkzeug.security import generate_password_hash

DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
IS_POSTGRES = DATABASE_URL.startswith("postgres")
SQLITE_PATH = os.environ.get("SQLITE_PATH", "studyquiz.db")

if IS_POSTGRES:
    import psycopg2
    import psycopg2.extras


PK = "SERIAL PRIMARY KEY" if IS_POSTGRES else "INTEGER PRIMARY KEY AUTOINCREMENT"

SCHEMA = [
    f"""
    CREATE TABLE IF NOT EXISTS users (
        id {PK},
        username VARCHAR(40) NOT NULL UNIQUE,
        email VARCHAR(255) NOT NULL UNIQUE,
        password_hash VARCHAR(255) NOT NULL,
        created_at VARCHAR(40) NOT NULL
    )
    """,
    f"""
    CREATE TABLE IF NOT EXISTS quizzes (
        id {PK},
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        title VARCHAR(200) NOT NULL,
        topic VARCHAR(200) NOT NULL,
        source_text TEXT,
        difficulty VARCHAR(20) NOT NULL,
        kind VARCHAR(20) NOT NULL DEFAULT 'standard',
        created_at VARCHAR(40) NOT NULL
    )
    """,
    f"""
    CREATE TABLE IF NOT EXISTS questions (
        id {PK},
        quiz_id INTEGER NOT NULL REFERENCES quizzes(id) ON DELETE CASCADE,
        position INTEGER NOT NULL,
        prompt TEXT NOT NULL,
        choice_a TEXT NOT NULL,
        choice_b TEXT NOT NULL,
        choice_c TEXT NOT NULL,
        choice_d TEXT NOT NULL,
        correct_index INTEGER NOT NULL,
        explanation TEXT NOT NULL,
        concept VARCHAR(120) NOT NULL
    )
    """,
    f"""
    CREATE TABLE IF NOT EXISTS attempts (
        id {PK},
        quiz_id INTEGER NOT NULL REFERENCES quizzes(id) ON DELETE CASCADE,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        score INTEGER NOT NULL,
        total INTEGER NOT NULL,
        study_notes TEXT,
        created_at VARCHAR(40) NOT NULL
    )
    """,
    f"""
    CREATE TABLE IF NOT EXISTS answers (
        id {PK},
        attempt_id INTEGER NOT NULL REFERENCES attempts(id) ON DELETE CASCADE,
        question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
        selected_index INTEGER,
        is_correct INTEGER NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_quizzes_user ON quizzes(user_id)",
    "CREATE INDEX IF NOT EXISTS idx_attempts_user ON attempts(user_id)",
    "CREATE INDEX IF NOT EXISTS idx_answers_attempt ON answers(attempt_id)",
]


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _connect():
    if IS_POSTGRES:
        return psycopg2.connect(DATABASE_URL, cursor_factory=psycopg2.extras.RealDictCursor)
    conn = sqlite3.connect(SQLITE_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def get_db():
    if "db" not in g:
        g.db = _connect()
    return g.db


def close_db(_exc=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def _sql(sql):
    return sql.replace("?", "%s") if IS_POSTGRES else sql


def query(sql, params=(), one=False):
    """Run a SELECT and return a list of dict rows (or one row / None)."""
    cur = get_db().cursor()
    cur.execute(_sql(sql), params)
    rows = [dict(r) for r in cur.fetchall()]
    cur.close()
    return (rows[0] if rows else None) if one else rows


def execute(sql, params=(), returning_id=False):
    """Run INSERT/UPDATE/DELETE and commit. Optionally return the new row id."""
    conn = get_db()
    cur = conn.cursor()
    if returning_id:
        sql = sql.rstrip() + " RETURNING id"
    cur.execute(_sql(sql), params)
    new_id = None
    if returning_id:
        row = cur.fetchone()
        new_id = row["id"] if IS_POSTGRES else row[0]
    conn.commit()
    cur.close()
    return new_id


def init_db():
    """Create tables if needed and seed the required test account (test / test)."""
    conn = _connect()
    cur = conn.cursor()
    for stmt in SCHEMA:
        cur.execute(stmt)
    conn.commit()

    cur.execute(_sql("SELECT id FROM users WHERE username = ?"), ("test",))
    if cur.fetchone() is None:
        cur.execute(
            _sql("INSERT INTO users (username, email, password_hash, created_at) VALUES (?, ?, ?, ?)"),
            ("test", "test@example.com", generate_password_hash("test"), now_iso()),
        )
        conn.commit()
    cur.close()
    conn.close()
