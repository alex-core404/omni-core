from datetime import timezone

from sqlalchemy import and_, or_

from app.models.message import Message

AI_EMAIL = "ai-bot@omni"


def conversation_filter(first: str, second: str):
    if AI_EMAIL in (first, second):
        user = second if first == AI_EMAIL else first
        return and_(
            Message.chat_with == AI_EMAIL,
            or_(
                (Message.sender_email == user) & (Message.recipient_email == AI_EMAIL),
                (Message.sender_email == AI_EMAIL) & (Message.recipient_email == user),
            ),
        )
    return or_(
        (Message.sender_email == first) & (Message.recipient_email == second),
        (Message.sender_email == second) & (Message.recipient_email == first),
        (Message.sender_email == AI_EMAIL) & (Message.recipient_email == first) & (Message.chat_with == second),
        (Message.sender_email == AI_EMAIL) & (Message.recipient_email == second) & (Message.chat_with == first),
    )


def message_participants(message: Message) -> set[str]:
    participants = {message.sender_email, message.recipient_email}
    if message.sender_email == AI_EMAIL and message.chat_with:
        participants.add(message.chat_with)
    return participants - {AI_EMAIL}


def utc_iso(value):
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()
