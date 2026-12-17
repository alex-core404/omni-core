"""Bound the AI's view of a conversation without changing stored messages."""
import json
import re
from hashlib import sha256

import tiktoken
from redis.exceptions import RedisError
from sqlalchemy.orm import Session, aliased

from app.ai_photos import unpack_photo_message
from app.chat_photos import PHOTO_URL, chat_photo_album
from app.crypto import decrypt_message
from app.file_tasks.storage import PREFIX
from app.message_access import AI_EMAIL, conversation_filter, utc_iso
from app.models.message import Message

HISTORY_MAX = 13_000
HISTORY_KEEP = 5_000
ENCODING = tiktoken.get_encoding("cl100k_base")
AI_COMMAND = re.compile(r"^\s*@ai(?:70)?(?=\s|$|[,:!?])(?:\s+(\d{1,3})\b)?", re.I)


def get_context_count(text: str, default: int = 20) -> int:
    match = AI_COMMAND.match(text)
    if not match or not match[1]:
        return default
    return max(1, min(int(match[1]), 500))


def clean_ai_command(text: str) -> str:
    return AI_COMMAND.sub("", text, count=1).strip()


def user_fields(text, author, timestamp, quote=None):
    fields = {"text": text.strip(), "utc": timestamp}
    if author:
        fields["author"] = author
    if quote:
        fields["reply_quote"] = quote
    return fields


def quoted_text(encrypted):
    if not encrypted:
        return None
    raw = decrypt_message(encrypted)
    if raw.startswith(PREFIX):
        return "Файловое задание"
    text, photos = unpack_photo_message(raw)
    if photos or PHOTO_URL.fullmatch(text) or chat_photo_album(text):
        return "Фото"
    return text


def shortened_question(text, timestamp, budget):
    """Keep both ends of a very large input and account for JSON escaping."""
    low, high = 0, len(text) // 2
    best = None
    while low <= high:
        n = (low + high) // 2
        excerpt = text[:n] + " …[сокращено]… " + text[len(text) - n:]
        content = json.dumps(user_fields(excerpt, None, timestamp), ensure_ascii=False)
        if len(ENCODING.encode_ordinary(content)) + 4 <= budget:
            best = (excerpt, content)
            low = n + 1
        else:
            high = n - 1
    return best


def load_history(db: Session, owner: str, partner: str, before_id: int,
                 names: dict | None, limit: int | None = None, start_id: int = 0):
    """Return a contiguous tail and the new lower bound, if a reset is needed."""
    personal = partner == AI_EMAIL
    visible = db.query(Message).filter(
        conversation_filter(owner, partner), Message.deleted_at.is_(None), Message.id < before_id,
    )
    quotes = aliased(Message, visible.subquery())
    query = (visible.add_columns(quotes)
             .outerjoin(quotes, Message.reply_to_id == quotes.id)
             .filter(Message.id >= start_id).order_by(Message.id.desc()))
    if limit is not None:
        query = query.limit(limit)

    rows = []
    total = 0
    keep = 0
    reset = False
    for row, quoted in query.yield_per(64):
        raw = decrypt_message(row)
        if raw.startswith(PREFIX):
            continue
        text, photo_count = unpack_photo_message(raw)
        if row.sender_email == AI_EMAIL:
            content = text
        else:
            if not personal:
                text = clean_ai_command(text)
            if photo_count or PHOTO_URL.fullmatch(text) or chat_photo_album(text):
                text = "[Были вложены фото.]" + ("\n" + text if photo_count else "")
            author = names.get(row.sender_email) if names else None
            fields = user_fields(text, author, utc_iso(row.created_at), quoted_text(quoted))
            content = json.dumps(fields, ensure_ascii=False)

        # Estimate serialized input, including a small per-message overhead.
        size = len(ENCODING.encode_ordinary(content)) + 4
        if total + size > HISTORY_MAX:
            reset = personal
            if personal and not keep and row.sender_email != AI_EMAIL:
                # A single unusually long question can exceed the entire budget.
                room = min(HISTORY_MAX - total, max(500, HISTORY_KEEP - total))
                shortened = shortened_question(text, utc_iso(row.created_at), room)
                if shortened:
                    text, content = shortened
                    rows.append((row.id, {"from": owner, "message": text, "content": content}))
                    keep = len(rows)
            break

        total += size
        item = {"from": row.sender_email, "message": text, "content": content, "id": row.id}
        if personal and row.sender_email == owner and photo_count:
            item["photo_id"] = row.client_id
        rows.append((row.id, item))
        if personal and row.sender_email != AI_EMAIL and (total <= HISTORY_KEEP or not keep):
            keep = len(rows)

    if reset:
        rows = rows[:keep]
    # Avoid beginning with a detached answer after deletion of its question.
    if personal:
        while rows and rows[-1][1]["from"] == AI_EMAIL:
            rows.pop()
    boundary = (rows[-1][0] if rows else before_id) if reset else None
    return [item for _, item in reversed(rows)], boundary


async def personal_history(db, redis, owner, before_id):
    # Only the first retained message ID lives in Redis, never chat text.
    key = "omni:ai:window:" + sha256(owner.encode()).hexdigest()
    try:
        start = int(await redis.zscore(key, "start") or 0)
    except RedisError:
        start = 0
    history, boundary = load_history(db, owner, AI_EMAIL, before_id, None, start_id=start)
    if boundary is not None:
        try:
            # Concurrent responses must never move the window backwards.
            await redis.zadd(key, {"start": boundary}, gt=True)
        except RedisError:
            print("Omni AI history boundary unavailable")
    return history
