#!/usr/bin/env bash
# Install only. No image generation or model calls.
set -euo pipefail
cd "$(dirname "$0")/.."
tar -xOzf omni-studio.tar.gz SHA256SUMS | shasum -a 256 -c -
job=${1:-}
if [[ -n "$job" && ! "$job" =~ ^[0-9a-fA-F-]{36}$ ]]; then echo "Неверный ID работы"; exit 1; fi
ssh -T -o StrictHostKeyChecking=yes -o ConnectTimeout=10 "$(cat .omni-host)" "job=$job;"'set -eu
umask 077
stage=$(mktemp -d /tmp/omni-studio-release.XXXXXXXX)
trap "rm -rf -- \"$stage\"" EXIT
tar -xzf - -C "$stage"
cd /opt/omni-core
venv/bin/python "$stage/scripts/check_studio_balance.py" || echo "Баланс не проверен"
bash "$stage/scripts/install_studio_icons.sh" --check
bash "$stage/install.sh" --check
if [[ -f instance/studio/gallery.sqlite3 ]]; then
    venv/bin/python "$stage/scripts/check_studio_job.py" ${job:+"$job"}
fi
bash "$stage/install.sh"
bash "$stage/scripts/install_studio_icons.sh"
' < omni-studio.tar.gz
