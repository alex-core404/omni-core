"""Read-only deployment check, without user content."""
import sqlite3
import sys
import time
from uuid import UUID

db = sqlite3.connect("file:instance/studio/gallery.sqlite3?mode=ro", uri=True)
if len(sys.argv)>1:
    job = str(UUID(sys.argv[1]))
    row = db.execute("""SELECT state, EXISTS(SELECT 1 FROM pictures p
        WHERE p.owner=w.owner AND p.id=w.id AND kind='image' AND length(data)>0)
        FROM works w WHERE id=?""", (job,)).fetchone()
    if row:
        print("Studio:", row[0], "· Фото сохранено" if row[1] else "· Файла нет")
    else:
        print("Работа не найдена")
if db.execute("SELECT 1 FROM works WHERE state='pending' AND created>? LIMIT 1",
              (time.time()-600,)).fetchone():
    sys.exit("Есть незавершённая генерация. Установка отложена, повтори команду позже.")
