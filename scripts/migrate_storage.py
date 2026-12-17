"""Offline storage upgrade. Stop all writers and back up first. Dry run by default."""
import argparse
import base64
import os
import sqlite3
import tempfile
from collections import Counter
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from sqlalchemy.orm import Session

from app.ai_photos import AI_PHOTO_DIR, read_photo
from app.chat_photos import attachment_urls, chat_photo_path, CHAT_PHOTO_DIR
from app.crypto import (MAGIC, PREFIX, master_key, encrypt_message, decrypt_message,
                        seal, unseal, seal_text, open_text)
from app.database import engine
from app.models.message import Message

FIELDS = [
    ("works", "prompt", "request"),
    ("studio_turns", "question", "question"),
    ("studio_turns", "answer", "answer"),
    ("studio_prompts", "prompt", "instruction"),
    ("studio_metrics", "prompt", "instruction"),
]


def legacy_message(content):
    key = os.environ.get("AES_SECRET_KEY", "").encode()[:32]
    if len(key) not in (16, 24, 32):
        raise RuntimeError("Supply the original AES_SECRET_KEY for offline migration")
    raw = base64.b64decode(content, validate=True)
    reader = Cipher(algorithms.AES(key), modes.CFB(raw[:16])).decryptor()
    return (reader.update(raw[16:]) + reader.finalize()).decode()


def messages(db, apply, counts):
    owners = {}
    last_id = -1
    while True:
        batch = db.query(Message).filter(Message.id > last_id).order_by(Message.id).limit(256).all()
        if not batch:
            break
        for row in batch:
            last_id = row.id
            if row.content.startswith(PREFIX):
                text = decrypt_message(row)
            else:
                text = legacy_message(row.content)
                counts["messages"] += 1
                if apply:
                    row.content = encrypt_message(row, text)
                    if decrypt_message(row) != text:
                        raise ValueError("Message verification failed")
            for url in attachment_urls(text):
                if owners.setdefault(url, row.sender_email) != row.sender_email:
                    raise ValueError("Multiple senders for one legacy attachment. Review before migration.")
        if apply:
            db.flush()
    return owners


def gallery(path, apply, counts):
    if not path.exists():
        return
    db = sqlite3.connect(path.resolve().as_uri() + ("?mode=rw" if apply else "?mode=ro"), uri=True)
    try:
        db.execute("PRAGMA secure_delete=ON")
        db.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        upgraded = "omni_storage_v1" in tables
        for table, field, kind in FIELDS:
            if table not in tables:
                continue
            for rid, owner, work, value in db.execute(
                    f"SELECT rowid,owner,id,{field} FROM {table} WHERE {field} IS NOT NULL"):
                scope = ("studio", owner, work, kind)
                if upgraded:
                    open_text(value, *scope)
                    continue
                counts["studio_fields"] += 1
                if apply:
                    encrypted = seal_text(value, *scope)
                    if open_text(encrypted, *scope) != value:
                        raise ValueError("Studio verification failed")
                    db.execute(f"UPDATE {table} SET {field}=? WHERE rowid=?", (encrypted, rid))
        if "pictures" in tables:
            for rid, owner, work, kind, mime, data in db.execute(
                    "SELECT rowid,owner,id,kind,mime,data FROM pictures"):
                scope = ("picture", owner, work, kind, mime)
                if upgraded:
                    unseal(data, *scope)
                    continue
                counts["studio_images"] += 1
                if apply:
                    encrypted = seal(data, *scope)
                    if unseal(encrypted, *scope) != data:
                        raise ValueError("Picture verification failed")
                    db.execute("UPDATE pictures SET data=? WHERE rowid=?", (encrypted, rid))
        if apply and not upgraded:
            db.execute("CREATE TABLE omni_storage_v1(version INTEGER)")
            db.commit()
            db.execute("VACUUM")
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        db.close()


def write_photo(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        tmp = Path(out.name)
        try:
            out.write(seal(data, "photo", path.parent.name, path.name))
            out.flush()
            os.fsync(out.fileno())
            if unseal(tmp.read_bytes(), "photo", path.parent.name, path.name) != data:
                raise ValueError("File verification failed")
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def photos(owners, apply, counts):
    for path in AI_PHOTO_DIR.glob("*/*.jpg"):
        data = path.read_bytes()
        if data.startswith(MAGIC):
            read_photo(path)
        else:
            counts["ai_photos"] += 1
            if apply:
                write_photo(path, data)
    for path in CHAT_PHOTO_DIR.glob("*/*"):
        if path.is_file():
            read_photo(path)
    for old in Path("uploads").glob("*"):
        if old.is_symlink() or not old.is_file():
            raise ValueError("Unexpected entry in uploads")
        if old.name == ".DS_Store":
            continue
        url = "/uploads/" + old.name
        target = (chat_photo_path(owners[url], url) if url in owners
                  else CHAT_PHOTO_DIR / "unassigned" / old.name)
        data = old.read_bytes()
        if target.exists() and read_photo(target) != data:
            raise ValueError("Conflicting upload destination")
        counts["uploads" if url in owners else "unassigned"] += 1
        if apply:
            if not target.exists():
                write_photo(target, data)
            if read_photo(target) != data:
                raise ValueError("Upload verification failed")
            old.unlink()
    for url, sender in owners.items():
        if not Path(url.lstrip("/")).exists() and not chat_photo_path(sender, url).exists():
            counts["missing_references"] += 1


def migrate(apply=False):
    master_key()
    counts = Counter()
    with Session(engine) as db, db.begin():
        owners = messages(db, apply, counts)
        gallery(Path("instance/studio/gallery.sqlite3"), apply, counts)
        photos(owners, apply, counts)
    return dict(counts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Rewrite storage after a successful dry run")
    args = parser.parse_args()
    print("Preflight:", migrate())
    if args.apply:
        print("Migrated:", migrate(True))
        print("Remaining:", migrate())
