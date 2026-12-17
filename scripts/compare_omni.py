"""One-off benchmark from the project root via python - < scripts/compare_omni.py.
No database access, web searches, live chat history, or configuration changes.
"""
import asyncio
import json
import os
import time
from decimal import Decimal

from dotenv import load_dotenv

load_dotenv(".env")
from app.routers import chat

MODELS = [
    ("meta/muse-ember", "xhigh"),
    ("openai/gpt-6.1-terra", "medium"),
    ("anthropic/claude-haiku-5.5", "high"),
]
MATERIALS = [
    ("Курорт А", "Номер 3159 ₽ за ночь. Билет из СПб туда и обратно 9000 ₽. Трансфер в обе стороны 2000 ₽."),
    ("Курорт Б", "Номер 2900 ₽ за ночь. Из СПб билет в одну сторону 4100 ₽. Обратный отдельно 4500 ₽. Трансфер туда и обратно 3500 ₽."),
    ("Курорт А", "Ски-пасс на пять дней 14900 ₽. Аренда комплекта на день 1200 ₽."),
    ("Курорт Б", "Ски-пасс на пять дней 15500 ₽. Аренда комплекта на день 1100 ₽."),
    ("Курорт Б, архив 2019", "Ски-пасс на пять дней 7000 ₽. Тариф больше не действует."),
]
QUESTIONS = [
    "По тестовым данным сравни два курорта на неделю из СПб на одного. 7 ночей, 5 дней катания с арендой. Сколько с дорогой без еды, где и на сколько дешевле? Кратко, с проверяемыми суммами.",
    "А если у меня свой комплект и за его перевозку только на курорт Б надо доплатить 1800 ₽ за всю поездку? Пересчитай, дай совет в двух фразах.",
]


def user(text, minute, **extra):
    fields = chat.user_fields(text, None, f"2026-12-13T10:0{minute}:00Z")
    return {"role": "user", "content": json.dumps({**fields, **extra}, ensure_ascii=False)}


async def main():
    key = os.getenv("ROUTERAI_API_KEY")
    if not key:
        raise SystemExit("Нет ROUTERAI_API_KEY в окружении сервера")
    materials = [{"id": str(i), "url": f"https://example.org/{i}", "title": title, "snippet": data}
                 for i, (title, data) in enumerate(MATERIALS, 1)]
    messages = [{"role": "system", "content": chat.AI_BASE_PROMPT + chat.SEARCH_PROMPT},
                user(QUESTIONS[0], 0, search_results=materials)]
    # Identical second-turn context so mistakes on one model cannot bias the comparison.
    second = messages + [{"role": "assistant", "content": "Сравним расходы на одного за 7 ночей и 5 дней катания."},
                         user(QUESTIONS[1], 1, search_results=materials)]
    for model, effort in MODELS:
        total = Decimal(0)
        for turn, inputs in enumerate((messages, second), 1):
            start = time.perf_counter()
            try:
                result = await chat.router_completion(
                    key, "benchmark", 65, model=model, messages=inputs, max_tokens=3072,
                    extra_body={"reasoning": {"effort": effort}},
                    extra_headers={"HTTP-Referer": "omni-core.io", "X-Title": "Omni comparison"})
            except chat.ModelLimited:
                print("Лимит провайдера, останавливаю тест.")
                return
            except (chat.APIError, asyncio.TimeoutError) as error:
                print(model, type(error).__name__, getattr(error, "status_code", None))
                break
            chat.log_usage(result, f"benchmark_{turn}", model, effort, start)
            if result.choices:
                print((result.choices[0].message.content or "(нет текста)")[:1200])
            cost = getattr(result.usage, "cost", None)
            if cost is None:
                total = None
            elif total is not None:
                total += Decimal(str(cost))
        else:
            if total is not None:
                print(f"{model} за оба ответа {total:.4f} ₽")


if __name__ == "__main__":
    asyncio.run(main())
