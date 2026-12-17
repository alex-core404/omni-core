#!/usr/bin/env bash
# Publish only the two static pages. No service restart or database changes.
set -euo pipefail
cd "$(dirname "$0")/.."
shasum -a 256 -c design/auth/SHA256SUMS
COPYFILE_DISABLE=1 tar --format=ustar -czf - app/static/{app,profile}.html design/auth/{BEFORE,SHA256SUMS} scripts/install_auth.sh |
ssh -T -o StrictHostKeyChecking=yes -o ConnectTimeout=10 "$(cat .omni-host)" 'set -eu
umask 077
stage=$(mktemp -d /tmp/omni-auth.XXXXXXXX)
trap "rm -rf -- \"$stage\"" EXIT
tar -xzf - -C "$stage"
bash "$stage/scripts/install_auth.sh"'
