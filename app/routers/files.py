"""Private, one-shot file conversations. Local disk, same single host as Studio."""
import asyncio
from contextlib import contextmanager
import fcntl
import json
import logging
import os
import time
from urllib.parse import quote
from uuid import UUID, uuid4

from app import controls
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile

from app.ai_photos import unpack_photo_message, read_ai_photos
from app.crypto import decrypt_message, encrypt_message
from app.database import SessionLocal, get_db
from app.file_tasks import engine, storage as fs
from app.file_tasks.inputs import InvalidFile, extension, SUFFIXES, prepare
from app.message_access import AI_EMAIL, conversation_filter, utc_iso
from app.models.message import Message
from app.routers.auth import get_current_user
from app.routers.chat import manager
from app.routers.upload import PRIVATE

router = APIRouter(prefix="/ai-files")
LOG = logging.getLogger("uvicorn.error")
SLOTS = asyncio.Semaphore(2)
TIMEOUT = 15 * 60


def owned(db, email, mid, allow_photo=False):
    row = db.query(Message).filter(Message.id == mid, Message.deleted_at.is_(None),
                                   conversation_filter(email, AI_EMAIL)).first()
    raw = row and decrypt_message(row)
    body = raw and fs.unpack(raw)
    if allow_photo and raw and not body and row.sender_email == email and row.client_id:
        _, count = unpack_photo_message(raw)
        if count:
            return row, {"photos": row.client_id, "files": []}
    if not body:
        raise HTTPException(404, "Сообщение с файлами не найдено")
    return row, body


def item_at(body, index):
    if not 0 <= index < len(body["files"]):
        raise HTTPException(404, "Файл не найден")
    return body["files"][index]


def progress(email, mid):
    if (fs.folder(email)/f"cancel-{mid}").exists():
        return dict(label="Обработка отменена.",finished=True)
    key = fs.status_key(mid)
    path = fs.folder(email) / key
    try:
        data = json.loads(fs.read(email,key))
        if not data["finished"] and time.time()-path.stat().st_mtime > TIMEOUT+30:
            return dict(label="Задание прервано. Повторите запрос.", finished=True)
        return data
    except FileNotFoundError:
        return dict(label="",finished=True)


def event(row, body):
    return dict(type="message",id=row.id,**{"from":row.sender_email},to=row.recipient_email,
                message=body["text"],chat_with=AI_EMAIL,created_at=utc_iso(row.created_at),
                client_id=row.client_id,reply_to_id=row.reply_to_id,files=fs.public(body["files"]),
                file_job=body["job"])


@contextmanager
def owner_lock(email):
    parent = fs.folder(email)
    parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with (parent / "active.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise HTTPException(409,"Дождитесь завершения предыдущего задания.")
        yield


@router.post("",status_code=202)
async def submit(request: Request, tasks: BackgroundTasks, email: str = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    if not os.getenv("ROUTERAI_API_KEY"):
        raise HTTPException(503,"Обработка файлов пока не настроена.")
    size = request.headers.get("content-length","")
    if len(size)>12 or not size.isdecimal() or not 0 < int(size) <= 101*fs.MB:
        raise HTTPException(413,"Загрузите до 100 МБ.")
    async with request.form(max_files=10, max_fields=6, max_part_size=32000) as form:
        try:
            cid = str(UUID(str(form.get("id"))))
            reply = int(form.get("reply",0))
            index = int(form.get("index",-1))
        except (ValueError,TypeError):
            raise HTTPException(422,"Проверьте выбранное сообщение.")
        prompt = str(form.get("prompt","")).strip()
        if index < -1 or (not reply and index != -1):
            raise HTTPException(422,"Не выбран исходный файл.")
        if (not prompt and (reply or not form.getlist("files"))) or len(prompt)>6000 or "\x00" in prompt:
            raise HTTPException(422,"Напишите задание до 6000 символов.")
        with owner_lock(email):
            old = db.query(Message).filter_by(sender_email=email,client_id=cid).first()
            if old:
                if old.deleted_at or old.recipient_email != AI_EMAIL or not fs.unpack(decrypt_message(old)):
                    raise HTTPException(409,"Это сообщение уже отправлено.")
                return {"id":old.id}
            if reply:
                _, original = owned(db,email,reply,allow_photo=True)
                if index != -1:
                    item_at(original,index)
                if not original["files"] and not original.get("photos"):
                    raise HTTPException(422,"В сообщении нет файла.")
            now = time.time()
            active = [p for p in fs.folder(email).glob("job-*") if now-p.stat().st_mtime < 86400]
            if any(not progress(email,int(p.name[4:]))["finished"] for p in active):
                raise HTTPException(409,"Дождитесь завершения предыдущего задания.")
            limits = controls.allowed(controls.owner(email), "files")
            if len(active) >= limits.get("jobs", int(os.getenv("AI_FILE_JOBS_DAILY","20"))):
                raise HTTPException(429,"Достигнут лимит заданий за 24 часа.")
            files = []
            remaining = 100*fs.MB
            try:
                for file in form.getlist("files"):
                    if not isinstance(file,UploadFile):
                        raise HTTPException(422,"Неверный формат загрузки.")
                    name = (file.filename or "").replace("\\","/").split("/")[-1]
                    if not name.isprintable() or len(name)>200 or extension(name) not in SUFFIXES:
                        raise HTTPException(422,"Этот тип файла или имя не поддерживается.")
                    data = await file.read(remaining+1)
                    remaining -= len(data)
                    if remaining<0 or not data:
                        raise HTTPException(413,"Файл пуст или общий размер превышает 100 МБ.")
                    files.append(await asyncio.to_thread(fs.save,email,name,data))
                if reply and files:
                    raise HTTPException(422,"Отправьте новые файлы отдельным сообщением.")
                row = Message(sender_email=email,recipient_email=AI_EMAIL,chat_with=AI_EMAIL,
                              client_id=cid,reply_to_id=reply or None)
                body = fs.pack(prompt,files,job=bool(prompt))
                row.content = encrypt_message(row,body)
                db.add(row)
                db.flush()
                mid = row.id
                # Keep the upload limit even when there is no model task.
                if prompt:
                    fs.status(email,mid,"В очереди")
                else:
                    fs.status(email,mid,"",True)
                    payload = event(row,fs.unpack(body))
                db.commit()
            except BaseException:
                db.rollback()
                fs.discard(email,files)
                raise
            if prompt:
                tasks.add_task(run_job,email,mid,index)
            else:
                tasks.add_task(manager.send_to,[email],payload)
            return {"id":mid}


def load_files(email, mid, index):
    with SessionLocal() as db:
        row,body = owned(db,email,mid)
        source = owned(db,email,row.reply_to_id,allow_photo=True)[1] if row.reply_to_id else body
        if source.get("photos"):
            photos = read_ai_photos(email,UUID(source["photos"]))
            return event(row,body), [(f"photo-{i}.jpg",data) for i,data in enumerate(photos,1)]
        entries = [item_at(source,index)] if index>=0 else source["files"]
        return event(row,body), [(f["name"],fs.read(email,f["key"])) for f in entries]


async def run_job(email,mid,index):
    outputs = []
    def update(label):
        if progress(email,mid)["finished"]:
            raise InvalidFile("Обработка отменена.")
        fs.status(email,mid,label)

    async def work():
        async with SLOTS:
            update("Открываю файлы")
            request, files = await asyncio.to_thread(load_files,email,mid,index)
            await manager.send_to([email],request)
            with controls.billing(email):
                return await engine.process(request["message"],files,update)

    async def watch():
        task = asyncio.create_task(work())
        try:
            while not task.done():
                await asyncio.wait({task},timeout=1)
                if progress(email,mid)["finished"]:
                    raise InvalidFile("Обработка отменена.")
            return task.result()
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task,return_exceptions=True)

    try:
        text, results = await asyncio.wait_for(watch(),TIMEOUT)
        if sum(len(data) for _,data,_ in results)>100*fs.MB:
            raise InvalidFile("Результат больше 100 МБ. Разделите задание.")
        for name,data,preview in results:
            outputs.append(await asyncio.to_thread(fs.save,email,name,data,preview))
        with SessionLocal() as db:
            request, _ = owned(db,email,mid)
            if request.reply_to_id:
                owned(db,email,request.reply_to_id,allow_photo=True)
            update("Сохраняю")
            row = Message(sender_email=AI_EMAIL,recipient_email=email,chat_with=AI_EMAIL,
                          reply_to_id=mid,client_id=str(uuid4()))
            row.content = encrypt_message(row,fs.pack(text,outputs))
            db.add(row)
            db.flush()
            payload = event(row,fs.unpack(decrypt_message(row)))
            db.commit()
            outputs = []
        fs.status(email,mid,"",True)
        await manager.send_to([email],payload)
    except Exception as exc:
        LOG.warning("Omni file task %s failed: %s",mid,type(exc).__name__)
        if not progress(email,mid)["finished"]:
            label = str(exc) if isinstance(exc,InvalidFile) else "Не удалось завершить задание. Попробуйте ещё раз."
            if isinstance(exc,asyncio.TimeoutError):
                label = "Время обработки истекло. Попробуйте загрузить меньше страниц."
            fs.status(email,mid,label,True)
    finally:
        fs.discard(email,outputs)


@router.get("/{mid}/status")
def job_status(mid:int,response:Response,email:str=Depends(get_current_user),db:Session=Depends(get_db)):
    owned(db,email,mid)
    response.headers.update(PRIVATE)
    return progress(email,mid)


@router.post("/{mid}/cancel")
def cancel(mid:int,email:str=Depends(get_current_user),db:Session=Depends(get_db)):
    owned(db,email,mid)
    if not progress(email,mid)["finished"]:
        fs.write(email,f"cancel-{mid}",b"")
        fs.status(email,mid,"Обработка отменена.",True)
    return progress(email,mid)


@router.get("/{mid}/{index}")
def download(mid:int,index:int,preview:bool=False,email:str=Depends(get_current_user),db:Session=Depends(get_db)):
    _,body = owned(db,email,mid)
    item = item_at(body,index)
    if preview and item["preview"]:
        return Response(item["preview"],media_type="text/plain",headers=PRIVATE)
    data = fs.read(email,item["key"])
    if preview:
        if extension(item["name"])=="zip":
            from zipfile import ZipFile
            from io import BytesIO
            from app.file_tasks.inputs import members
            try:
                with ZipFile(BytesIO(data)) as z:
                    text = "\n".join(i.filename for i in members(z))
            except Exception:
                raise HTTPException(422,"Не удалось открыть ZIP.")
            return Response(text,media_type="text/plain",headers=PRIVATE)
        try:
            units = prepare([(item["name"],data)])
        except InvalidFile as exc:
            raise HTTPException(422,str(exc))
        if units[0][2]:
            return Response(units[0][2],media_type="image/jpeg",headers=PRIVATE)
        return Response("\n".join(u[1] for u in units)[:3000],media_type="text/plain",headers=PRIVATE)
    headers = {**PRIVATE,"Content-Disposition":"attachment; filename*=UTF-8''"+quote(item["name"],safe="")}
    return Response(data,media_type="application/octet-stream",headers=headers)
