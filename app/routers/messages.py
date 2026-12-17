from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.ai_photos import AI_PHOTO_PREFIXES, ai_photo_path, unpack_photo_message
from app.crypto import decrypt_message, encrypt_message
from app.database import get_db
from app.message_access import message_participants, utc_iso, AI_EMAIL
from app.file_tasks import storage as fs
from app.models.message import Message
from app.models.reaction import Reaction
from app.routers.auth import get_current_user
from app.routers.chat import manager

router = APIRouter(prefix="/messages")


class EditMessage(BaseModel):
    message: str = Field(min_length=1, max_length=20000)


def own_message(db: Session, message_id: int, email: str):
    row = db.query(Message).filter_by(id=message_id, sender_email=email).with_for_update().first()
    if row is None:
        raise HTTPException(404, "Сообщение не найдено")
    return row


@router.patch("/{message_id}")
async def edit_message(message_id: int, body: EditMessage, email: str = Depends(get_current_user), db: Session = Depends(get_db)):
    row = own_message(db, message_id, email)
    if row.deleted_at:
        raise HTTPException(404, "Сообщение удалено")
    text = body.message.strip()
    previous = decrypt_message(row)
    attachment_prefixes = ("/uploads/", *AI_PHOTO_PREFIXES)
    if not text or text.startswith(attachment_prefixes) or previous.startswith(attachment_prefixes):
        raise HTTPException(422, "Можно изменить текст сообщения")
    participants = message_participants(row)
    if previous != text:
        row.content = encrypt_message(row, text)
        row.edited_at = datetime.now(timezone.utc)
    update = {"type": "message_changed", "id": row.id, "message": text, "edited_at": utc_iso(row.edited_at)}
    db.commit()
    if previous != text:
        await manager.send_to(participants, update)
    return update


@router.delete("/{message_id}")
async def delete_message(message_id: int, email: str = Depends(get_current_user), db: Session = Depends(get_db)):
    row = db.query(Message).filter_by(id=message_id).with_for_update().first()
    if not row or (row.sender_email != email and not (
        row.sender_email == AI_EMAIL and row.recipient_email == email and row.chat_with == AI_EMAIL
        and not row.deleted_at and fs.unpack(decrypt_message(row))
    )):
        raise HTTPException(404, "Сообщение не найдено")
    participants = message_participants(row)
    attachment = None
    photo_id = None
    photo_count = 0
    if row.deleted_at is None:
        raw = decrypt_message(row)
        attachment = fs.unpack(raw)
        _, photo_count = unpack_photo_message(raw)
        if row.client_id and photo_count:
            photo_id = UUID(row.client_id)
        row.deleted_at = datetime.now(timezone.utc)
        row.content = encrypt_message(row, "")
        db.query(Reaction).filter_by(message_id=message_id).delete()
    update = {"type": "message_changed", "id": row.id, "deleted_at": utc_iso(row.deleted_at)}
    db.commit()
    if attachment:
        fs.discard(email,attachment["files"])
        if attachment["job"]:
            fs.status(email,message_id,"",True)
    if photo_id:
        for index in range(1, photo_count + 1):
            try:
                ai_photo_path(email, photo_id, index).unlink(missing_ok=True)
            except OSError as error:
                print(f"Could not delete Omni AI photo: {type(error).__name__}")
    await manager.send_to(participants, update)
    return update
