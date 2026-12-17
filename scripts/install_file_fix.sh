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
# A previous presentation fix may already be installed.
while read -r expected path; do
    if [[ $path == app/static/app.html ]] && printf '%s  %s\n' 68fd8ad8fbd95c17ccf4e87c053b69bf9443e336bdcf32d5c299139115da43e8 "$path" | sha256sum --status -c -; then
        continue  # HTML upload support already installed.
    fi
    if ! printf '%s  %s\n' "$expected" "$path" | sha256sum --status -c - && ! cmp -s "$path" "$stage/$path"; then
        echo "Версия отличается — $path. Сервис не изменён."
        exit 1
    fi
done < "$stage/scripts/file_fix.before"
files=(app/file_tasks/engine.py app/file_tasks/outputs.py app/file_tasks/inputs.py app/static/app.html app/routers/files.py)
py="$root/venv/bin/python"
while IFS= read -r -d '' path; do
    if [[ ! -e $stage/$path ]]; then install -D -m 600 "$path" "$stage/$path"; fi
done < <(find app -type f -name '*.py' -print0)
(
    cd "$stage"
    export PYTHONPATH="$stage" DATABASE_URL=sqlite:// ACCESS_TOKEN_EXPIRE_MINUTES=60 PYTHON_DOTENV_DISABLED=1
    export ROUTERAI_API_KEY='' SERPER_API_KEY=''
    "$py" -B -m unittest discover -s tests -p 'test_file*.py'
)
if [[ $1 == --check ]]; then exit 0; fi
mkdir -p /root/omni-backups
backup=$(mktemp -d /root/omni-backups/file-fix-XXXXXXXX)
echo "Копия — $backup"
cp --parents -p "${files[@]}" "$backup/"
for f in "${files[@]}"; do cmp -s "$f" "$backup/$f"; done
rollback(){
    trap - EXIT INT TERM
    set +e
    for f in "${files[@]}"; do cp -p "$backup/$f" "$f"; done
    systemctl restart omni.service
    echo "Восстановлена копия $backup. Проверьте omni.service."
    exit 1
}
trap rollback EXIT
trap 'exit 1' INT TERM
for f in "${files[@]}"; do install -m 644 "$stage/$f" "$f"; done
systemctl restart omni.service
fetch=(curl -sS --max-time 5 --noproxy '*' --resolve omni-core-app.ru:443:127.0.0.1)
for _ in {1..25}; do
    code=$("${fetch[@]}" -o /dev/null -w '%{http_code}' https://omni-core-app.ru/ai-files/1/status || true)
    if [[ $code == 401 || $code == 403 ]] && "${fetch[@]}" -f https://omni-core-app.ru/static/app.html | cmp -s - app/static/app.html; then
        trap - EXIT INT TERM
        echo 'Обработка ответов обновлена. Сервис доступен.'
        exit 0
    fi
    sleep 1
done
exit 1
