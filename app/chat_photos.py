import re
from hashlib import sha256
from pathlib import Path

CHAT_PHOTO_DIR = Path("instance/chat-photos")


MAX_CHAT_PHOTOS = 5
PHOTO_URL = re.compile(
    r"/uploads/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\.(?:jpe?g|png|gif|webp|heic)"
)


def chat_photo_album(text: str) -> list[str]:
    if not text.startswith("/uploads/") or "\n" not in text:
        return []
    urls = text.split("\n")
    if 2 <= len(urls) <= MAX_CHAT_PHOTOS and all(PHOTO_URL.fullmatch(url) for url in urls):
        return urls
    return []


def attachment_urls(text):
    return [text] if PHOTO_URL.fullmatch(text) else chat_photo_album(text)


def chat_photo_path(email, url):
    if not PHOTO_URL.fullmatch(url):
        raise ValueError("Invalid attachment reference")
    return CHAT_PHOTO_DIR / sha256(email.encode()).hexdigest() / url.removeprefix("/uploads/")
