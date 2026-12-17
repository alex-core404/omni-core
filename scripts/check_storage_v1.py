"""Read-only deployment check. No row contents, secret values or hashes printed."""
import hashlib
from pathlib import Path
import subprocess

REMOTE = r'''
import base64, hashlib, sqlite3, subprocess
from pathlib import Path
for name, digest in expected.items():
    p = Path(name)
    if not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest() != digest:
        print("Отличается или отсутствует:", name)
print("Проверено файлов:", len(expected))
pid = subprocess.check_output(["systemctl","show","omni.service","-p","MainPID","--value"],text=True).strip()
if pid.isdigit() and int(pid):
    proc = Path("/proc") / pid
    if (proc/"cwd").resolve() == Path.cwd():
        vals = [s.partition(b"=")[2] for s in (proc/"environ").read_bytes().split(b"\0") if s.startswith(b"OMNI_DATA_KEY=")]
        try:
            ok = len(vals)==1 and len(base64.b64decode(vals[0], validate=True))==32
        except ValueError:
            ok=False
        print("OMNI_DATA_KEY в окружении запуска, корректный формат:",ok)
    else:
        print("Неожиданный каталог службы")
else:
    print("Служба не запущена")
keyfile=Path("/etc/omni/storage.env")
if keyfile.is_file():
    print("Права файла ключа:",oct(keyfile.stat().st_mode & 0o777))
p=Path("instance/studio/gallery.sqlite3")
if p.is_file():
    db=sqlite3.connect(p.resolve().as_uri()+"?mode=ro",uri=True)
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA query_only=ON")
    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    print("Метка миграции Studio:", "omni_storage_v1" in tables)
    for t,c in [('works','prompt'),('studio_turns','question'),('studio_turns','answer'),('studio_prompts','prompt'),('studio_metrics','prompt'),('pictures','data')]:
        if t not in tables:
            print("Нет таблицы",t)
            continue
        prefix=b"\x00omni:v1:" if t=="pictures" else "omni:v1:"
        count,missing=db.execute(f"SELECT count(*),count(CASE WHEN substr({c},1,?)<>? THEN 1 END) FROM {t} WHERE {c} IS NOT NULL",(len(prefix),prefix)).fetchone()
        print(t,c,"всего",count,"без метки шифрования",missing)
    db.close()
else:
    print("База Studio отсутствует")
'''
if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    names = [line.split()[1] for line in (root/"scripts/storage.before").read_text().splitlines() if line.strip()]
    names.append("app/routers/auth.py")
    hashes = {name:hashlib.sha256((root/name).read_bytes()).hexdigest() for name in names}
    payload = "expected="+repr(hashes)+"\n"+REMOTE
    compile(payload,"storage_check","exec")
    raise SystemExit(subprocess.run(["ssh","-T","-o","StrictHostKeyChecking=yes","-o","ConnectTimeout=10",
        (Path(__file__).resolve().parents[1] / ".omni-host").read_text().strip(),"cd /opt/omni-core && venv/bin/python -IB -"],input=payload,text=True).returncode)
