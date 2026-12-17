#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mode=${1:---check}
case "$mode" in
    --check|--apply|--package) ;;
    *) echo "Usage: bash scripts/deploy_storage.sh [--check|--apply|--package]" >&2; exit 2 ;;
esac
files=(scripts/storage.before scripts/install_storage.py scripts/migrate_storage.py STORAGE.md)
while read -r digest file; do files+=("$file"); done < scripts/storage.before
package() {
    COPYFILE_DISABLE=1 tar --format=ustar -czf - "${files[@]}"
}
if [[ "$mode" == --package ]]; then package; exit; fi
package | ssh -T -o StrictHostKeyChecking=yes -o ConnectTimeout=10 -o ServerAliveInterval=20 "$(cat .omni-host)" "
set -eu
umask 077
stage=\$(mktemp -d /root/omni-storage.XXXXXXXX)
tar -xzf - -C \"\$stage\"
cd /opt/omni-core
echo \"Пакет — \$stage\"
if [ '$mode' = --check ]; then
    exec venv/bin/python -IBu \"\$stage/scripts/install_storage.py\" --check
fi
echo \"Журнал — \$stage/install.log\"
result=0
systemd-run --wait --collect --property=WorkingDirectory=/opt/omni-core \\
  --property=StandardOutput=append:\$stage/install.log --property=StandardError=inherit \\
  /opt/omni-core/venv/bin/python -IBu \"\$stage/scripts/install_storage.py\" --apply || result=\$?
cat \"\$stage/install.log\"
exit \$result
"
