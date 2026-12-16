"""The storage sync manager without Qt, as the phone app runs it: the same ``storagesync.py`` on the stand-ins in
``core/eventloop.py``. Runs in a child process in which PySide6 and shiboken6 cannot be imported."""

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SCRIPT = textwrap.dedent(
    r'''
    import json, os, sys, threading, time
    from pathlib import Path

    for name in ("PySide6", "PySide6.QtCore", "shiboken6"):
        sys.modules[name] = None  # import fails, as on the phone

    from fotothiki import storagesync as S
    from fotothiki.core import eventloop as ev
    from fotothiki.core import storage_config as sc
    from fotothiki.core.storage.memory import MemoryStorage
    from fotothiki.core.storagesync.state import State
    from storagesync_devices import Device

    tmp = Path(sys.argv[1])
    lib = tmp / "phone"
    for rel, data in {"a.jpg": b"photo a", "x/b.jpg": b"photo b"}.items():
        (lib / rel).parent.mkdir(parents=True, exist_ok=True)
        (lib / rel).write_bytes(data)
    storage = MemoryStorage()
    loop = ev.default_loop()
    on_loop = []

    class Drives:
        volumes = []

    def make():
        return S.StorageSync(Drives(), sc.StorageConfig.load(), open_storage=lambda _cfg: storage,
                             open_state=lambda: State(tmp / "state.sqlite"), autostart=False)

    m = loop.call(make)
    seen = []
    for name in ("setupFinished", "syncFinished", "questionsChanged", "changed"):
        getattr(m, name).connect(lambda *a, n=name: (seen.append(n), on_loop.append(loop.on_loop())))

    def wait(cond, timeout=30):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if loop.call(cond):
                return
            time.sleep(0.02)
        raise SystemExit("timed out")

    def quiet():
        wait(lambda: m._run_thread is None and m._task_thread is None and not m._queued)

    def sync():
        n = seen.count("syncFinished")
        assert loop.call(m.sync_now)
        wait(lambda: seen.count("syncFinished") > n)
        quiet()

    draft = S.Draft(kind=sc.KIND_S3, endpoint="https://s3.example.test", bucket="photos", prefix="library",
                    access_key="marker-access", secret_key="marker-secret")
    assert loop.call(lambda: m.turn_on(draft, "Phone", lib))
    wait(lambda: seen.count("syncFinished") >= 1)
    quiet()
    uploaded = sorted(p for p in storage.snapshot() if not p.startswith(".fotothiki-storage/"))

    laptop = Device(tmp, "Laptop", storage).join()
    laptop.sync()
    laptop.sidecar("a.jpg", edits={"exposure": 2.0}, tags=["trip"])
    laptop.sync()
    side = lib / ".fotothiki" / "a.jpg.json"
    side.parent.mkdir(exist_ok=True)
    side.write_text(json.dumps({"version": 1, "edits": {"exposure": -1.0}, "tags": ["mine"]}))
    sync()
    questions = loop.call(m.questions)
    asked = [(q.kind, q.path, [c.answer for c in q.choices]) for q in questions]
    n = seen.count("syncFinished")
    loop.call(lambda: m.answer(questions[0].id, "mine"))  # applies the answer with a sync of its own
    wait(lambda: seen.count("syncFinished") > n)
    quiet()
    laptop.sync()
    combined = json.loads(laptop.files()[".fotothiki/a.jpg.json"])
    status = loop.call(m.status)
    print(json.dumps({
        "qt_loaded": any(k.startswith("PySide6") and sys.modules[k] is not None for k in sys.modules),
        "uploaded": uploaded, "asked": asked, "edits": combined["edits"], "tags": sorted(combined["tags"]),
        "state": status.state, "problem": status.problem, "questions": status.questions,
        "slots_on_loop": all(on_loop) and bool(on_loop),
    }))
    loop.call(m.shutdown)
    '''
)


def test_the_manager_runs_on_the_stand_ins_as_on_the_phone(tmp_path):
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT / "src"), str(ROOT / "tests")])
    env["FOTOTHIKI_CONFIG_DIR"] = str(tmp_path / "config")
    env["FOTOTHIKI_SECRETS_FILE"] = str(tmp_path / "secrets.json")
    env["FOTOTHIKI_CACHE_DIR"] = str(tmp_path / "cache")
    done = subprocess.run([sys.executable, "-c", SCRIPT, str(tmp_path)], env=env, capture_output=True, text=True,
                          timeout=120)  # fmt: skip
    assert done.returncode == 0, done.stderr[-3000:]
    out = json.loads(done.stdout.strip().splitlines()[-1])
    assert out["qt_loaded"] is False
    assert out["uploaded"] == ["a.jpg", "x/b.jpg"]
    assert out["asked"] == [["edits", ".fotothiki/a.jpg.json", ["theirs", "mine"]]]
    assert out["edits"] == {"exposure": -1.0} and out["tags"] == ["mine", "trip"]
    assert (out["state"], out["problem"], out["questions"]) == ("idle", "", 0)
    assert out["slots_on_loop"] is True
