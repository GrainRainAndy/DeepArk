"""Restore only deepark's persona row, never overwrite conversation databases."""
import argparse
import datetime
import json
import os
from pathlib import Path
import sqlite3
import subprocess

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--data-dir', type=Path, required=True, help='AstrBot data directory')
parser.add_argument('--backup-root', type=Path, required=True, help='authorized backup root')
parser.add_argument('backup_directory', type=Path, help='persona backup directory')
args = parser.parse_args()
root = args.backup_root.resolve()
backup = args.backup_directory.resolve()
if backup.parent!=root or not backup.name.startswith('persona-'):raise SystemExit('Expected an existing persona backup directory')
old=json.loads((backup/'previous-deepark-persona.json').read_text())
if not isinstance(old,list) or len(old)!=4 or old[0]!='deepark':
    raise SystemExit('Backup predates creation of deepark; restore default via WebUI instead')
dbpath = args.data_dir.resolve() / 'data_v4.db'
if not dbpath.is_file():
    parser.error('the AstrBot data directory must contain data_v4.db')
mount = subprocess.run(
    [
        "docker", "inspect", "--type", "container", "--format",
        '{{range .Mounts}}{{if eq .Destination "/AstrBot/data"}}{{println .Source}}{{end}}{{end}}',
        "astrbot",
    ],
    check=True,
    capture_output=True,
    text=True,
).stdout.splitlines()
sources = [Path(line).resolve() for line in mount if line.strip()]
if sources != [dbpath.parent]:
    parser.error("--data-dir must match the data directory mounted into astrbot")
subprocess.run(['docker','stop','astrbot'],check=True,stdout=subprocess.DEVNULL)
try:
    stamp=datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    with sqlite3.connect(dbpath.as_uri() + '?mode=rw', uri=True) as db:
        current=db.execute('SELECT persona_id,system_prompt,tools,skills FROM personas WHERE persona_id=?',('deepark',)).fetchone()
        if current is None:
            raise SystemExit("The current database has no deepark persona to roll back")
        saved = root / ("before-persona-rollback-" + stamp + ".json")
        fd = os.open(saved, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(current, f, ensure_ascii=False)
        db.execute('UPDATE personas SET system_prompt=?,tools=?,skills=?,updated_at=? WHERE persona_id=?',(old[1],old[2],old[3],datetime.datetime.now(datetime.timezone.utc).isoformat(),'deepark'))
        db.commit()
    print('Restored persona row only; chat histories preserved')
finally:
    subprocess.run(['docker','start','astrbot'],check=True,stdout=subprocess.DEVNULL)
