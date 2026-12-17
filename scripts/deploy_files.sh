#!/usr/bin/env bash
# Package the file feature only. Do not copy .env, instance/, uploads/ or the local venv.
set -euo pipefail
cd "$(dirname "$0")/.."
mode=${1:---check}
case "$mode" in
    --check|--apply|--package) ;;
    *) echo "Usage: bash scripts/deploy_files.sh [--check|--apply|--package]" >&2; exit 2 ;;
esac
files=(scripts/files.before scripts/install_files.sh requirements-files.txt tests/test_file_tasks.py
       app/file_tasks/*.py app/routers/files.py)
while read -r digest file; do files+=("$file"); done < scripts/files.before
package() { COPYFILE_DISABLE=1 tar --format=ustar -czf - "${files[@]}"; }
if [[ "$mode" == --package ]]; then package; exit; fi
package | ssh -T -o StrictHostKeyChecking=yes -o ConnectTimeout=10 -o ServerAliveInterval=20 "$(cat .omni-host)" "
set -eu
umask 077
stage=\$(mktemp -d /root/omni-files.XXXXXXXX)
tar -xzf - -C \"\$stage\"
echo \"Пакет — \$stage\"
if [ '$mode' = --check ]; then exec bash \"\$stage/scripts/install_files.sh\" --check; fi
echo \"Журнал — \$stage/install.log\"
result=0
systemd-run --wait --collect --property=StandardOutput=append:\$stage/install.log --property=StandardError=inherit \\
  /bin/bash \"\$stage/scripts/install_files.sh\" --apply || result=\$?
cat \"\$stage/install.log\"
exit \$result
"
