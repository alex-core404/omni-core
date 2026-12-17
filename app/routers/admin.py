from datetime import datetime
import json
from pathlib import Path
from fastapi import Response
from pydantic import BaseModel, ConfigDict, Field
from app import controls
from app.routers import studio
from app.routers.auth import get_current_user
from app.file_tasks import storage

import os
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from app.database import get_db
from app.models.user import User
from app.models.message import Message
import redis.asyncio as aioredis

router = APIRouter()

ADMIN_KEY = os.getenv("ADMIN_KEY")
redis_client = aioredis.from_url("redis://localhost:6379")

@router.get("/admin/stats")
async def get_stats(key: str, db: Session = Depends(get_db)):
    if not ADMIN_KEY or key != ADMIN_KEY:
        raise HTTPException(status_code=403, detail="Access denied")

    users = db.query(User).all()
    result = []

    for u in users:
        is_online = await redis_client.get(f"online:{u.email}")
        last_seen_raw = await redis_client.get(f"last_seen:{u.email}")
        last_seen = last_seen_raw.decode() if last_seen_raw else None

        result.append({
            "email": u.email,
            "username": u.username,
            "online": bool(is_online),
            "last_seen": last_seen
        })

    return {
        "users_count": len(users),
        "users": result
    }

@router.delete("/admin/user/{user_email}")
async def delete_user(user_email: str, key: str, db: Session = Depends(get_db)):
    if not ADMIN_KEY or key != ADMIN_KEY:
        raise HTTPException(status_code=403, detail="Access denied")

    user = db.query(User).filter(User.email == user_email).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    db.query(Message).filter(
        (Message.sender_email == user_email) |
        (Message.recipient_email == user_email)
    ).delete()
    db.delete(user)
    db.commit()

    return {"status": "deleted", "email": user_email}

@router.delete("/admin/messages/{user_email}")
async def clear_user_messages(user_email: str, key: str, db: Session = Depends(get_db)):
    if not ADMIN_KEY or key != ADMIN_KEY:
        raise HTTPException(status_code=403, detail="Access denied")

    deleted = db.query(Message).filter(
        (Message.sender_email == user_email) |
        (Message.recipient_email == user_email)
    ).delete()
    db.commit()

    return {"status": "cleared", "deleted_count": deleted}

OWNER_FILE = Path("instance/admin-owner.json")


def is_owner(user):
    if not user or not OWNER_FILE.is_file():
        return False
    return json.loads(OWNER_FILE.read_text()) == [user.id, controls.owner(user.email)]


@router.get("/admin/access")
def access(response: Response, email=Depends(get_current_user), db=Depends(get_db)):
    response.headers["Cache-Control"] = "private, no-store"
    return {"allowed": is_owner(db.query(User).filter_by(email=email).first())}


def require_owner(response: Response, email=Depends(get_current_user), db=Depends(get_db)):
    response.headers["Cache-Control"] = "private, no-store"
    user = db.query(User).filter_by(email=email).first()
    if not is_owner(user):
        raise HTTPException(403,"Доступ только для владельца")
    return user


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=0)
    images: int | None = Field(default=None, ge=0, le=10000)
    jobs: int | None = Field(default=None, ge=0, le=10000)
    rub: float | None = Field(default=None, ge=0, le=1000000, allow_inf_nan=False)
    chat: bool = True
    files: bool = True
    studio: bool = True
    light: bool = False


@router.put("/admin/accounts/{uid}")
def update(uid: int, data: Settings, owner=Depends(require_owner), db=Depends(get_db)):
    user = db.get(User,uid)
    if not user:
        raise HTTPException(404,"Аккаунт не найден")
    if user.id == owner.id:
        raise HTTPException(403,"Владелец защищён от самоограничения")
    key = controls.owner(user.email)
    if data.images is not None and key in studio.daily_quota_exempt_ids():
        raise HTTPException(422,"У этого аккаунта нет лимита генераций")
    controls.save(key,data.model_dump(exclude_none=True,exclude={"revision"}),data.revision)
    return {"revision":data.revision+1}


@router.get("/admin/overview")
def overview(owner=Depends(require_owner), db=Depends(get_db)):
    now = datetime.now(controls.MSK)
    day = now.date().isoformat()
    month = day[:7]+"-01"
    with controls.connect() as conn:
        limits = {r["owner"]:dict(json.loads(r["policy"]),revision=r["revision"])
                  for r in conn.execute("SELECT * FROM limits")}
        totals = {r["owner"]:dict(r) for r in conn.execute("""
            SELECT owner,sum(rub) month,sum(CASE WHEN day=? THEN rub ELSE 0 END) today,
            sum(calls) calls,sum(missing) missing FROM usage WHERE day>=? GROUP BY owner""",(day,month))}
        models = [dict(r) for r in conn.execute("""SELECT model,sum(rub) rub,sum(calls) calls,
            sum(missing) missing FROM usage WHERE day>=? GROUP BY model ORDER BY rub DESC""",(month,))]
    with studio.database() as gallery:
        images = {r["owner"]:r["n"] for r in gallery.execute("""
            SELECT owner,count(*) n FROM works WHERE day=? AND
            (state='ready' OR (state='pending' AND created>?)) GROUP BY owner""",
            (day,now.timestamp()-studio.IMAGE_WAIT_SECONDS))}
    users = []
    for user in db.query(User).order_by(User.id.desc()):
        key = controls.owner(user.email)
        exempt = key in studio.daily_quota_exempt_ids()
        default = studio.STUDIO_IMAGE_LIMITS.get(key,int(os.getenv("STUDIO_USER_DAILY","4")))
        settings = limits.get(key,{"revision":0})
        jobs = 0
        for path in storage.folder(user.email).glob("job-*"):
            try:
                jobs += int(now.timestamp()-path.stat().st_mtime < 86400)
            except FileNotFoundError:
                continue
        users.append(dict(id=user.id,email=user.email,name=user.username,created=user.created_at,
                          self=user.id==owner.id,limits=settings,images=images.get(key,0),jobs=jobs,
                          default_images=None if exempt else default,usage=totals.get(key,{})))
        users[-1]["usage"].pop("owner",None)
    return dict(day=day,users=users,models=models,shared=int(os.getenv("STUDIO_TOTAL_DAILY","30")),
                default_jobs=int(os.getenv("AI_FILE_JOBS_DAILY","20")))
