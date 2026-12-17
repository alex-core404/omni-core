"""Run from the Omni root with venv/bin/python -u - < scripts/compare_long.py.
Synthetic chats only. Stdout is JSON Lines, no secrets, no changes to the service.
"""
import asyncio
import json
import os
import secrets
import time
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv
load_dotenv(".env")
from app.ai_context import ENCODING, user_fields
from app.routers import chat

MODELS = [
    ("meta/muse-ember", "xhigh"),
    ("openai/gpt-6.1-terra", "medium"),
    ("anthropic/claude-haiku-5.5", "high"),
]
STEPS = ("talk", "reply", "memory", "decision", "reset", "warm", "full13")
LIMIT = 3072
SYSTEM = {"role": "system", "content": chat.AI_BASE_PROMPT + chat.SEARCH_PROMPT}
START = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=5)


def emit(**data):
    print(json.dumps(data, ensure_ascii=False), flush=True)


def user(text, index):
    utc = (START + timedelta(minutes=index)).isoformat()
    return {"role": "user", "content": json.dumps(user_fields(text, None, utc), ensure_ascii=False)}


def assistant(text):
    return {"role": "assistant", "content": text}


def size(messages):
    return sum(len(ENCODING.encode_ordinary(m["content"])) + 4 for m in messages)


def pair(history, question, answer):
    history.extend([user(question, len(history)), assistant(answer)])


def fill(history, target):
    # Different mini-conversations, interspersed with unrelated names and prices.
    topics = ("проверка проектора", "регистрация гостей", "домашняя афиша", "поиск волонтёров",
              "подбор короткометражек", "разговор после показа", "расстановка стульев",
              "запись звука", "дизайн билетов", "фотозона", "встреча с режиссёром", "обмен книгами")
    people = ("Антон", "Олег", "Маша", "Лена", "Андрей", "Женя", "Тимур")
    places = ("Маяк", "Фонарь", "Мост", "Гараж", "Луна", "Окно", "Студия", "Сад")
    formats = [
        ("В заметках прошлой весны у меня «{topic}», зал «{place}». Там {name} занимался всем один. Как разгрузить человека?",
         "Раздели подготовку и работу на месте. Для зала «{place}» оставь один короткий чек-лист, а за час до начала пусть подключится второй человек."),
        ("Для архива разбираю старые сметы. В «{place}» было {n} человек, по {p} рублей с каждого, отдельная статья — {topic}. Сколько собрали?",
         "Собрали {total} ₽. Это вся сумма до вычета расходов, в том числе по статье «{topic}»."),
        ("На старой встрече в «{place}» затянулась часть «{topic}». Напиши короткую заметку для команды без обвинений.",
         "В «{place}» мы не уложились по времени. В следующий раз заранее назначим ведущего и оставим десять минут запаса перед началом."),
        ("Нашёл старую карточку проекта «{place}». Участников {n}, в поле «{topic}» стоит {name}. Как это компактно записать в журнал?",
         "«{place}» · {n} участников · {topic} — {name}. Отдельно можно оставить одну строку для выводов после встречи."),
    ]
    used = size(history)
    while used < target:
        i = len(history) // 2
        n, p = 8 + i % 17, 100 + 50 * (i % 6)
        fields = dict(topic=topics[(i + i//4) % len(topics)], place=places[(i+i//3) % len(places)],
                      name=people[i % len(people)], n=n, p=p, total=n*p)
        question, answer = (x.format(**fields) for x in formats[i % len(formats)])
        pair(history, question, answer)
        used += size(history[-2:])


def tail(history, limit):
    start = len(history)
    used = 0
    while start >= 2:
        cost = size(history[start-2:start])
        if used + cost > limit:
            break
        used += cost
        start -= 2
    return history[start:]


def scenario():
    history = []
    code = "Лён-" + str(1000 + secrets.randbelow(9000))
    pair(history, f"Делаю камерный киноклуб «Север». Код папки {code}. Обращайся на ты. На первый показ есть 12 000 ₽, гостей 14. Зал нужен без ступенек, Саша на коляске.",
         "Записал. Для площадки проверим доступный вход и путь до места в зале.")
    fill(history, 4700)
    talk = "слушай, я задолбался тащить этот клуб один. друг обещал заняться афишей, опять пропал, а я вместо отдыха сижу правлю шрифт. может вообще забить?"
    reply = "а ему что написать? мы друзья, не хочу звучать как начальник. кинь прям сообщение в две короткие фразы, без пояснений"
    pair(history, talk, "Похоже, больше всего вымотало то, что вся ответственность снова на тебе. Давай отделим решение про клуб от разговора с другом.")
    pair(history, reply, "Слушай, сможешь сегодня закончить афишу? Если не успеваешь, скажи до шести, я упрощу её и закрою вопрос.")
    fill(history, 7000)
    pair(history, "Обновление про «Север». Теперь нас ровно 16 вместе со мной. Потолок на всё снизили до 10 500 ₽. Билеты продавать не будем.",
         "Учту новые условия и бесплатный вход.")
    fill(history, 8950)
    memory = "Вернёмся к первому показу «Севера». Напомни код папки, актуальный бюджет, число людей и важное требование к залу. Одной строкой."
    decision = ("Мне нравится «Лофт» за 6000, там 20 мест, но на входе ступени и нет пандуса или подъёмника. "
                "«Парк» без ступеней на 16 мест стоит 7600, плюс возвратный залог 2000, вернут наутро. "
                "«Река» без ступеней на 18 мест стоит 8300 без залога. В любом случае вода по 100 ₽ на каждого. "
                "До завтра есть только наш бюджет. Что бронировать сегодня и сколько останется? До 4 предложений.")
    long = history.copy()
    fill(long, 12600)
    full = "По нашей переписке про «Север» напомни код папки, последнее число людей, бюджет и условие по доступности. Никаких догадок."
    reset = "Про «Север» напомни код папки и последние бюджет с числом людей. Если чего-то не видно в переписке, так и скажи."
    warm = "Теперь по 150 рублей за воду на человека, плюс аренда 8300 без залога. Уложимся? Одним предложением, с разницей."
    return history, long, code, (talk, reply, memory, decision, reset, warm, full)


async def run_model(model, effort, base, long, code, questions):
    early = next(i for i, m in enumerate(base) if m["role"] == "user" and json.loads(m["content"])["text"] == questions[0])
    history = base[:early]
    total = 0
    for i, (stage, question) in enumerate(zip(STEPS, questions)):
        if stage == "memory":
            # Use identical past exchanges for the controlled memory tasks.
            history = base.copy()
        elif stage == "reset":
            # Independent branch so the memory probe itself cannot leak the code.
            before = base.copy()
            fill(before, 10020)
            history = tail(before, 4000)
        elif stage == "full13":
            history = long.copy()
        current = user(question, len(history))
        start = time.perf_counter()
        try:
            result = await chat.router_completion(
                os.environ["ROUTERAI_API_KEY"], "benchmark", 80, model=model,
                messages=[SYSTEM, *history, current], max_tokens=LIMIT,
                extra_body={"reasoning": {"effort": effort}},
                extra_headers={"HTTP-Referer": "omni-core.io", "X-Title": "Omni long comparison"})
        except chat.ModelLimited:
            emit(model=model, stage=stage, error="429")
            return False
        except (chat.APIError, asyncio.TimeoutError) as error:
            emit(model=model, stage=stage, error=type(error).__name__, status=getattr(error, "status_code", None))
            break
        usage = result.usage
        choice = result.choices[0] if result.choices else None
        answer = (choice.message.content or "").strip() if choice else ""
        details = getattr(usage, "prompt_tokens_details", None)
        cost = getattr(usage, "cost", None)
        total = None if cost is None or total is None else total + float(cost)
        emit(model=model, actual=result.model, effort=effort, stage=stage, history=size(history),
             seconds=round(time.perf_counter()-start, 2), cost=cost, prompt=getattr(usage, "prompt_tokens", None),
             cached=getattr(details, "cached_tokens", getattr(usage, "cache_read_input_tokens", None)),
             written=getattr(details, "cache_write_tokens", getattr(usage, "cache_creation_input_tokens", None)),
             output=getattr(usage, "completion_tokens", None),
             reasoning=getattr(getattr(usage, "completion_tokens_details", None), "reasoning_tokens", None),
             finish=choice.finish_reason if choice else None, answer=answer)
        history.extend([current, assistant(answer or "Ответ не получен.")])
    else:
        emit(model=model, total=total)
    return True


async def main():
    if not os.getenv("ROUTERAI_API_KEY"):
        raise SystemExit("Нет ключа RouterAI в окружении сервера")
    data = scenario()
    emit(code=data[2], questions=data[3])
    for model, effort in MODELS:
        if not await run_model(model, effort, *data):
            break


if __name__ == "__main__":
    asyncio.run(main())
