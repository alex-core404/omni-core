"""One fixed paid RouterAI comparison. Reopening it reuses server-side attempts."""
import ast
import base64
import html
import inspect
import json
import random
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
QUESTION = "Создай маленького грустного робота, который впервые увидел живой цветок на заброшенной планете. Как кадр из дорогого мультфильма."
MODELS = ["deepseek/deepseek-v4.1-flash-1214", "meta/muse-ember-1.1",
          "openai/gpt-6.1-terra", "google/gemini-3.8-flash"]


def run(models, question, guide, folder, photo=None, aspect="16:9", saved=None):
    import base64, json, os, re, sys, time
    from pathlib import Path
    import httpx
    from dotenv import load_dotenv
    load_dotenv(".env")
    key = os.environ["ROUTERAI_API_KEY"]
    folder = Path(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    context = dict(history=[], active_image=False, images=int(bool(photo)), message=question)
    messages = [dict(role="system", content=guide),
                dict(role="user", content=[dict(type="text", text=json.dumps(context, ensure_ascii=False))])]
    extra = {}
    if photo:
        from PIL import Image
        from io import BytesIO
        with Image.open(BytesIO(base64.b64decode(photo))) as img:
            img.thumbnail((768, 768))
            buf = BytesIO()
            img.convert("RGB").save(buf, "JPEG", quality=86)
        def ref(data):
            return dict(type="image_url", image_url=dict(url="data:image/jpeg;base64," + data))
        messages[1]["content"].append(ref(base64.b64encode(buf.getvalue()).decode()))
        extra["input_references"] = [ref(photo)]
    rows = []
    with httpx.Client(timeout=httpx.Timeout(600, connect=10), headers={
            "Authorization": "Bearer " + key, "X-Title": "Omni Studio comparison"}) as client:
        for i, model in enumerate(models):
            path = folder / f"{i}.json"
            if path.exists():
                rows.append(json.loads(path.read_text()))
                continue
            row = dict(model=model, error="Попытка уже начата. Повтор отключён.")
            with path.open("x") as f:
                json.dump(row, f)
            rows.append(row)
            def save():
                tmp = path.with_suffix(".tmp")
                tmp.write_text(json.dumps(row))
                tmp.replace(path)

            def call(stage, endpoint, payload):
                print(f"{i+1}/4 · {stage}", file=sys.stderr, flush=True)
                start = time.monotonic()
                response = client.post("https://routerai.ru/api/v1/" + endpoint, json=payload)
                row[stage] = dict(seconds=round(time.monotonic()-start, 2), status=response.status_code)
                response.raise_for_status()
                body = response.json()
                row[stage]["cost"] = (body.get("usage") or {}).get("cost")
                save()
                if body.get("error"):
                    raise ValueError()
                return body

            try:
                if saved is not None:
                    row["prompt"] = saved[i]["prompt"]
                else:
                    body = call("Промпт", "chat/completions", dict(model=model, max_tokens=3072,
                        reasoning={"effort":"low"}, response_format={"type":"json_object"}, messages=messages))
                    choice = body["choices"][0]
                    if choice.get("finish_reason") in ("length", "content_filter"):
                        raise ValueError()
                    raw = choice["message"]["content"]
                    if isinstance(raw, list):
                        raw = "".join(p["text"] for p in raw if p.get("type") == "text")
                    plan = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.I))
                    row["prompt"] = plan["text"].strip()
                    if plan["action"] != "image" or not 1 <= len(row["prompt"]) <= 5000:
                        raise ValueError()
                save()
                result = call("Картинка", "images", dict(model="openai/gpt-image-2.5-sunburst",
                    prompt=row["prompt"], quality="medium" if saved is not None else "low", resolution="1K", aspect_ratio=aspect,
                    n=1, output_format="png", background="opaque", **extra))
                image = result["data"][0]["b64_json"]
                if not base64.b64decode(image, validate=True).startswith(b"\x89PNG\r\n\x1a\n"):
                    raise ValueError()
                row["image"] = image
                del row["error"]
            except Exception as exc:
                row["error"] = type(exc).__name__
                if isinstance(exc, httpx.HTTPStatusError):
                    row["error"] += f" HTTP {exc.response.status_code}"
                    if exc.response.status_code in (401, 402, 403, 429):
                        save()
                        break
            save()
    return rows


def gallery(rows, title="Первый цветок", question=QUESTION, aspect="16:9", paired=False):
    modes = "Стандарт и Детальный" if paired else "Стандарт"
    costs = []
    cards = []
    for i, row in enumerate(rows, 1):
        info = [html.escape(row["model"]), html.escape(row.get("prompt", ""))]
        for stage in ("Промпт", "Картинка"):
            if stage in row:
                stage_data = row[stage]
                cost = stage_data.get("cost")
                price = "цена неизвестна"
                if cost is not None:
                    costs.append(float(cost))
                    price = f"{float(cost):.4f} ₽"
                info.append(f"{stage} · {price} · {float(stage_data['seconds']):.2f} с")
        view = html.escape(row.get("error", ""))
        if "image" in row:
            data = base64.b64encode(base64.b64decode(row["image"], validate=True)).decode()
            view = f'<img alt="Кадр {i}" src="data:image/png;base64,{data}">'
        label = f"Кадр {i}"
        if paired:
            label = f"Кадр {(i+1)//2} · " + ("Стандарт" if i % 2 else "Детальный")
        cards.append(f'<article><h2>{label}</h2>{view}<section><p>' + '</p><p>'.join(info) + '</p></section></article>')
    layout = "main{grid-template-columns:repeat(2,minmax(0,1fr))}@media(max-width:720px){main{grid-template-columns:1fr}}" if paired else ""
    return """<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Omni · """ + html.escape(title) + """</title><style>
body{background:#121219;color:#f4f3fc;font:16px/1.5 system-ui;margin:3vw}main{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(520px,100%),1fr));gap:22px}
img{width:100%;border-radius:16px}button{background:#cfc0ff;padding:12px 20px;border:0;border-radius:22px;font:inherit;cursor:pointer}
section{display:none;overflow-wrap:anywhere}.show section{display:block}p{color:#c8c6dc}""" + layout + """</style>
<h1>""" + html.escape(title) + """</h1><p>""" + html.escape(question) + f"""</p><p>Sunburst · {modes} · {aspect} · По известным списаниям {sum(costs):.4f} ₽</p>
<button onclick="this.textContent=document.body.classList.toggle('show')?'Скрыть авторов':'Показать авторов и промпты'">Показать авторов и промпты</button>
<main>{''.join(cards)}</main></html>"""


def studio_costs(owner):
    import sqlite3, sys, time
    try:
        db = sqlite3.connect("file:instance/studio/gallery.sqlite3?mode=ro", uri=True)
        rows = db.execute("""
            SELECT w.aspect, CASE WHEN w.parent IS NOT NULL THEN 'продолжение'
                WHEN EXISTS (SELECT 1 FROM pictures p WHERE p.owner=w.owner AND p.id=w.id
                    AND p.kind='source') THEN 'загрузка' ELSE 'текст' END AS kind,
                COUNT(*), MIN(w.cost), AVG(w.cost), MAX(w.cost), AVG(m.plan_cost)
            FROM works w JOIN studio_generators g ON g.owner=w.owner AND g.id=w.id
            LEFT JOIN studio_metrics m ON m.owner=w.owner AND m.id=w.id
            WHERE w.owner=? AND w.created>=? AND w.quality='low' AND g.generator='sunburst'
                AND w.state='ready' AND w.cost IS NOT NULL
            GROUP BY 1,2 ORDER BY 1,2
        """, (owner, time.time()-48*3600)).fetchall()
        db.close()
        print("Studio · Стандарт за 48 ч · формат / тип / количество / мин, среднее, макс ₽ / средний промпт ₽", file=sys.stderr)
        for aspect, kind, n, lo, avg, hi, plan in rows:
            print(aspect, kind, n, f"{lo:.3f} {avg:.3f} {hi:.3f}",
                  round(plan, 3) if plan is not None else "—", file=sys.stderr)
        if not rows:
            print("Нет подходящих работ", file=sys.stderr)
    except sqlite3.Error as error:
        print("Сверка Studio недоступна", type(error).__name__, file=sys.stderr)


if __name__ == "__main__":
    if sys.argv[1:] not in ([], ["whale"], ["race"], ["costs"], ["cannes"], ["pilot"], ["salmon"], ["krieg"], ["krieg-original"], ["krieg-compare"]):
        sys.exit("Запуск: venv/bin/python scripts/robot_blind.py [whale|race|costs|cannes|pilot|salmon|krieg|krieg-original|krieg-compare]")
    scene = sys.argv[1] if len(sys.argv) > 1 else "robot"
    title, question, seed = "Первый цветок", QUESTION, 17261217
    photo, aspect = None, "16:9"
    paired = scene == "krieg-compare"
    if paired or scene == "krieg-original":
        title, seed = "Криговец", 154920
        question = "Сгенерируй мне как криговец заставляет копать богов хаоса и императора человечества траншеи"
    if scene == "krieg":
        title, seed = "Наряд вне очереди", 641073
        question = ("Создай ироничную сцену во вселенной Warhammer 40 000. Обычный криговец "
                    "из Корпуса Смерти Крига заставляет всех четырёх богов Хаоса и Императора "
                    "Человечества копать траншею. Кхорн, Тзинч, Нургл, Слаанеш и Император "
                    "сами орудуют лопатами в грязи, а криговец деловито проверяет их работу. "
                    "Покажи всех шестерых в одном кадре. Для криговца это самый обычный рабочий день.")
    if scene == "salmon":
        title, seed = "Лосось на кухне", 312906
        question = ("Создай красивый кинематографичный кадр. На кухне повар нарезает филе лосося "
                    "тонкими ломтиками. Рядом на столешнице стоит маленький мультяшный лосось "
                    "и наблюдает за происходящим. Поймай момент, когда до него доходит, "
                    "что именно нарезает повар. Передай его реакцию через взгляд, мимику и позу.")
    sources = {"cannes": "97064347-cb79-4246-9071-82c40423101f.jpeg",
               "pilot": "6a8838b8-6705-49ac-84c4-1523890ee942.jpeg"}
    if scene in sources:
        sys.path.insert(0, str(ROOT))
        from app.routers.upload import normalize_ai_photo
        source = Path.home() / "Downloads" / sources[scene]
        photo = base64.b64encode(normalize_ai_photo(source.read_bytes())).decode()
    if scene == "pilot":
        title, seed = "После финиша", 550812
        question = ("Сделай моего брата с фотографии пилотом Формулы-1 после победы в ночной гонке. "
                    "Он идёт по пит-лейну в гоночном комбинезоне, держит шлем под мышкой "
                    "и на ходу оборачивается к фотографу с лёгкой улыбкой. "
                    "Вокруг вспышки камер, позади болид и ликующая команда. "
                    "Сохрани его черты лица, возраст и стрижку. "
                    "Горизонтальный кадр по пояс, как настоящая спортивная фотография.")
    if scene == "cannes":
        title, seed, aspect = "Красная дорожка в Каннах", 851902, "3:4"
        question = ("Перенеси девушку с фотографии на красную дорожку Каннского кинофестиваля. "
                    "Она в элегантном вечернем платье и дорогих украшениях, слегка повернулась "
                    "к фотографам в свете вспышек. Сохрани её лицо, возраст и естественную улыбку. "
                    "Вертикальный портрет по пояс, как настоящий репортажный снимок с премьеры.")
    if scene == "whale":
        title, seed = "Ночная смена", 18125713
        question = ("Ночь. В маленькой круглосуточной закусочной у окна сидит уставшая официантка "
                    "с чашкой кофе. За окном между многоэтажками медленно проплывает огромный кит. "
                    "Она единственная, кто его заметил. Сделай как фотореалистичный кадр из дорогого кино.")
    if scene == "race":
        title, seed = "Большая гонка", 724135
        question = ("Сделай рекламный постер гонки улиток после дождя. Две настоящие улитки "
                    "мчатся к финишу по садовой дорожке, а на трибунах сходят с ума жуки-болельщики. "
                    "Сними это так, будто решается судьба чемпионата мира по Формуле-1. "
                    "Единственная надпись на постере — «БЫСТРЕЕ НЕКУДА».")
    tree = ast.parse((ROOT / "app/routers/studio.py").read_text())
    guide = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                 and getattr(n.targets[0], "id", "") == "STUDIO_GUIDE")
    code = "import json\n" + inspect.getsource(run) + (
        f"\nprint(json.dumps(run({MODELS!r},{question!r},{guide!r},'/root/omni-{scene}-20261217-v1',{photo!r},{aspect!r})))")
    if paired:
        code = "import json, sys\n" + inspect.getsource(run) + f"""
models = {MODELS!r}
folder = '/root/omni-krieg-original-20261217-v1'
standard = run(models, {question!r}, {guide!r}, folder)
if len(standard) != len(models) or any(row.get('model') != model or not row.get('image') or not row.get('prompt')
                                        for row, model in zip(standard, models)):
    sys.exit('Стандарт ещё не завершён или есть ошибка. Детальный режим не запускался.')
print('Детальный · те же промпты', file=sys.stderr)
medium = run(models, '', '', folder + '-medium', saved=standard)
pairs = []
for i, row in enumerate(standard):
    other = medium[i] if i < len(medium) else dict(model=models[i], error='Пропущено')
    if other.get('image') and (other['model'] != row['model'] or other['prompt'] != row['prompt']):
        sys.exit('Промпты не совпадают')
    pairs.append([row, other])
print(json.dumps(pairs))
"""
    if scene in ("race", "costs"):
        owner = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                     and getattr(n.targets[0], "id", "") == "STUDIO_OWNER")
        audit = inspect.getsource(studio_costs) + f"\nstudio_costs({owner!r})\n"
        code = audit if scene == "costs" else audit + code
    result = subprocess.run(["ssh", "-T", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=10",
        "-o", "ServerAliveInterval=20", (Path(__file__).resolve().parents[1] / ".omni-host").read_text().strip(), "cd /opt/omni-core && umask 077 && venv/bin/python -"],
        input=code.encode(), stdout=subprocess.PIPE)
    if result.returncode:
        sys.exit("Нет отчёта. После восстановления связи запусти ту же команду.")
    if scene == "costs":
        sys.exit(0)
    rows = json.loads(result.stdout)
    random.Random(seed).shuffle(rows)
    if paired:
        rows = [item for pair in rows for item in pair]
    folder = ROOT / f"design/{scene}-test"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    page = folder / "index.html"
    page.write_text(gallery(rows, title, question, aspect, paired))
    print("Получено изображений", sum("image" in row for row in rows), "из", 8 if paired else 4, page)
    if sys.platform == "darwin":
        subprocess.run(["open", str(page)])
