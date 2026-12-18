set -eu
d=$(mktemp -d)
trap 'rm -rf -- "$d"' EXIT
mkdir -p "$d"/{in/cache,in/scratch,out}
touch "$d"/in/{state,cache/thumb,scratch/original}
python3 - "$d/in/jobs.sqlite" <<'PYTHON'
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    db.execute("CREATE TABLE jobs (id TEXT, done INTEGER)")
    db.execute("INSERT INTO jobs VALUES ('synthetic', 17)")
PYTHON
tar -C "$d/in" --exclude=./cache --exclude=./scratch -cf "$d/backup" .
tar -C "$d/out" -xf "$d/backup"
test -f "$d/out/state" && test ! -e "$d/out/cache" && test ! -e "$d/out/scratch"
python3 - "$d/out/jobs.sqlite" <<'PYTHON'
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert db.execute("SELECT * FROM jobs").fetchall() == [("synthetic", 17)]
PYTHON
