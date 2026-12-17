"""Read-only aggregate check of the stored message format. No decryption."""
import subprocess
from pathlib import Path

QUERY = """
SELECT count(*),
       count(*) FILTER (WHERE content LIKE 'omni:v1:%'),
       count(*) FILTER (WHERE content IS NULL OR content NOT LIKE 'omni:v1:%'),
       count(*) FILTER (WHERE sender_email LIKE '%@%' AND recipient_email LIKE '%@%')
FROM messages
"""
REMOTE = r'''
import os,subprocess
from pathlib import Path
from dotenv import load_dotenv
from sqlalchemy import create_engine
pid=subprocess.check_output(["systemctl","show","omni.service","-p","MainPID","--value"],text=True).strip()
if not pid.isdigit() or not int(pid) or (Path("/proc")/pid/"cwd").resolve()!=Path.cwd():
    raise SystemExit("Не удалось определить процесс Omni")
for item in (Path("/proc")/pid/"environ").read_bytes().split(b"\0"):
    if item.startswith(b"DATABASE_URL="):
        os.environ["DATABASE_URL"]=item.split(b"=",1)[1].decode()
        break
else:
    os.environ.pop("DATABASE_URL",None)
load_dotenv(Path(".env"))
try:
    engine=create_engine(os.environ["DATABASE_URL"],hide_parameters=True)
    if engine.dialect.name!="postgresql":
        raise SystemExit("Ожидался PostgreSQL")
    with engine.connect() as conn:
        conn.exec_driver_sql("SET TRANSACTION READ ONLY")
        conn.exec_driver_sql("SET LOCAL statement_timeout = '15s'")
        result=conn.exec_driver_sql(QUERY.replace("%","%%")).one()
        for label,n in zip(("Сообщений","С меткой omni:v1","Без метки","Оба адреса содержат @"),result):
            print(label,n)
except Exception as exc:
    raise SystemExit("Проверка не выполнена: "+type(exc).__name__)
'''
if __name__=="__main__":
    payload="QUERY="+repr(QUERY)+"\n"+REMOTE
    compile(payload,"check_messages","exec")
    raise SystemExit(subprocess.run(["ssh","-T","-o","StrictHostKeyChecking=yes","-o","ConnectTimeout=10",
        (Path(__file__).resolve().parents[1] / ".omni-host").read_text().strip(),"cd /opt/omni-core && venv/bin/python -IB -"],input=payload,text=True).returncode)
