#!/usr/bin/env bash
# Package the file feature only. Do not copy .env, instance/, uploads/ or the local venv.
set -euo pipefail
cd "$(dirname "$0")/.."
mode=${1:---check}
case "$mode" in
    --check|--apply|--package) ;;
    *) echo "Usage: bash scripts/deploy_file_fix.sh [--check|--apply|--package]" >&2; exit 2 ;;
esac
files=(scripts/file_fix.before scripts/install_file_fix.sh tests/test_file_tasks.py tests/test_file_response.py
       app/file_tasks/engine.py app/file_tasks/outputs.py app/file_tasks/inputs.py app/static/app.html app/routers/files.py)
package() { COPYFILE_DISABLE=1 tar --format=ustar -czf - "${files[@]}"; }
if [[ "$mode" == --package ]]; then package; exit; fi
package | ssh -T -o StrictHostKeyChecking=yes -o ConnectTimeout=10 -o ServerAliveInterval=20 "$(cat .omni-host)" "
set -eu
umask 077
stage=\$(mktemp -d /root/omni-file-fix.XXXXXXXX)
tar -xzf - -C \"\$stage\"
echo \"Пакет — \$stage\"
if [ '$mode' = --check ]; then exec bash \"\$stage/scripts/install_file_fix.sh\" --check; fi
echo \"Журнал — \$stage/install.log\"
result=0
systemd-run --wait --collect --property=StandardOutput=append:\$stage/install.log --property=StandardError=inherit \\
  /bin/bash \"\$stage/scripts/install_file_fix.sh\" --apply || result=\$?
cat \"\$stage/install.log\"
exit \$result
"
