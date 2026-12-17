from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from app.routers import auth, chat, history, admin, contacts, upload, reactions, push, messages, studio, files
from app.crypto import master_key, decrypt_message
from app import controls
from app.database import SessionLocal
from app.models.message import Message


@asynccontextmanager
async def lifespan(app):
    master_key()
    controls.initialize()
    with SessionLocal() as db:
        first = db.query(Message).order_by(Message.id).first()
        if first:
            decrypt_message(first)
    if studio.DB.is_file():
        with studio.database() as db:
            db.execute("SELECT read_field(prompt,owner,id,'request') FROM works LIMIT 1").fetchone()
            db.execute("SELECT read_field(question,owner,id,'question') FROM studio_turns LIMIT 1").fetchone()
    yield


app = FastAPI(lifespan=lifespan)

app.mount("/static", StaticFiles(directory="app/static"), name="static")

app.include_router(auth.router)
app.include_router(chat.router)
app.include_router(history.router)
app.include_router(admin.router)
app.include_router(contacts.router)
app.include_router(upload.router)
app.include_router(reactions.router)
app.include_router(push.router)
app.include_router(messages.router)
app.include_router(studio.router)
app.include_router(files.router)

@app.get("/sw.js", include_in_schema=False)
async def shell_worker():
    return FileResponse("app/static/sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})

@app.get("/")
async def root(request: Request, response: Response):
    if "text/html" in request.headers.get("accept", ""):
        return FileResponse("app/static/app.html", media_type="text/html", headers={"Vary": "Accept", "Cache-Control": "no-cache"})
    response.headers["Vary"] = "Accept"
    return {"message": "Omni is alive!"}
