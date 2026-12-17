from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import case, func, or_
from sqlalchemy.orm import Session

from app.ai_photos import message_text, unpack_photo_message
from app.chat_photos import chat_photo_album
from app.crypto import decrypt_message
from app.file_tasks import storage as fs
from app.database import get_db
from app.message_access import AI_EMAIL, conversation_filter, utc_iso
from app.models.message import Message
from app.models.reaction import Reaction
from app.routers.auth import get_current_user

router = APIRouter()


def history_response(db: Session, first: str, second: str, after_id: int, sync: bool, changed_since: datetime | None):
    checked_at = datetime.now(timezone.utc)
    conversation = conversation_filter(first, second)
    base = db.query(Message).filter(conversation)
    query = base.filter(Message.deleted_at.is_(None))
    if after_id:
        query = query.filter(Message.id > after_id)
    messages = query.order_by(Message.created_at, Message.id).all()
    reactions = {}
    if sync and messages:
        counts = db.query(Reaction.message_id, Reaction.emoji, func.count(Reaction.id)).filter(
            Reaction.message_id.in_(query.with_entities(Message.id).statement)
        ).group_by(Reaction.message_id, Reaction.emoji)
        for message_id, emoji, count in counts:
            reactions.setdefault(message_id, {})[emoji] = count
    reply_ids = {message.reply_to_id for message in messages if message.reply_to_id}
    quotes = {}
    if reply_ids:
        for row in base.filter(Message.id.in_(reply_ids)).all():
            quote = "Сообщение удалено" if row.deleted_at else message_text(decrypt_message(row))
            quotes[row.id] = "Фото" if chat_photo_album(quote) else quote
    rows = []
    for row in messages:
        raw = decrypt_message(row)
        text, photo_count = unpack_photo_message(raw)
        item = {
            "id": row.id, "from": row.sender_email, "message": text,
            "created_at": utc_iso(row.created_at), "is_read": row.is_read,
            "reply_to_id": row.reply_to_id, "reply_to_text": quotes.get(row.reply_to_id),
            "is_ai": row.sender_email == AI_EMAIL, "edited_at": utc_iso(row.edited_at),
        }
        if body := fs.unpack(raw):
            item.update(files=fs.public(body["files"]),file_job=body["job"])
            if body["job"]:
                from app.routers.files import progress
                item["file_progress"] = progress(row.sender_email,row.id)
        elif photo_count:
            item.update(photo_id=row.client_id, photo_count=photo_count)
        elif album := chat_photo_album(text):
            item.update(message=album[0], photo_urls=album)
        if sync:
            item["client_id"] = row.client_id
            item["reactions"] = reactions.get(row.id, {})
        rows.append(item)
    if not sync:
        return rows

    changes = []
    if changed_since:
        # Replay a short overlap so an update committing during a poll is picked up next time.
        since = changed_since - timedelta(seconds=15)
        for row in base.filter(or_(Message.edited_at >= since, Message.deleted_at >= since)).all():
            if row.deleted_at:
                changes.append({"id": row.id, "deleted_at": utc_iso(row.deleted_at)})
            else:
                changes.append({"id": row.id, "edited_at": utc_iso(row.edited_at), "message": decrypt_message(row)})
    return {"messages": rows, "changes": changes, "checked_at": utc_iso(checked_at)}


@router.get("/history/{user1}/{user2}")
def get_history(
    user1: str, user2: str, after_id: int = 0, sync: bool = False, changed_since: datetime | None = None,
    current_user: str = Depends(get_current_user), db: Session = Depends(get_db),
):
    if current_user not in (user1, user2):
        raise HTTPException(status_code=403, detail="Access denied")
    with db.begin():
        return history_response(db, user1, user2, after_id, sync, changed_since)


@router.get("/unread/{user_email}")
async def get_unread(user_email: str, current_user: str = Depends(get_current_user), db: Session = Depends(get_db)):
    if current_user != user_email:
        raise HTTPException(status_code=403, detail="Access denied")
    sender = case(
        ((Message.sender_email == AI_EMAIL) & Message.chat_with.is_not(None), Message.chat_with),
        else_=Message.sender_email,
    )
    counts = db.query(sender, func.count(Message.id)).filter(
        Message.recipient_email == user_email, Message.is_read.is_(False), Message.deleted_at.is_(None),
    ).group_by(sender).all()
    return dict(counts)


@router.post("/read/{user_email}/{contact_email}")
async def mark_as_read(user_email: str, contact_email: str, current_user: str = Depends(get_current_user), db: Session = Depends(get_db)):
    if current_user != user_email:
        raise HTTPException(status_code=403, detail="Access denied")
    query = db.query(Message).filter(
        Message.recipient_email == user_email,
        Message.is_read.is_(False), Message.deleted_at.is_(None),
    )
    if contact_email == AI_EMAIL:
        query = query.filter(Message.sender_email == AI_EMAIL, Message.chat_with == AI_EMAIL)
    else:
        query = query.filter(or_(
            Message.sender_email == contact_email,
            (Message.sender_email == AI_EMAIL) & (Message.chat_with == contact_email),
        ))
    query.update({"is_read": True}, synchronize_session=False)
    db.commit()
    return {"status": "ok"}


@router.get("/ai-history/{user_email}")
def get_ai_history(
    user_email: str, after_id: int = 0, sync: bool = False, changed_since: datetime | None = None,
    current_user: str = Depends(get_current_user), db: Session = Depends(get_db),
):
    if current_user != user_email:
        raise HTTPException(status_code=403, detail="Access denied")
    with db.begin():
        return history_response(db, user_email, AI_EMAIL, after_id, sync, changed_since)
