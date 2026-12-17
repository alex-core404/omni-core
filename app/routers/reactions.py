from fastapi import APIRouter, Depends, HTTPException
from starlette.concurrency import run_in_threadpool
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database import get_db
from app.message_access import message_participants
from app.models.message import Message
from app.models.reaction import Reaction
from app.routers.auth import get_current_user
from app.routers.chat import manager

router = APIRouter()

ALLOWED_EMOJIS = {
    "👍", "❤️", "😂", "🔥", "😮", "😢", "omni-orbit", "omni-eyes", "omni-support",
    "omni-think", "omni-party", "omni-smile", "omni-wink", "omni-delight", "omni-ponder",
}


def accessible_message(db, message_id, email, lock=False):
    query = db.query(Message).filter(Message.id == message_id, Message.deleted_at.is_(None))
    row = (query.with_for_update() if lock else query).first()
    if row is None or email not in message_participants(row):
        raise HTTPException(404, "Сообщение не найдено")
    return row


def reaction_counts(db, message_id):
    return dict(db.query(Reaction.emoji, func.count(Reaction.id)).filter(
        Reaction.message_id == message_id,
    ).group_by(Reaction.emoji).all())


def update_reaction(db, message_id, emoji, current_user):
    if emoji not in ALLOWED_EMOJIS:
        raise HTTPException(400, "Недоступная реакция")
    message = accessible_message(db, message_id, current_user, lock=True)
    participants = message_participants(message)
    existing = db.query(Reaction).filter_by(message_id=message_id, user_email=current_user).first()
    if not existing:
        db.add(Reaction(message_id=message_id, user_email=current_user, emoji=emoji))
        status = "added"
    elif existing.emoji == emoji:
        db.delete(existing)
        status = "removed"
    else:
        existing.emoji = emoji
        status = "changed"
    db.flush()
    counts = reaction_counts(db, message_id)
    db.commit()
    return participants, status, counts


@router.post("/reactions/{message_id}/{emoji}")
async def add_reaction(message_id: int, emoji: str, current_user: str = Depends(get_current_user), db: Session = Depends(get_db)):
    participants, status, counts = await run_in_threadpool(update_reaction, db, message_id, emoji, current_user)
    await manager.send_to(participants, {"type": "reactions_changed", "id": message_id, "counts": counts})
    return {"status": status, "counts": counts}


@router.get("/reactions/{message_id}")
def get_reactions(message_id: int, current_user: str = Depends(get_current_user), db: Session = Depends(get_db)):
    # Older clients request each message separately. Return the connection before sending the response.
    with db.begin():
        accessible_message(db, message_id, current_user)
        return reaction_counts(db, message_id)
