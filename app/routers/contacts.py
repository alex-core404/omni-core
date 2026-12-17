from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import case, func, or_
from sqlalchemy.orm import Session
from app.ai_photos import message_text
from app.chat_photos import chat_photo_album
from app.crypto import decrypt_message
from app.database import get_db
from app.message_access import AI_EMAIL, utc_iso
from app.models.contact import Contact
from app.models.message import Message
from app.models.user import User
from app.routers.auth import get_current_user

router = APIRouter()

@router.post("/contacts/add")
async def add_contact(owner_email: str, contact_email: str, current_user: str = Depends(get_current_user), db: Session = Depends(get_db)):
    if current_user != owner_email:
        raise HTTPException(status_code=403, detail="Access denied")
    existing = db.query(Contact).filter(
        Contact.owner_email == owner_email,
        Contact.contact_email == contact_email
    ).first()
    if existing:
        raise HTTPException(status_code=400, detail="Контакт уже добавлен")
    contact = Contact(owner_email=owner_email, contact_email=contact_email)
    db.add(contact)
    db.commit()
    return {"status": "ok"}

@router.get("/contacts/{owner_email}")
async def get_contacts(owner_email: str, current_user: str = Depends(get_current_user), db: Session = Depends(get_db)):
    if current_user != owner_email:
        raise HTTPException(status_code=403, detail="Access denied")
    contacts = db.query(Contact, User.username).outerjoin(User, User.email == Contact.contact_email).filter(
        Contact.owner_email == owner_email
    ).all()
    counterpart = case(
        (Message.sender_email == owner_email, Message.recipient_email),
        ((Message.sender_email == AI_EMAIL) & (Message.recipient_email == owner_email), Message.chat_with),
        (Message.sender_email == AI_EMAIL, Message.recipient_email),
        else_=Message.sender_email,
    )
    ranked = db.query(
        counterpart.label("contact"), Message.content, Message.created_at,
        Message.sender_email, Message.recipient_email, Message.chat_with, Message.client_id,
        func.row_number().over(partition_by=counterpart, order_by=(Message.created_at.desc(), Message.id.desc())).label("rank"),
    ).filter(
        Message.deleted_at.is_(None),
        or_(Message.sender_email == owner_email, Message.recipient_email == owner_email,
            (Message.sender_email == AI_EMAIL) & (Message.chat_with == owner_email)),
        counterpart.in_([contact.contact_email for contact, _ in contacts]),
    ).subquery()
    latest = {row.contact: row for row in db.query(ranked).filter(ranked.c.rank == 1)}
    result = []
    for c, username in contacts:
        last = latest.get(c.contact_email)
        preview = message_text(decrypt_message(last)) if last else None
        result.append({
            "email": c.contact_email,
            "username": username or c.contact_email,
            "last_message": "Фото" if preview and chat_photo_album(preview) else preview,
            "last_at": utc_iso(last.created_at) if last else None,
        })
    return result

@router.delete("/contacts/delete")
async def delete_contact(owner_email: str, contact_email: str, current_user: str = Depends(get_current_user), db: Session = Depends(get_db)):
    if current_user != owner_email:
        raise HTTPException(status_code=403, detail="Access denied")
    contact = db.query(Contact).filter(
        Contact.owner_email == owner_email,
        Contact.contact_email == contact_email
    ).first()
    if not contact:
        raise HTTPException(status_code=404, detail="Контакт не найден")
    db.delete(contact)
    db.commit()
    return {"status": "ok"}

