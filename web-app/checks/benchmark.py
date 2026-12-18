"""Measure local catalogue only. No network or image data."""
import resource
import tempfile
from pathlib import Path
from time import perf_counter

from fotothiki.core.storagesync import records
from fotothiki.core.storagesync.catalogue import Catalogue

with tempfile.TemporaryDirectory() as work:
    root = Path(work)
    catalogue = Catalogue(root)
    start = perf_counter()
    with catalogue._db:
        for i in range(56000):
            catalogue._apply(records.Record(records.make_id("a"*16, i+1, 1),
                             f"Album{i//200}/{i}.jpg", records.FILE, "b"*64, 3000000, 1700000000))
    built = perf_counter()
    assert sum(a.photos for a in catalogue.albums()) == 56000
    albums = perf_counter()
    assert len(catalogue.photos("Album2")) == 200
    print(f"seed {built-start:.2f}s, folders {(albums-built)*1000:.1f}ms, album {(perf_counter()-albums)*1000:.1f}ms")
    catalogue.close()
    print("SQLite bytes", sum(p.stat().st_size for p in root.iterdir()),
          "peak KiB", resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
