"""Private attachments are reachable only through a live message in the owner's AI chat."""
import json
import os
from hashlib import sha256
from pathlib import Path
from uuid import uuid4, UUID

from app.crypto import seal, unseal

PREFIX = "\0omni-files-v1\n"
ROOT = Path("instance/ai-files")
MB = 1024 * 1024


def pack(text, files, job=False):
    return PREFIX + json.dumps(dict(text=text, files=files, job=job), ensure_ascii=False)


def unpack(content):
    return json.loads(content[len(PREFIX):]) if content.startswith(PREFIX) else None


def folder(owner):
    return ROOT / sha256(owner.encode()).hexdigest()


def write(owner, key, data):
    parent = folder(owner)
    parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    tmp = parent / str(uuid4())
    try:
        tmp.write_bytes(seal(data, "ai-file", owner, key))
        os.replace(tmp, parent / key)
    finally:
        tmp.unlink(missing_ok=True)


def read(owner, key):
    if not (key.startswith("job-") and key[4:].isdigit()) and str(UUID(key)) != key:
        raise ValueError("Invalid file key")
    return unseal((folder(owner) / key).read_bytes(), "ai-file", owner, key)


def save(owner, name, data, preview=""):
    key = str(uuid4())
    write(owner, key, data)
    return dict(name=name, size=len(data), key=key, preview=preview[:1800])


def public(files):
    return [dict(name=f["name"], size=f["size"]) for f in files]


def discard(owner, files):
    for item in files:
        (folder(owner) / str(UUID(item["key"]))).unlink(missing_ok=True)


def status_key(mid):
    return f"job-{mid}"


def status(owner, mid, label, finished=False):
    write(owner, status_key(mid), json.dumps(dict(label=label, finished=finished)).encode())
