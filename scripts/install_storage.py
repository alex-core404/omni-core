"""One-time upgrade of the single-host systemd deployment. Run from /opt/omni-core."""
import ast
import base64
import fcntl
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from dotenv import load_dotenv

STAGE = Path(__file__).resolve().parents[1]
ROOT = Path("/opt/omni-core")
KEYFILE = Path("/etc/omni/storage.env")
DROPIN = Path("/etc/systemd/system/omni.service.d/storage.conf")
UNIT = "omni.service"


def require(condition, reason):
    if not condition:
        raise SystemExit(reason)


def run(*args, **kwargs):
    subprocess.run(args, check=True, **kwargs)


def service_env():
    pid = subprocess.check_output(["systemctl", "show", UNIT, "-p", "MainPID", "--value"], text=True).strip()
    require(pid.isdigit() and int(pid), "Сервис не запущен")
    proc = Path("/proc") / pid
    require((proc / "cwd").resolve() == ROOT, "Неожиданный рабочий каталог сервиса")
    env = dict(item.split(b"=", 1) for item in (proc / "environ").read_bytes().split(b"\0") if b"=" in item)
    for name in ("DATABASE_URL", "AES_SECRET_KEY", "OMNI_DATA_KEY", "ACCESS_TOKEN_EXPIRE_MINUTES",
                 "ADMIN_KEY", "TIKTOKEN_CACHE_DIR", "TMPDIR"):
        os.environ.pop(name, None)
        if name.encode() in env:
            os.environ[name] = env[name.encode()].decode()
    load_dotenv(ROOT / ".env")
    require("OMNI_DATA_KEY" not in os.environ and not KEYFILE.exists() and not DROPIN.exists(),
            "Уже есть конфигурация шифрования. Повторная генерация ключа запрещена.")
    if "AES_SECRET_KEY" not in os.environ:
        tree = ast.parse(Path("app/crypto.py").read_text())
        defaults = [node.args[1].value for node in ast.walk(tree) if isinstance(node, ast.Call)
                    and len(node.args) == 2 and getattr(node.args[0], "value", None) == "AES_SECRET_KEY"
                    and isinstance(node.args[1], ast.Constant)]
        require(len(defaults) == 1, "Не удалось определить прежний ключ")
        os.environ["AES_SECRET_KEY"] = defaults[0]
        print("Старый ключ берётся из установленной версии приложения.")
    if not os.getenv("ADMIN_KEY"):
        print("ADMIN_KEY отсутствует. После обновления административный API будет закрыт.")
    os.environ["OMNI_DATA_KEY"] = base64.b64encode(os.urandom(32)).decode()
    return proc.stat()


def pg_environment(url):
    require(url.get_backend_name() == "postgresql" and url.database and not url.query,
            "Нужен обычный PostgreSQL URL без дополнительных параметров")
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG")}
    for name, value in (("PGHOST", url.host), ("PGPORT", url.port), ("PGUSER", url.username),
                        ("PGPASSWORD", url.password), ("PGDATABASE", url.database)):
        if value is not None:
            env[name] = str(value)
    return env


def backup(pg):
    folder = Path("/root/omni-backups")
    folder.mkdir(mode=0o700, exist_ok=True)
    target = Path(tempfile.mkdtemp(dir=folder, prefix="storage-"))
    print("Копия —", target)
    secret = Path("/etc/omni") / (target.name + ".pass")
    secret.parent.mkdir(parents=True, exist_ok=True)
    with secret.open("x") as out:
        out.write(base64.b64encode(os.urandom(32)).decode() + "\n")
        out.flush()
        os.fsync(out.fileno())
    print("Ключ резервной копии —", secret)
    gpg = ["gpg", "--batch", "--no-symkey-cache", "--pinentry-mode", "loopback",
           "--passphrase-file", str(secret)]
    data = [name for name in ("app", "instance", "uploads", "scripts") if Path(name).exists()]
    for name, pack, verify, env in [
        ("postgres.dump.gpg", ["pg_dump", "--no-password", "-Fc"], ["pg_restore", "--file=/dev/null"], pg),
        ("files.tar.gpg", ["tar", "-cf", "-", *data], ["tar", "-df", "-"], None),
    ]:
        dest = target / name
        with subprocess.Popen(pack, stdout=subprocess.PIPE, env=env) as source:
            run(*gpg, "--output", dest, "--symmetric", "--cipher-algo", "AES256",
                "--compress-algo", "none", stdin=source.stdout)
            require(source.wait() == 0, "Ошибка создания резервной копии")
        with subprocess.Popen([*gpg, "--decrypt", dest], stdout=subprocess.PIPE) as source:
            run(*verify, stdin=source.stdout)
            # tar may stop at the end marker before reading the final padding.
            source.stdout.read()
            require(source.wait() == 0, "Ошибка проверки резервной копии")
    os.sync()
    print("Зашифрованные копии прочитаны, файловая копия сверена.")


def check_jobs():
    if Path("instance/studio/gallery.sqlite3").exists():
        import sqlite3
        conn = sqlite3.connect("file:instance/studio/gallery.sqlite3?mode=ro", uri=True)
        try:
            require(not conn.execute("SELECT 1 FROM works WHERE state='pending' AND created>? LIMIT 1",
                                     (time.time()-600,)).fetchone(), "Дождитесь завершения генераций")
            require(not conn.execute("SELECT 1 FROM studio_turns WHERE answer IS NULL AND created>? LIMIT 1",
                                     (time.time()-90,)).fetchone(), "Studio ещё отвечает")
        finally:
            conn.close()


def install_key():
    for path, data in [(KEYFILE, "OMNI_DATA_KEY=" + os.environ["OMNI_DATA_KEY"] + "\n"),
                       (DROPIN, f"[Service]\nEnvironmentFile={KEYFILE}\n")]:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
    run("systemctl", "daemon-reload")


def health():
    curl = ["curl", "-s", "--noproxy", "*", "--resolve", "omni-core-app.ru:443:127.0.0.1",
            "--max-time", "5", "-o", "/dev/null", "-w", "%{http_code}"]
    for _ in range(20):
        if all(subprocess.run(curl + ["https://omni-core-app.ru" + path],
                              stdout=subprocess.PIPE).stdout in (b"401", b"403")
               for path in ("/messages/1/photos/1", "/studio/works")):
            return
        time.sleep(1)
    raise SystemExit("Проверка API не прошла. Проверьте omni.service и прокси.")


def check_versions():
    files = []
    differences = []
    for line in (STAGE / "scripts/storage.before").read_text().splitlines():
        digests, name = line.split()
        path = Path(name)
        if path.is_symlink() or not path.is_file():
            differences.append(f"{name} — отсутствует или является ссылкой")
            continue
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        # The original Studio installer appended its router at EOF.
        if actual not in digests.split(","):
            differences.append(f"{name} — SHA-256 {actual}")
        files.append(path)
    if differences:
        raise SystemExit("Версии файлов отличаются. Установка отменена.\n" + "\n".join(differences))
    return files


def main(apply):
    require(os.geteuid() == 0 and Path.cwd() == ROOT and STAGE != ROOT, "Нужны root и отдельный каталог пакета")
    os.umask(0o077)
    lock = open("/run/omni-connection-install.lock", "a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    files = check_versions()
    for cmd in ("pg_dump", "pg_restore", "tar", "curl", "gpg"):
        require(shutil.which(cmd), f"Не найдена команда {cmd}")
    owner = service_env()
    # Test the release with the rest of the installed Python modules.
    for src in Path("app").rglob("*.py"):
        dest = STAGE / src
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
    sys.path.insert(0, str(STAGE))
    from scripts.migrate_storage import engine, migrate
    from app.main import app
    require(app, "Ошибка загрузки API")
    pg = pg_environment(engine.url)
    run("pg_dump", "--schema-only", "--no-password", "-f", "/dev/null", env=pg)
    require(all(not Path(name).is_symlink() for name in ("app", "uploads", "instance")),
            "Требуется отдельная проверка ссылок на каталоги")
    for folder in ("instance", "uploads"):
        require(not any(p.is_symlink() for p in Path(folder).rglob("*")), "Обнаружена ссылка в хранилище")
    check_jobs()
    print("Проверка переноса —", migrate())
    engine.dispose()
    if not apply:
        print("Проверка завершена. Рабочие данные и сервис не изменены.")
        return
    phase = "backup"
    try:
        run("systemctl", "stop", UNIT)
        check_jobs()
        backup(pg)
        print("Повторная проверка —", migrate())
        install_key()
        phase = "migration"
        instance = Path("instance")
        if not instance.exists():
            instance.mkdir()
            os.chown(instance, owner.st_uid, owner.st_gid)
        print("Перенос —", migrate(True))
        remaining = migrate()
        require(not set(remaining).difference({"missing_references"}), "Перенос не завершён")
        print("Остаток —", remaining)
        for folder in ("instance/ai-photos", "instance/chat-photos", "instance/studio"):
            root = Path(folder)
            if root.exists():
                for path in (root, *root.rglob("*")):
                    if not path.is_symlink() and path.stat().st_uid == 0:
                        os.chown(path, owner.st_uid, owner.st_gid)
        for path in [*files, Path("scripts/migrate_storage.py"), Path("STORAGE.md")]:
            path.parent.mkdir(exist_ok=True)
            tmp = path.with_name("." + path.name + ".storage-new")
            with tmp.open("xb") as out:
                out.write((STAGE / path).read_bytes())
            if path.exists():
                info = path.stat()
                os.chown(tmp, info.st_uid, info.st_gid)
                shutil.copymode(path, tmp)
            else:
                tmp.chmod(0o644)
            tmp.replace(path)
        phase = "start"
        run("systemctl", "start", UNIT)
        health()
        print("Omni обновлена. Сохраните отдельную защищённую копию", KEYFILE)
    except BaseException:
        if phase == "backup":
            run("systemctl", "start", UNIT)
        elif phase == "migration":
            print("Сервис оставлен остановленным. Не меняйте ключ. Проверьте копию и этап переноса.")
        raise


if __name__ == "__main__":
    require(sys.argv[1:] in (["--check"], ["--apply"]), "Укажите --check или --apply")
    main(sys.argv[1] == "--apply")
