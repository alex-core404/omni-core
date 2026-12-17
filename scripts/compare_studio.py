"""One-off portrait comparison. Run locally with venv/bin/python scripts/compare_studio.py."""
import argparse
import base64
import html
import inspect
import io
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
TASKS = [
    "Замени только фон на вечерний Петербург с огнями набережной в мягком расфокусе. Сохрани лицо, веснушки, ракурс, волосы и одежду без изменений.",
    "Сделай деловой поясной портрет этой же женщины в тёмно-синем жакете с белой рубашкой в светлой студии. Взгляд прямо в камеру, голова без наклона. Сохрани возраст, черты лица, веснушки и цвет волос. Без ретуши.",
]
MODELS = [('black-forest-labs/flux-3-1-image', q) for q in ('low', 'high')] + [('openai/gpt-image-2.6-flare','medium')]


def remote(ref, tasks, models, completed=(), total=0):
    import os, sys, json, time, httpx
    from dotenv import load_dotenv
    load_dotenv('.env')
    key = os.getenv('ROUTERAI_API_KEY')
    if not key:
        sys.exit('Нет ключа RouterAI')
    with httpx.Client(timeout=180, headers={'Authorization': 'Bearer '+key, 'X-Title':'Omni Studio comparison'}) as client:
        jobs = [(i, prompt, model, quality) for i, prompt in enumerate(tasks) for model, quality in models]
        # Complete FLUX comparisons even when GPT is temporarily rate-limited.
        jobs.sort(key=lambda job: job[2].startswith('openai/'))
        for i, prompt, model, quality in jobs:
            if (i, model, quality) in completed:
                continue
            if total >= 20:
                sys.exit('Достигнут порог расходов.')
            print(i+1, model, quality, file=sys.stderr, flush=True)
            payload = dict(model=model, prompt=prompt, n=1, quality=quality, aspect_ratio='1:1', resolution='1K',
                           input_references=[dict(type='image_url', image_url=dict(url='data:image/png;base64,'+ref))])
            started = time.monotonic()
            try:
                res = client.post('https://routerai.ru/api/v1/images', json=payload)
                res.raise_for_status()
                data = res.json()
                cost = (data.get('usage') or {}).get('cost')
                img = data['data'][0]['b64_json']
                if not img or cost is None:
                    sys.exit('Нет изображения или данных о цене. Тест остановлен.')
                total += float(cost)
                print(json.dumps([i, model, quality, cost, round(time.monotonic()-started,1), img.split(',')[-1]]), flush=True)
                print('Расход за тест, ₽',round(total,3),file=sys.stderr,flush=True)
                if total >= 20:
                    sys.exit('Расход достиг 20 ₽. Новых запросов не будет.')
            except httpx.HTTPStatusError as e:
                retry = e.response.headers.get("retry-after", "")
                if e.response.status_code == 429 and retry.isdigit():
                    print("Повтор возможен через", retry, "с", file=sys.stderr)
                sys.exit('RouterAI HTTP '+str(e.response.status_code))
            except Exception as e:
                sys.exit('Ошибка '+type(e).__name__+'. Повтор отключён.')


def report(folder, results):
    page = ['''<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Omni • Слепое сравнение</title><style>body{background:#16161a;color:#eee;font:16px/1.5 system-ui;margin:4%}section{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}img{width:100%;border-radius:16px;display:block}button,summary{font:inherit;color:#dacaff;cursor:pointer;background:#302a3d;border:0;border-radius:12px;padding:10px;margin:12px 0}article.pick{outline:2px solid #d5c2ff;border-radius:16px}article{text-align:center}details{margin-top:30px}@media(max-width:800px){section{grid-template-columns:1fr 1fr}}</style>
<h1>Omni Studio · Сравнение</h1><p>Открой снимок для увеличения. Сравни форму глаз, нос, линию подбородка и текстуру кожи. Выбери лучший вариант в каждой строке, затем открой результаты.</p>''']
    answers = []
    for i, task in enumerate(TASKS):
        group = [r for r in results if r[0]==i]
        if not group:
            continue
        secrets.SystemRandom().shuffle(group)
        page.append(f'<h3>{i+1}. {task}</h3><section><article><a target="_blank" href="source.png"><img src="source.png"></a>Оригинал</article>')
        for letter, (_, model, quality, cost, elapsed, name) in zip('ABC', group):
            page.append(f'''<article><a target="_blank" href="{name}"><img src="{name}"></a><button onclick="this.closest('section').querySelectorAll('article').forEach(a=>a.classList.remove('pick'));this.parentNode.classList.add('pick')">{letter}</button></article>''')
            answers.append(f'{i+1}{letter} · {html.escape(model)} {quality} · {float(cost):.3f} ₽ · {elapsed} с')
        page.append('</section>')
    page.append('<details><summary>Показать модели и стоимость</summary>'+'<br>'.join(answers)+f'<p>Всего {sum(float(r[3]) for r in results):.3f} ₽</p></details>')
    (folder/'index.html').write_text(''.join(page),encoding='utf8')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--resume', type=Path)
    parser.add_argument('--flux-only', action='store_true', help='Пропустить обращения к GPT')
    args = parser.parse_args()
    models = MODELS[:2] if args.flux_only else MODELS
    requested = {(i, model, q) for i in range(len(TASKS)) for model, q in models}
    folder = args.resume or Path(tempfile.mkdtemp(prefix='studio-test-',dir=ROOT/'design'))
    results = []
    if args.resume:
        results = json.loads((folder/'metrics.json').read_text())
    with Image.open(ROOT/'design/studio/gallery.png') as sheet:
        assert sheet.size == (1536,1024)
        buf = io.BytesIO()
        sheet.crop((2,2,510,510)).save(buf,format="PNG")
    if args.resume:
        if (folder/'source.png').read_bytes() != buf.getvalue():
            sys.exit('Исходник отличается, остановка.')
    else:
        (folder/'source.png').write_bytes(buf.getvalue())
    ref = base64.b64encode(buf.getvalue()).decode()
    completed = [(r[0],r[1],r[2]) for r in results]
    total = sum(float(r[3]) for r in results)
    if requested.issubset(completed) or total >= 20:
        sys.exit('Тест завершён или достигнут порог расходов.')
    script = inspect.getsource(remote)+f'\nremote({ref!r},{TASKS!r},{models!r},{completed!r},{total!r})\n'
    with tempfile.TemporaryFile() as inp:
        inp.write(script.encode())
        inp.seek(0)
        with subprocess.Popen(['ssh','-T',(Path(__file__).resolve().parents[1] / ".omni-host").read_text().strip(),'cd /opt/omni-core && venv/bin/python -u -'],stdin=inp,stdout=subprocess.PIPE) as proc:
            for line in proc.stdout:
                i, model, quality, cost, elapsed, raw = json.loads(line)
                name = secrets.token_hex(5)+'.png'
                with Image.open(io.BytesIO(base64.b64decode(raw,validate=True))) as im:
                    print(im.size, flush=True)
                    im.save(folder/name)
                results.append([i,model,quality,cost,elapsed,name])
                (folder/'metrics.json').write_text(json.dumps(results,indent=2))
                report(folder,results)
    if results:
        print(folder/'index.html')
        subprocess.run(['open',str(folder/'index.html')],check=False)
    return proc.returncode or int(not requested.issubset(tuple(r[:3]) for r in results))


if __name__ == '__main__':
    sys.exit(main())
