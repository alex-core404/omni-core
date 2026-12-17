#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
before=8ab4b78faa82ad8c5286521c37380127d548ccb29804f502466b614b35bdf7d3
after=$(shasum -a 256 app/routers/studio.py | cut -d' ' -f1)
remote=$(cat <<'REMOTE'
set -euo pipefail
umask 077
cd /opt/omni-core
exec 9>/run/omni-connection-install.lock
flock -n 9
file=app/routers/studio.py
stage=$(mktemp -d /root/omni-studio-limit.XXXXXXXX)
cat > "$stage/studio.py"
echo "$after  $stage/studio.py" | sha256sum --quiet -c -
if cmp -s "$file" "$stage/studio.py"; then echo "Обновление уже установлено"; exit 0; fi
echo "$before  $file" | sha256sum --quiet -c - || { echo "Версия Studio отличается. Установка отменена."; exit 1; }
venv/bin/python -m py_compile "$stage/studio.py"
systemctl is-active --quiet omni.service
cp -p "$file" "$stage/backup.py"
echo "Копия — $stage/backup.py"
rollback() {
    trap - EXIT INT TERM
    cp -p "$stage/backup.py" "$file"
    systemctl restart omni.service
    echo "Восстановлена прежняя версия."
    exit 1
}
trap rollback EXIT
trap "exit 1" INT TERM
install -m 644 "$stage/studio.py" "$file"
systemctl restart omni.service
for i in {1..25}; do
    code=$(curl -s --max-time 4 --noproxy "*" --resolve omni-core-app.ru:443:127.0.0.1 -o /dev/null -w "%{http_code}" https://omni-core-app.ru/studio/works || true)
    if [[ $code == 401 || $code == 403 ]] && systemctl is-active --quiet omni.service; then
        trap - EXIT INT TERM
        echo "Studio доступна. Персональный лимит обновлён."
        exit 0
    fi
    sleep 1
done
exit 1
REMOTE
)
ssh -T -o StrictHostKeyChecking=yes -o ConnectTimeout=10 "$(cat .omni-host)" \
    "before=$before; after=$after; $remote" < app/routers/studio.py
