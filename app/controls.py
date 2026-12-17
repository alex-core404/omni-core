"""Per-account settings and aggregate cost counters. No prompts, addresses or replies."""
from contextlib import contextmanager, closing
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import logging
import math
from pathlib import Path
import sqlite3

from fastapi import HTTPException

DB = Path("instance/controls.sqlite3")
MSK = timezone(timedelta(hours=3))
actor = ContextVar("usage_owner", default=None)


def owner(email):
    return sha256(email.encode()).hexdigest()


def today():
    return datetime.now(MSK).date().isoformat()


@contextmanager
def connect():
    with closing(sqlite3.connect(DB, timeout=3)) as db, db:
        db.row_factory = sqlite3.Row
        yield db


def initialize():
    DB.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with connect() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS limits(owner TEXT PRIMARY KEY, policy TEXT NOT NULL, revision INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS usage(day TEXT, owner TEXT, model TEXT, calls INTEGER, rub REAL, missing INTEGER,
          PRIMARY KEY(day,owner,model));
        CREATE TABLE IF NOT EXISTS changes(id INTEGER PRIMARY KEY, created TEXT DEFAULT CURRENT_TIMESTAMP,
          owner TEXT, policy TEXT, revision INTEGER);
        """)
    DB.chmod(0o600)


def policy(key):
    if not DB.exists():
        return {}
    with connect() as db:
        row = db.execute("SELECT policy FROM limits WHERE owner=?", (key,)).fetchone()
        return json.loads(row[0]) if row else {}


def save(key, settings, revision):
    encoded = json.dumps(settings)
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT revision FROM limits WHERE owner=?", (key,)).fetchone()
        if revision != (row[0] if row else 0):
            raise HTTPException(409, "Настройки изменились. Обновите список.")
        values = (key, encoded, revision+1)
        db.execute("INSERT OR REPLACE INTO limits VALUES(?,?,?)", values)
        db.execute("INSERT INTO changes(owner,policy,revision) VALUES(?,?,?)", values)


@contextmanager
def billing(email):
    token = actor.set(owner(email))
    try:
        yield
    finally:
        actor.reset(token)


def record(model, cost, key=None):
    key = key or actor.get()
    if not key or not DB.exists():
        return
    try:
        amount = float(cost)
        known = math.isfinite(amount) and amount >= 0
    except (ValueError,TypeError):
        known = False
    try:
        with connect() as db:
            db.execute("""INSERT INTO usage VALUES(?,?,?,1,?,?)
                ON CONFLICT(day,owner,model) DO UPDATE SET calls=calls+1,
                rub=rub+excluded.rub, missing=missing+excluded.missing""",
                (today(), key, model, amount if known else 0, int(not known)))
    except sqlite3.Error:
        logging.getLogger("uvicorn.error").error("Could not save API usage")


def allowed(key, service):
    settings = policy(key)
    if settings.get(service) is False:
        raise HTTPException(403, "Владелец отключил доступ к этому разделу.")
    budget = settings.get("rub")
    if budget is not None:
        with connect() as db:
            used = db.execute("SELECT coalesce(sum(rub),0) FROM usage WHERE day=? AND owner=?",
                              (today(),key)).fetchone()[0]
        if used >= budget:
            raise HTTPException(429, "Дневной бюджет ИИ исчерпан.")
    return settings
