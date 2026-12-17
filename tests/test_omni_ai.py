"""Offline regression tests. No production database, Redis or paid calls."""
import asyncio
import io
import json
import os
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from openai import RateLimitError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from redis.exceptions import RedisError

with patch.dict(os.environ, {"DATABASE_URL": "sqlite://", "ACCESS_TOKEN_EXPIRE_MINUTES": "60",
                             "AI_MODEL": "", "AI_REASONING_EFFORT": "", "AI_SHARED_EFFORT": "",
                             "PYTHON_DOTENV_DISABLED": "1"}):
    from app.ai_context import AI_COMMAND, clean_ai_command, get_context_count, load_history, personal_history
    from app.crypto import encrypt_message
    from app.message_access import AI_EMAIL
    from app.models.message import Message
    from app.models.user import User
    from app.routers import chat
    from app.web_search import format_search_answer, search_web, page_excerpt, safe_queries, skip_search


class ChatTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        keys = patch.dict(os.environ, OMNI_DATA_KEY="A" * 43 + "=")
        keys.start()
        self.addCleanup(keys.stop)
        env = patch.dict(os.environ, ROUTERAI_API_KEY="", SERPER_API_KEY="")
        env.start()
        self.addCleanup(env.stop)
        engine = create_engine("sqlite://")
        Message.__table__.create(engine)
        User.__table__.create(engine)
        self.sessions = sessionmaker(bind=engine, expire_on_commit=False)
        self.db = self.sessions()
        self.addCleanup(engine.dispose)
        self.addCleanup(self.db.close)
        self.redis = AsyncMock()
        self.redis.zscore.return_value = None

    def add(self, sender, text, recipient=AI_EMAIL, partner=AI_EMAIL, deleted=False, reply=None):
        row = Message(sender_email=sender, recipient_email=recipient,
                      chat_with=partner, deleted_at=datetime.now() if deleted else None, reply_to_id=reply)
        row.content = encrypt_message(row, text)
        self.db.add(row)
        self.db.commit()
        return row.id

    def test_command(self):
        self.assertEqual(get_context_count("  @AI 50 итоги"), 50)
        self.assertEqual(get_context_count("@ai"), 20)
        self.assertEqual(get_context_count("@ai 999 вопрос"), 500)
        self.assertEqual(clean_ai_command("@ai 50 письмо: user@ai.ru"), "письмо: user@ai.ru")
        self.assertEqual(clean_ai_command("@ai 2026 год"), "2026 год")
        self.assertIsNone(AI_COMMAND.match("@airbnb"))
        self.assertIsNone(AI_COMMAND.match("почта@ai.ru"))

    async def test_history_resets_once_then_grows(self):
        ids = []
        for i in range(7):
            ids.append(self.add("a", f"question {i}" + " x" * 990))
            self.add(AI_EMAIL, f"answer {i}" + " y" * 990, "a")
        history = await personal_history(self.db, self.redis, "a", 15)
        self.assertEqual(len(history), 4)
        self.assertTrue(history[0]["message"].startswith("question 5"))
        self.redis.zadd.assert_awaited_once()
        key, value = self.redis.zadd.await_args.args
        self.assertEqual(value, {"start": ids[5]})
        self.redis.zscore.return_value = value["start"]
        self.add("a", "new")
        self.add(AI_EMAIL, "response", "a")
        grown = await personal_history(self.db, self.redis, "a", 17)
        self.assertEqual(grown[:-2], history)
        self.assertEqual(self.redis.zscore.await_args.args[0], key)
        self.redis.zadd.assert_awaited_once()
        self.assertEqual(self.db.query(Message).count(), 16)

    def test_no_holes_or_orphaned_answer(self):
        self.add("a", "old")
        self.add("a", " x" * 14000)
        self.add(AI_EMAIL, "long reply", "a")
        self.add("a", "new")
        self.add(AI_EMAIL, "new reply", "a")
        rows, _ = load_history(self.db, "a", AI_EMAIL, 6, None)
        self.assertEqual([row["message"] for row in rows], ["new", "new reply"])

    def test_quote_must_be_visible_in_same_chat(self):
        private = self.add("a", "secret")
        old = self.add("a", "deleted", "b", None, deleted=True)
        visible = self.add("b", "shared", "a", None)
        for reply in [old, private, visible]:
            self.add("a", "about this", "b", None, reply=reply)
        rows, _ = load_history(self.db, "a", "b", 7, {"a": "A", "b": "B"})
        self.assertEqual([json.loads(r["content"]).get("reply_quote") for r in rows],
                         [None, None, None, "shared"])

    async def test_unavailable_redis_and_oversized_turn(self):
        self.redis.zscore.side_effect = RedisError()
        self.redis.zadd.side_effect = RedisError()
        self.add("a", "начало" + "🎬" * 10000 + "конец")
        self.add(AI_EMAIL, "reply", "a")
        history = await personal_history(self.db, self.redis, "a", 3)
        self.assertEqual(len(history), 2)
        self.assertTrue(history[0]["message"].startswith("начало"))
        self.assertTrue(history[0]["message"].endswith("конец"))
        self.assertIn("[сокращено]", history[0]["message"])

    def test_private_and_shared_chats_are_separate(self):
        self.add("a", "private a")
        self.add(AI_EMAIL, "private reply", "a")
        self.add("b", "private b")
        self.add("a", "hello", "b", None)
        self.add("b", "deleted", "a", None, deleted=True)
        self.add("b", "@ai 50 help", "a", None)
        self.add(AI_EMAIL, "shared reply", "b", "a")
        self.add(AI_EMAIL, "another chat", "a", "c")
        self.add("a", "later", "b", None)
        names = {"a": "A", "b": "B"}
        for first, second in [("a", "b"), ("b", "a")]:
            shared, _ = load_history(self.db, first, second, 9, names)
            self.assertEqual([r["message"] for r in shared], ["hello", "help", "shared reply"])
            self.assertEqual(json.loads(shared[1]["content"])["author"], "B")
        private, _ = load_history(self.db, "a", AI_EMAIL, 9, None)
        self.assertEqual([r["message"] for r in private], ["private a", "private reply"])

    async def test_shared_delivery(self):
        self.db.add_all([User(email=x, username=x.upper(), hashed_password="test") for x in ("a", "b")])
        self.add("a", "private")
        self.add("a", "ignore", "b", None)
        self.add("b", "Friday", "a", None)
        current = self.add("a", "@ai 2 когда?", "b", None)
        with patch.object(chat, "SessionLocal", self.sessions), patch.object(chat, "manager", AsyncMock()) as manager, \
                patch.object(chat, "ask_ai", AsyncMock(return_value="В пятницу")) as ai, \
                patch.object(chat, "notify_user", AsyncMock()):
            await chat.deliver_chat_message(current, "@ai 2 когда?", None, [], [], False)
            args = ai.await_args
            self.assertEqual([r["message"] for r in args.args[1]], ["Friday"])
            self.assertFalse(args.kwargs["is_personal_ai"])
            self.assertEqual(args.kwargs["reasoning_effort"], "medium")
            self.assertEqual(args.kwargs["participant_names"]["b"], "Участник 2 (B)")
            self.assertEqual([c.args[1]["chat_with"] for c in manager.send_to.await_args_list], ["b", "a"])
            self.assertEqual(self.db.query(Message).filter_by(sender_email=AI_EMAIL).one().chat_with, "b")

    async def test_shared_greetings_one_generation_and_no_planner(self):
        response = SimpleNamespace(usage=None, model=chat.AI_MODEL, id="mock", choices=[
            SimpleNamespace(message=SimpleNamespace(content="Привет!"), finish_reason="stop")
        ])
        turns = []
        async def generate(api_key, mode, timeout, on_text=None, **request):
            self.assertEqual(mode, "shared")
            turns.append(chat._turn_id.get())
            await on_text("Привет!")
            return response

        with patch.dict(os.environ, ROUTERAI_API_KEY="test", SERPER_API_KEY="test"), \
                patch.object(chat, "SessionLocal", self.sessions), patch.object(chat, "manager", AsyncMock()), \
                patch.object(chat, "router_completion", AsyncMock(side_effect=generate)) as sdk, \
                patch.object(chat, "notify_user", AsyncMock()), patch.object(chat, "search_web", AsyncMock()) as search, \
                redirect_stdout(io.StringIO()) as logs:
            for text in ["@ai салют", "@ai привет", "@борис тут?", "@ai борис тут?", "@ai, привет🙂"]:
                row = self.add("a", text, "b", None)
                await chat.deliver_chat_message(row, text, None, [], [], False)
            self.assertEqual(sdk.await_count, 4)
            search.assert_not_awaited()
            self.assertEqual(len(set(turns)), 4)
            self.assertEqual(chat._turn_id.get(), "-")
            for turn in turns:
                self.assertEqual(logs.getvalue().count("turn=" + turn), 2)
            self.assertNotIn("борис", logs.getvalue())

    async def test_compact_greeting_keeps_next_turn_history(self):
        old = self.add("a", "маршрут из Петербурга")
        with patch.object(chat, "SessionLocal", self.sessions), patch.object(chat, "manager", AsyncMock()), \
                patch.object(chat, "notify_user", AsyncMock()), patch.object(chat, "auto_search", AsyncMock(return_value=(None, None))) as plan, \
                patch.object(chat, "ask_ai", AsyncMock(return_value="Привет!")) as ai, \
                patch.object(chat, "personal_history", AsyncMock(return_value=[{"message":"маршрут из Петербурга","from":"a","id":old}])) as history:
            await chat.deliver_chat_message(self.add("a", "привет"), "привет", None, [], [], False)
            history.assert_not_awaited()
            plan.assert_not_awaited()
            self.assertEqual(ai.await_args.args[1], [])
            self.assertLess(len(ai.await_args.args[3]), 150)
            self.assertEqual(ai.await_args.kwargs["reasoning_effort"], chat.AI_REASONING_EFFORT)
            for text, quote, force in [("а в марте?", None, False), ("привет", "цитата", False),
                                       ("привет", None, True), ("Привет, как доехать?", None, False)]:
                await chat.deliver_chat_message(self.add("a", text), text, quote, [], [], force)
                self.assertEqual(ai.await_args.args[1][0]["message"], "маршрут из Петербурга")
            self.assertEqual(plan.await_count, 4)

    def test_greeting_does_not_hide_search(self):
        for question in ["Салют в СПб сегодня во сколько?", "Привет, сколько сейчас стоит билет?",
                         "билеты онлайн", "Борис тут? Найди расписание", "а по понедельникам туда можно?"]:
            self.assertFalse(skip_search(question), question)
        self.assertFalse(skip_search("салют", force=True))
        for greeting in ["првиет", "привте", "првет", "приветт", "hello", "здарова"]:
            self.assertTrue(skip_search(greeting), greeting)

    async def test_reuse_only_the_referenced_photo(self):
        photo = {"id": 1, "photo_id": "00000000-0000-4000-8000-000000000001"}
        other = {"id": 2, "photo_id": "00000000-0000-4000-8000-000000000002"}
        q = "а сколько в том заказе с фотки стоили одни ручки?"
        with patch.object(chat, "read_ai_photos", return_value=[b"picture"]) as read:
            self.assertEqual(await chat.referenced_photos("a", q, None, [photo]), [b"picture"])
            self.assertEqual(await chat.referenced_photos("a", "привет", None, [photo]), [])
            self.assertEqual(await chat.referenced_photos("a", q, None, [photo, other]), [])
            self.assertEqual(await chat.referenced_photos("a", q, 1, [photo, other]), [b"picture"])
            self.assertEqual(str(read.call_args.args[1]), photo["photo_id"])
            self.assertEqual(await chat.referenced_photos("a", q, 3, [photo]), [])
            self.assertEqual(read.call_count, 2)

    async def test_shared_and_personal_search(self):
        self.add("a", "Личный секрет")
        self.add("b", "Поедем в Шерегеш", "a", None)
        query = "А сколько там стоит жильё?"
        results = [{"id": "1", "url": "https://example.org"}]
        with patch.dict(os.environ, SERPER_API_KEY="test"), patch.object(chat, "SessionLocal", self.sessions), \
                patch.object(chat, "manager", AsyncMock()) as manager, patch.object(chat, "redis_client", self.redis), \
                patch.object(chat, "ask_ai", AsyncMock(return_value="ответ")) as ai, \
                patch.object(chat, "notify_user", AsyncMock()), \
                patch.object(chat, "contextual_search_queries", AsyncMock(return_value=["Шерегеш жильё цены"])) as plan, \
                patch.object(chat, "search_web", AsyncMock(return_value=results)) as search:
            ordinary = self.add("a", query, "b", None)
            await chat.deliver_chat_message(ordinary, query, None, [], [], False)
            plan.assert_not_awaited()
            ai.assert_not_awaited()
            current = self.add("a", "@ai 3 " + query, "b", None)
            await chat.deliver_chat_message(current, "@ai 3 " + query, None, [], [], False)
            self.assertEqual(plan.await_args.args[0], query)
            self.assertEqual([x["message"] for x in plan.await_args.args[1]], ["Поедем в Шерегеш", query])
            search.assert_awaited_once_with(["Шерегеш жильё цены"], "test")
            self.assertEqual(ai.await_args.kwargs["reasoning_effort"], "medium")
            self.assertEqual(ai.await_args.kwargs["web_results"], results)
            self.assertIn("search_results", ai.await_args.args[3])
            self.assertEqual([c.args[1]["searching"] for c in manager.send_to.await_args_list
                              if c.args[1]["type"] == "ai_search"], [True, False])
            private = self.add("a", "Сколько стоит неделя в Шерегеше?")
            await chat.deliver_chat_message(private, "Сколько стоит неделя в Шерегеше?", None, [], [], False)
            self.assertEqual(search.await_count, 2)
            self.assertEqual(ai.await_args.kwargs["reasoning_effort"], "medium")
            self.assertEqual(ai.await_args.kwargs["web_results"], results)
            await chat.deliver_chat_message(private, "На фото", None, [b"jpeg"], [], False)
            self.assertEqual(ai.await_args.kwargs["reasoning_effort"], "medium")
            shared_photo = self.add("a", "@ai На фото", "b", None)
            await chat.deliver_chat_message(shared_photo, "@ai На фото", None, [b"jpeg"], [], False)
            self.assertEqual(ai.await_args.kwargs["reasoning_effort"], "medium")
            self.assertEqual(plan.await_count, 2)

    async def test_recover_after_consecutive_errors(self):
        self.add("a", "На неделю в Шерегеш")
        self.add(AI_EMAIL, "Питание не включено", "a")
        for question in ("а по еде что ?", "?", "?"):
            self.add("a", question)
            self.add(AI_EMAIL, chat.UNAVAILABLE_NOTICE, "a")
        current = self.add("a", "?")
        with patch.object(chat, "SessionLocal", self.sessions), patch.object(chat, "manager", AsyncMock()), \
                patch.object(chat, "redis_client", self.redis), patch.object(chat, "notify_user", AsyncMock()), \
                patch.object(chat, "auto_search", AsyncMock(return_value=(None, None))) as plan, \
                patch.object(chat, "ask_ai", AsyncMock(return_value="обед")) as ai:
            await chat.deliver_chat_message(current, "?", None, [], [], False)
            self.assertEqual(plan.await_args.args[0], "а по еде что ?")
            self.assertEqual([x["message"] for x in plan.await_args.args[1]],
                             ["На неделю в Шерегеш", "Питание не включено"])
            self.assertEqual(ai.await_args.args[0], "а по еде что ?")
            self.assertEqual(ai.await_args.kwargs["reasoning_effort"], chat.AI_REASONING_EFFORT)
            for question in ("Привет!", "Расскажи анекдот", "Расскажи анекдот про кино и объясни его"):
                await chat.deliver_chat_message(self.add("a", question), question, None, [], [], False)
                self.assertEqual(ai.await_args.kwargs["reasoning_effort"], "medium")
                shared = self.add("a", "@ai " + question, "b", None)
                await chat.deliver_chat_message(shared, "@ai " + question, None, [], [], False)
                self.assertEqual(ai.await_args.kwargs["reasoning_effort"], "medium")

    def test_retry_respects_author_and_success(self):
        history = [{"from": "b", "message": "без интернета посчитай", "content": "{}"},
                   {"from": AI_EMAIL, "message": chat.LIMIT_NOTICE}]
        self.assertEqual(chat.recover_question("?", history, "a")[0], "?")
        self.assertEqual(chat.recover_question("?", history, "b")[0], "без интернета посчитай")
        history[1]["message"] = "Готово"
        self.assertEqual(chat.recover_question("?", history, "b")[0], "?")

    async def test_rate_limit_stops_planning_and_blocks_immediate_retry(self):
        http = httpx.Response(429, headers={"Retry-After": "30"}, request=httpx.Request("POST", "https://example.org"))
        error = RateLimitError("sensitive", response=http, body=None)
        with patch.dict(os.environ, ROUTERAI_API_KEY="test", SERPER_API_KEY="test"), \
                patch.object(chat, "SessionLocal", self.sessions), patch.object(chat, "manager", AsyncMock()) as manager, \
                patch.object(chat, "redis_client", self.redis), patch.object(chat, "notify_user", AsyncMock()), \
                patch.object(chat, "AsyncOpenAI") as sdk, patch.object(chat, "_router_resume_at", 0), \
                patch.object(chat, "search_web", AsyncMock()) as web, redirect_stdout(io.StringIO()) as logs:
            create = AsyncMock(side_effect=error)
            sdk.return_value.__aenter__.return_value.chat.completions.create = create
            for question in ("а по еде что ?", "?", "Привет!"):
                await chat.deliver_chat_message(self.add("a", question), question, None, [], [], False)
                self.assertEqual(manager.send_to.await_args.args[1]["message"], chat.LIMIT_NOTICE)
            create.assert_awaited_once()
            self.assertEqual(sdk.call_args.kwargs["max_retries"], 0)
            web.assert_not_awaited()
            self.assertIn("status=429 retry_after_s=30", logs.getvalue())
            self.assertNotIn("sensitive", logs.getvalue())
            chat._router_resume_at = 0
            await chat.deliver_chat_message(self.add("a", "Привет!"), "Привет!", None, [], [], False)
            self.assertEqual(create.await_count, 2)
            self.assertIn("mode=personal", logs.getvalue())

    async def test_streamed_terra_sdk_usage_and_visible_text(self):
        from openai import AsyncOpenAI
        events = [{"delta": {"reasoning": "secret"}}, {"delta": {"content": "Привет"}},
                  {"delta": {"content": "!"}}, {"delta": {}, "finish_reason": "stop"}]
        chunks = [dict(choices=[dict(index=0, **event)]) for event in events]
        chunks.append(dict(choices=[], usage={"prompt_tokens": 40, "completion_tokens": 5, "total_tokens": 45,
            "prompt_tokens_details": {"cached_tokens": 30}, "cost": .005}))
        async def respond(request):
            body = json.loads(request.content)
            self.assertEqual(body["model"], "openai/gpt-6.1-terra")
            self.assertTrue(body["stream_options"]["include_usage"])
            self.assertEqual(body["reasoning"]["effort"], "medium")
            payload = "".join("data: " + json.dumps(dict(id="test", object="chat.completion.chunk",
                created=1, model=body["model"], **row)) + "\n\n" for row in chunks)
            return httpx.Response(200, text=payload + "data: [DONE]\n\n", headers={"Content-Type": "text/event-stream"})

        client = AsyncOpenAI(api_key="test", http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)))
        partial = AsyncMock()
        with patch.dict(os.environ, ROUTERAI_API_KEY="test"), patch.object(chat, "AsyncOpenAI", return_value=client), patch("builtins.print") as output:
            answer = await chat.ask_ai("Привет", [], chat.AI_MODEL, "Test", is_personal_ai=False, user_email="a",
                reasoning_effort=chat.AI_SHARED_EFFORT, sent_at="now", on_text=partial)
        self.assertIn("cached_tokens=30", str(output.call_args_list))
        self.assertIn("cost=0.005", str(output.call_args_list))
        self.assertEqual(answer, "Привет!")
        self.assertEqual(partial.await_args_list[0].args[0], "Привет")

    async def test_stable_prefix_and_usage(self):
        row_id = self.add("a", "user@ai.ru")
        history, _ = load_history(self.db, "a", AI_EMAIL, row_id + 1, None)
        first = json.loads(history[0]["content"])
        usage = SimpleNamespace(prompt_tokens_details=SimpleNamespace(cached_tokens=1024, cache_write_tokens=40),
                                completion_tokens_details=None, cost=.001)
        response = SimpleNamespace(model="mock", id="test", usage=usage, choices=[
            SimpleNamespace(message=SimpleNamespace(content="ok"), finish_reason="stop")])
        with patch.dict(os.environ, ROUTERAI_API_KEY="test"), patch.object(chat, "AsyncOpenAI") as sdk, \
                redirect_stdout(io.StringIO()) as logs:
            create = AsyncMock(return_value=response)
            sdk.return_value.__aenter__.return_value.chat.completions.create = create
            options = dict(model="mock", system_prompt=chat.AI_BASE_PROMPT + chat.SEARCH_PROMPT,
                           is_personal_ai=True, user_email="a", reasoning_effort=chat.AI_REASONING_EFFORT)
            await chat.ask_ai(first["text"], [], sent_at=first["utc"], **options)
            await chat.ask_ai("и ещё", history, sent_at="2030-01-01", reply_quote="цитата", **options)
            old, new = [c.kwargs for c in create.await_args_list]
            self.assertEqual(old["messages"], new["messages"][:2])
            self.assertEqual(json.loads(new["messages"][-1]["content"])["reply_quote"], "цитата")
            self.assertEqual(old["max_tokens"], 8192)
            self.assertEqual(old["extra_body"]["reasoning"]["effort"], "medium")
            self.assertNotIn("temperature", old)
            self.assertIn("cached_tokens=1024 cache_write_tokens=40 cost=0.001", logs.getvalue())
            self.assertNotIn(first["text"], logs.getvalue())


class SearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_trip_comparison_and_period_keep_both_routes(self):
        history = [{"from": "a", "message": "Сколько стоит неделя в Шерегеше?"}]
        comparison = "а если из спб . и для сравнения например взять кировск апатиты. куда дешевле в итоге выйдет?"
        plan = {"queries": ["СПб Апатиты стоимость поезда", "СПб Шерегеш дорога стоимость",
                            "Кировск тарифы скипасс", "Кировск проживание"]}
        with patch.dict(os.environ, ROUTERAI_API_KEY="test"), patch.object(
            chat, "search_json", AsyncMock(return_value=plan)
        ) as api:
            for question in (comparison, "неделю", "март"):
                result = await chat.contextual_search_queries(question, history, None, "mock")
                context = api.await_args.args[3]
                self.assertTrue(context["price_comparison"])
                self.assertTrue(context["force_search"])
                self.assertEqual(result, plan["queries"])
                self.assertIn("Шерегеше", context["recent_turns"][0]["text"])
                if question != comparison:
                    self.assertTrue(context["recent_turns"][-1]["text"].endswith("Какой месяц?"))
                history.extend([{"from": "a", "message": question},
                                {"from": AI_EMAIL, "message": "Пояснение " * 90 + "Какой месяц?"}])
            history.append({"from": "a", "message": "Теперь о литературе"})
            for question in ("март", "что дешевле по этим цифрам", "Что дешевле: 420 ₽ или 430 ₽?"):
                await chat.contextual_search_queries(question, history, None, "mock")
                self.assertFalse(api.await_args.args[3]["force_search"])

    async def test_comparison_does_not_send_raw_text_or_bypass_opt_out(self):
        with patch.dict(os.environ, ROUTERAI_API_KEY="test", SERPER_API_KEY="test"), patch.object(
            chat, "search_json", AsyncMock(return_value={"queries": ["private@example.org"]})
        ) as plan, patch.object(chat, "search_web", AsyncMock()) as search:
            await chat.auto_search("Без интернета, куда дешевле поехать?", [], None, "mock", "a", "b")
            plan.assert_not_awaited()
            await chat.auto_search("Куда дешевле поехать из СПб?", [], None, "mock", "a", "b")
            plan.assert_awaited_once()
            search.assert_not_awaited()

    async def test_read_matching_destination_before_similar_city(self):
        pages = []
        async def handler(request):
            data = json.loads(request.content)
            if "q" in data:
                return httpx.Response(200, json={"organic": [
                    {"link": "https://example.org/1", "title": "Санкт-Петербург — Киров билеты"},
                    {"link": "https://example.org/2", "title": "Санкт-Петербург — Апатиты билеты"},
                ]})
            pages.append(data["url"])
            return httpx.Response(200, json={"text": "Расписание"})
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch.dict(os.environ, AI_SEARCH_READ_PAGES="1"), patch("app.web_search.httpx.AsyncClient", return_value=client):
            result = await search_web(["Санкт-Петербург Апатиты билеты"], "test")
        self.assertEqual(pages, ["https://example.org/2"])
        self.assertEqual(result[0]["excerpt"], "Расписание")
        self.assertEqual(chat.new_queries(["Кировск цены 2027"], ["Киров цены 2027", "Кировск тарифы"]),
                         ["Кировск тарифы"])

    def test_citations_follow_first_mention_and_keep_destinations(self):
        sources = [{"id": str(i), "url": f"https://example.org/{i}"} for i in range(1, 17)]
        answer = format_search_answer("Поезд [14]\nЖильё [6, 14]\nПрокат [16]", sources)
        self.assertIn("Поезд [1](<https://example.org/14>)", answer)
        self.assertIn("Жильё [2](<https://example.org/6>) [1](<https://example.org/14>)", answer)
        self.assertIn("[3 · example.org](<https://example.org/16>)", answer)
        self.assertEqual(answer.count(" · example.org"), 3)

    async def test_follow_up_after_errors_and_an_unhelpful_answer(self):
        thread = [{"from": "a", "message": "Сколько стоит неделя в Шерегеше?"},
                  {"from": AI_EMAIL, "message": "Без питания и дороги " * 120}]
        for text in ("а по еде что ?", "?", "?"):
            thread.extend([{"from": "a", "message": text},
                           {"from": AI_EMAIL, "message": chat.UNAVAILABLE_NOTICE}])
        thread.extend([{"from": "a", "message": "?"},
                       {"from": AI_EMAIL, "message": "По еде актуальные цены проверить не удалось."}])
        with patch.dict(os.environ, ROUTERAI_API_KEY="test"), patch.object(
            chat, "search_json", AsyncMock(return_value={"queries": ["Шерегеш кафе меню цены"]})
        ) as plan:
            queries = await chat.contextual_search_queries("что по еде?", thread, None, "mock")
            turns = plan.await_args.args[3]["recent_turns"]
            self.assertEqual(len(turns), 4)
            self.assertIn("Шерегеше", turns[0]["text"])
            self.assertEqual(turns[2]["text"], "а по еде что ?")
            self.assertEqual(queries, ["Шерегеш кафе меню цены"])

    async def test_offline_skips_planner_even_with_history(self):
        with patch.dict(os.environ, SERPER_API_KEY="test"), patch.object(chat, "AsyncOpenAI") as sdk, \
                patch.object(chat, "search_web", AsyncMock()) as search:
            for question in ["расскажи анекдот", "анектод", "дата постройки москвы", "Когда основали Москву?",
                             "18 * 3", "без интернета скажи цену", "Не ищи, просто прикинь", "привет!"]:
                self.assertEqual(await chat.auto_search(question, [], "Где купить?", "mock", "a", "b"), (None, None))
            sdk.assert_not_called()
            search.assert_not_awaited()
        self.assertFalse(skip_search("Когда основали Москву? Проверь по источникам"))
        self.assertFalse(skip_search("Сколько стоит неделя в Шерегеше?"))

    async def test_editing_and_acknowledgement_skip_only_planner(self):
        examples = [
            "напиши ему за меня в две строки, без наездов и без денег",
            "перенесли на воскресенье, лимит теперь 2700. ответь просто ок",
            "Ответь только «ок».", "Сделай короче", "Перепиши это помягче",
        ]
        with patch.dict(os.environ, SERPER_API_KEY="test"), patch.object(
            chat, "contextual_search_queries", AsyncMock(return_value=[])
        ) as plan:
            for question in examples:
                self.assertEqual(await chat.auto_search(question, [], None, "mock", "a", "b"), (None, None))
                self.assertFalse(skip_search(question, force=True))
            plan.assert_not_awaited()

    def test_followups_and_fact_checks_still_reach_planner(self):
        for question in ["а по понедельникам туда можно?", "март", "что по еде?",
                         "напиши ему за меня актуальную цену", "Перепиши и проверь расписание",
                         "Проверь на сайте. Ответь только ок", "Если музей открыт. Ответь просто ок",
                         "Ответь просто ок и найди билеты"]:
            self.assertFalse(skip_search(question), question)

    async def test_planner_caps_queries_and_fails_closed(self):
        choice = SimpleNamespace(message=SimpleNamespace(content='{"multi":true,"queries":["a","b","c","d","e"]}'), finish_reason="stop")
        response = SimpleNamespace(model="mock", id="test", usage=None, choices=[choice])
        with patch.dict(os.environ, ROUTERAI_API_KEY="test"), patch.object(chat, "AsyncOpenAI") as sdk:
            create = AsyncMock(return_value=response)
            sdk.return_value.__aenter__.return_value.chat.completions.create = create
            self.assertEqual(await chat.contextual_search_queries("q", [], None, "mock"), ["a", "b", "c", "d"])
            self.assertEqual(create.await_args.kwargs["extra_body"]["reasoning"]["effort"], "low")
            choice.message.content = '{"queries":["a","b"]}'
            self.assertEqual(await chat.contextual_search_queries("q", [], None, "mock"), ["a"])
            choice.message.content = '{"queries":[]}'
            self.assertEqual(await chat.contextual_search_queries("пересчитай на двоих", [], None, "mock"), [])
            choice.message.content = "unknown"
            self.assertEqual(await chat.contextual_search_queries("q", [], None, "mock"), [])
            create.side_effect = asyncio.TimeoutError()
            self.assertEqual(await chat.contextual_search_queries("q", [], None, "mock"), [])

    def test_public_query_filter_and_excerpts(self):
        self.assertEqual(safe_queries(["a@b.ru", "тел. +7 (999) 123-45-67", "  Шерегеш  жильё ", "шерегеш жильё"]),
                         ["Шерегеш жильё"])
        self.assertEqual(safe_queries(["www.test.org", "пароль 12345", "https://example.org", "x"*600]), [])
        excerpt = page_excerpt("Навигация " * 1200 + "Прокат сноуборда 1500 руб.", "Шерегеш прокат сноуборда")
        self.assertIn("1500", excerpt)

    async def test_search_budget(self):
        for count, expected in [(1, 5), (4, 16)]:
            calls = []
            async def handle(request):
                data = json.loads(request.content)
                calls.append(data)
                if "q" in data:
                    return httpx.Response(200, json={"organic": [
                        {"link": f"https://example.org/{data['q']}/{i}"} for i in range(8)]})
                return httpx.Response(200, json={"text": "page"})
            client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
            with patch.dict(os.environ, AI_SEARCH_READ_PAGES="1"), patch("app.web_search.httpx.AsyncClient", return_value=client):
                results = await search_web([str(i) for i in range(count)], "test")
            self.assertEqual(len(results), expected)
            self.assertEqual(sum("url" in c for c in calls), count)
            self.assertEqual(sum("q" in c for c in calls), count)

    async def test_search_combines_sources_and_keeps_snippets_on_page_failure(self):
        async def handler(request):
            data = json.loads(request.content)
            if request.url.host == "google.serper.dev":
                return httpx.Response(200, json={"organic": [
                    {"link": "https://example.org/" + data["q"], "snippet": data["q"]},
                    {"link": "https://example.org/shared"}, {"link": "file:///bad"}]})
            self.assertEqual(request.url.host, "scrape.serper.dev")
            if data["url"].endswith("b"):
                return httpx.Response(503)
            return httpx.Response(200, json={"text": "page " * 2000})

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch.dict(os.environ, AI_SEARCH_READ_PAGES="1"), patch("app.web_search.httpx.AsyncClient", return_value=client):
            results = await search_web(["a", "b"], "test")
        self.assertEqual([row["id"] for row in results], ["1", "2", "3"])
        self.assertEqual(len(results[0]["excerpt"]), 3500)
        self.assertEqual(results[1]["snippet"], "b")
        self.assertNotIn("excerpt", results[1])

    async def test_only_one_targeted_review(self):
        queries = ["Шерегеш еда", "Шерегеш прокат", "Шерегеш жильё"]
        first = [{"id": "1", "url": "https://example.org/a", "excerpt": "Прокат 1000 ₽"}]
        extra = [{"id": "1", "url": "https://example.org/a#dup"},
                 {"id": "2", "url": "https://example.org/b", "snippet": "Обед 500 ₽"}]
        review = {"queries": ["Шерегеш еда!", "Шерегеш меню", "Шерегеш кафе", "Шерегеш столовая"]}
        with patch.dict(os.environ, ROUTERAI_API_KEY="test"), patch.object(chat, "manager", AsyncMock()) as manager, \
                patch.object(chat, "search_json", AsyncMock(return_value=review)) as decide, \
                patch.object(chat, "search_web", AsyncMock(side_effect=[first, extra])) as web:
            results = await chat.search_with_follow_up("mock", queries, "key", "private@example.org", {})
            self.assertEqual([r["id"] for r in results], ["1", "2"])
            self.assertEqual(results[1]["snippet"], "Обед 500 ₽")
            self.assertEqual(web.await_count, 2)
            web.assert_awaited_with(["Шерегеш меню", "Шерегеш кафе"], "key", exclude_urls={"https://example.org/a"})
            decide.assert_awaited_once()
            self.assertNotIn("private@", str(decide.await_args))
            self.assertEqual(decide.await_args.args[-1], "search_review")
            self.assertTrue(manager.send_to.await_args.args[1]["refining"])

    async def test_review_limits_and_partial_failures(self):
        first = [{"id": "1", "url": "https://example.org"}]
        for question, planned, calls in [
            ("Эрмитаж часы работы", ["Эрмитаж расписание"], 1),
            ("Шерегеш меню", [], 1),
            ("Шерегеш цены", ["Шерегеш user@example.org", "Билеты в Париж"], 1),
            ("Шерегеш меню", ["Шерегеш кафе", "Шерегеш обед"], 2),
        ]:
            with patch.dict(os.environ, ROUTERAI_API_KEY="test"), patch.object(chat, "manager", AsyncMock()), \
                    patch.object(chat, "search_json", AsyncMock(return_value={"queries": planned})) as decide, \
                    patch.object(chat, "search_web", AsyncMock(side_effect=[first, asyncio.TimeoutError()])) as web:
                results = await chat.search_with_follow_up("mock", [question], "key", "a", {})
                self.assertEqual(results, first)
                self.assertEqual(web.await_count, calls)
                if "Эрмитаж" in question:
                    decide.assert_not_awaited()
                if calls == 2:
                    self.assertEqual(web.await_args.args[0], ["Шерегеш кафе"])

    async def test_follow_up_can_recover_empty_search(self):
        second = [{"id": "1", "url": "https://example.org"}]
        with patch.object(chat, "manager", AsyncMock()), \
                patch.object(chat, "missing_search_queries", AsyncMock(return_value=["Эрмитаж расписание"])), \
                patch.object(chat, "search_web", AsyncMock(side_effect=[[], second])):
            self.assertEqual(await chat.search_with_follow_up("mock", ["Эрмитаж часы"], "k", "a", {}), second)

    def test_readable_references_and_partial_answers(self):
        sources = [{"id": "1", "url": "https://example.org"}]
        answer = format_search_answer("До 18:00[1]\n[[NO_EVIDENCE]]", sources)
        self.assertIn("18:00 [1](<https://example.org>)", answer)
        self.assertNotIn("NO_EVIDENCE", answer)
        self.assertIn("[Меню](<https://example.org>)", format_search_answer("[Меню][1]", sources))
        answer = format_search_answer("Обед 999999 ₽", sources)
        self.assertNotIn("999999", answer)
        self.assertIn("https://example.org", answer)

    def test_search_citations(self):
        results = [{"id": str(i), "url": f"https://example.org/{i}"} for i in (1, 2)]
        for raw in ["Цена [1, 2]", "Цена [1](https://example.org/1)", "Цена [1][2]"]:
            answer = format_search_answer(raw, results)
            self.assertIn("Цена", answer)
            self.assertIn("https://example.org/1", answer)
        self.assertNotIn("bad", format_search_answer("ok [1]\nbad [7]", results))
        self.assertNotIn("bad", format_search_answer("bad [1](https://unknown.example)", results))
