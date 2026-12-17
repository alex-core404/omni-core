import json
import os
import unittest
from io import BytesIO
from unittest.mock import patch, AsyncMock

from PIL import Image
from pptx import Presentation
with patch.dict(os.environ, DATABASE_URL="sqlite://", ACCESS_TOKEN_EXPIRE_MINUTES="60"):
    from app.file_tasks import engine


class TestResponse(unittest.IsolatedAsyncioTestCase):
    prompt = "Сделай презентацию PowerPoint на 8 слайдов про самые интересные места Японии. Добавь фотографии и интересные факты."

    def example(self):
        return json.dumps(dict(title="Япония", formats="PowerPoint", columns=None, rows=None,
            slides=[dict(title=t,body=["Пример текста","Дополнительная строка"],image="1" if i==0 else "нет")
                    for i,t in enumerate(["Киото","Токио","Нара","Осака","Химэдзи","Фудзи","Никко"])]))

    async def test_pptx(self):
        photo=BytesIO()
        Image.new("RGB",(120,180),"blue").save(photo,"JPEG")
        research=AsyncMock(return_value=([{"url":"https://example.org/1"}],[(photo.getvalue(),"Фото","https://example.org/2")]))
        ai=AsyncMock(return_value="Ответ модели:\n```JSON\n"+self.example()+"\n```")
        with patch.object(engine,"research",research),patch.object(engine,"completion",ai):
            _, files=await engine.process(self.prompt,[],lambda _:None)
        ai.assert_awaited_once()
        deck=Presentation(BytesIO(files[0][1]))
        self.assertEqual(len(deck.slides),8)
        self.assertTrue(any(s.shape_type==13 for s in deck.slides[1].shapes))
        self.assertIn("example.org/1",deck.slides[0].notes_slide.notes_text_frame.text)

    async def test_structured_text_and_included_cover(self):
        data = json.loads(self.example())
        data.update(title={"text":"Япония"},answer=["Готово"],accent=123456,
                    columns=[2026],rows=[[{"text":"пример"}]])
        data["slides"].insert(0,dict(title="Япония",body=None,subtitle="Путешествие"))
        data["slides"][1].update(title={"text":"Киото"},body=[{"text":"Храмы"},2026])
        data["slides"][2].update(chart=dict(label=2026,categories=[1,2],values=[1,2]))
        ai = AsyncMock(return_value=json.dumps(data))
        with patch.object(engine,"research",AsyncMock(return_value=([],[]))),patch.object(engine,"completion",ai):
            _, files = await engine.process(self.prompt,[],lambda _:None)
        ai.assert_awaited_once()
        deck = Presentation(BytesIO(files[0][1]))
        self.assertEqual(len(deck.slides),8)
        text = " ".join(s.text for slide in deck.slides for s in slide.shapes if s.has_text_frame)
        for word in ("Путешествие","Храмы","Киото","2026"):
            self.assertIn(word,text)

    async def test_no_paid_retry_or_private_logs(self):
        bad = json.loads(self.example())
        bad["slides"][1]["body"] = "PRIVATE" * 1000
        ai = AsyncMock(return_value=json.dumps(bad))
        with patch.object(engine,"research",AsyncMock(return_value=([],[]))),patch.object(engine,"completion",ai):
            with self.assertLogs("uvicorn.error") as logs, self.assertRaisesRegex(engine.InvalidFile,"sections.1.body:string_too_long"):
                await engine.process(self.prompt,[],lambda _:None)
        self.assertNotIn("PRIVATE",str(logs.output))
        ai.assert_awaited_once()

    async def test_commons_thumbnail_and_license(self):
        import httpx
        photo = BytesIO()
        Image.new("RGB",(180,120),"green").save(photo,"JPEG")
        calls = []
        def handler(request):
            calls.append(request.url.host)
            if request.url.host == "commons.wikimedia.org":
                pages = {}
                for i,(host,license_name) in enumerate([
                    ("thumb.wikimedia.org.evil.example","CC0"),
                    ("thumb.wikimedia.org","All rights reserved"),
                    ("thumb.wikimedia.org","CC0")]):
                    pages[str(i)] = dict(index=i,title=f"File:Photo{i}.jpg",imageinfo=[dict(
                        extmetadata={"LicenseShortName":{"value":license_name}},
                        thumburl=f"https://{host}/photo{i}.jpg",
                        descriptionurl=f"https://commons.wikimedia.org/wiki/File:Photo{i}.jpg")])
                return httpx.Response(200,json={"query":{"pages":pages}})
            return httpx.Response(200,content=photo.getvalue())
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch.object(engine.httpx,"AsyncClient",return_value=client):
            pics = await engine.illustrations(["Fuji"])
        self.assertEqual(calls,["commons.wikimedia.org","thumb.wikimedia.org"])
        self.assertEqual(len(pics),1)
        self.assertIn("Photo2.jpg",pics[0][1])

    async def test_skip_external_search(self):
        with patch.object(engine.chat,"search_json",AsyncMock()) as planner:
            for prompt,attachments in [(self.prompt,True),(self.prompt+" Без интернета",False)]:
                self.assertEqual(await engine.research(prompt,attachments,lambda _:None),([],[]))
            planner.assert_not_awaited()

    async def test_cafe_chart_without_network(self):
        prompt = ("Сделай PowerPoint на 5 слайдов без интернета и без фото о расходах кафе. "
                  "Добавь диаграмму за три месяца: январь 15000, февраль 18000, март 17000 рублей.")
        months = ["Январь","Февраль","Март"]
        amounts = [15000,18000,17000]
        sections = [dict(title=name,body=f"{amount} рублей") for name,amount in zip(months,amounts)]
        sections.append(dict(title="Расходы",body="За три месяца",chart=dict(
            label="Рубли",categories=months,values=amounts)))
        data = dict(formats=["pptx"],title="Кафе",answer="Готово",accent=235268,sections=sections)
        ai = AsyncMock(return_value=json.dumps(data))
        with patch.object(engine.chat,"search_json",AsyncMock()) as planner,patch.object(engine,"completion",ai):
            reply, files = await engine.process(prompt,[],lambda _:None)
        planner.assert_not_awaited()
        ai.assert_awaited_once()
        self.assertEqual(reply,"Готово")
        deck = Presentation(BytesIO(files[0][1]))
        self.assertEqual(len(deck.slides),5)
        chart, = [shape.chart for s in deck.slides for shape in s.shapes if shape.has_chart]
        self.assertEqual(list(chart.series[0].values),amounts)
        self.assertEqual([x.label for x in chart.plots[0].categories],months)
        self.assertEqual(str(deck.slides[0].background.fill.fore_color.rgb),"235268")
