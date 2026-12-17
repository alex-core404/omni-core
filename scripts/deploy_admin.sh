#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mode=${1:---check}
case "$mode" in --apply|--check|--backup|--package) ;; *) exit 2 ;; esac
package() {
    COPYFILE_DISABLE=1 tar --format=ustar -czf - scripts/{admin.before,admin_release.py,install_storage.py,migrate_storage.py} \
      app/{main,controls}.py app/routers/{admin,chat,studio,files}.py app/static/{admin,profile,app}.html tests/test_*.py
}
if [[ "$mode" == --package ]]; then package; exit; fi
package | ssh -T -o StrictHostKeyChecking=yes -o ConnectTimeout=10 -o ServerAliveInterval=20 "$(cat .omni-host)" "
set -eu
umask 077
stage=\$(mktemp -d /root/omni-control.XXXXXXXX)
tar -xzf - -C \"\$stage\"
cd /opt/omni-core
echo \"Журнал — \$stage/install.log\"
result=0
systemd-run --wait --collect --property=WorkingDirectory=/opt/omni-core --property=StandardOutput=append:\$stage/install.log --property=StandardError=inherit /opt/omni-core/venv/bin/python -Bu \"\$stage/scripts/admin_release.py\" $mode || result=\$?
cat \"\$stage/install.log\"
exit \$result
"
