#!/usr/bin/env bash
set -euo pipefail
src=$(cd "$(dirname "$0")/.." && pwd)
cd /opt/omni-core
exec 9>/run/omni-connection-install.lock
flock -n 9 || { echo "Идёт другое обновление"; exit 1; }
(cd "$src" && sha256sum --quiet -c design/auth/SHA256SUMS)
verify_page(){
    local page=$1
    local url="https://omni-core-app.ru/${page#app/}"
    echo "Проверяю $url"
    curl -fsS --noproxy '*' --resolve omni-core-app.ru:443:127.0.0.1 --max-time 10 -H 'Accept: text/html' "$url" |
        cmp -s - "$page" || { echo "Страница не прошла проверку — $url"; return 1; }
}
for page in app/static/{profile,app}.html; do verify_page "$page"; done
if sha256sum --quiet -c "$src/design/auth/SHA256SUMS" >/dev/null 2>&1; then
    echo "Обновление уже установлено"
    exit 0
fi
sha256sum --quiet -c "$src/design/auth/BEFORE" || { echo "Версия на сервере отличается. Изменений нет."; exit 1; }
mkdir -p /root/omni-backups
backup=$(mktemp -d /root/omni-backups/auth-XXXXXXXX)
echo "Копия — $backup"
cp -p app/static/{app,profile}.html "$backup/"
replace(){
    local tmp
    tmp=$(mktemp app/static/.auth-XXXXXXXX) || return 1
    cp -p "$2" "$tmp" && cat "$1" > "$tmp" && mv -f "$tmp" "$2"
}
rollback(){
    trap - EXIT INT TERM HUP
    set +e
    for name in app profile; do replace "$backup/$name.html" "app/static/$name.html"; done
    sha256sum --quiet -c "$src/design/auth/BEFORE" && echo "Предыдущие страницы восстановлены"
    exit 1
}
trap rollback EXIT
trap 'exit 1' INT TERM HUP
for name in profile app; do
    page="app/static/$name.html"
    replace "$src/$page" "$page"
    verify_page "$page"
done
sha256sum --quiet -c "$src/design/auth/SHA256SUMS"
trap - EXIT INT TERM HUP
echo 'Omni обновлена. Экраны входа и профиля проверены.'
