from hashlib import sha256
from pathlib import Path
from uuid import UUID

from app.crypto import unseal
from app.file_tasks import storage as attachments


AI_PHOTO_PREFIX = "\0omni-ai-photo\n"
AI_PHOTOS_PREFIX = "\0omni-ai-photos:"
AI_PHOTO_PREFIXES = (AI_PHOTO_PREFIX, AI_PHOTOS_PREFIX, attachments.PREFIX)
MAX_AI_PHOTOS = 10
AI_PHOTO_DIR = Path("instance/ai-photos")


def ai_photo_path(email: str, photo_id: UUID, index: int = 1) -> Path:
    owner = sha256(email.encode()).hexdigest()
    suffix = "" if index == 1 else f"-{index}"
    return AI_PHOTO_DIR / owner / f"{photo_id}{suffix}.jpg"


def pack_photo_message(text: str, count: int) -> str:
    prefix = AI_PHOTO_PREFIX if count == 1 else f"{AI_PHOTOS_PREFIX}{count}\n"
    return prefix + text


def unpack_photo_message(content: str) -> tuple[str, int]:
    if body := attachments.unpack(content):
        return body["text"], 0
    if content.startswith(AI_PHOTO_PREFIX):
        return content.removeprefix(AI_PHOTO_PREFIX), 1
    if content.startswith(AI_PHOTOS_PREFIX):
        count, separator, text = content.removeprefix(AI_PHOTOS_PREFIX).partition("\n")
        if separator and count in {str(n) for n in range(2, MAX_AI_PHOTOS+1)}:
            return text, int(count)
    return content, 0


def read_photo(path):
    return unseal(path.read_bytes(), "photo", path.parent.name, path.name)


def read_ai_photos(email: str, photo_id: UUID) -> list[bytes]:
    photos = [read_photo(ai_photo_path(email, photo_id))]
    for index in range(2, MAX_AI_PHOTOS + 1):
        try:
            photos.append(read_photo(ai_photo_path(email, photo_id, index)))
        except FileNotFoundError:
            break
    return photos


def message_text(content: str) -> str:
    return unpack_photo_message(content)[0]
