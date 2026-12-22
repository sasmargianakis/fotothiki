import json
from pathlib import Path

import pytest

from fotothiki.core.backup_config import (
    EXCLUDED,
    EXCLUDED_INHERITED,
    INCLUDED,
    INHERITED,
    NONE,
    BackupConfig,
    FolderRef,
    FolderStats,
    make_ref,
    resolve,
)
from fotothiki.core.volumes import Volume

P = Path("/data/photos")
VOLS = [
    Volume(Path("/"), "root", "", False),
    Volume(Path("/media/u/DRIVE"), "DRIVE", "AAAA", True),
]


def cfg() -> BackupConfig:
    return BackupConfig()


def paths(refs):
    return [r.path for r in refs]


def test_status_basic():
    c = cfg()
    c.include(P, VOLS)
    c.exclude(P / "a" / "b", VOLS)
    assert c.status(P) == INCLUDED
    assert c.status(P / "a") == INHERITED
    assert c.status(P / "a" / "b") == EXCLUDED
    assert c.status(P / "a" / "b" / "c") == EXCLUDED_INHERITED
    assert c.status(Path("/other")) == NONE
    assert c.status(Path("/data")) == NONE


def test_nearest_ancestor_wins_include_inside_exclude():
    c = cfg()
    c.include(P, VOLS)
    c.exclude(P / "a", VOLS)
    assert c.status(P / "a" / "x") == EXCLUDED_INHERITED
    c.include(P / "a" / "x", VOLS)
    assert c.status(P / "a" / "x") == INCLUDED
    assert c.status(P / "a" / "x" / "y") == INHERITED
    assert c.status(P / "a" / "z") == EXCLUDED_INHERITED


def test_include_cases():
    c = cfg()
    c.include(P, VOLS)
    c.include(P, VOLS)
    c.include(P / "sub", VOLS)  # inherited: nothing to do
    assert paths(c.included) == [P]
    c.exclude(P / "sub", VOLS)
    c.include(P / "sub", VOLS)  # excluded: remove the exclude
    assert c.excluded == [] and paths(c.included) == [P]
    c.exclude(P / "sub", VOLS)
    c.include(P / "sub" / "deep", VOLS)  # excluded-inherited: own include
    assert set(paths(c.included)) == {P, P / "sub" / "deep"}
    assert paths(c.excluded) == [P / "sub"]


def test_include_absorbs_children_keeps_excludes():
    c = cfg()
    c.include(P / "a", VOLS)
    c.include(P / "b", VOLS)
    c.exclude(P / "a" / "x", VOLS)
    c.set_stats(make_ref(P / "a", VOLS), FolderStats(files=3))
    c.include(P, VOLS)
    assert paths(c.included) == [P]
    assert paths(c.excluded) == [P / "a" / "x"]
    assert str(P / "a") not in c.stats


def test_exclude_cases():
    c = cfg()
    c.exclude(P, VOLS)  # none: nothing
    assert c.excluded == []
    c.include(P, VOLS)
    c.exclude(P, VOLS)  # included: same as clear
    assert c.included == [] and c.excluded == []
    c.include(P, VOLS)
    c.exclude(P / "a" / "b", VOLS)
    c.exclude(P / "a" / "b", VOLS)  # excluded: nothing
    c.exclude(P / "a" / "b" / "c", VOLS)  # excluded-inherited: nothing
    assert paths(c.excluded) == [P / "a" / "b"]
    c.exclude(P / "a", VOLS)  # drops the exclude underneath
    assert paths(c.excluded) == [P / "a"]


def test_exclude_inherited_drops_nested_includes():
    c = cfg()
    c.include(P, VOLS)
    c.exclude(P / "a", VOLS)
    c.include(P / "a" / "k", VOLS)
    c.exclude(P / "a" / "k" / "z", VOLS)
    c.clear(P / "a")  # P/a is inherited again, with an include and an exclude below it
    assert c.status(P / "a") == INHERITED
    c.exclude(P / "a", VOLS)
    assert paths(c.included) == [P]
    assert paths(c.excluded) == [P / "a"]


def test_clear_drops_excludes_and_stats():
    c = cfg()
    c.include(P, VOLS)
    c.exclude(P / "a", VOLS)
    c.set_stats(make_ref(P, VOLS), FolderStats(files=9))
    c.clear(P / "nothing")
    assert c.excluded and c.included
    c.clear(P)
    assert c.included == [] and c.excluded == [] and c.stats == {}


def test_clear_exclude_only():
    c = cfg()
    c.include(P, VOLS)
    c.exclude(P / "a", VOLS)
    c.clear(P / "a")
    assert c.excluded == [] and paths(c.included) == [P]


def test_clear_keeps_excludes_of_nested_include():
    c = cfg()
    c.include(P, VOLS)
    c.exclude(P / "a", VOLS)
    c.include(P / "a" / "k", VOLS)
    c.exclude(P / "a" / "k" / "z", VOLS)
    c.clear(P)
    assert paths(c.included) == [P / "a" / "k"]
    assert paths(c.excluded) == [P / "a" / "k" / "z"]


def test_excludes_for_and_count():
    c = cfg()
    c.include(P, VOLS)
    c.include(Path("/data/other"), VOLS)
    c.exclude(P / "a", VOLS)
    c.exclude(P / "b" / "c", VOLS)
    ref = c.included[0] if c.included[0].path == P else c.included[1]
    assert sorted(c.excludes_for(ref)) == [P / "a", P / "b" / "c"]
    assert c.excluded_count(ref) == 2


def test_sorted_no_duplicates():
    c = cfg()
    c.include(Path("/data/z"), VOLS)
    c.include(Path("/data/a"), VOLS)
    c.include(Path("/data/a"), VOLS)
    assert paths(c.included) == [Path("/data/a"), Path("/data/z")]


def test_stats_default_and_set():
    c = cfg()
    ref = FolderRef(P)
    assert c.stats_for(ref) == FolderStats()
    c.set_stats(ref, FolderStats("2026-01-01T00:00:00+00:00", 5, 100, "abc"))
    assert c.stats_for(ref).files == 5


def test_json_round_trip(tmp_path):
    f = tmp_path / "sub" / "backup.json"
    c = BackupConfig(host="h", user="u", port=22, repo_dir="r", last_run="2026-01-01T00:00:00+00:00")
    c.file_path = f
    c.include(P, VOLS)
    c.include(Path("/media/u/DRIVE/pics/2024"), VOLS)
    c.exclude(P / "tmp", VOLS)
    ext = [r for r in c.included if r.external][0]
    c.set_stats(ext, FolderStats("2026-01-02T00:00:00+00:00", 10, 2048, "snap1"))
    c.save()
    assert not list(f.parent.glob("*.tmp"))
    assert json.loads(f.read_text())["version"] == 1
    back = BackupConfig.load(f)
    assert back.host == "h" and back.port == 22 and back.repo_dir == "r"
    assert back.included == c.included and back.excluded == c.excluded
    assert back.stats_for(ext) == FolderStats("2026-01-02T00:00:00+00:00", 10, 2048, "snap1")
    assert back.last_run == c.last_run
    assert back.host_name  # filled on first save
    ref = [r for r in back.included if r.external][0]
    assert (ref.volume_uuid, ref.volume_label, ref.rel_path) == ("AAAA", "DRIVE", "pics/2024")


def test_default_path_is_config_dir(config_dir):
    c = BackupConfig.load()
    c.host, c.user = "h", "u"
    c.save()
    assert (config_dir / "backup.json").exists()
    assert BackupConfig.load().connected


@pytest.mark.parametrize("content", [None, "{not json", "[]", '{"included": [{"nopath": 1}]}'])
def test_load_missing_or_corrupt(tmp_path, content):
    f = tmp_path / "backup.json"
    if content is not None:
        f.write_text(content)
    c = BackupConfig.load(f)
    assert c.included == [] and not c.connected and c.port == 22


def test_repository(monkeypatch):
    c = BackupConfig(host="u1.storage.example.com", user="u1-sub1", port=23)
    assert c.repository == "sftp://u1-sub1@u1.storage.example.com:23/fotothiki-backup"
    monkeypatch.setenv("FOTOTHIKI_BACKUP_REPO", "/tmp/test-repo")
    assert c.repository == "/tmp/test-repo"


def test_connected():
    assert not BackupConfig(host="h").connected
    assert BackupConfig(host="h", user="u").connected


def test_make_ref():
    ext = make_ref(Path("/media/u/DRIVE/a/b"), VOLS)
    assert (ext.volume_uuid, ext.volume_label, ext.rel_path) == ("AAAA", "DRIVE", "a/b")
    assert make_ref(Path("/media/u/DRIVE"), VOLS).rel_path == ""
    internal = make_ref(Path("/data/x"), VOLS)
    assert not internal.external and internal.rel_path == ""


def test_resolve_external_new_mount_point(tmp_path):
    mount = tmp_path / "mnt"
    (mount / "pics").mkdir(parents=True)
    ref = FolderRef(Path("/media/u/DRIVE/pics"), "AAAA", "DRIVE", "pics")
    vols = [Volume(mount, "DRIVE", "AAAA", True)]
    assert resolve(ref, vols) == mount / "pics"
    assert resolve(FolderRef(Path("/x"), "AAAA", "DRIVE", ""), vols) == mount
    assert resolve(FolderRef(Path("/x"), "AAAA", "DRIVE", "missing"), vols) is None


def test_resolve_absent_volume_does_not_touch_path(monkeypatch):
    old = Path("/media/u/DRIVE/pics")
    real = Path.is_dir

    def guarded(self, *a, **k):
        if self == old:
            raise AssertionError("stale path was touched")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "is_dir", guarded)
    ref = FolderRef(old, "AAAA", "DRIVE", "pics")
    assert resolve(ref, [VOLS[0]]) is None


def test_resolve_internal(tmp_path):
    (tmp_path / "here").mkdir()
    assert resolve(FolderRef(tmp_path / "here"), []) == tmp_path / "here"
    assert resolve(FolderRef(tmp_path / "gone"), []) is None


def test_display():
    home = Path.home()
    assert FolderRef(home / "Pictures" / "x").display == str(Path("~") / "Pictures" / "x")
    assert FolderRef(home).display == "~"
    assert FolderRef(Path("/data/photos")).display == str(Path("/data/photos"))
    assert FolderRef(Path("/m/D/a"), "AAAA", "DRIVE", "a/b").display == "DRIVE / a/b"
    assert FolderRef(Path("/m/D"), "AAAA", "DRIVE", "").display == "DRIVE"


def test_ref_dict_round_trip():
    r = FolderRef(Path("/m/D/a"), "AAAA", "DRIVE", "a")
    assert FolderRef.from_dict(r.to_dict()) == r


def test_a_new_configuration_uses_port_22(tmp_path):
    assert BackupConfig().port == 22
    f = tmp_path / "backup.json"
    BackupConfig.load(f).save()  # nothing connected yet
    assert json.loads(f.read_text())["port"] == 22 and BackupConfig.load(f).port == 22


@pytest.mark.parametrize("saved, port", [
    ({"host": "h", "user": "u"}, 23),  # saved before the port was a choice: it meant 23, and still does
    ({"host": "h"}, 23),
    ({"host": "h", "user": "u", "port": 2222}, 2222),  # a saved port is kept exactly
    ({"host": "h", "user": "u", "port": 22}, 22),
    ({"host": "h", "user": "u", "port": 23}, 23),
    ({"host": "", "user": ""}, 22),  # nothing connected: the usual port
])
def test_a_saved_configuration_keeps_its_port(tmp_path, saved, port):
    f = tmp_path / "backup.json"
    f.write_text(json.dumps(saved))
    cfg = BackupConfig.load(f)
    assert cfg.port == port
    cfg.save()  # saving writes what it means, so it cannot change later
    assert BackupConfig.load(f).port == port and json.loads(f.read_text())["port"] == port
    if cfg.host:
        assert cfg.repository == f"sftp://{cfg.user}@h:{port}/{cfg.repo_dir}"
