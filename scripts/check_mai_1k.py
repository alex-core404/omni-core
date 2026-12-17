"""One-off RouterAI probe. Run on the Studio host, without touching Studio data."""
import base64
import io
import os
import sys

import httpx
from dotenv import dotenv_values
from PIL import Image, ImageDraw


def reference():
    img = Image.new("RGB", (1024, 1024), "#a5c4db")
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 610, 1024, 1024), "#395e76")
    draw.polygon([(200, 580), (810, 580), (705, 726), (340, 726)], "#ca3826")
    draw.polygon([(490, 180), (490, 560), (230, 560)], "#fffce7")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


SIZES = {"1:1": "1024x1024", "16:9": "1360x768", "9:16": "768x1360", "3:4": "864x1152"}


def probe(post, key, aspect="auto"):
    # The test reference is square. Keep auto and the old panorama prompt to isolate size.
    requested = SIZES["1:1" if aspect == "auto" else aspect]
    payload = dict(model="microsoft/mai-image-2.7-flash", aspect_ratio=aspect,
                   background="opaque", n=1, size=requested,
                   prompt="Recompose this red sailboat in a wide 2.39:1 cinematic panorama of a mountain lake at sunset.",
                   input_references=[dict(type="image_url", image_url=dict(url=reference()))])
    print(f"MAI Flash · aspect_ratio={aspect} · size={requested} · один запрос", flush=True)
    response = post("https://routerai.ru/api/v1/images", json=payload,
                    headers={"Authorization": "Bearer " + key, "X-Title": "Omni Studio QA"},
                    timeout=180)
    if not response.is_success:
        sys.exit(f"HTTP {response.status_code}. Тест остановлен, повторов нет.")
    body = response.json()
    if body.get("error") or not body.get("data"):
        sys.exit("RouterAI не вернул изображение. Тест остановлен.")
    raw = base64.b64decode(body["data"][0]["b64_json"])
    with Image.open(io.BytesIO(raw)) as img:
        cost = (body.get("usage") or {}).get("cost")
        price = "цена неизвестна" if cost is None else f"{cost} ₽"
        print(f"{img.width} × {img.height}, {img.width * img.height / 1e6:.3f} Мп, {price}", flush=True)
        if f"{img.width}x{img.height}" == requested:
            return "Размер совпал. Один результат не гарантирует лимит."
        if img.width * img.height > 1_100_000:
            return "Размер не совпал, результат превышает 1,1 Мп."
        return "Размер не совпал, результат в пределах 1,1 Мп."


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--aspect", choices=["auto", *SIZES], default="auto")
    args = parser.parse_args()
    env = dotenv_values(".env")
    key = next((os.getenv(k) or env.get(k) for k in ("ROUTERAI_TEST_API_KEY", "ROUTERAI_API_KEY")
                if os.getenv(k) or env.get(k)), None)
    if not key:
        sys.exit("Нет ключа RouterAI.")
    try:
        print(probe(httpx.post, key, args.aspect))
    except Exception as exc:
        sys.exit(f"{type(exc).__name__}. Тест остановлен без повтора.")
