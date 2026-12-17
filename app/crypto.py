"""Authenticated storage. Only the offline migration can read legacy formats."""
import base64
import json
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from dotenv import load_dotenv

load_dotenv()
MAGIC = b"\x00omni:v1:"
PREFIX = "omni:v1:"


def master_key():
    try:
        key = base64.b64decode(os.environ["OMNI_DATA_KEY"], validate=True)
        if len(key) == 32:
            return key
    except (KeyError, ValueError):
        pass
    raise RuntimeError("OMNI_DATA_KEY must be 32 random bytes encoded in base64")


def cipher(domain, owner):
    info = json.dumps(["omni:v1", domain, owner]).encode()
    return AESGCM(HKDF(algorithm=SHA256(), length=32, salt=None, info=info).derive(master_key()))


def seal(data, domain, owner, *context):
    nonce = os.urandom(12)
    return MAGIC + nonce + cipher(domain, owner).encrypt(nonce, data, json.dumps(context).encode())


def unseal(data, domain, owner, *context):
    if not data.startswith(MAGIC):
        raise ValueError("Unrecognized encrypted data. Check storage migration.")
    payload = data[len(MAGIC):]
    return cipher(domain, owner).decrypt(payload[:12], payload[12:], json.dumps(context).encode())


def seal_text(text, *scope):
    return PREFIX + base64.b64encode(seal(text.encode(), *scope)).decode()


def open_text(value, *scope):
    if value is None:
        return None
    if not value.startswith(PREFIX):
        raise ValueError("Unrecognized protected text. Check storage migration.")
    return unseal(base64.b64decode(value[len(PREFIX):], validate=True), *scope).decode()


def message_scope(row):
    return "message", (row.sender_email, row.recipient_email, row.chat_with), row.client_id


def encrypt_message(row, text):
    return seal_text(text, *message_scope(row))


def decrypt_message(row):
    return open_text(row.content, *message_scope(row))
