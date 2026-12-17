from io import BytesIO
import os
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, UploadFile, File, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.crypto import decrypt_message, seal
from app.database import get_db
from app.models.message import Message
from app.chat_photos import attachment_urls, chat_photo_path
from PIL import Image, ImageOps
from starlette.concurrency import run_in_threadpool

from app.ai_photos import MAX_AI_PHOTOS, ai_photo_path, read_photo
from app.routers.auth import get_current_user

try:
    from pillow_heif import register_heif_opener
except ModuleNotFoundError:
    register_heif_opener = None

if register_heif_opener:
    register_heif_opener(thumbnails=False, depth_images=False, aux_images=False)

router = APIRouter()

PRIVATE = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
MAX_SIZE = 20 * 1024 * 1024

@router.post("/upload")
async def upload_file(file: UploadFile = File(...), email: str = Depends(get_current_user)):
    contents = await file.read(MAX_SIZE + 1)
    if len(contents) > MAX_SIZE:
        raise HTTPException(status_code=413, detail="Файл слишком большой (макс. 20 MB)")

    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in [".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic"]:
        raise HTTPException(status_code=400, detail="Неподдерживаемый формат")

    filename = f"{uuid4()}{ext}"
    url = f"/uploads/{filename}"
    path = chat_photo_path(email, url)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("xb") as f:
        f.write(seal(contents, "photo", path.parent.name, path.name))
    return {"url": url}


@router.get("/messages/{message_id}/photos/{index}")
def get_chat_photo(message_id: int, index: int, email: str = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    row = db.query(Message).filter(
        Message.id == message_id, Message.deleted_at.is_(None),
        (Message.sender_email == email) | (Message.recipient_email == email),
    ).first()
    urls = attachment_urls(decrypt_message(row)) if row else []
    if not 1 <= index <= len(urls):
        raise HTTPException(404, "Фото не найдено")
    path = chat_photo_path(row.sender_email, urls[index - 1])
    if not path.is_file():
        raise HTTPException(404, "Фото не найдено")
    ext = path.suffix[1:]
    return Response(read_photo(path), media_type="image/" + ("jpeg" if ext == "jpg" else ext), headers=PRIVATE)


def normalize_ai_photo(data: bytes) -> bytes:
    with Image.open(BytesIO(data), formats=("JPEG", "PNG", "WEBP", "GIF", "HEIF") if register_heif_opener else ("JPEG", "PNG", "WEBP", "GIF")) as image:
        if image.width * image.height > 25_000_000:
            raise ValueError("Слишком большое разрешение фото. Максимум 25 мегапикселей.")
        image.draft("RGB", (1568, 1568))
        image = ImageOps.exif_transpose(image)
        image.thumbnail((1568, 1568))
        image = image.convert("RGBA")
        background = Image.new("RGB", image.size, "white")
        background.paste(image, mask=image.getchannel("A"))
        result = BytesIO()
        background.save(result, format="JPEG", quality=88)
        return result.getvalue()


def store_ai_photos(email: str, photos: list[bytes]) -> UUID:
    photo_id = uuid4()
    ai_photo_path(email, photo_id).parent.mkdir(mode=0o700, exist_ok=True, parents=True)
    written = []
    try:
        for index in range(len(photos), 0, -1):
            path = ai_photo_path(email, photo_id, index)
            with path.open("xb") as output:
                written.append(path)
                output.write(seal(photos[index - 1], "photo", path.parent.name, path.name))
    except OSError:
        for path in written:
            path.unlink(missing_ok=True)
        raise
    return photo_id


@router.post("/ai-photos")
async def upload_ai_photo(
    file: UploadFile | None = File(None),
    files: list[UploadFile] | None = File(None),
    email: str = Depends(get_current_user),
):
    uploads = ([file] if file is not None else []) + (files or [])
    if not 1 <= len(uploads) <= MAX_AI_PHOTOS:
        raise HTTPException(422, f"Выберите от 1 до {MAX_AI_PHOTOS} фото.")

    remaining = 100 * 1024 * 1024
    photos = []
    for upload in uploads:
        data = await upload.read(remaining + 1)
        if len(data) > remaining:
            raise HTTPException(413, "Общий размер фото превышает 100 МБ.")
        remaining -= len(data)
        try:
            photos.append(await run_in_threadpool(normalize_ai_photo, data))
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        except (OSError, Image.DecompressionBombError) as error:
            raise HTTPException(422, "Не удалось открыть фото. Попробуйте JPEG или PNG.") from error
    photo_id = await run_in_threadpool(store_ai_photos, email, photos)
    return {"id": str(photo_id), "count": len(photos)}


@router.get("/ai-photos/{photo_id}")
async def get_ai_photo(
    photo_id: UUID, index: int = Query(1, ge=1, le=MAX_AI_PHOTOS),
    email: str = Depends(get_current_user),
):
    path = ai_photo_path(email, photo_id, index)
    if not path.is_file():
        raise HTTPException(404, "Фото не найдено")
    return Response(await run_in_threadpool(read_photo, path), media_type="image/jpeg", headers=PRIVATE)

    
