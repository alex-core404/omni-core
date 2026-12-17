"""Read-only Omni storage audit. Run from the project root on the Mac."""
import ast
import hashlib
import subprocess
from pathlib import Path

FILES = ['crypto.py','main.py','database.py','models/message.py','models/user.py',
         'routers/auth.py','routers/chat.py','routers/studio.py','routers/upload.py','ai_photos.py']
REMOTE = r'''
import ast, hashlib, os, sys
from pathlib import Path
from dotenv import dotenv_values
for name, digest in expected.items():
    p = Path("app") / name
    print(name, "совпадает" if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest()==digest else "отличается или отсутствует")
db=Path("instance/studio/gallery.sqlite3")
if db.is_file():
    with db.open("rb") as f:
        print("Studio:", "обычный заголовок SQLite" if f.read(16)==b"SQLite format 3\0" else "формат неизвестен")
    print("Права файла Studio:", oct(db.stat().st_mode & 0o777))
tree=ast.parse(Path("app/crypto.py").read_text())
defaults=[n.args[1].value for n in ast.walk(tree) if isinstance(n,ast.Call) and
    getattr(n.func,"attr","")=="getenv" and len(n.args)>1 and
    getattr(n.args[0],"value",None)=="AES_SECRET_KEY" and isinstance(n.args[1],ast.Constant)]
def status(value):
    if not value:
        return "не задан"
    key=value.encode()[:32]
    if any(key==s.encode()[:32] for s in defaults if isinstance(s,str)):
        return "совпадает со встроенным"
    return "отдельный, длина допустима" if len(key) in (16,24,32) else "некорректная длина"
env=dotenv_values(".env",interpolate=False)
name="AES_SECRET_KEY"
val=env.get(name)
print("Ключ в .env:", "есть подстановка, проверить отдельно" if val and "${" in val else status(val))
found=False
for p in Path("/proc").glob("[0-9]*"):
    try:
        if (p/"cwd").resolve()!=Path.cwd() or int(p.name)==os.getpid(): continue
        command=(p/"cmdline").read_bytes()
        if not any(t in command for t in (b"uvicorn",b"gunicorn",b"app.main:app")): continue
        initial=dict(s.split(b"=",1) for s in (p/"environ").read_bytes().split(b"\0") if b"=" in s)
        print("Ключ при запуске процесса",p.name, status(initial.get(name.encode(),b"").decode()))
        found=True
    except (OSError,UnicodeError,RuntimeError):
        continue
if not found: print("Процесс Omni не найден, окружение запуска не проверено")
'''
if __name__ == '__main__':
    expected={name:hashlib.sha256((Path('app')/name).read_bytes()).hexdigest() for name in FILES}
    payload='expected='+repr(expected)+'\n'+REMOTE
    ast.parse(payload)
    raise SystemExit(subprocess.run(['ssh','-T','-o','StrictHostKeyChecking=yes',(Path(__file__).resolve().parents[1] / ".omni-host").read_text().strip(),
        'cd /opt/omni-core && venv/bin/python -'],input=payload,text=True).returncode)
