import asyncio
import os
import re
from urllib.parse import quote, urlsplit

import httpx


SERPER_URL = "https://google.serper.dev/search"
MAX_QUERIES = 4
MAX_FOLLOW_UP_QUERIES = 2
WEB_SEARCH_MAX_QUERY_LENGTH = 200
WEB_SEARCH_NO_EVIDENCE = "[[NO_EVIDENCE]]"
WEB_SEARCH_SHOW_LINKS = "[[SHOW_LINKS]]"
SOURCE_REFERENCE = re.compile(r"(?:\[((?![0-9]+\])[^\[\]\n]{1,180})\])?\[([0-9]+)\](?!\()")


NO_WEB = re.compile(
    r"\b(?:без\s+(?:интернета|сети|(?:веб[- ]?)?поиска)|не\s+(?:ищи|гугли|проверяй в интернете|"
    r"используй (?:интернет|поиск))|no web search|do not (?:search|browse))\b", re.I
)
PRIVATE = re.compile(
    r"@|://|www\.|(?:\d[ ().+\-]*){9,}|[\w-]{32,}|"
    r"\b(?:пароль|password|секретный ключ|api[_ -]?key|токен|bearer|код из смс)\b", re.I
)
GREETING = re.compile(
    r"(?:привет(?:ик)?|првиет|привте|првет|приветт|салют|здравствуй(?:те)?|доброе утро|добрый (?:день|вечер)|здарова|hello|hi)"
    r"[\s!?.…🙂😊👋😀😁👍\ufe0f\U0001f3fb-\U0001f3ff]*", re.I
)
SMALL_TALK = re.compile(
    r"(?:спасибо|ок(?:ей)?|да|нет|как дела|пока|thanks|"
    r"(?:(?:ты|вы|кто|кто-нибудь)[, ]+)?(?:тут|здесь|на связи|в сети|онлайн)|"
    r"@?[а-яёa-z][\w-]{1,31}[, ]+(?:тут|здесь|на связи)\s*\?|"
    r"(?:расскажи |придумай |давай )?(?:анек[дт]от|шутку)(?: про .+)?)"
    r"[\s!?.…🙂😊👋😀😁👍\ufe0f\U0001f3fb-\U0001f3ff]*", re.I
)

def standalone_greeting(question: str) -> bool:
    normalized = " ".join(question.replace("\u200b", "").split()).lstrip(",: ")
    return bool(GREETING.fullmatch(normalized))


# Only skip the planner for complete editing requests, never just a prefix.
EDIT_ONLY = re.compile(
    r"(?:(?:перепиши|перефразируй|сократи|упрости|сделай короче|сделай покороче)"
    r"(?: (?:это|текст|ответ|сообщение|последний ответ))?|"
    r"напиши (?:ему|ей|им) за меня|что (?:ему|ей|им) ответить)"
    r"(?:(?:,? | и )(?:в (?:две|три|[1-5]) строк[уи]?|в одну строку|покороче|короче|"
    r"помягче|мягче|вежливо|своими словами|без (?:наездов|денег|эмодзи|воды|мата|пояснений)))*"
    r"[!?.…]*", re.I
)
ACK_ONLY = re.compile(
    r"(?:^|[.!]\s+)ответь (?:просто|только) [«\"“]?(?:ок(?:ей)?|ok|понял|принято)[»\"”]?[.!…]*$",
    re.I,
)
HISTORY_FACT = re.compile(
    r"(?:(?:год|дата) (?:основания|постройки)|когда (?:основали|построили|"
    r"(?:был[аои]? )?(?:основан[аоы]?|построен[аоы]?))) (?:город[а]? )?[\w-]+[?.!]*", re.I
)
PRICE_COMPARISON = re.compile(
    r"\b(?:(?:куда|где|что|как|какой\w*|насколько)\b.{0,45}\b(?:дешевле|выгоднее|дороже)|"
    r"сравн\w*\b.{0,80}\b(?:цен\w*|стоимост\w*|расход\w*|бюджет\w*|дешевле|выгоднее))\b", re.I | re.S
)
PERIOD = re.compile(
    r"\b(?:(?:январ|феврал|март|апрел|июн|июл|август|сентябр|октябр|ноябр|декабр)[ьяаеу]?|"
    r"ма[йяе]|недел[юияь]|ноч[ьи]|ночей|дней)\b",
    re.I,
)


def price_comparison(question, recent_turns):
    """Signal a likely market comparison to the planner, never forward chat text to search."""
    if PERIOD.search(question) and len(question.split()) <= 6 and not PRICE_COMPARISON.search(question):
        # A short reply can supply the missing travel period. Stop at a change of topic.
        for turn in reversed(recent_turns):
            if turn["speaker"] == "user":
                previous = turn["text"]
                if PRICE_COMPARISON.search(previous):
                    question = previous
                    break
                if len(previous.split()) > 6 or not PERIOD.search(previous):
                    return False
    if NO_WEB.search(question) or re.search(r"по (?:этим|моим) (?:цифрам|данным)|пересчитай|без новых данных", question, re.I):
        return False
    amounts = re.findall(r"\d\s*(?:₽|руб|тыс|доллар|евро|\$)", question, re.I)
    return bool(PRICE_COMPARISON.search(question)) and len(amounts) < 2


def skip_search(question: str, *, force=False) -> bool:
    if not question or NO_WEB.search(question):
        return True
    if force:
        return False
    normalized = " ".join(question.replace("\u200b", "").split()).lstrip(",: ")
    if EDIT_ONLY.fullmatch(normalized) or (
        ACK_ONLY.search(normalized) and not re.search(
            r"\?|https?://|ищи|найди|поиск|проверь|загугли|посмотри|интернет|источник|уточни|сверь|\bесли\b|узнай",
            normalized, re.I,
        )
    ):
        return True
    return bool(GREETING.fullmatch(normalized) or SMALL_TALK.fullmatch(normalized) or HISTORY_FACT.fullmatch(normalized)
                or re.fullmatch(r"[\d\s+*/=().,%×÷-]+", question))


def safe_queries(planned) -> list[str]:
    """Fail closed: never fall back to forwarding the user's original text."""
    if not isinstance(planned, list):
        return []
    queries = []
    seen = set()
    for value in planned[:MAX_QUERIES]:
        if not isinstance(value, str):
            continue
        query = " ".join(value.split())
        if not query or len(query) > WEB_SEARCH_MAX_QUERY_LENGTH or PRIVATE.search(query):
            continue
        if query.casefold() not in seen:
            queries.append(query)
            seen.add(query.casefold())
    return queries


def new_queries(original: list[str], planned) -> list[str]:
    """Keep distinct, on-topic follow-ups, with at most one for a single lookup."""
    def words(query):
        return re.findall(r"\w+", query.casefold())

    seen = {tuple(words(q)) for q in original}
    generic = {"цена", "цены", "стоимость", "тарифы", "билеты", "купить", "официальный", "сайт"}
    anchors = {word for query in original for word in words(query)
               if len(word) >= 3 and not word.isdigit() and word not in generic}
    fresh = []
    for query in safe_queries(planned):
        key = tuple(words(query))
        if not key or key in seen or not anchors.intersection(key):
            continue
        fresh.append(query)
        seen.add(key)
    return fresh[:min(len(original), MAX_FOLLOW_UP_QUERIES)]


def rank_search_items(query, items):
    """Prefer exact terms before spending the single page read for this query."""
    terms = set(re.findall(r"\w{3,}", query.casefold()))
    if len(terms) < 2:
        return items

    def score(item):
        title = set(re.findall(r"\w+", item["title"].casefold()))
        snippet = set(re.findall(r"\w+", item["snippet"].casefold()))
        return len(terms & title) + len(terms & (title | snippet))

    return sorted(items, key=score, reverse=True)


def page_excerpt(text: str, query: str, limit: int = 3500) -> str:
    """Prefer a relevant section over a page's navigation and introduction."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    terms = {word[:5] for word in re.findall(r"\w{3,}", query.casefold())}

    def score(start):
        window = text[start:start + limit].casefold()
        return sum(term in window for term in terms)

    start = max(range(0, len(text), limit // 2), key=score)
    start = min(start, len(text) - limit)
    return text[start:start + limit]


async def read_page(client, result, query):
    # Serper fetches its own search result. Never connect to a result URL from Omni.
    try:
        response = await asyncio.wait_for(
            client.post("https://scrape.serper.dev", json={"url": result["url"]}), timeout=5
        )
        response.raise_for_status()
        payload = response.json()
        text = payload.get("text") if isinstance(payload, dict) else None
        if isinstance(text, str) and text.strip():
            result["excerpt"] = page_excerpt(text, query)
    except (httpx.HTTPError, ValueError, asyncio.TimeoutError):
        pass  # The original snippet remains available.


async def search_web(queries: list[str], api_key: str, *, exclude_urls=()) -> list[dict[str, str]]:
    queries = safe_queries(queries)
    if not queries:
        return []
    result_limit = 5 if len(queries) == 1 else min(16, 4 * len(queries))
    async with httpx.AsyncClient(timeout=7, headers={"X-API-KEY": api_key}) as client:
        responses = await asyncio.gather(*(
            client.post(SERPER_URL, json={"q": query, "gl": "ru", "hl": "ru", "num": min(8, result_limit)})
            for query in queries
        ), return_exceptions=True)
        batches = []
        failure = None
        for query, response in zip(queries, responses):
            if isinstance(response, httpx.HTTPError):
                failure = response
                continue
            if isinstance(response, BaseException):
                raise response
            try:
                response.raise_for_status()
                batches.append((query, rank_search_items(query, search_items(response.json()))))
            except (httpx.HTTPError, ValueError) as error:
                failure = error
        if not batches and failure:
            raise failure

        # Interleave rankings so a comparison covers both subjects.
        results = []
        seen = set(exclude_urls)
        pages = []
        covered = set()
        for rank in range(8):
            for query, batch in batches:
                if rank >= len(batch) or batch[rank]["url"].split("#", 1)[0] in seen:
                    continue
                item = batch[rank]
                seen.add(item["url"].split("#", 1)[0])
                results.append({**item, "id": str(len(results) + 1)})
                if query not in covered:
                    pages.append((results[-1], query))
                    covered.add(query)
                if len(results) == result_limit:
                    break
            if len(results) == result_limit:
                break

        if os.getenv("AI_SEARCH_READ_PAGES", "1") == "1":
            await asyncio.gather(*(read_page(client, item, query) for item, query in pages))
        print(f"Omni search queries={len(responses)} results={len(results)} "
              f"pages={sum('excerpt' in item for item in results)}")
        return results


def search_items(payload) -> list[dict[str, str]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("organic"), list):
        return []
    results = []
    seen = set()
    for item in payload["organic"][:8]:
        if not isinstance(item, dict):
            continue
        url = item.get("link")
        if not isinstance(url, str) or not url.startswith(("https://", "http://")) or len(url) > 2048:
            continue
        if any(ord(char) < 32 or char.isspace() or char == "\\" for char in url):
            continue
        try:
            parsed = urlsplit(url)
            if not parsed.hostname or parsed.username is not None:
                continue
        except ValueError:
            continue
        if url in seen:
            continue
        seen.add(url)
        result = {
            "url": url,
            "title": str(item.get("title") or parsed.hostname)[:150],
            "snippet": str(item.get("snippet") or "")[:700],
        }
        if isinstance(item.get("date"), str) and item["date"].strip():
            result["search_result_date"] = item["date"].strip()[:80]
        results.append(result)
    return results


def format_search_answer(answer: str | None, results: list[dict[str, str]]) -> str:
    answer = (answer or "").strip()
    show_links = answer.startswith(WEB_SEARCH_SHOW_LINKS)
    if show_links:
        answer = answer.removeprefix(WEB_SEARCH_SHOW_LINKS).lstrip()
    # A partial answer with valid references is still useful.
    answer = answer.replace(WEB_SEARCH_NO_EVIDENCE, "").strip()

    sources = {result["id"]: result["url"] for result in results}
    # Accept grouped citations and links that point to an actual result.
    by_url = {url: key for key, url in sources.items()}

    def normalize_link(match):
        label, url = match.groups()
        key = by_url.get(url)
        if not key:
            return label
        return f"[{key}]" if label.isdigit() else f"[{label}][{key}]"

    answer = re.sub(r"!?\[([^\[\]\n]+)\]\(<?(https?://[^\s>]+?)>?\)", normalize_link, answer)
    answer = re.sub(
        r"\[(\d+(?:\s*[,;]\s*\d+)+)\]",
        lambda m: " ".join(f"[{i}]" for i in re.findall(r"\d+", m[1])), answer,
    )
    lines = []
    references = {}
    skipped_line = False
    for line in answer.splitlines():
        line_references = [match[2] for match in SOURCE_REFERENCE.finditer(line)]
        if any(key not in sources for key in line_references):
            skipped_line = True
            continue
        for key in line_references:
            references.setdefault(key, len(references) + 1)
        lines.append(line)
    answer = "\n".join(lines).strip()
    if not references:
        # Never pass off unreferenced numbers as verified. Offer the pages for checking.
        answer = "Не удалось подтвердить точный ответ. Ниже — страницы по теме для самостоятельной проверки."
        references = {item["id"]: i for i, item in enumerate(results[:3], 1)}
        skipped_line = show_links = False
    if skipped_line:
        answer += "\n\n*Часть ответа опущена: для неё не удалось сопоставить источники.*"

    def inline_link(match: re.Match[str]) -> str:
        label, source_id = match.groups()
        destination = quote(sources[source_id], safe=":/?#[]@!$&'()*+,;=%")
        if label:
            label = label.replace("\\", "\\\\")
            return f"[{label}](<{destination}>)"
        # Keep a time/price and its source visually separate even in plain Markdown.
        space = " " if match.start() and not match.string[match.start() - 1].isspace() else ""
        return f"{space}[{references[source_id]}](<{destination}>)"

    answer = SOURCE_REFERENCE.sub(inline_link, answer)
    if show_links:
        return answer

    links = []
    for source_id, number in references.items():
        url = sources[source_id]
        domain = urlsplit(url).hostname
        label = "".join(char for char in domain if char.isalnum() or char in ".-:") or "Источник"
        destination = quote(url, safe=":/?#[]@!$&'()*+,;=%")
        links.append(f"- [{number} · {label}](<{destination}>)")
    return answer + "\n\n**Источники**\n\n" + "\n".join(links)
