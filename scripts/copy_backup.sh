#!/usr/bin/env bash
# Copy ciphertext only. The passphrase and the live data key stay outside this folder.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
name=${1:-}
[[ $name =~ ^storage-[A-Za-z0-9_-]+$ ]] || { echo "Укажите имя копии storage-…"; exit 2; }
host=$(cat .omni-host)
folder=${OMNI_BACKUP_DIR:-"$HOME/Omni-Backups"}
mkdir -p "$folder"
dest=$(mktemp -d "$folder/$name.XXXXXXXX")
echo "Каталог копии — $dest"
ssh -T -o StrictHostKeyChecking=yes "$host" "set -eu; cd /root/omni-backups/$name; sha256sum files.tar.gpg postgres.dump.gpg; stat -c %s files.tar.gpg postgres.dump.gpg; cat files.tar.gpg; cat postgres.dump.gpg" |
python3 -c '
import hashlib,sys
from pathlib import Path
src=sys.stdin.buffer
dest=Path(sys.argv[1])
files=["files.tar.gpg","postgres.dump.gpg"]
checks=[src.readline(512).decode().split() for _ in files]
sizes=[int(src.readline(64)) for _ in files]
for name,(expected,reported),size in zip(files,checks,sizes):
    if name!=reported or size<=0: raise SystemExit("Ошибка заголовка")
    digest=hashlib.sha256()
    with (dest/name).open("xb") as out:
        while size:
            data=src.read(min(size,1024*1024))
            if not data: raise SystemExit("Передача прервана")
            digest.update(data)
            out.write(data)
            size-=len(data)
    if digest.hexdigest()!=expected: raise SystemExit("Контрольная сумма не совпала")
if src.read(1): raise SystemExit("Лишние данные")
(dest/"SHA256SUMS").write_text("".join(h+"  "+f+"\n" for h,f in checks))
' "$dest"
echo "Обе зашифрованные копии получены и сверены."
