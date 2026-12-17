"""Single-host release. Back up encrypted data before touching the installed code."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from install_storage import ROOT, STAGE, UNIT, backup, check_jobs, health, pg_environment, require, run

NEW = ("app/controls.py","app/static/admin.html")
CHECK_ONLY = {"app/routers/auth.py","app/file_tasks/engine.py"}
PIN = Path("instance/admin-owner.json")


def config():
    pid = subprocess.check_output(["systemctl","show",UNIT,"-p","MainPID","--value"],text=True).strip()
    require(pid.isdigit() and int(pid)>0,"Сервис не запущен")
    proc = Path("/proc")/pid
    require((proc/"cwd").resolve()==ROOT,"Другой каталог сервиса")
    for item in (proc/"environ").read_bytes().split(b"\0"):
        if item.startswith((b"DATABASE_URL=",b"OMNI_DATA_KEY=")):
            k,v = item.decode().split("=",1)
            os.environ[k]=v
    load_dotenv(ROOT/".env")
    require(os.getenv("OMNI_DATA_KEY"),"Не найден ключ хранилища")
    return os.environ["DATABASE_URL"]


def check_files():
    files = []
    for line in (STAGE/"scripts/admin.before").read_text().splitlines():
        expected,name = line.split()
        path = Path(name)
        require(path.is_file() and not path.is_symlink(),f"Проверьте {name}")
        accepted = {expected}
        if name=="app/routers/studio.py":
            accepted.add("8ab4b78faa82ad8c5286521c37380127d548ccb29804f502466b614b35bdf7d3")
        if name not in CHECK_ONLY:
            accepted.add(hashlib.sha256((STAGE/path).read_bytes()).hexdigest())
            files.append(path)
        require(hashlib.sha256(path.read_bytes()).hexdigest() in accepted,f"Версия отличается — {name}")
    for name in NEW:
        path=Path(name)
        require(not path.is_symlink() and (not path.exists() or path.read_bytes()==(STAGE/path).read_bytes()),
                f"Уже существует другая версия {name}")
        files.append(path)
    return files


def test():
    for path in Path("app").rglob("*.py"):
        dest=STAGE/path
        if not dest.exists():
            dest.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(path,dest)
    env=dict(os.environ,DATABASE_URL="sqlite://",ACCESS_TOKEN_EXPIRE_MINUTES="60",
             PYTHONPATH=str(STAGE),PYTHON_DOTENV_DISABLED="1",ROUTERAI_API_KEY="",SERPER_API_KEY="")
    env.pop("OMNI_DATA_KEY",None)
    run(sys.executable,"-B","-m","unittest","discover","-s","tests",cwd=STAGE,env=env)


def owner(url):
    from ast import parse, literal_eval, Assign
    tree=parse((STAGE/"app/routers/studio.py").read_text())
    target=next(literal_eval(n.value) for n in tree.body if isinstance(n,Assign)
                and getattr(n.targets[0],"id","")=="STUDIO_OWNER")
    with create_engine(url).connect() as db:
        ids=[uid for uid,email in db.execute(text("SELECT id,email FROM users"))
             if hashlib.sha256(email.encode()).hexdigest()==target]
    require(len(ids)==1,"Не найден единственный владелец Studio. Установка остановлена.")
    pin=[ids[0],target]
    require(not PIN.exists() or json.loads(PIN.read_text())==pin,"Владелец уже назначен другому аккаунту")
    return pin


def busy():
    check_jobs()
    for path in Path("instance/ai-files").glob("*/job-*"):
        if time.time()-path.stat().st_mtime < 930:
            from app.crypto import unseal
            status=json.loads(unseal(path.read_bytes(),"ai-file",path.parent.name,path.name))
            require(status["finished"],"Дождитесь завершения обработки файлов")


def replace(src,dest):
    with tempfile.NamedTemporaryFile(dir=dest.parent,delete=False) as out:
        out.write(src.read_bytes())
        os.fchmod(out.fileno(),0o644)
    os.replace(out.name,dest)


def main(mode):
    os.umask(0o077)
    require(Path.cwd()==ROOT and ROOT!=STAGE,"Проверьте каталог")
    sys.path.append(str(ROOT))
    lock=open("/run/omni-connection-install.lock","a")
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    url=config()
    pg=pg_environment(make_url(url))
    for cmd in ("gpg","pg_dump","pg_restore","tar","curl"):
        require(shutil.which(cmd),f"Не найден {cmd}")
    run("pg_dump","--schema-only","--no-password","-f","/dev/null",env=pg)
    files=[]
    if mode!="--backup":
        files=check_files()
        test()
        pin=owner(url)
    busy()
    if mode=="--check":
        print("Проверка пройдена. Сервис не изменён.")
        return
    old=STAGE/"previous"
    for path in files:
        if path.exists():
            (old/path).parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(path,old/path)
    changed=False
    created=False
    try:
        run("systemctl","stop",UNIT)
        busy()
        backup(pg)
        if files:
            changed=True
            if not PIN.exists():
                with PIN.open("x") as f:
                    created=True
                    json.dump(pin,f)
                    os.fchown(f.fileno(),PIN.parent.stat().st_uid,PIN.parent.stat().st_gid)
            for path in files:
                replace(STAGE/path,path)
        run("systemctl","start",UNIT)
        health()
        if files:
            code=subprocess.check_output(["curl","-s","--noproxy","*","--max-time","6",
                 "--resolve","omni-core-app.ru:443:127.0.0.1","-o","/dev/null","-w","%{http_code}",
                 "https://omni-core-app.ru/admin/overview"],text=True)
            require(code in ("401","403"),"Закрытый маршрут недоступен")
    except BaseException:
        if changed:
            run("systemctl","stop",UNIT)
            for path in files:
                if (old/path).exists():
                    replace(old/path,path)
                else:
                    path.unlink(missing_ok=True)
            if created:
                PIN.unlink(missing_ok=True)
        run("systemctl","start",UNIT)
        raise
    print("Копия проверена. Сервис доступен.", "Панель установлена." if files else "")


if __name__=="__main__":
    require(sys.argv[1:] in (["--backup"],["--check"],["--apply"]),"Неверный режим")
    main(sys.argv[1])
