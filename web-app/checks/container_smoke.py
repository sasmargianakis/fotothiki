"""Run from repo root with web test PYTHONPATH after building foto24:test."""
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from fotothiki.core.storage.memory import MemoryStorage
from storagesync_devices import Device
from test_storagesync_thumbs import jpeg

with TemporaryDirectory() as work:
    storage = MemoryStorage()
    pc = Device(Path(work), "desktop", storage).join()
    pc.engine.publish_viewer = True
    pc.write("A/x.jpg", jpeg())
    pc.sync()
    data = json.dumps({k: v.hex() for k, v in storage.snapshot().items()})

script = """
import io, sys, json, os
from pathlib import Path
from fotothiki.core.storage.memory import MemoryStorage
from library_api import Library
import editing
assert os.getuid() == 10001
store = MemoryStorage()
for path, value in json.load(sys.stdin).items():
    raw = bytes.fromhex(value)
    store.write(path, io.BytesIO(raw), len(raw), only_if_absent=True)
lib = Library(Path('/data'), store)
lib.browse('A')
assert lib.image('A/x.jpg','display')
state = editing.begin(lib, 'A/x.jpg')
state['light'][0] = 1.25
editing.save(lib, state)
lib.browse('A')
assert lib.export('A/x.jpg','original',True)[8:12] == b'WEBP'
lib.close()
"""
subprocess.run(["docker", "run", "--rm", "-i", "--network=none", "foto24:test", "python", "-c", script],
               text=True, input=data, check=True)
