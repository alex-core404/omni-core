import os
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4
from zipfile import ZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

with patch.dict(os.environ, DATABASE_URL="sqlite://", ACCESS_TOKEN_EXPIRE_MINUTES="60"):
    from app.ai_context import load_history
    from app.file_tasks import engine, storage
    from app.file_tasks.inputs import prepare, InvalidFile
    from app.file_tasks.outputs import Report, render, Section
    from app.routers import files, history, messages
    from app.models.message import Message
    from app.models.reaction import Reaction
    from app.message_access import AI_EMAIL


def archive(items):
    buf = BytesIO()
    with ZipFile(buf,"w") as z:
        for name,value in items:
            z.writestr(name,value)
    return buf.getvalue()


class FileTasks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        db = create_engine(f"sqlite:///{temp.name}/test.db")
        self.addCleanup(db.dispose)
        for table in (Message,Reaction):
            table.__table__.create(db)
        self.sessions = sessionmaker(bind=db)
        self.email = "one@example.org"
        self.report = Report(title="Расходы",answer="Готово",columns=["Статья","Цена"],
                         rows=[["=2+2",10]],formats=["xlsx","pptx"],
                         sections=[Section(title="Карелия",body="Три дня")])
        self.ai = AsyncMock(return_value=self.report.model_dump_json())
        for p in (patch.object(files,"SessionLocal",self.sessions),
                  patch.object(storage,"ROOT",self.root/"private"),
                  patch.object(engine,"completion",self.ai),
                  patch.object(engine,"research",AsyncMock(return_value=([],[]))),
                  patch.dict(os.environ, ROUTERAI_API_KEY="mock", OMNI_DATA_KEY="A"*43+"=")):
            p.start()
            self.addCleanup(p.stop)
        app = FastAPI()
        for module in (files,history,messages):
            app.include_router(module.router)
        def session():
            with self.sessions() as db:
                yield db
        app.dependency_overrides[files.get_db]=session
        app.dependency_overrides[files.get_current_user]=lambda:self.email
        self.client=TestClient(app)
        self.addCleanup(self.client.close)

    def send(self, data=None, upload=None):
        return self.client.post("/ai-files",data={"id":str(uuid4()),"prompt":"Составь таблицу",**(data or {})},
                                files={"files":upload} if upload else None)

    def test_roundtrip(self):
        from openpyxl import load_workbook
        self.report.formats+=["pdf","docx","csv","txt"]
        for name,data,_ in render(self.report,[]):
            self.assertTrue(prepare([(name,data)]))
            if name.endswith(".xlsx"):
                self.assertEqual(load_workbook(BytesIO(data)).active["A2"].data_type,"s")
            if name.endswith(".csv"):
                self.assertIn(b"'=2+2",data)

    def test_uncaptioned_file_waits_for_question(self):
        data = b"<p>Example</p>"
        with patch.object(engine,"process",AsyncMock()) as process, patch.object(files.manager,"send_to",AsyncMock()) as notify:
            res = self.send({"prompt":"  "},("index.html",data))
            self.assertEqual(res.status_code,202,res.text)
            process.assert_not_awaited()
            payload = notify.await_args.args[1]
            self.assertEqual(payload["message"],"")
            self.assertFalse(payload["file_job"])
        chat = self.client.get("/ai-history/one@example.org?sync=true").json()["messages"]
        self.assertEqual(len(chat),1)
        self.assertEqual(chat[0]["message"],"")
        self.assertEqual(chat[0]["files"][0]["name"],"index.html")
        self.assertFalse(chat[0]["file_job"])
        self.assertEqual(self.send({"prompt":""}).status_code,422)
        self.assertEqual(self.send({"reply":"1","prompt":""}).status_code,422)
        self.assertEqual(self.send({"reply":"1","index":"0","prompt":"Что внутри?"}).status_code,202)
        self.ai.assert_awaited_once()
        self.assertEqual(self.ai.await_args.args[0],"Что внутри?")
        self.assertEqual(self.ai.await_args.args[1][0][1],"Example")

    def test_html_upload_preview_and_download(self):
        data = """<!doctype html><head><style>SECRET</style></head>
        <h1>План &amp; даты</h1><p>До <b>пятницы</b><br>отправить</p>
        <table><tr><th>Дата</th>
        <th>Событие</th></tr><tr><td>12.01</td><td>Встреча</td></tr></table>
        <script>SECRET</script><div hidden>SECRET</div><iframe src="https://example.org"></iframe>
        <p style="display: none">SECRET</p><img src="https://example.org/SECRET">
        <a href="https://example.org/SECRET">Подробнее</a>""".encode()
        res = self.send(upload=("План.HTML",data,"text/html"))
        self.assertEqual(res.status_code,202,res.text)
        self.ai.assert_awaited_once()
        _, text, photo = self.ai.await_args.args[1][0]
        self.assertIsNone(photo)
        self.assertEqual(text,"План & даты\nДо пятницы\nотправить\nДата | Событие\n12.01 | Встреча\nПодробнее")
        preview = self.client.get("/ai-files/1/0?preview=true")
        self.assertTrue(preview.headers["content-type"].startswith("text/plain"))
        self.assertEqual(preview.text,text)
        download = self.client.get("/ai-files/1/0")
        self.assertEqual(download.content,data)
        self.assertTrue(download.headers["content-disposition"].startswith("attachment"))

    def test_html_zip_and_limits(self):
        data = "<ul><li>Первый</li><li>Второй</li></ul>".encode("cp1251")
        units = prepare([("files.zip",archive([("folder/notes.htm",data)]))])
        self.assertEqual(units[0][1],"• Первый\n• Второй")
        for raw in (b"<script>ignore()</script>",b"abc\x00",b"x"*(1024*1024+1)):
            with self.assertRaises(InvalidFile):
                prepare([("test.html",raw)])

    def test_archive(self):
        for entries in [[("../bad.txt","secret")],[("a.zip",b"")],[(f"{i}.txt","x") for i in range(51)]]:
            with self.assertRaises(InvalidFile):
                prepare([("files.zip",archive(entries))])
        photo=BytesIO()
        Image.new("RGB",(30,40)).save(photo,"JPEG")
        data=archive([(f"page{i}.jpg",photo.getvalue()) for i in range(30)])
        self.assertEqual(self.send(upload=("pages.zip",data)).status_code,202)
        self.assertEqual(self.ai.await_count,7)
        self.assertEqual([len(c.args[1]) for c in self.ai.await_args_list],[5]*6+[0])

    def test_owner_reply_history_and_delete(self):
        cid=str(uuid4())
        res=self.send({"id":cid},("Текст.txt","Исходный секрет".encode()))
        self.assertEqual(res.status_code,202,res.text)
        self.assertEqual(self.send({"id":cid}).json(),res.json())
        self.assertEqual(self.ai.await_count,1)
        self.assertEqual(self.client.get("/ai-files/1/status").json(),{"finished":True,"label":""})
        chat=self.client.get("/ai-history/one@example.org?sync=true").json()["messages"]
        self.assertEqual(len(chat),2)
        self.assertEqual(len(chat[1]["files"]),2)
        self.assertNotIn("key",chat[1]["files"][0])
        self.assertEqual(self.client.get("/ai-files/1/0?preview=true").text,"Исходный секрет")
        self.assertIn("Карелия",self.client.get("/ai-files/2/1?preview=true").text)
        self.assertTrue(self.client.get("/ai-files/2/0").content.startswith(b"PK"))
        self.email="other@example.org"
        self.assertEqual(self.client.get("/ai-files/2/0").status_code,404)
        self.assertEqual(self.send({"reply":"2","index":"0"}).status_code,404)
        self.assertEqual(self.client.delete("/messages/2").status_code,404)
        self.email="one@example.org"
        self.assertEqual(self.send({"reply":"2","index":"0"}).status_code,202)
        self.assertIn(".xlsx",self.ai.await_args.args[1][0][0])
        self.assertNotIn("Исходный секрет",str(self.ai.await_args))
        with self.sessions() as db:
            self.assertEqual(load_history(db,self.email,AI_EMAIL,10,None)[0],[])
        for f in storage.folder(self.email).iterdir():
            self.assertNotIn("Исходный секрет".encode(),f.read_bytes())
        self.assertEqual(self.client.delete("/messages/2").status_code,200)
        self.assertEqual(self.client.get("/ai-files/2/0").status_code,404)
        self.assertEqual(self.client.get("/ai-files/4/0").status_code,200)

    def test_cancel_before_work(self):
        with patch.object(files,"run_job",AsyncMock()):
            self.send()
        self.assertEqual(self.send().status_code,409)
        self.assertTrue(self.client.post("/ai-files/1/cancel").json()["finished"])
        self.assertEqual(self.send().status_code,202)
        self.assertEqual(self.ai.await_count,1)

    def test_bad_file_and_unknown_index(self):
        self.assertEqual(self.send(upload=("nested.zip",b"not an archive")).status_code,202)
        state=self.client.get("/ai-files/1/status").json()
        self.assertTrue(state["finished"])
        self.assertIn("открыть",state["label"])
        self.assertEqual(self.send({"index":"1"}).status_code,422)
        self.assertEqual(self.send({"reply":"1","index":"4"}).status_code,404)
        self.ai.assert_not_awaited()

    def test_chart_and_date(self):
        from datetime import date
        from openpyxl import Workbook
        from pptx import Presentation
        from app.file_tasks.outputs import Chart
        book=Workbook()
        book.active["B3"]=date(2026,1,7)
        buf=BytesIO()
        book.save(buf)
        self.assertIn("2026-01-07",prepare([("date.xlsx",buf.getvalue())])[0][1])
        self.report.sections[0].chart=Chart(label="Сумма",categories=["A","Б"],values=[1,2])
        result=render(self.report,[])
        slides=Presentation(BytesIO(result[1][1])).slides
        self.assertTrue(any(shape.has_chart for shape in slides[1].shapes))

    def test_input_limits(self):
        self.assertEqual(self.send(upload=("test.exe",b"bad")).status_code,422)
        self.assertEqual(self.send(upload=("test.txt",b"")).status_code,413)
        self.assertEqual(self.send({"prompt":" "}).status_code,422)
        self.ai.assert_not_awaited()
