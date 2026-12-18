import scratch


def test_private_cleanup(tmp_path):
    stale = tmp_path / "scratch/export/run-interrupted"
    stale.mkdir(parents=True)
    (stale / "original").touch()
    draft = tmp_path / "draft"
    draft.touch()
    work = scratch.directory(tmp_path, "export")
    assert not stale.exists() and work.is_dir() and draft.exists()


def test_killed_process(tmp_path):
    """SIGKILL leaves the copy behind. The next start removes it, never the scratch of a live process."""
    import subprocess
    import sys
    from pathlib import Path
    code = ("import scratch, sys, time; d = scratch.directory(sys.argv[1], 'publisher'); "
            "(d / 'original').write_bytes(b'x'); print(d, flush=True); time.sleep(60)")
    held = subprocess.Popen([sys.executable, "-c", code, str(tmp_path)], stdout=subprocess.PIPE, text=True)
    try:
        left = Path(held.stdout.readline().strip())
        scratch.workspace.cache_clear()
        scratch.directory(tmp_path, "publisher")
        assert (left / "original").exists()
        held.kill()
        held.wait()
        scratch.workspace.cache_clear()
        scratch.directory(tmp_path, "publisher")
        assert not left.exists()
    finally:
        held.kill()
        held.stdout.close()


def test_one_workspace(tmp_path):
    assert scratch.directory(tmp_path, "publisher") == scratch.directory(str(tmp_path), "publisher")
