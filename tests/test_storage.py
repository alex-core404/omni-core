import base64
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

with patch.dict(os.environ, DATABASE_URL="sqlite://", ACCESS_TOKEN_EXPIRE_MINUTES="60"):
    from app import crypto
    from app.ai_photos import ai_photo_path, read_ai_photos
    from app.chat_photos import chat_photo_path
    from app.models.message import Message
    from app.routers import upload, studio
    from scripts import migrate_storage as migration


class TestStorage(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(temp.name)
        self.engine = create_engine("sqlite://", poolclass=StaticPool,
                                    connect_args={"check_same_thread": False})
        self.addCleanup(self.engine.dispose)
        Message.__table__.create(self.engine)
        for setting in (patch.dict(os.environ, OMNI_DATA_KEY=base64.b64encode(os.urandom(32)).decode(),
                                   AES_SECRET_KEY="x"*32), patch.object(migration, "engine", self.engine)):
            setting.start()
            self.addCleanup(setting.stop)

    def test_strict_key_and_authenticated_context(self):
        row = Message(sender_email="a", recipient_email="b")
        row.content = crypto.encrypt_message(row, "секрет")
        self.assertNotEqual(row.content, crypto.encrypt_message(row, "секрет"))
        self.assertEqual(crypto.decrypt_message(row), "секрет")
        row.recipient_email = "c"
        with self.assertRaises(InvalidTag):
            crypto.decrypt_message(row)
        data = crypto.seal(b"photo", "photo", "owner")
        with self.assertRaises(InvalidTag):
            crypto.unseal(data[:-1] + bytes([data[-1] ^ 1]), "photo", "owner")
        for invalid in ("", "abcd", "!"*44):
            with patch.dict(os.environ, OMNI_DATA_KEY=invalid), self.assertRaises(RuntimeError):
                crypto.master_key()

    def test_upload_permissions(self):
        app = FastAPI()
        app.include_router(upload.router)
        client = TestClient(app)
        self.addCleanup(client.close)
        db = Session(self.engine)
        self.addCleanup(db.close)
        app.dependency_overrides[upload.get_db] = lambda: db
        files = {"file": ("sample.jpg", b"private bytes")}
        self.assertIn(client.post("/upload", files=files).status_code, (401, 403))
        self.email = "a"
        app.dependency_overrides[upload.get_current_user] = lambda: self.email
        url = client.post("/upload", files=files).json()["url"]
        self.assertNotIn(b"private bytes", chat_photo_path("a", url).read_bytes())
        self.assertEqual(client.get(url).status_code, 404)
        row = Message(sender_email="a", recipient_email="b")
        row.content = crypto.encrypt_message(row, url)
        db.add(row)
        db.commit()
        path = f"/messages/{row.id}/photos/1"
        for self.email in ("a", "b"):
            self.assertEqual(client.get(path).content, b"private bytes")
        self.email = "c"
        self.assertEqual(client.get(path).status_code, 404)
        other = Message(sender_email="c", recipient_email="d")
        other.content = crypto.encrypt_message(other, url)
        db.add(other)
        db.commit()
        self.assertEqual(client.get(f"/messages/{other.id}/photos/1").status_code, 404)
        row.deleted_at = datetime.now()
        db.commit()
        self.email = "b"
        self.assertEqual(client.get(path).status_code, 404)

    def test_offline_migration(self):
        photo_id = uuid4()
        photo = ai_photo_path("a", photo_id)
        photo.parent.mkdir(parents=True)
        photo.write_bytes(b"old ai photo")
        old = Path("uploads") / f"{uuid4()}.jpg"
        old.parent.mkdir()
        old.write_bytes(b"old chat photo")
        url = "/" + str(old)
        iv = os.urandom(16)
        enc = Cipher(algorithms.AES(b"x"*32), modes.CFB(iv)).encryptor()
        value = base64.b64encode(iv + enc.update(url.encode()) + enc.finalize()).decode()
        with Session(self.engine) as db, db.begin():
            db.add(Message(sender_email="a", recipient_email="b", content=value))
        with studio.database() as db:
            db.execute("DROP TABLE omni_storage_v1")
            db.execute("INSERT INTO studio_turns(owner,id,question,answer) VALUES ('a','1','omni:v1:legacy','answer')")
            db.execute("INSERT INTO pictures VALUES ('a','1','image',?,'image/png')", (b"image bytes",))
        self.assertEqual(migration.migrate(), dict(messages=1, ai_photos=1, uploads=1,
                                                   studio_fields=2, studio_images=1))
        self.assertEqual(old.read_bytes(), b"old chat photo")
        with patch.dict(os.environ, AES_SECRET_KEY=""), self.assertRaises(RuntimeError):
            migration.migrate(True)
        migration.migrate(True)
        self.assertEqual(migration.migrate(True), {})
        self.assertFalse(old.exists())
        self.assertEqual(read_ai_photos("a", photo_id), [b"old ai photo"])
        self.assertEqual(upload.read_photo(chat_photo_path("a", url)), b"old chat photo")
        with Session(self.engine) as db:
            self.assertEqual(crypto.decrypt_message(db.query(Message).one()), url)
        with studio.database() as db:
            self.assertEqual(studio.picture(db, "a", "1", "image")[0], b"image bytes")
            self.assertEqual(db.execute("SELECT read_field(question,owner,id,'question') FROM studio_turns").fetchone()[0],
                             "omni:v1:legacy")
        self.assertNotIn(b"omni:v1:legacy", studio.DB.read_bytes())
        self.assertNotIn(b"image bytes", studio.DB.read_bytes())
