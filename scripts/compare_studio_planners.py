"""Studio comparisons. Only --deploy-cafe installs the Studio release first."""
import base64
import hashlib
import inspect
import os
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Historical order is required for --resume and --check-flux.
MODELS = ['google/gemini-3.5-flash-lite', 'anthropic/claude-haiku-5.5', 'meta/muse-ember']
QUESTION = 'это мой друг Борис , сделай так будто он сражается с орками в средиземье'


def run_tests(raw, question, models, total=0, saved=None, *, test_key=None):
    import base64, json, os, time, tempfile, httpx, re
    from pathlib import Path
    from unittest.mock import patch
    from dotenv import load_dotenv
    load_dotenv('.env')
    from app.routers import studio
    key = test_key or os.environ['ROUTERAI_API_KEY']
    inputs = [(studio.normalize_ai_photo(base64.b64decode(raw)), 'image/jpeg')]
    original = httpx.Client.post

    def send(client, url, *, json, headers):
        nonlocal total
        stage = 'plan' if url.endswith('/chat/completions') else 'image'
        if stage in stats or total >= 6:
            raise RuntimeError('Stopped')
        if stage == 'plan':
            stats["effort"] = json["reasoning"]["effort"]
        else:
            assert url.endswith('/images') and json['model'] == 'black-forest-labs/flux-3-1-image'
            assert json['quality'] == 'low' and json['n'] == 1
        if stage == 'image' and total + 1.615 > 6:
            raise RuntimeError('Budget')
        stats[stage] = {}
        # Reserve the cost if a request times out or no price is returned.
        reserve = 1.615 if stage == 'image' else 0.5
        total += reserve
        start = time.monotonic()
        response = original(client, url, json=json, headers={**headers, 'X-Title':'Omni Studio comparison'})
        stats[stage].update(seconds=round(time.monotonic()-start,2), status=response.status_code)
        body = response.json()
        if isinstance(body, dict) and 'error' in body:
            err = body['error']
            details = err if isinstance(err, dict) else {}
            msg = str(details.get('message') or (err if isinstance(err,str) else 'Без описания'))
            msg = re.sub(r'https?://\S+|data:\S+|[A-Za-z0-9+/=_-]{64,}', '[скрыто]', msg.replace(key,'[ключ]'))[:400]
            stats[stage].update(code=details.get('code'), message=msg,
                                request_id=body.get('id') or response.headers.get('x-request-id'))
            stats['error'] = f"{stage} · {details.get('code') or response.status_code} · {msg}"
            raise ValueError('RouterAI error')
        response.raise_for_status()
        usage = body.get('usage') or {}
        stats[stage].update(model=body.get('model',json['model']),cost=usage.get('cost'),
                            cached=(usage.get('prompt_tokens_details') or {}).get('cached_tokens'))
        if usage.get('cost') is not None:
            total += float(usage['cost']) - reserve
        if stage == 'image':
            rows = body.get('data')
            first = rows[0] if isinstance(rows,list) and rows else None
            if not isinstance(first,dict) or not first.get('b64_json'):
                err = body.get('error')
                details = err if isinstance(err,dict) else {}
                stats[stage].update(fields=list(body)[:20], item_fields=list(first)[:20] if isinstance(first,dict) else [],
                                    code=details.get('code'), request_id=body.get('id') or response.headers.get('x-request-id'))
                stats['error'] = 'Генератор не вернул b64_json. Код ' + str(details.get('code') or 'не указан')
                raise ValueError('No image')
        return response

    with tempfile.TemporaryDirectory() as temp, patch.object(studio,'DB',Path(temp)/'test.sqlite'), patch.object(httpx.Client,'post',send):
        for model in models:
            if total >= 6:
                break
            effort = saved["effort"] if saved is not None else "medium"
            stats = dict(requested=model, effort=effort)
            try:
                if saved is not None:
                    action, prompt = 'image', saved['prompt']
                    stats.update(plan=saved['plan'], previous_image=saved['image'])
                else:
                    action, prompt = studio.studio_plan(key, question, [], inputs, None, planner=model)
                stats.update(action=action,prompt=prompt)
                if action == 'image' and total < 6:
                    studio.generate('qa',model,prompt,'auto',inputs,key)
                    if 'error' in stats:
                        raise ValueError('No image')
                    with studio.database() as db:
                        data, mime = studio.picture(db,'qa',model,'image')
                    stats.update(mime=mime, data=base64.b64encode(data).decode())
            except Exception as exc:
                stats.setdefault('error', str(exc) if isinstance(exc,RuntimeError) and str(exc)=='Budget' else type(exc).__name__)
            print(json.dumps(stats),flush=True)


def report(folder, question=QUESTION):
    from html import escape
    page = ['<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Omni Studio</title><style>body{background:#16161a;color:#eee;font:16px/1.5 system-ui;margin:3%}main{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,310px),1fr));gap:20px}img{width:100%;border-radius:16px}summary{cursor:pointer;color:#cebfff}article{overflow-wrap:anywhere}</style><h1>Omni Studio</h1>',escape(question),'<main>']
    for path in sorted(folder.glob('*.json')):
        item = json.loads(path.read_text())
        page.append(f'<article><h3>{escape(item["requested"])} · {escape(item["effort"])}</h3>')
        if 'file' in item:
            name = escape(item['file'])
            page.append(f'<a href="{name}"><img src="{name}"></a>')
        for stage,label in [('plan','Промпт'),('image','Генерация')]:
            if stage in item:
                m = item[stage]
                if m.get('code'):
                    page.append(f'<p>Код ошибки RouterAI {escape(str(m["code"]))}</p>')
                price = 'цена неизвестна' if m.get('cost') is None else f'{float(m["cost"]):.3f} ₽'
                page.append(f'<p>{label} · {price} · {m.get("seconds","—")} с · HTTP {m.get("status","—")}</p>')
        page.append(escape(item.get('error',''))+'<details><summary>Ответ посредника</summary>'+escape(item.get('prompt',''))+'</details></article>')
    (folder/'index.html').write_text(''.join(page)+'</main>',encoding='utf8')


def deploy_and_compare(raw, question, models):
    import tarfile
    archive = ROOT / "omni-studio.tar.gz"
    with tarfile.open(archive) as release:
        for name in ("app/routers/studio.py", "app/static/app.html", "app/static/studio.html"):
            if release.extractfile(name).read() != (ROOT / name).read_bytes():
                sys.exit("Архив не совпадает с проектом. Установка отменена.")
    encoded = base64.b64encode(archive.read_bytes()).decode()
    remote = f"""
import base64, os, subprocess, sys, tempfile
with tempfile.TemporaryDirectory(prefix='studio-release-') as folder:
    subprocess.run(['tar','-xzf','-','-C',folder], input=base64.b64decode({encoded!r}), check=True)
    for args in (['--check'], []):
        subprocess.run(['bash',folder+'/install.sh', *args], stdout=sys.stderr, check=True)
os.chdir('/opt/omni-core')
sys.path.insert(0, os.getcwd())
{inspect.getsource(run_tests)}
run_tests({raw!r}, {question!r}, {models!r})
"""
    cmd = ["ssh", "-T", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=10",
           (Path(__file__).resolve().parents[1] / ".omni-host").read_text().strip(), "cd /opt/omni-core && venv/bin/python -u -"]
    print("Установка Studio, затем два теста через API проекта. Без повторов.", flush=True)
    proc = subprocess.run(cmd, input=remote.encode(), stdout=subprocess.PIPE)
    if proc.returncode and not proc.stdout:
        sys.exit("SSH или установка завершились ошибкой. Проверь вывод выше.")
    return [json.loads(line) for line in proc.stdout.splitlines() if line.startswith(b'{"requested":')]


def compare_scene(raw, offline, deploy=False):
    import io
    import httpx
    from contextlib import redirect_stdout
    from unittest.mock import patch
    from dotenv import dotenv_values
    sys.path.insert(0, str(ROOT))
    os.environ.setdefault("DATABASE_URL", "sqlite://")
    os.environ.setdefault("ACCESS_TOKEN_EXPIRE_MINUTES", "60")
    from app.routers import studio

    question = ("Это мой друг Борис. Сделай кадр из фильма, будто он ночью в маленьком кафе "
                "в Токио у окна. Он только что услышал шутку и смеётся, глядя на собеседника "
                "справа за кадром. В руке чашка кофе. За стеклом дождь и огни города. "
                "Хочу живой случайный момент, сохрани его узнаваемым.")
    models = ["anthropic/claude-haiku-5.5", "deepseek/deepseek-v4.1-flash-1214"]
    if offline:
        requests = []

        def capture(client, url, *, json, headers):
            requests.append(json)
            raise RuntimeError("offline")

        with patch.object(httpx.Client, "post", capture):
            for model in models:
                try:
                    studio.studio_plan("offline", question, [], [
                        (studio.normalize_ai_photo(base64.b64decode(raw)), "image/jpeg")
                    ], None, planner=model)
                except RuntimeError as exc:
                    if str(exc) != "offline":
                        raise
        assert [r.pop("model") for r in requests] == models
        efforts = {model: req.pop("reasoning")["effort"] for model, req in zip(models, requests)}
        assert efforts == {"anthropic/claude-haiku-5.5": "medium", "deepseek/deepseek-v4.1-flash-1214": "low"}
        assert requests[0] == requests[1]
        photo = requests[0]["messages"][1]["content"][1]["image_url"]["url"]
        assert photo.startswith("data:image/jpeg;base64,")
        print("Офлайн, данные совпадают", efforts, hashlib.sha256(photo.encode()).hexdigest())
        return

    if deploy:
        results = deploy_and_compare(raw, question, models)
    else:
        key = os.getenv("ROUTERAI_TEST_API_KEY") or dotenv_values(ROOT / ".env").get("ROUTERAI_TEST_API_KEY")
        if not key or not key.strip():
            sys.exit("Нет отдельного ROUTERAI_TEST_API_KEY. Запросы не отправлены.")
        stream = io.StringIO()
        with redirect_stdout(stream):
            run_tests(raw, question, models, test_key=key)
        results = [json.loads(line) for line in stream.getvalue().splitlines()]
    if not results:
        sys.exit("Нет результатов сравнения. Проверь вывод выше.")
    folder = Path(tempfile.mkdtemp(prefix="studio-cafe-"))
    for i, item in enumerate(results):
        if "data" in item:
            suffix = {"image/jpeg":"jpg", "image/png":"png", "image/webp":"webp"}[item["mime"]]
            item["file"] = f"{i}.{suffix}"
            (folder/item["file"]).write_bytes(base64.b64decode(item.pop("data"), validate=True))
        (folder/f"{i}.json").write_text(json.dumps(item, ensure_ascii=False, indent=2))
        print(item["requested"], item.get("error", item.get("action")))
    report(folder, question)
    print(folder/"index.html")
    if deploy and sys.platform == "darwin":
        subprocess.run(["open", str(folder/"index.html")], check=False)
    return int(len(results) != 2 or any("file" not in item for item in results))


if __name__ == '__main__':
    for photo in (Path('/private/tmp/omni-studio.Ak3EOmmg/boris.jpg'),
                  Path.home()/'Desktop/photo_2024-11-26_18-17-09.jpg'):
        try:
            data = photo.read_bytes()
        except OSError:
            continue
        if hashlib.sha256(data).hexdigest() == '89276e5c955e93e39ab630e31a9a21fe66266c72b453a28365587bb989d5409c':
            break
    else:
        sys.exit('Исходное фото Бориса недоступно. Запросы не отправлены.')
    raw = base64.b64encode(data).decode()
    if sys.argv[1:] == ["--deploy-cafe"]:
        sys.exit(compare_scene(raw, False, deploy=True))
    if sys.argv[1:] in (["--cafe"], ["--dry-run"]):
        sys.exit(compare_scene(raw, sys.argv[1] == "--dry-run"))
    if len(sys.argv) != 3 or sys.argv[1] not in ('--resume','--check-flux'):
        sys.exit("Укажи --resume и папку теста. Новый платный запуск отключён.")
    folder = Path(sys.argv[2]).resolve()
    if not (folder/'0.json').is_file():
        sys.exit("Не найден первый отчёт. Запросы не отправлены.")
    remaining = []
    total = 0
    for i, model in enumerate(MODELS):
        path = folder/f'{i}.json'
        if not path.exists():
            remaining.append(model)
            continue
        item = json.loads(path.read_text())
        if item['requested'] != model:
            sys.exit('Отчёт другой серии.')
        for stage, reserve in [('plan',0.5),('image',1.615)]:
            if stage in item:
                cost = item[stage].get('cost')
                total += reserve if cost is None else float(cost)
    saved = None
    if sys.argv[1] == '--check-flux':
        saved = json.loads((folder/'1.json').read_text())
        if saved.get('action') != 'image' or saved.get('image',{}).get('code') != 400 or 'file' in saved:
            sys.exit('Нет неудачного запроса Haiku.')
        # This specific batch has three confirmed zero-cost FLUX responses.
        if folder.name != 'studio-test-ennv30xz' or remaining:
            sys.exit('Нужен исходный отчёт этой серии.')
        remaining = [MODELS[1]]
        total = 1.615 + sum(float(json.loads((folder/f'{i}.json').read_text())['plan']['cost']) for i in range(3))
        marker = folder/'.flux-check'
        if marker.exists():
            sys.exit('Проверка уже запускалась. Повтор отключён.')
        marker.touch(exist_ok=False)
    if not remaining or total >= 6:
        sys.exit('Нет новых запросов в пределах бюджета.')
    script = inspect.getsource(run_tests)+f'\nrun_tests({raw!r},{QUESTION!r},{remaining!r},{total!r},{saved!r})\n'
    print(folder,flush=True)
    with tempfile.TemporaryFile() as inp:
        inp.write(script.encode())
        inp.seek(0)
        cmd = ['ssh','-T',(Path(__file__).resolve().parents[1] / ".omni-host").read_text().strip(),'cd /opt/omni-core && venv/bin/python -u -']
        if os.getenv('ROUTERAI_API_KEY'):
            cmd = [sys.executable,'-u','-']
        with subprocess.Popen(cmd,cwd=ROOT,stdin=inp,stdout=subprocess.PIPE) as proc:
            count = 0
            for line in proc.stdout:
                result = json.loads(line)
                name = MODELS.index(result['requested'])
                if 'data' in result:
                    suffix = {'image/jpeg':'jpg','image/png':'png','image/webp':'webp'}[result['mime']]
                    result['file'] = f'{name}.{suffix}'
                    (folder/result['file']).write_bytes(base64.b64decode(result.pop('data'),validate=True))
                    count += 1
                (folder/f'{name}.json').write_text(json.dumps(result,ensure_ascii=False,indent=2))
                report(folder)
                print(result["requested"],result.get("error","готово"),flush=True)
    if (folder/"index.html").exists():
        print(folder/"index.html")
        subprocess.run(["open",str(folder/"index.html")],check=False)
    sys.exit(proc.returncode or int(count != len(remaining)))
