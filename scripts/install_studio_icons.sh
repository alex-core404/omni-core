#!/usr/bin/env bash
set -euo pipefail
src=$(cd "$(dirname "$0")/.." && pwd)
cd /opt/omni-core
exec 9>/run/omni-connection-install.lock
flock -n 9
(cd "$src" && sha256sum --quiet -c LOOP)
if sha256sum --quiet -c "$src/LOOP" 2>/dev/null; then echo 'Петля уже установлена'; exit 0; fi
sha256sum --quiet -c "$src/design/pwa/orbit.sha256" || { echo 'Версия значков на сервере отличается'; exit 1; }
[[ ${1:-} != --check ]] || exit 0
mkdir -p /root/omni-backups
backup=$(mktemp -d /root/omni-backups/loop-XXXXXXXX)
files=(app/static/icon-{180,192,512}.png app/static/manifest.webmanifest app/static/push/sw.js app/static/profile.html)
cp -p --parents "${files[@]}" "$backup/"
echo "Копия значков — $backup"
trap 'for f in "${files[@]}"; do cp -p "$backup/$f" "$f"; done' EXIT
for f in "${files[@]}"; do
  if [[ $f == app/static/profile.html ]]; then
    sed -i 's/icon-180.png?v=orbit/icon-180.png?v=loop/g' "$f"
  else
    cat "$src/$f" > "$f"
  fi
done
sha256sum --quiet -c "$src/LOOP"
grep -qF 'icon-180.png?v=loop' app/static/profile.html
trap - EXIT
echo 'Значки Omni обновлены'
