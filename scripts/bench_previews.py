"""Benchmark the storage sync's preview backfill (issue #25): rendering and uploads, one or more workers.

Everything lives in the ``--work`` folder this script makes (a library of made-up photos, the sync's database,
a folder storage) and in a throwaway SFTP container on 127.0.0.1 that it starts and stops itself. It never opens
the owner's settings, library or storage.

    python scripts/bench_previews.py make --work /tmp/bench --jpegs12 160 --jpegs24 80 --raws 16 \
        --raw-sample ~/Android/fotothiki-samples/sony_a7m3.ARW
    python scripts/bench_previews.py all --work /tmp/bench --workers 1,2,4 --storages folder,sftp,sftp52
    python scripts/bench_previews.py all --work /tmp/bench --src /path/to/older/src --workers 1   # a baseline

``make`` writes the photos once. ``all`` copies them into a library per storage, sends the originals once (not
timed), then for each worker count deletes the storage's previews and times one sync that makes them all again:
each measurement runs in a fresh process, so its peak memory is its own. ``sftp52`` is the same SFTP server behind a
proxy (another process) that holds every packet back 26 ms each way: a 52 ms round trip, as measured on the owner's
storage. ``--src`` runs another checkout's ``src`` (an older engine ignores the worker settings).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import resource
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SFTP_IMAGE = "atmoz/sftp:alpine"
DERIVED = ("thumbs", "display", "previews")  # under .fotothiki-storage


# ---------------------------------------------------------------------------------------------------------------
# the made-up library
# ---------------------------------------------------------------------------------------------------------------
def make(args) -> None:
    import numpy as np
    from PIL import Image

    photos = Path(args.work) / "photos"
    photos.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(25)

    def scene(w: int, h: int) -> Image.Image:
        small = rng.integers(0, 255, (max(2, h // 120), max(2, w // 120), 3), dtype=np.uint8)
        base = np.asarray(Image.fromarray(small).resize((w, h), Image.BICUBIC), dtype=np.int16)
        for _ in range(12):  # hard edges, as in buildings and horizons
            y0, x0 = rng.integers(0, h), rng.integers(0, w)
            base[y0 : y0 + rng.integers(50, h // 3), x0 : x0 + rng.integers(50, w // 3)] += rng.integers(-60, 60, 3).astype(np.int16)
        noise = rng.integers(-7, 8, (h, w, 1), dtype=np.int16)
        return Image.fromarray(np.clip(base + noise, 0, 255).astype(np.uint8))

    made = 0
    for count, (w, h), tag in ((args.jpegs12, (4000, 3000), "12mp"), (args.jpegs24, (6000, 4000), "24mp")):
        for n in range(count):
            target = photos / f"{tag}" / f"IMG_{tag}_{n:04d}.jpg"
            if target.exists():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            scene(w, h).save(target, "JPEG", quality=88)
            made += 1
    if args.raws:
        sample = Path(args.raw_sample).expanduser()
        data = sample.read_bytes()
        for n in range(args.raws):
            target = photos / "raw" / f"DSC_{n:04d}{sample.suffix}"
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                # A few bytes after the end make every copy its own photo (its own fingerprint) with the same picture.
                target.write_bytes(data + b"\0FOTOTHIKI-BENCH-" + str(n).encode())
                made += 1
    total = sum(p.stat().st_size for p in photos.rglob("*") if p.is_file())
    print(f"{made} made; {sum(1 for p in photos.rglob('*') if p.is_file())} photos, {total / 1e9:.2f} GB in {photos}")


# ---------------------------------------------------------------------------------------------------------------
# a throwaway SFTP server, and a proxy that adds a round trip
# ---------------------------------------------------------------------------------------------------------------
def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def start_sftp(work: Path) -> dict:
    import paramiko

    conf = work / "sftp"
    conf.mkdir(exist_ok=True)
    os.chmod(conf, 0o755)
    user = "bench"
    key_file = conf / "client-key"
    if not key_file.exists():
        key = paramiko.RSAKey.generate(2048)
        key.write_private_key_file(str(key_file))
        (conf / "client-key.pub").write_text(f"{key.get_name()} {key.get_base64()} bench\n")
    os.chmod(conf / "client-key.pub", 0o644)
    name = f"fotothiki-bench-sftp-{secrets.token_hex(4)}"
    port = _free_port()
    subprocess.run(
        ["docker", "run", "-d", "--rm", "--name", name, "-p", f"127.0.0.1:{port}:22",
         "-v", f"{conf / 'client-key.pub'}:/home/{user}/.ssh/keys/client-key.pub:ro",
         SFTP_IMAGE, f"{user}::1001:100:upload"],
        check=True, capture_output=True,
    )  # fmt: skip
    known = conf / "known_hosts"
    deadline = time.monotonic() + 60
    while True:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=3) as sock:
                transport = paramiko.Transport(sock)
                transport.start_client(timeout=5)
                host_key = transport.get_remote_server_key()
                transport.close()
            client = paramiko.SSHClient()
            keys = paramiko.HostKeys()
            keys.add(f"[127.0.0.1]:{port}", host_key.get_name(), host_key)
            keys.save(str(known))
            client.load_host_keys(str(known))
            client.set_missing_host_key_policy(paramiko.RejectPolicy())
            client.connect("127.0.0.1", port, username=user, pkey=paramiko.PKey.from_path(str(key_file)),
                           allow_agent=False, look_for_keys=False, timeout=5)
            client.open_sftp().listdir("/upload")
            client.close()
            break
        except Exception:
            if time.monotonic() > deadline:
                subprocess.run(["docker", "stop", name], capture_output=True)
                raise SystemExit("the SFTP container did not come up")
            time.sleep(0.5)
    return {"container": name, "port": port, "user": user, "key_file": str(key_file), "known_hosts": str(known),
            "host_key": [host_key.get_name(), host_key.get_base64()]}


def add_known_port(server: dict, port: int) -> None:
    """Trust the same host key on the proxy's port."""
    with open(server["known_hosts"], "a") as out:
        out.write(f"[127.0.0.1]:{port} {server['host_key'][0]} {server['host_key'][1]}\n")


def proxy(args) -> None:
    """Forward 127.0.0.1:listen to target, holding every piece back ``delay`` ms in each direction (order kept)."""
    delay = args.delay_ms / 1000.0
    host, _, port = args.target.rpartition(":")

    async def pipe(reader, writer):
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()

        async def take():
            while True:
                data = await reader.read(65536)
                queue.put_nowait((loop.time() + delay, data))
                if not data:
                    return

        async def give():
            while True:
                due, data = await queue.get()
                wait = due - loop.time()
                if wait > 0:
                    await asyncio.sleep(wait)
                if not data:
                    try:
                        writer.write_eof()
                    except OSError:
                        pass
                    return
                writer.write(data)
                await writer.drain()

        try:
            await asyncio.gather(take(), give())
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()

    async def one(reader, writer):
        try:
            up_reader, up_writer = await asyncio.open_connection(host, int(port))
        except OSError:
            writer.close()
            return
        await asyncio.gather(pipe(reader, up_writer), pipe(up_reader, writer))

    async def main():
        server = await asyncio.start_server(one, "127.0.0.1", args.listen)
        print("ready", flush=True)
        async with server:
            await server.serve_forever()

    asyncio.run(main())


# ---------------------------------------------------------------------------------------------------------------
# one measurement (in its own process)
# ---------------------------------------------------------------------------------------------------------------
def _open(cfg: dict):
    from fotothiki.core.storage.folder import FolderStorage
    from fotothiki.core.storage.sftp import SftpStorage

    if cfg["storage"] == "folder":
        return FolderStorage(cfg["folder"])
    port = cfg.get("proxy_port") or cfg["port"]
    return SftpStorage("127.0.0.1", port, cfg["user"], cfg["folder"], cfg["key_file"], cfg["known_hosts"])


def _engine(cfg: dict, storage):
    from fotothiki.core.storagesync.engine import Engine
    from fotothiki.core.storagesync.state import State

    state = State(Path(cfg["home"]) / "state.sqlite")
    return Engine(Path(cfg["home"]) / "library", storage, state, name="bench", limit=10**6), state


def setup(cfg: dict) -> None:
    """Join and send the originals (not timed)."""
    storage = _open(cfg)
    engine, state = _engine(cfg, storage)
    try:
        engine.join()
        started = time.monotonic()
        summary = engine.sync_once()
        print(json.dumps({"setup_seconds": round(time.monotonic() - started, 1), "uploaded": summary.uploaded}))
    finally:
        state.close()
        storage.close()


def measure(cfg: dict) -> None:
    from fotothiki.core.storagesync import derivatives, engine as eng, layout
    from fotothiki.core.storagesync.steps import EngineStorage

    lock = threading.Lock()
    tally = {"renders": 0, "render_s": 0.0, "puts": 0, "put_s": 0.0, "bytes": 0, "kinds": {}}
    generate = derivatives.generate

    def timed_generate(*a, **k):
        t = time.perf_counter()
        try:
            return generate(*a, **k)
        finally:
            with lock:
                tally["renders"] += 1
                tally["render_s"] += time.perf_counter() - t

    put = EngineStorage.put

    def timed_put(self, path, data, **k):
        t = time.perf_counter()
        try:
            return put(self, path, data, **k)
        finally:
            if path.startswith((layout.THUMBS, layout.DISPLAYS, layout.PREVIEWS)):
                kind = path[len(layout.AREA) + 1 :].split("/")[0]
                with lock:
                    tally["puts"] += 1
                    tally["put_s"] += time.perf_counter() - t
                    tally["bytes"] += len(data)
                    tally["kinds"][kind] = tally["kinds"].get(kind, 0) + 1

    derivatives.generate = timed_generate
    EngineStorage.put = timed_put

    peak = [0]
    sampling = threading.Event()

    def sample():
        while not sampling.wait(0.05):
            with open("/proc/self/status") as status:
                for line in status:
                    if line.startswith("VmRSS:"):
                        peak[0] = max(peak[0], int(line.split()[1]))

    backfill = eng.Engine._backfill_viewer
    span = {}

    def timed_backfill(self):
        span["cpu0"], span["t0"] = os.times(), time.perf_counter()
        sampler = threading.Thread(target=sample, daemon=True)
        sampler.start()
        try:
            return backfill(self)
        finally:
            span["t1"], span["cpu1"] = time.perf_counter(), os.times()
            sampling.set()
            sampler.join()

    eng.Engine._backfill_viewer = timed_backfill

    load_before = round(os.getloadavg()[0], 2)
    storage = _open(cfg)
    engine, state = _engine(cfg, storage)
    engine.publish_viewer = True
    engine.refresh_viewer = True
    workers = cfg["workers"]
    # An engine from before #25 has neither setting and ignores them.
    engine.preview_workers = workers
    engine.preview_uploads = cfg.get("transfers") or workers
    try:
        summary = engine.sync_once()
    finally:
        state.close()
        storage.close()
    wall = span["t1"] - span["t0"]
    cpu = (span["cpu1"].user - span["cpu0"].user) + (span["cpu1"].system - span["cpu0"].system)
    print(json.dumps({
        "label": cfg["label"], "storage": cfg["storage_label"], "workers": workers, "transfers": engine.preview_uploads,
        "photos": tally["renders"], "files": tally["puts"], "kinds": tally["kinds"], "bytes": tally["bytes"],
        "wall_s": round(wall, 2), "render_s": round(tally["render_s"], 2), "put_s": round(tally["put_s"], 2),
        "photos_per_hour": round(tally["renders"] / wall * 3600) if wall else 0,
        "mb_per_s": round(tally["bytes"] / wall / 1e6, 2) if wall else 0,
        "cpu_pct": round(100 * cpu / wall) if wall else 0,
        "peak_rss_mb": round(peak[0] / 1024), "max_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024),
        "thumbs_made": summary.thumbs_made, "displays_made": summary.displays_made,
        "previews_made": summary.previews_made, "notes": summary.notes, "left": len(summary.left),
        "load1_before": load_before, "load1_after": round(os.getloadavg()[0], 2),
    }))


def _child(args) -> None:
    cfg = json.loads(args.config)
    sys.path.insert(0, cfg["src"])
    {"setup": setup, "measure": measure}[args.what](cfg)


# ---------------------------------------------------------------------------------------------------------------
# the whole run
# ---------------------------------------------------------------------------------------------------------------
def _run_child(what: str, cfg: dict) -> dict:
    env = dict(os.environ, PYTHONPATH=cfg["src"], QT_QPA_PLATFORM="offscreen")
    out = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "child", what, json.dumps(cfg)],
        capture_output=True, text=True, env=env,
    )
    if out.returncode != 0:
        raise SystemExit(f"{what} failed:\n{out.stdout}\n{out.stderr}")
    return json.loads(out.stdout.strip().splitlines()[-1])


def _clear(cfg: dict, server: dict | None) -> None:
    """Remove the previews from the storage, so the next measurement makes them all again."""
    if cfg["storage"] == "folder":
        for name in DERIVED:
            shutil.rmtree(Path(cfg["folder"]) / ".fotothiki-storage" / name, ignore_errors=True)
        return
    assert server is not None
    paths = " ".join(f"'/home/{server['user']}{cfg['folder']}/.fotothiki-storage/{n}'" for n in DERIVED)
    subprocess.run(["docker", "exec", server["container"], "sh", "-c", f"rm -rf {paths}"], check=True)


def run_all(args) -> None:
    work = Path(args.work).resolve()
    photos = work / "photos"
    if not photos.is_dir():
        raise SystemExit("run 'make' first")
    src = str(Path(args.src).resolve()) if args.src else str(HERE.parent / "src")
    label = args.label or ("worktree" if not args.src else Path(args.src).resolve().parent.name)
    storages = args.storages.split(",")
    counts = [int(n) for n in args.workers.split(",")]
    server = None
    proxy_proc = None
    results = []
    try:
        if any(s.startswith("sftp") for s in storages):
            server = start_sftp(work)
        for which in storages:
            home = Path(tempfile.mkdtemp(prefix=f"run-{which}-", dir=work))
            shutil.copytree(photos, home / "library")
            cfg = {"src": src, "home": str(home), "label": label, "storage_label": which}
            if which == "folder":
                (home / "storage").mkdir()
                cfg.update(storage="folder", folder=str(home / "storage"))
            else:
                folder = f"/upload/{home.name}"
                subprocess.run(["docker", "exec", server["container"], "sh", "-c",
                                f"mkdir -p '/home/{server['user']}{folder}' && chown 1001:100 '/home/{server['user']}{folder}'"],
                               check=True)
                cfg.update(storage="sftp", folder=folder, **{k: server[k] for k in ("port", "user", "key_file", "known_hosts")})
            print(f"[{which}] sending the originals…", flush=True)
            print(f"[{which}] {_run_child('setup', cfg)}", flush=True)
            if which.startswith("sftp") and which != "sftp":
                delay = int(which[len("sftp"):]) / 2
                port = _free_port()
                add_known_port(server, port)
                proxy_proc = subprocess.Popen(
                    [sys.executable, str(Path(__file__).resolve()), "proxy", "--listen", str(port),
                     "--target", f"127.0.0.1:{server['port']}", "--delay-ms", str(delay)],
                    stdout=subprocess.PIPE, text=True,
                )  # fmt: skip
                assert proxy_proc.stdout.readline().strip() == "ready"
                cfg["proxy_port"] = port
            for n in counts:
                for transfers in ([None] + ([int(t) for t in args.transfers.split(",")] if args.transfers else [])):
                    _clear(cfg, server)
                    one = _run_child("measure", dict(cfg, workers=n, transfers=transfers))
                    results.append(one)
                    print(json.dumps(one), flush=True)
            if proxy_proc is not None:
                proxy_proc.terminate()
                proxy_proc.wait()
                proxy_proc = None
            if not args.keep:
                shutil.rmtree(home, ignore_errors=True)
    finally:
        if proxy_proc is not None:
            proxy_proc.terminate()
        if server is not None:
            subprocess.run(["docker", "stop", server["container"]], capture_output=True)
    out = work / f"results-{label}-{time.strftime('%Y%m%dT%H%M%S')}.json"
    out.write_text(json.dumps(results, indent=1))
    print(f"\nwritten to {out}\n")
    print("| code | storage | workers | uploads | photos | files | MB | wall s | render s (sum) | upload s (sum) |"
          " photos/h | MB/s | CPU % | peak RSS MB |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in results:
        print(f"| {r['label']} | {r['storage']} | {r['workers']} | {r['transfers']} | {r['photos']} | {r['files']} |"
              f" {r['bytes'] / 1e6:.0f} | {r['wall_s']} | {r['render_s']} | {r['put_s']} | {r['photos_per_hour']:,} |"
              f" {r['mb_per_s']} | {r['cpu_pct']} | {r['peak_rss_mb']} |")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("make")
    p.add_argument("--work", required=True)
    p.add_argument("--jpegs12", type=int, default=160)
    p.add_argument("--jpegs24", type=int, default=80)
    p.add_argument("--raws", type=int, default=0)
    p.add_argument("--raw-sample", default="")
    p = sub.add_parser("all")
    p.add_argument("--work", required=True)
    p.add_argument("--src", default="")
    p.add_argument("--label", default="")
    p.add_argument("--workers", default="1,2,4")
    p.add_argument("--transfers", default="", help="extra upload counts to try with each worker count")
    p.add_argument("--storages", default="folder,sftp,sftp52")
    p.add_argument("--keep", action="store_true")
    p = sub.add_parser("proxy")
    p.add_argument("--listen", type=int, required=True)
    p.add_argument("--target", required=True)
    p.add_argument("--delay-ms", type=float, required=True)
    p = sub.add_parser("child")
    p.add_argument("what")
    p.add_argument("config")
    args = parser.parse_args()
    {"make": make, "all": run_all, "proxy": proxy, "child": _child}[args.command](args)


if __name__ == "__main__":
    main()
