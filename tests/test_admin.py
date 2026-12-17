import os
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

with patch.dict(os.environ,DATABASE_URL="sqlite://",ACCESS_TOKEN_EXPIRE_MINUTES="60"):
    from app import controls
    from app.routers import admin,studio
    from app.models.user import User


class AdminTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for obj,attr,filename in [(controls,"DB","controls"),(studio,"DB","gallery"),
                                  (admin,"OWNER_FILE","owner"),(admin.storage,"ROOT","files")]:
            p = patch.object(obj,attr,root/filename)
            p.start()
            self.addCleanup(p.stop)
        controls.initialize()
        engine = create_engine(f"sqlite:///{root}/users")
        self.addCleanup(engine.dispose)
        User.__table__.create(engine)
        sessions = sessionmaker(bind=engine)
        self.email = "admin@example.org"
        self.key = controls.owner("guest@example.org")
        with sessions.begin() as db:
            db.add_all([User(id=i,email=e,hashed_password="never-show-this") for i,e in
                        [(1,self.email),(2,"guest@example.org")]])
        admin.OWNER_FILE.write_text(json.dumps([1,controls.owner(self.email)]))
        app = FastAPI()
        app.include_router(admin.router)
        def session():
            with sessions() as db:
                yield db
        app.dependency_overrides[admin.get_db] = session
        app.dependency_overrides[admin.get_current_user] = lambda:self.email
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def test_owner_only(self):
        self.assertEqual(self.client.put("/admin/accounts/1",json={"revision":0}).status_code,403)
        self.email = "guest@example.org"
        self.assertFalse(self.client.get("/admin/access").json()["allowed"])
        self.assertEqual(self.client.get("/admin/overview").status_code,403)
        self.assertEqual(self.client.put("/admin/accounts/2",json={"revision":0}).status_code,403)
        self.assertEqual(controls.policy(self.key),{})

    def test_limits_and_concurrent_edit(self):
        url = "/admin/accounts/2"
        self.assertEqual(self.client.put(url,json={"revision":0,"jobs":-1}).status_code,422)
        data = {"revision":0,"images":9,"jobs":5,"rub":2,"chat":False,"light":True}
        self.assertEqual(self.client.put(url,json=data).status_code,200)
        self.assertEqual(self.client.put(url,json=data).status_code,409)
        self.assertEqual(studio.personal_limit(self.key),9)
        self.assertEqual(controls.allowed(self.key,"files")["jobs"],5)
        with self.assertRaises(HTTPException):
            controls.allowed(self.key,"chat")
        with controls.billing("guest@example.org"):
            controls.record("model",2.5)
            controls.record("model",None)
        with self.assertRaises(HTTPException):
            controls.allowed(self.key,"studio")
        result = self.client.get("/admin/overview")
        self.assertEqual(result.status_code,200)
        self.assertIn("no-store",result.headers["cache-control"])
        self.assertNotIn("never-show-this",result.text)
        self.assertNotIn(self.key,result.text)
        self.assertEqual(result.json()["models"],[{"model":"model","calls":2,"rub":2.5,"missing":1}])
        self.assertEqual(self.client.put(url,json={"revision":1,"images":0}).status_code,200)
        self.assertEqual(studio.personal_limit(self.key),0)
        self.assertTrue(controls.allowed(self.key,"chat")["chat"])
