#!/usr/bin/env bash
set -euo pipefail
umask 077
stage=$(cd "$(dirname "$0")/.." && pwd)
root=/opt/omni-core
cd "$root"
[[ $stage != "$root" && ( ${1:-} == --check || ${1:-} == --apply ) ]]
exec 9>/run/omni-connection-install.lock
flock -n 9 || { echo 'Идёт другое обновление'; exit 1; }
systemctl is-active --quiet omni.service
sha256sum --quiet -c "$stage/scripts/files.before" || { echo 'Версии отличаются. Сервис не изменён.'; exit 1; }
for new in app/file_tasks app/routers/files.py requirements-files.txt; do
    [[ ! -e $new && ! -L $new ]] || { echo "Уже существует $new"; exit 1; }
done
[[ -r /usr/share/fonts/truetype/dejavu/DejaVuSans.ttf ]] || { echo 'Для PDF нужен пакет fonts-dejavu-core'; exit 1; }
py=$root/venv/bin/python
mapfile -t old < <(awk '{print $2}' "$stage/scripts/files.before")
new=(app/routers/files.py requirements-files.txt)
for path in "$stage"/app/file_tasks/*.py; do new+=("${path#"$stage"/}"); done
# Only Python source, never the running environment or user files.
while IFS= read -r -d '' path; do
    if [[ ! -e $stage/$path ]]; then install -D -m 600 "$path" "$stage/$path"; fi
done < <(find app -type f -name '*.py' -print0)
"$py" -m pip install --disable-pip-version-check --only-binary=:all: --target "$stage/deps" -q -r "$stage/requirements-files.txt"
(
    cd "$stage"
    export PYTHONPATH="$stage/deps:$stage"
    export DATABASE_URL=sqlite:// ACCESS_TOKEN_EXPIRE_MINUTES=60 PYTHON_DOTENV_DISABLED=1
    export ROUTERAI_API_KEY='' SERPER_API_KEY=''
    "$py" -B -m unittest discover -s tests -p test_file_tasks.py
    "$py" -B -c 'from app.main import app; assert any(r.path == "/ai-files" for r in app.routes)'
)
echo 'Проверка кода и тестовых документов пройдена. Вызовов моделей не было.'
if command -v nginx >/dev/null; then
    nginx -T 2>/dev/null | awk '/^[[:space:]]*client_max_body_size / {print "nginx:",$1,$2; found=1} END {if(!found)print "Проверьте лимит загрузки nginx для /ai-files"}'
fi
if [[ $1 == --check ]]; then exit 0; fi
# Use a private dependency folder, avoiding changes to the service's existing packages.
lib=$root/instance/omni-file-libs
pth=$("$py" -c 'import sysconfig;print(sysconfig.get_path("purelib"))')/omni-files.pth
[[ ! -e $lib && ! -e $pth && $pth == "$root"/venv/* ]]
mkdir -p /root/omni-backups
backup=$(mktemp -d /root/omni-backups/files-XXXXXXXX)
echo "Копия кода — $backup"
cp --parents -p "${old[@]}" "$backup/"
(cd "$backup" && sha256sum --quiet -c "$stage/scripts/files.before")
sha256sum --quiet -c "$stage/scripts/files.before"
rollback() {
    trap - EXIT INT TERM
    set +e
    systemctl stop omni.service
    for f in "${old[@]}"; do cp -p "$backup/$f" "$f"; done
    for f in app/routers/files.py app/file_tasks requirements-files.txt "$pth" "$lib"; do
        if [[ -e $f ]]; then mv "$f" "$backup/"; fi
    done
    systemctl start omni.service
    echo "Обновление не прошло. Проверьте omni.service и копию $backup"
    exit 1
}
trap rollback EXIT
trap 'exit 1' INT TERM
systemctl stop omni.service
install -d -m 755 "$lib" app/file_tasks
cp -R "$stage/deps/." "$lib/"
chmod -R a+rX "$lib"
printf '%s\n' "$lib" > "$pth"
chmod 644 "$pth"
for f in "${old[@]}" "${new[@]}"; do install -m 644 "$stage/$f" "$f"; done
"$py" -B -c 'from app.main import app; import pptx,docx,openpyxl,reportlab,pypdfium2'
systemctl start omni.service
fetch=(curl -sS --max-time 5 --noproxy '*' --resolve omni-core-app.ru:443:127.0.0.1)
for _ in {1..25}; do
    code=$("${fetch[@]}" -o /dev/null -w '%{http_code}' https://omni-core-app.ru/ai-files/1/status || true)
    if [[ $code == 401 || $code == 403 ]] && "${fetch[@]}" -f https://omni-core-app.ru/static/app.html | cmp -s - app/static/app.html; then
        trap - EXIT INT TERM
        echo 'Omni обновлена. Интерфейс и закрытый доступ к файлам проверены.'
        exit 0
    fi
    sleep 1
done
exit 1
