"""Kill the publisher inside the built image. Run from repo root after building foto24:test.

No network, no storage and no credentials: the container only has its own loopback and a throwaway /data.
"""
import json
import subprocess
import time

IMAGE = "foto24:test"


def docker(*args, check=True):
    return subprocess.run(["docker", *args], text=True, capture_output=True, check=check).stdout.strip()


def inside(code):
    return json.loads(docker("exec", name, "python", "-c", "import json, os, pathlib, signal, urllib.request\n" + code))


PROCESSES = """
def running(word):
    found = []
    for p in pathlib.Path('/proc').glob('[0-9]*/cmdline'):
        try:
            args = p.read_bytes().split(b'\\0')
        except OSError:
            continue
        if any(a.endswith(word) for a in args[:3]):
            found.append(int(p.parent.name))
    return sorted(found)
"""
STATE = PROCESSES + """
answer = urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=3).read().decode()
print(json.dumps(dict(web=running(b'gunicorn'), publisher=running(b'jobs.py'), health=answer,
                      copies=[str(p) for p in pathlib.Path('/data/scratch').rglob('original')])))
"""


def wait(test, seconds=30):
    end = time.monotonic() + seconds
    while True:
        try:
            state = inside(STATE)
            if test(state):
                return state
        except subprocess.CalledProcessError:
            state = None  # still starting
        if time.monotonic() > end:
            raise SystemExit(f"Timed out. Last state {state}\n" + docker("logs", name, check=False))
        time.sleep(.5)


name = docker("run", "-d", "--network=none", "--tmpfs", "/data:uid=10001,gid=10001,mode=0700", IMAGE)
try:
    first = wait(lambda s: s["web"] and len(s["publisher"]) == 1)
    inside("""
folder = next(pathlib.Path('/data/scratch/publisher').glob('run-*'))
(folder / 'original').write_bytes(b'synthetic')
os.kill(%d, signal.SIGKILL)
print('{}')
""" % first["publisher"][0])
    after = wait(lambda s: len(s["publisher"]) == 1 and s["publisher"] != first["publisher"] and not s["copies"])
    assert after["web"] == first["web"] and after["health"] == "ok", (first, after)
    denied = inside("""
import urllib.error
def status(path):
    try:
        return urllib.request.urlopen('http://127.0.0.1:8080' + path, timeout=3).status
    except urllib.error.HTTPError as error:
        return error.code
print(json.dumps([status(p) for p in ('/', '/me', '/browse', '/image?id=x', '/shared', '/desktop/jobs/x')]))
""")
    assert denied == [403] * 6, denied  # nothing configured: closed, not open
    began = time.monotonic()
    docker("stop", "-t", "10", name)
    assert docker("inspect", "-f", "{{.State.ExitCode}}", name) == "0" and time.monotonic() - began < 10
finally:
    docker("rm", "-f", name, check=False)
print("Publisher restarted, web process kept, scratch cleared, unconfigured access denied, clean stop.")
