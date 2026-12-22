"""An installation made before the rename (LR Light, ``lrlight``) is found and converted by the new code.

Everything happens under ``tmp_path``: the "old profile" is built by hand with the old names and the new code is
pointed at it through the same injectable resolvers the app uses (the default settings and cache folders, HOME).
Nothing here resolves a real default location of this computer.
"""

import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QSettings

from conftest import wait_until
from fotothiki import backup as backup_mod
from fotothiki.backup import BackupManager
from fotothiki.core import (
    backup_config, galleries, held, importer, legacy, otherscan, paths, restic, secrets, sidecar, sshsetup,
    sync_config, tagindex, unison as U,
)
from fotothiki.core.backup_config import BackupConfig
from fotothiki.core.develop import EditSettings
from fotothiki.drives import VolumeMonitor
from fotothiki.state import AppState

EDITS = EditSettings(exposure=0.5, shadows=40)
FACES = [{"box": [0.1, 0.1, 0.3, 0.3], "name": "Anna"}, {"box": [0.5, 0.5, 0.7, 0.7], "hidden": True}]
TAGS = ["kayak camping", "sunset"]
ADDRESS = "https://gallery.example.test"

is_root = hasattr(os, "geteuid") and os.geteuid() == 0

# No LR Light version ever ran on Windows, so legacy.disabled() is always True there and nothing is converted.
no_conversion_on_windows = pytest.mark.skipif(
    sys.platform == "win32", reason="There is nothing to convert on Windows: no LR Light version ever ran there")


# ---------------------------------------------------------------------------
# Building an old-format profile and library by hand
# ---------------------------------------------------------------------------
def write(path: Path, data: bytes | str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode() if isinstance(data, str) else data)
    return path


def legacy_sidecar(photo: Path, edits=None, faces=None, tags=None, folder=legacy.OLD_SIDECAR_DIR) -> Path:
    """What an old copy of the app wrote: ``<folder>/.lrlight/<name>.json`` in the documented format."""
    content: dict = {"version": 1}
    if edits is not None:
        content["edits"] = sidecar._stored(edits)
    if faces:
        content["faces"] = faces
    if tags:
        content["tags"] = tags
    return write(photo.parent / folder / f"{photo.name}.json", json.dumps(content, indent=2))


def make_old_library(root: Path) -> dict[str, Path]:
    """A library whose sidecars sit in ``.lrlight`` folders and whose holding folder is ``.lrlight-held``."""
    photos = {
        "a": write(root / "01-01-2024" / "a.ARW", os.urandom(300)),
        "b": write(root / "01-01-2024" / "b.ARW", os.urandom(200)),
        "c": write(root / "01-01-2024" / "Sub folder" / "c d.ARW", os.urandom(100)),
        "d": write(root / "02-01-2024" / "d.ARW", os.urandom(50)),
    }
    legacy_sidecar(photos["a"], EDITS, FACES, TAGS)
    legacy_sidecar(photos["b"], tags=TAGS[:1])
    legacy_sidecar(photos["c"], EDITS)
    write(root / ".lrlight-held" / "2026-01-01_120000" / "x" / "old.ARW", b"held photo")
    write(root / ".lrlight-held" / "2026-01-01_120000" / "x" / ".lrlight" / "old.ARW.json", b"{}")
    return photos


def sidecar_blobs(root: Path) -> list[bytes]:
    """Every sidecar file's bytes (old or new folder name), outside the holding folders, as a sorted multiset."""
    found = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (legacy.OLD_HELD_DIR, legacy.HELD_DIR)]
        if os.path.basename(folder) in (legacy.OLD_SIDECAR_DIR, legacy.SIDECAR_DIR):
            found += [Path(folder, f).read_bytes() for f in files]
    return sorted(found)


def photo_bytes(root: Path) -> dict[str, bytes]:
    found = {}
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (legacy.OLD_HELD_DIR, legacy.HELD_DIR, legacy.OLD_SIDECAR_DIR,
                                                legacy.SIDECAR_DIR)]
        for name in files:
            found[os.path.relpath(os.path.join(folder, name), root)] = Path(folder, name).read_bytes()
    return found


def outside_held(root: Path, name: str) -> list[Path]:
    """Folders called ``name`` below ``root``, leaving out the holding folders (what is held stays as it was)."""
    return [p for p in root.rglob(name) if not {legacy.HELD_DIR, legacy.OLD_HELD_DIR} & set(p.relative_to(root).parts)]


def tree(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() + ("/" if p.is_dir() else "") for p in root.rglob("*"))


def assert_edits_load(photos: dict[str, Path]) -> None:
    assert sidecar.load_edits(photos["a"]) == EDITS and sidecar.load_faces(photos["a"]) == FACES
    assert sidecar.load_tags(photos["a"]) == TAGS and sidecar.load_tags(photos["b"]) == TAGS[:1]
    assert sidecar.load_edits(photos["c"]) == EDITS and sidecar.load_edits(photos["b"]) == EditSettings()
    assert sidecar.load_edits(photos["d"]) == EditSettings() and sidecar.load_tags(photos["d"]) == []


def make_old_profile(tmp_path: Path) -> SimpleNamespace:
    """The settings folder, cache folder, Qt settings and a library of an old installation."""
    support, caches = tmp_path / "Library" / "Application Support", tmp_path / "Library" / "Caches"
    config, cache = support / "lrlight", caches / "lrlight"
    write(config / "galleries.json", json.dumps({"address": ADDRESS, "default_days": 30, "default_size": "2048"}))
    write(config / "backup.json", json.dumps({
        "version": 1, "host": "u1.storage.example.com", "user": "u1", "port": 23, "host_name": "pc",
        "included": [], "excluded": [], "stats": {}, "last_run": "2026-11-01T10:00:00+02:00"}))  # no repo_dir
    write(config / "secrets.json", json.dumps({"repository-password": "hunter2", "gallery-upload-key": "oldkey",
                                                f"gallery-upload-key@{ADDRESS}": "scoped"}))
    write(config / "ssh" / "id_ed25519", "PRIVATE-DUMMY")
    write(config / "ssh" / "id_ed25519.pub", "ssh-ed25519 AAAA dummy")
    write(config / "ssh" / "known_hosts", "[u1.storage.example.com]:23 ssh-ed25519 AAAAKEY\n")
    write(config / "shared_galleries.json", json.dumps({"galleries": {"trip": {"title": "Trip", "files": {}}}}))
    write(config / "import_ledger.json", json.dumps({"version": 2, "imported": ["k1", "k2"], "digests": {}}))
    cfg = sync_config.SyncConfig(file_path=config / "sync.json")
    cfg.remote = sync_config.RemoteConfig(host="mac.example.test", user="s", path="~/Pictures/Library")
    cfg.mark_synced(sync_config.PAIR_REMOTE, "10 copied")
    cfg.save()
    write(cache / "tags.sqlite", b"tag index")
    write(cache / "thumbs" / "ab" / "abcdef.jpg", b"jpg")
    legacy_ini = tmp_path / "old-settings.ini"
    library = tmp_path / "Pictures" / "Library"
    photos = make_old_library(library)
    old = QSettings(str(legacy_ini), QSettings.Format.IniFormat)
    old.setValue("library/root_refs", json.dumps([{"path": str(library)}]))
    old.setValue("library/favorites", [str(library / "01-01-2024")])
    old.setValue("view/thumbnail_size", 222)
    old.sync()
    return SimpleNamespace(support=support, caches=caches, config=config, cache=cache, ini=legacy_ini,
                           library=library, photos=photos, new_config=support / "fotothiki",
                           new_cache=caches / "fotothiki", files={p.relative_to(config).as_posix()
                                                                  for p in config.rglob("*") if p.is_file()})


@pytest.fixture
def old_profile(tmp_path):
    return make_old_profile(tmp_path)


@pytest.fixture
def defaults(old_profile, monkeypatch):
    """Point the *default* locations (not the override variables) at the old profile's neighbours, so the
    legacy -> new logic of ``paths`` runs for real, entirely under tmp_path."""
    monkeypatch.delenv("FOTOTHIKI_CONFIG_DIR")
    monkeypatch.delenv("FOTOTHIKI_CACHE_DIR")
    monkeypatch.setattr(paths, "default_config_dir", lambda: old_profile.new_config)
    monkeypatch.setattr(paths, "default_cache_dir", lambda: old_profile.new_cache)
    monkeypatch.setattr(secrets, "backend", lambda: "file")
    monkeypatch.delenv("FOTOTHIKI_SECRETS_FILE")
    return old_profile


# ---------------------------------------------------------------------------
# Settings and cache folders
# ---------------------------------------------------------------------------
@no_conversion_on_windows
def test_settings_and_cache_are_found_under_the_new_names(defaults):
    p = defaults
    assert paths.config_dir() == p.new_config and paths.cache_dir() == p.new_cache
    assert not p.config.exists() and not p.cache.exists()
    assert {f.relative_to(p.new_config).as_posix() for f in p.new_config.rglob("*") if f.is_file()} == p.files
    assert (p.new_cache / "tags.sqlite").read_bytes() == b"tag index" and (p.new_cache / "thumbs/ab/abcdef.jpg").exists()
    # the normal entry points find the data
    assert galleries.load_config().address == ADDRESS
    assert galleries.get_key(ADDRESS) == "scoped"
    assert secrets.get_secret("repository-password") == "hunter2"
    assert galleries.Record().slugs() == ["trip"]
    assert len(importer.Ledger()) == 2
    assert sshsetup.ssh_dir() == p.new_config / "ssh"
    assert (sshsetup.ssh_dir() / "id_ed25519").read_text() == "PRIVATE-DUMMY"
    assert "AAAAKEY" in sshsetup.SshTarget("u1.storage.example.com", "u1").known_hosts.read_text()
    cfg = BackupConfig.load()
    assert cfg.host == "u1.storage.example.com" and cfg.repo_dir == "lrlight-backup"
    assert cfg.repository == "sftp://u1@u1.storage.example.com:23/lrlight-backup"
    sync = sync_config.SyncConfig.load()
    assert sync.pair(sync_config.PAIR_REMOTE).first_done and sync.remote.host == "mac.example.test"


@no_conversion_on_windows
def test_gallery_key_falls_back_to_the_unscoped_one_through_the_moved_file(defaults):
    (defaults.config / "secrets.json").write_text(json.dumps({"gallery-upload-key": "oldkey"}))
    assert galleries.get_key(ADDRESS) == "oldkey"
    assert galleries.get_key("https://other.example.test") == ""


@no_conversion_on_windows
def test_both_folders_with_content_merge_what_is_missing_and_the_new_one_wins(defaults):
    write(defaults.new_config / "galleries.json", json.dumps({"address": "https://new.example.test"}))
    assert paths.config_dir() == defaults.new_config
    assert galleries.load_config().address == "https://new.example.test"
    assert (defaults.config / "galleries.json").read_text().count(ADDRESS)  # the clashing entry stays where it was
    assert [p.name for p in defaults.config.iterdir()] == ["galleries.json"]  # everything else moved across
    assert {f.relative_to(defaults.new_config).as_posix() for f in defaults.new_config.rglob("*") if f.is_file()} \
        == defaults.files
    assert galleries.get_key(ADDRESS) == "scoped"


@no_conversion_on_windows
def test_a_stray_new_cache_folder_does_not_hide_the_old_thumbnails(defaults):
    write(defaults.new_cache / "stray.tmp", b"x")
    assert paths.cache_dir() == defaults.new_cache
    assert (defaults.new_cache / "thumbs/ab/abcdef.jpg").exists() and (defaults.new_cache / "tags.sqlite").exists()
    assert (defaults.new_cache / "stray.tmp").exists() and not defaults.cache.exists()


@no_conversion_on_windows
def test_the_unison_state_folders_merge_one_level_down(tmp_path):
    home = tmp_path / "home"
    write(home / ".lrlight-sync" / "unison" / "arOLD", b"old archive")
    write(home / ".lrlight-sync" / "unison" / "arBOTH", b"old version")
    write(home / ".fotothiki-sync" / "unison" / "arBOTH", b"new version")
    write(home / ".fotothiki-sync" / "unison" / "arNEW", b"new")
    assert legacy.migrate_sync_state(home)
    state = home / ".fotothiki-sync" / "unison"
    assert (state / "arOLD").read_bytes() == b"old archive" and (state / "arBOTH").read_bytes() == b"new version"
    assert (home / ".lrlight-sync" / "unison" / "arBOTH").read_bytes() == b"old version"
    assert not (home / ".lrlight-sync" / "unison" / "arOLD").exists()


def test_the_test_session_never_resolves_a_real_user_location():
    real_home = Path(os.path.expanduser("~"))
    for resolved in (paths.config_dir(), paths.cache_dir(), U.state_dir(), Path(os.environ["FOTOTHIKI_SETTINGS_FILE"]),
                     Path(os.environ["FOTOTHIKI_SECRETS_FILE"])):
        assert real_home not in resolved.parents or "fotothiki-tests-" in str(resolved) or "pytest-" in str(resolved)
        assert "Library" not in resolved.parts[:4] or "pytest-" in str(resolved) or "fotothiki-tests-" in str(resolved)
    assert paths.config_dir() != paths.default_config_dir() and paths.cache_dir() != paths.default_cache_dir()
    assert U.state_dir() != Path.home() / U.STATE_SUBDIR


@no_conversion_on_windows
def test_an_empty_new_folder_is_replaced(defaults):
    defaults.new_config.mkdir(parents=True)
    paths.config_dir()
    assert not defaults.config.exists() and (defaults.new_config / "galleries.json").exists()


@no_conversion_on_windows
def test_the_conversion_happens_once_per_process(defaults):
    paths.config_dir()
    shutil.copytree(defaults.new_config, defaults.config)  # the old folder "comes back"
    shutil.rmtree(defaults.new_config)
    assert paths.config_dir() == defaults.new_config
    assert not (defaults.new_config / "galleries.json").exists()  # not looked at again
    assert (defaults.config / "galleries.json").exists()


def test_kill_switch_and_override_variables_prevent_the_conversion(defaults, monkeypatch):
    monkeypatch.setenv("FOTOTHIKI_NO_MIGRATE", "1")
    assert paths.config_dir() == defaults.new_config and paths.cache_dir() == defaults.new_cache
    assert defaults.config.exists() and defaults.cache.exists()
    assert not (defaults.new_config / "galleries.json").exists()
    assert not legacy.migrate_user_folder(defaults.new_config, defaults.config)
    monkeypatch.delenv("FOTOTHIKI_NO_MIGRATE")
    legacy.reset()
    # an override variable: the folder named there is used as it is; the default one is never looked at
    other = defaults.support.parent / "chosen"
    monkeypatch.setenv("FOTOTHIKI_CONFIG_DIR", str(other))
    monkeypatch.setenv("FOTOTHIKI_CACHE_DIR", str(other / "cache"))
    assert paths.config_dir() == other and paths.cache_dir() == other / "cache"
    assert defaults.config.exists() and defaults.cache.exists()
    assert not (defaults.new_config / "galleries.json").exists()


@no_conversion_on_windows
def test_the_kill_switch_value_zero_does_not_disable(monkeypatch):
    monkeypatch.setenv("FOTOTHIKI_NO_MIGRATE", "0")
    assert not legacy.disabled()
    monkeypatch.setenv("FOTOTHIKI_NO_MIGRATE", "1")
    assert legacy.disabled()


@no_conversion_on_windows
def test_linux_qt_settings_file_is_renamed_inside_the_moved_folder(tmp_path):
    old, new = tmp_path / "config" / "lrlight", tmp_path / "config" / "fotothiki"
    write(old / "lrlight.conf", "[view]\nsize=5\n")
    write(old / "backup.json", "{}")
    assert legacy.migrate_user_folder(new, old, rename_files={"lrlight.conf": "fotothiki.conf"})
    assert (new / "fotothiki.conf").read_text() == "[view]\nsize=5\n" and not (new / "lrlight.conf").exists()


@no_conversion_on_windows
def test_the_real_default_resolvers_stay_under_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    assert tmp_path / "home" in paths.default_config_dir().parents
    assert tmp_path / "home" in paths.default_cache_dir().parents
    assert paths.default_config_dir().name == "fotothiki" and legacy.old_counterpart(paths.default_config_dir()).name == "lrlight"


# ---------------------------------------------------------------------------
# Qt settings
# ---------------------------------------------------------------------------
def ini(path: Path) -> QSettings:
    return QSettings(str(path), QSettings.Format.IniFormat)


@no_conversion_on_windows
def test_qsettings_values_are_copied_once_and_the_old_ones_stay(old_profile, tmp_path):
    new = ini(tmp_path / "new.ini")
    assert legacy.migrate_qsettings(new, ini(old_profile.ini)) == 3
    again = ini(tmp_path / "new.ini")
    assert again.value("view/thumbnail_size", type=int) == 222
    assert json.loads(again.value("library/root_refs")) == [{"path": str(old_profile.library)}]
    assert again.value("library/favorites") == [str(old_profile.library / "01-01-2024")]
    assert ini(old_profile.ini).value("view/thumbnail_size", type=int) == 222  # left in place
    ini(tmp_path / "new.ini").setValue("view/thumbnail_size", 111)
    # the new settings have keys now: the old ones are not copied again, nothing is overwritten
    new2 = ini(tmp_path / "new.ini")
    new2.setValue("view/thumbnail_size", 111)
    new2.sync()
    assert legacy.migrate_qsettings(ini(tmp_path / "new.ini"), ini(old_profile.ini)) == 0
    assert ini(tmp_path / "new.ini").value("view/thumbnail_size", type=int) == 111


def test_qsettings_kill_switch_and_nothing_to_copy(old_profile, tmp_path, monkeypatch):
    assert legacy.migrate_qsettings(ini(tmp_path / "n.ini"), ini(tmp_path / "empty.ini")) == 0
    monkeypatch.setenv("FOTOTHIKI_NO_MIGRATE", "1")
    assert legacy.migrate_qsettings(ini(tmp_path / "n.ini"), ini(old_profile.ini)) == 0
    assert not ini(tmp_path / "n.ini").allKeys()


@no_conversion_on_windows
def test_app_state_started_on_the_copied_settings_has_the_mapped_folder_and_favourite(qapp, old_profile, tmp_path):
    legacy.migrate_qsettings(ini(tmp_path / "new.ini"), ini(old_profile.ini))
    state = AppState(ini(tmp_path / "new.ini"), drives=VolumeMonitor(lambda: [], watch=False))
    assert state.roots == [old_profile.library]
    assert state.favorites == [old_profile.library / "01-01-2024"] and state.thumbnail_size == 222


# ---------------------------------------------------------------------------
# Secrets (the keychain / secret service, through fakes: the real ones are never touched)
# ---------------------------------------------------------------------------
class FakeStore:
    """A fake `secret-tool`: entries keyed by (service, account)."""

    def __init__(self, **entries):
        self.entries = {tuple(k.split("|")): v for k, v in entries.items()}
        self.calls = []

    def run(self, argv, stdin):
        self.calls.append((argv[1], dict(zip(argv[2::2], argv[3::2]))))
        verb = argv[1]
        attrs = argv[argv.index("service"):] if "service" in argv else []
        key = (attrs[1], attrs[3]) if attrs else None
        if verb == "lookup":
            value = self.entries.get(key)
            return subprocess.CompletedProcess(argv, 0 if value is not None else 1, value or "", "")
        if verb == "store":
            self.entries[key] = stdin
        elif verb == "clear":
            self.entries.pop(key, None)
        return subprocess.CompletedProcess(argv, 0, "", "")


@pytest.fixture
def secret_service(monkeypatch):
    store = FakeStore(**{"lrlight|gallery-upload-key": "oldkey", "lrlight|repository-password": "hunter2"})
    monkeypatch.setattr(secrets, "backend", lambda: "secret-service")
    monkeypatch.setattr(secrets, "_run", store.run)
    return store


@no_conversion_on_windows
def test_a_secret_saved_under_the_old_service_is_found_copied_and_kept(secret_service):
    assert secrets.get_secret("repository-password") == "hunter2"
    assert secret_service.entries[("fotothiki", "repository-password")] == "hunter2"  # best-effort copy
    assert secret_service.entries[("lrlight", "repository-password")] == "hunter2"  # never removed
    assert secrets.get_secret("never-saved") is None


def test_a_new_entry_wins_over_the_old_one(secret_service):
    secret_service.entries[("fotothiki", "repository-password")] = "new"
    assert secrets.get_secret("repository-password") == "new"
    assert not any(c[1].get("service") == "lrlight" for c in secret_service.calls)


@no_conversion_on_windows
def test_the_gallery_key_reaches_the_unscoped_old_one_through_the_old_service(secret_service, tmp_path):
    galleries.save_config(galleries.GalleryConfig(address=ADDRESS))
    assert galleries.get_key(ADDRESS) == "oldkey"
    assert galleries.get_key("https://other.example.test") == ""


@no_conversion_on_windows
def test_the_old_service_is_not_asked_with_the_kill_switch_and_a_failed_copy_still_returns(secret_service, monkeypatch):
    monkeypatch.setenv("FOTOTHIKI_NO_MIGRATE", "1")
    assert secrets.get_secret("repository-password") is None
    monkeypatch.delenv("FOTOTHIKI_NO_MIGRATE")
    original = secret_service.run

    def failing_store(argv, stdin):
        if argv[1] == "store":
            raise OSError("locked")
        return original(argv, stdin)

    monkeypatch.setattr(secrets, "_run", failing_store)
    assert secrets.get_secret("repository-password") == "hunter2"
    assert ("fotothiki", "repository-password") not in secret_service.entries


@no_conversion_on_windows
def test_deleting_a_secret_does_not_let_the_old_copy_come_back(secret_service):
    assert secrets.get_secret("repository-password") == "hunter2"
    secrets.delete_secret("repository-password")
    assert secrets.get_secret("repository-password") is None


@no_conversion_on_windows
def test_keychain_lookup_under_the_old_service(monkeypatch):
    sent = []

    def run(argv, stdin):
        sent.append(stdin)
        if "-s lrlight " in stdin:
            return subprocess.CompletedProcess(argv, 0, "hunter2\n", "")
        if stdin.startswith("add-generic-password"):
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "security: could not be found in the keychain")

    monkeypatch.setattr(secrets, "backend", lambda: "keychain")
    monkeypatch.setattr(secrets, "_run", run)
    assert secrets.get_secret("repository-password") == "hunter2"
    assert sent[0].startswith("find-generic-password -s fotothiki ") and "-s lrlight " in sent[1]
    assert sent[2].startswith("add-generic-password -U -s fotothiki ")
    assert not any(s.startswith("delete") for s in sent)


# ---------------------------------------------------------------------------
# A library: the sidecar folders and the holding folder
# ---------------------------------------------------------------------------
@no_conversion_on_windows
def test_the_whole_library_is_converted_and_nothing_is_lost(old_profile):
    lib, photos = old_profile.library, old_profile.photos
    blobs, files = sidecar_blobs(lib), photo_bytes(lib)
    report = legacy.migrate_library(lib)
    assert report.folders == 2 and report.held == "renamed" and not report.leftovers and not report.errors
    assert not outside_held(lib, ".lrlight") and not (lib / ".lrlight-held").exists()
    assert sidecar_blobs(lib) == blobs and photo_bytes(lib) == files  # every sidecar, every photo, byte for byte
    assert_edits_load(photos)
    assert sidecar.sidecar_path(photos["a"]) == lib / "01-01-2024" / ".fotothiki" / "a.ARW.json"
    # the holding folder is read under its new name
    [batch] = held.batches(lib)
    assert batch.name == "2026-01-01_120000" and sorted(f.rel for f in batch.files) == ["x/.lrlight/old.ARW.json", "x/old.ARW"]
    assert (lib / ".fotothiki-held" / batch.name / "x" / "old.ARW").read_bytes() == b"held photo"


@no_conversion_on_windows
def test_a_second_run_changes_nothing(old_profile):
    legacy.migrate_library(old_profile.library)
    before = tree(old_profile.library)
    blobs = sidecar_blobs(old_profile.library)
    report = legacy.migrate_library(old_profile.library)
    assert not report.changed and report.folders == 0 and report.held == "none"
    assert tree(old_profile.library) == before and sidecar_blobs(old_profile.library) == blobs


@no_conversion_on_windows
def test_a_folder_is_converted_the_first_time_its_sidecar_is_used(old_profile):
    photos = old_profile.photos
    assert sidecar.load_edits(photos["c"]) == EDITS  # no migrate_library call at all
    assert not (photos["c"].parent / ".lrlight").exists() and (photos["c"].parent / ".fotothiki").is_dir()
    assert (photos["a"].parent / ".lrlight").is_dir()  # other folders are not touched until they are used
    sidecar.save_tags(photos["b"], ["new"])
    assert not (photos["b"].parent / ".lrlight").exists()
    assert sidecar.load_tags(photos["b"]) == ["new"] and sidecar.load_edits(photos["a"]) == EDITS


@no_conversion_on_windows
def test_the_tag_record_finds_tags_in_old_folders(old_profile, tmp_path):
    index = tagindex.TagIndex(tmp_path / "tags.sqlite")
    assert tagindex.refresh(index, [old_profile.library])
    names = {photo.name for photo in old_profile.photos.values() if tagindex.sidecar_stamp(photo)}
    assert names == {"a.ARW", "b.ARW", "c d.ARW"}
    assert not outside_held(old_profile.library, ".lrlight")


@no_conversion_on_windows
def test_a_held_file_restored_from_an_old_batch_goes_back_into_the_new_sidecar_folder(old_profile):
    lib = old_profile.library
    result = held.restore(lib, "2026-01-01_120000", "x/.lrlight/old.ARW.json")
    assert result.restored == ["x/.fotothiki/old.ARW.json"] and (lib / "x" / ".fotothiki" / "old.ARW.json").is_file()
    assert not (lib / "x" / ".lrlight").exists()


@no_conversion_on_windows
def test_held_operations_convert_the_holding_folder_first(old_profile):
    lib = old_profile.library
    assert held.stats(lib) == (2, len(b"held photo") + 2)
    assert (lib / ".fotothiki-held").is_dir() and not (lib / ".lrlight-held").exists()


@no_conversion_on_windows
def test_when_both_exist_missing_files_move_identical_ones_go_and_different_ones_stay(tmp_path):
    folder = tmp_path / "Trip"
    photo = write(folder / "p.ARW", b"photo")
    other = write(folder / "q.ARW", b"photo2")
    third = write(folder / "r.ARW", b"photo3")
    legacy_sidecar(photo, EDITS)  # missing in the new folder: moved
    legacy_sidecar(other, tags=["same"])
    legacy_sidecar(other, tags=["same"], folder=".fotothiki")  # identical bytes: the old duplicate is removed
    legacy_sidecar(third, tags=["old"])
    legacy_sidecar(third, tags=["new"], folder=".fotothiki")  # different: both stay, the new one wins
    different_old = (folder / ".lrlight" / "r.ARW.json").read_bytes()
    different_new = (folder / ".fotothiki" / "r.ARW.json").read_bytes()
    report = legacy.migrate_library(tmp_path)
    assert report.leftovers == [str(folder)] and report.folders == 0
    assert sorted(p.name for p in (folder / ".fotothiki").iterdir()) == ["p.ARW.json", "q.ARW.json", "r.ARW.json"]
    assert [p.name for p in (folder / ".lrlight").iterdir()] == ["r.ARW.json"]
    assert (folder / ".lrlight" / "r.ARW.json").read_bytes() == different_old
    assert (folder / ".fotothiki" / "r.ARW.json").read_bytes() == different_new
    assert sidecar.load_edits(photo) == EDITS and sidecar.load_tags(third) == ["new"]
    assert legacy.has_leftovers(folder)


@no_conversion_on_windows
def test_the_holding_folders_merge_without_overwriting(tmp_path):
    write(tmp_path / ".lrlight-held" / "2026-01-01_120000" / "a", b"old batch")
    write(tmp_path / ".lrlight-held" / "2026-02-02_120000" / "b", b"clash old")
    write(tmp_path / ".fotothiki-held" / "2026-02-02_120000" / "b", b"clash new")
    report = legacy.migrate_library(tmp_path)
    assert report.held == "leftover"
    assert (tmp_path / ".fotothiki-held" / "2026-01-01_120000" / "a").read_bytes() == b"old batch"
    assert (tmp_path / ".fotothiki-held" / "2026-02-02_120000" / "b").read_bytes() == b"clash new"
    assert (tmp_path / ".lrlight-held" / "2026-02-02_120000" / "b").read_bytes() == b"clash old"


@no_conversion_on_windows
@pytest.mark.skipif(is_root or sys.platform == "win32", reason="permissions do not stop root")
def test_a_read_only_folder_still_shows_its_edits_through_the_read_fallback(tmp_path):
    folder = tmp_path / "card"
    photo = write(folder / "p.ARW", b"photo")
    legacy_sidecar(photo, EDITS, FACES, TAGS)
    os.chmod(folder, 0o555)  # nothing can be renamed inside
    try:
        report = legacy.migrate_library(tmp_path)
        assert report.leftovers == [str(folder)] and (folder / ".lrlight").is_dir()
        assert sidecar.load_edits(photo) == EDITS and sidecar.load_faces(photo) == FACES
        assert sidecar.load_tags(photo) == TAGS
        assert sidecar.sidecar_path(photo) == folder / ".fotothiki" / "p.ARW.json"  # writes go to the new name
        assert tagindex.sidecar_stamp(photo) is not None
        with pytest.raises(OSError):
            sidecar.save_tags(photo, ["x"])
    finally:
        os.chmod(folder, 0o755)


@no_conversion_on_windows
def test_a_symlinked_sidecar_folder_is_not_followed_or_renamed(tmp_path):
    elsewhere = tmp_path / "elsewhere"
    write(elsewhere / "x.json", b"{}")
    folder = tmp_path / "lib" / "Trip"
    folder.mkdir(parents=True)
    os.symlink(elsewhere, folder / ".lrlight")
    photo = write(folder / "x", b"p")
    report = legacy.migrate_library(tmp_path / "lib")
    assert report.folders == 0 and not report.leftovers
    assert (folder / ".lrlight").is_symlink() and not (folder / ".fotothiki").exists()
    assert (elsewhere / "x.json").read_bytes() == b"{}"
    assert sidecar.load_edits(photo) == EditSettings()
    assert (folder / ".lrlight").is_symlink()


@no_conversion_on_windows
def test_the_walk_does_not_follow_links_to_other_folders_or_enter_holding_folders(tmp_path):
    outside = tmp_path / "outside"
    legacy_sidecar(write(outside / "o.ARW", b"o"), EDITS)
    lib = tmp_path / "lib"
    lib.mkdir()
    os.symlink(outside, lib / "link")
    write(lib / ".fotothiki-held" / "2026-01-01_120000" / ".lrlight" / "h.json", b"{}")
    legacy.migrate_library(lib)
    assert (outside / ".lrlight").is_dir() and not (outside / ".fotothiki").exists()
    assert (lib / ".fotothiki-held" / "2026-01-01_120000" / ".lrlight" / "h.json").exists()


def test_the_kill_switch_stops_every_library_conversion(old_profile, monkeypatch):
    monkeypatch.setenv("FOTOTHIKI_NO_MIGRATE", "1")
    before = tree(old_profile.library)
    assert not legacy.migrate_library(old_profile.library).changed
    assert sidecar.load_tags(old_profile.photos["a"]) == []  # nothing was converted, so nothing is found
    held.stats(old_profile.library)
    assert tree(old_profile.library) == before


@no_conversion_on_windows
def test_two_conversions_of_one_library_at_once_wait_for_each_other(old_profile):
    reports = []
    threads = [threading.Thread(target=lambda: reports.append(legacy.migrate_library(old_profile.library)))
               for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(r.folders for r in reports) == 2 and not any(r.errors for r in reports)
    assert_edits_load(old_profile.photos)


@no_conversion_on_windows
def test_a_cancelled_walk_stops(old_profile):
    report = legacy.migrate_library(old_profile.library, cancelled=lambda: True)
    assert report.cancelled and report.folders == 0


@no_conversion_on_windows
def test_app_state_converts_connected_mapped_folders_in_the_background(qapp, old_profile, tmp_path):
    settings = ini(tmp_path / "s.ini")
    settings.setValue("library/root_refs", json.dumps([{"path": str(old_profile.library)}]))
    state = AppState(settings, drives=VolumeMonitor(lambda: [], watch=False))
    assert state.roots == [old_profile.library]
    wait_until(qapp, lambda: not outside_held(old_profile.library, ".lrlight")
               and not (old_profile.library / ".lrlight-held").exists())
    assert_edits_load(old_profile.photos)


@no_conversion_on_windows
def test_a_backup_run_converts_the_folder_before_restic_looks_at_it(qapp, old_profile, monkeypatch):
    seen = {}

    class FakeRestic:
        def __init__(self, repo):
            pass

        def unlock(self):
            pass

        def backup(self, folder, excludes=(), *, run_id, progress=None, cancel=None):
            seen["old"] = outside_held(folder, ".lrlight")
            seen["new"] = outside_held(folder, ".fotothiki")
            return SimpleNamespace(snapshot_id="s", files=1, size=1, added=0, warnings=())

    monkeypatch.setattr(backup_mod, "Restic", FakeRestic)
    manager = BackupManager(VolumeMonitor(lambda: [], watch=False), BackupConfig())
    manager._repo = lambda: None  # type: ignore[method-assign]
    ref = backup_config.make_ref(old_profile.library, [])
    result = manager._backup_worker([(ref, [], 0)], "r1")
    assert result.ok and seen["old"] == [] and len(seen["new"]) == 2
    manager.shutdown()


# ---------------------------------------------------------------------------
# Backup: repository folder, tags and excludes
# ---------------------------------------------------------------------------
def test_a_saved_backup_file_without_repo_dir_keeps_the_old_name(tmp_path):
    path = write(tmp_path / "b.json", json.dumps({"host": "h", "user": "u"}))
    assert BackupConfig.load(path).repo_dir == "lrlight-backup"
    write(path, json.dumps({"host": "h", "user": "u", "repo_dir": "mine"}))
    assert BackupConfig.load(path).repo_dir == "mine"  # an explicit value is kept
    write(path, json.dumps({"host": "h", "user": "u", "repo_dir": "fotothiki-backup"}))
    assert BackupConfig.load(path).repo_dir == "fotothiki-backup"
    write(path, json.dumps({"included": []}))
    assert BackupConfig.load(path).repo_dir == "fotothiki-backup"  # a brand-new configuration
    assert BackupConfig().repo_dir == "fotothiki-backup"


def test_snapshots_of_both_tags_are_listed_and_new_ones_get_the_new_tag(tmp_path, monkeypatch):
    seen = []
    reply = json.dumps([
        {"id": "a" * 64, "short_id": "aaaaaaaa", "time": "2026-11-01T10:00:00Z", "hostname": "pc",
         "paths": ["/p"], "tags": ["lrlight", "run-1"]},
        {"id": "b" * 64, "short_id": "bbbbbbbb", "time": "2026-12-01T10:00:00Z", "hostname": "pc",
         "paths": ["/p"], "tags": ["fotothiki", "run-2"]}])
    tool = restic.Restic.__new__(restic.Restic)
    tool.repo = SimpleNamespace(host_name="pc")
    tool._run_ok = lambda args, **kw: (seen.append(list(args)), SimpleNamespace(lines=[reply]))[1]
    snaps = tool.snapshots()
    assert [s.run_id for s in snaps] == ["2", "1"]
    args = seen[0]
    tags = [args[i + 1] for i, a in enumerate(args) if a == "--tag"]
    assert tags == ["fotothiki", "lrlight"]  # repeated --tag is "or" in restic

    def fake_exec(args, on_line=None, **kw):
        seen.append(list(args))
        on_line(json.dumps({"message_type": "summary", "snapshot_id": "x" * 64, "total_files_processed": 1}))
        return SimpleNamespace(code=0)

    tool._exec = fake_exec
    (tmp_path / "f").mkdir()
    tool.backup(tmp_path / "f", run_id="r9")
    args = seen[1]
    assert [args[i + 1] for i, a in enumerate(args) if a == "--tag"] == ["fotothiki", "run-r9"]
    excluded = [args[i + 1] for i, a in enumerate(args) if a == "--exclude"]
    assert ".fotothiki-held" in excluded and ".lrlight-held" in excluded


# ---------------------------------------------------------------------------
# Unison: ignore rules, state folder, the other computer
# ---------------------------------------------------------------------------
def test_unison_ignores_the_old_names_as_well_as_the_new_ones():
    for name in (".fotothiki-held", ".lrlight-held", "a.ARW.fotothiki-part", "a.ARW.lrlight-part",
                 "a.ARW.fotothiki-rename", "a.ARW.lrlight-rename"):
        assert U.is_ignored(f"Trip/{name}")
    assert U.is_ignored(".lrlight-held/2026-01-01_120000/x") and U.is_ignored("a/b.lrlight-part")
    assert not U.is_ignored("Trip/.lrlight/a.ARW.json")  # the sidecar folder itself is synced (and converted)
    profile = U.build_profile(U.Pair(U.Side("a", Path("/a"), "a"), U.Side("b", Path("/b"), "b")), preview=True)
    for name in (".fotothiki-held", ".lrlight-held", "*.fotothiki-part", "*.lrlight-part", "*.lrlight-rename"):
        assert f"ignore = Name {name}" in profile


@no_conversion_on_windows
def test_the_unison_state_folder_is_renamed_when_the_new_one_is_missing(tmp_path, monkeypatch):
    home = tmp_path / "home"
    write(home / ".lrlight-sync" / "unison" / "arabc123", b"archive")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("FOTOTHIKI_SYNC_STATE")
    assert U.state_dir() == home / ".fotothiki-sync" / "unison"
    assert (home / ".fotothiki-sync" / "unison" / "arabc123").read_bytes() == b"archive"
    assert not (home / ".lrlight-sync").exists()


def test_the_unison_state_folder_is_left_alone_with_the_kill_switch(tmp_path, monkeypatch):
    home = tmp_path / "home"
    write(home / ".lrlight-sync" / "unison" / "old", b"1")
    shutil.rmtree(home / ".lrlight-sync")
    write(home / ".lrlight-sync" / "unison" / "old", b"1")
    legacy.reset()
    monkeypatch.setenv("FOTOTHIKI_NO_MIGRATE", "1")
    assert not legacy.migrate_sync_state(home) and (home / ".lrlight-sync").exists()


def test_the_override_variable_means_the_default_state_folder_is_not_looked_at(tmp_path, monkeypatch):
    home = tmp_path / "home"
    write(home / ".lrlight-sync" / "unison" / "old", b"1")
    monkeypatch.setenv("HOME", str(home))
    assert U.state_dir() == tmp_path / "unison-state"  # conftest's override
    assert (home / ".lrlight-sync").exists()


def run_sh(script: str, **env) -> str:
    proc = subprocess.run(["sh", "-s"], input=script, capture_output=True, text=True, env={**os.environ, **env})
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


@no_conversion_on_windows
def test_the_remote_script_converts_the_other_computers_library_without_overwriting(tmp_path):
    home = tmp_path / "remote home"
    root = home / "My Pictures" / "Lib rary"
    write(home / ".lrlight-sync" / "unison" / "ar1", b"archive")
    write(root / "Trip one" / ".lrlight" / "a.json", b"A")
    write(root / "Trip one" / "deeper dir" / ".lrlight" / "b.json", b"B")
    write(root / "Clash" / ".lrlight" / "c.json", b"old")
    write(root / "Clash" / ".fotothiki" / "c.json", b"new")
    write(root / ".lrlight-held" / "2026-01-01_120000" / "x" / ".lrlight" / "h.json", b"H")  # inside: untouched
    write(root / "Linked" / "t", b"t")
    os.symlink(tmp_path, root / "Linked" / ".lrlight")
    script = legacy.remote_script(str(root), str(home))
    assert run_sh(script).strip() == ""
    assert (root / "Trip one" / ".fotothiki" / "a.json").read_bytes() == b"A" and not (root / "Trip one" / ".lrlight").exists()
    assert (root / "Trip one" / "deeper dir" / ".fotothiki" / "b.json").read_bytes() == b"B"
    assert (root / "Clash" / ".lrlight" / "c.json").read_bytes() == b"old"
    assert (root / "Clash" / ".fotothiki" / "c.json").read_bytes() == b"new"
    assert (root / ".fotothiki-held" / "2026-01-01_120000" / "x" / ".lrlight" / "h.json").read_bytes() == b"H"
    assert not (root / ".lrlight-held").exists()
    assert (root / "Linked" / ".lrlight").is_symlink() and not (root / "Linked" / ".fotothiki").exists()
    assert (home / ".fotothiki-sync" / "unison" / "ar1").read_bytes() == b"archive" and not (home / ".lrlight-sync").exists()
    before = tree(home)
    run_sh(script)  # idempotent
    assert tree(home) == before


@no_conversion_on_windows
def test_the_remote_script_uses_home_when_no_home_is_known_and_keeps_an_existing_new_state_folder(tmp_path):
    home = tmp_path / "h"
    write(home / ".lrlight-sync" / "x", b"1")
    write(home / ".fotothiki-sync" / "y", b"2")
    (tmp_path / "root").mkdir()
    run_sh(legacy.remote_script(str(tmp_path / "root")), HOME=str(home))
    assert (home / ".lrlight-sync" / "x").exists() and (home / ".fotothiki-sync" / "y").exists()
    shutil.rmtree(home / ".fotothiki-sync")
    run_sh(legacy.remote_script(str(tmp_path / "root")), HOME=str(home))
    assert (home / ".fotothiki-sync" / "x").exists()


@no_conversion_on_windows
def test_the_remote_script_does_nothing_for_a_missing_root(tmp_path):
    assert run_sh(legacy.remote_script(str(tmp_path / "nope"), str(tmp_path))) == ""


@no_conversion_on_windows
def test_remote_preparation_runs_the_conversion_before_the_holding_folder_is_made(tmp_path, monkeypatch):
    """_prepare asks the other computer to convert its folders, then makes its holding folder, in that order."""
    scripts = []
    remote_lib = tmp_path / "remote lib"
    remote_lib.mkdir()
    write(remote_lib / "T" / ".lrlight" / "a.json", b"A")

    def run(script):
        scripts.append(script)
        return subprocess.run(["sh", "-s"], input=script, capture_output=True, text=True).stdout

    ssh = sshsetup.SshTarget("mac.example.test", "s", 22, tmp_path / "k", tmp_path / "kh")
    pair = U.Pair(U.Side("This", tmp_path / "local", "pc"),
                  U.Side("Mac", remote_lib, "mac", ssh, "/bin/true", str(tmp_path / "rh"), "/bin/true"))
    (tmp_path / "local").mkdir()
    monkeypatch.setattr(U, "local_unison", lambda binary=None: (Path("/bin/true"), (2, 53, 7)))
    prepared = U._prepare(pair, preview=True, force=None, choices=None, auto_paths=(), run_remote=run,
                          binary=None, cancel=None, seal_old=False)
    U._cleanup(prepared)
    assert "LRL_MIGRATE_FAIL" in scripts[0] and "mkdir -p" in scripts[1]
    assert (remote_lib / "T" / ".fotothiki" / "a.json").exists() and (remote_lib / ".fotothiki-held").is_dir()


# ---------------------------------------------------------------------------
# The other computer's scan: its cache under the new or the old folder name
# ---------------------------------------------------------------------------
@no_conversion_on_windows
@pytest.mark.parametrize("folder, expected", [("lrlight", "lrlight"), ("fotothiki", "fotothiki")])
def test_the_other_scan_looks_in_the_new_cache_folder_first_then_the_old(tmp_path, folder, expected):
    home = tmp_path / "rh"
    write(home / ".cache" / folder / "faces.sqlite", b"x" * 7)

    def run(script):
        return run_sh(script, HOME=str(home), FOTOTHIKI_CACHE_DIR="", XDG_CACHE_HOME="", LRLIGHT_CACHE_DIR="")

    found = otherscan.locate(run)
    assert found.file == f"{home}/.cache/{expected}/faces.sqlite" and found.size == 7
    write(home / ".cache" / "fotothiki" / "faces.sqlite", b"y" * 3)
    assert otherscan.locate(run).file == f"{home}/.cache/fotothiki/faces.sqlite"


# ---------------------------------------------------------------------------
# The whole thing through the entry points, with real Unison
# ---------------------------------------------------------------------------
BINARY = U.find_unison()
real = pytest.mark.skipif(BINARY is None, reason="unison is not installed")


def _old_ignore():
    return tuple(n for n in U.IGNORE_NAMES if "fotothiki" not in n)


def _rename_all(root: Path, old: str, new: str) -> int:
    n = 0
    for p in sorted(root.rglob(old), key=lambda p: -len(p.parts)):
        if p.is_dir() and not p.is_symlink():
            p.rename(p.with_name(new))
            n += 1
    return n


@no_conversion_on_windows
@real
def test_a_pair_synchronised_by_the_old_version_is_not_a_first_sync_for_the_new_one(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    a, b = tmp_path / "pc lib", tmp_path / "drive lib"
    for root in (a, b):
        root.mkdir()
    photo = write(a / "Trip" / "p 1.ARW", b"photo one")
    legacy_sidecar(photo, EDITS, FACES, TAGS)
    write(a / "Trip" / "p 2.ARW", b"photo two")
    legacy_sidecar(a / "Trip" / "p 2.ARW", tags=["x"])
    write(b / "only-b.jpg", b"only b")
    pair = U.Pair(U.Side("This computer", a, "pc"), U.Side("Drive", b, "drive"), fat=True)

    # --- what the old version did: its state folder, its server user name, its ignore list, no conversion
    monkeypatch.setenv("FOTOTHIKI_SYNC_STATE", str(home / ".lrlight-sync" / "unison"))
    with monkeypatch.context() as old:
        old.setattr(U, "_SERVER_USER", "lrlight")
        old.setattr(U, "IGNORE_NAMES", _old_ignore())
        old.setattr(legacy, "migrate_library", lambda *a, **k: legacy.Report())
        old.setattr(legacy, "migrate_held", lambda *a, **k: legacy.NONE)
        first = U.apply(pair, force="a")
        assert first.ok
        # the old version's holding folder, named the old way
        (a / ".fotothiki-held").rename(a / ".lrlight-held")
        (b / ".fotothiki-held").rename(b / ".lrlight-held")
        assert not U.preview(pair).no_archive
    assert (b / "Trip" / ".lrlight" / "p 1.ARW.json").is_file() and not list(a.rglob(".fotothiki"))
    assert any(p.name.startswith("ar") for p in (home / ".lrlight-sync" / "unison").iterdir())
    assert not (home / ".fotothiki-sync").exists()
    blobs_a, blobs_b = sidecar_blobs(a), sidecar_blobs(b)
    photos_a, photos_b = photo_bytes(a), photo_bytes(b)

    # --- the new version, started on the same computer: no override, so ~/.lrlight-sync is found
    monkeypatch.delenv("FOTOTHIKI_SYNC_STATE")
    legacy.reset()
    pv = U.preview(pair)
    assert not pv.no_archive  # the archives were found: this is not a first sync
    assert pv.items == [] and U.plan(pv).is_empty  # nothing to transfer: both sides were converted alike
    assert (home / ".fotothiki-sync" / "unison").is_dir() and not (home / ".lrlight-sync").exists()
    for root in (a, b):
        assert not outside_held(root, ".lrlight") and not (root / ".lrlight-held").exists()
        assert (root / ".fotothiki-held").is_dir()
    assert sidecar_blobs(a) == blobs_a and sidecar_blobs(b) == blobs_b
    assert photo_bytes(a) == photos_a and photo_bytes(b) == photos_b
    assert sidecar.load_edits(photo) == EDITS and sidecar.load_faces(photo) == FACES
    again = U.apply(pair)
    assert again.ok and again.copied == 0 and not again.skipped
    assert U.preview(pair).items == []


@no_conversion_on_windows
@real
def test_an_old_pair_where_only_one_side_was_converted_by_hand_still_matches(tmp_path, monkeypatch):
    """The other computer's folders were converted by the remote script, this one by migrate_library."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    write(a / "T" / "x.ARW", b"x")
    legacy_sidecar(a / "T" / "x.ARW", tags=["t"])
    pair = U.Pair(U.Side("A", a, "pc"), U.Side("B", b, "bee"))
    monkeypatch.setenv("FOTOTHIKI_SYNC_STATE", str(home / ".lrlight-sync" / "unison"))
    with monkeypatch.context() as old:
        old.setattr(U, "_SERVER_USER", "lrlight")
        old.setattr(U, "IGNORE_NAMES", _old_ignore())
        old.setattr(legacy, "migrate_library", lambda *a, **k: legacy.Report())
        assert U.apply(pair, force="a").ok
    monkeypatch.delenv("FOTOTHIKI_SYNC_STATE")
    legacy.reset()
    run_sh(legacy.remote_script(str(b), str(home)))  # what the preparation of a remote side runs there
    assert (b / "T" / ".fotothiki" / "x.ARW.json").is_file()
    pv = U.preview(pair)
    assert not pv.no_archive and pv.items == []


class _FallbackSettings:
    """A QSettings stand-in that, like QSettings on macOS, also lists system-wide keys while fallbacks are on."""

    def __init__(self, own):
        self.own, self.fallbacks = dict(own), True

    def setFallbacksEnabled(self, on):
        self.fallbacks = on

    def fallbacksEnabled(self):
        return self.fallbacks

    def allKeys(self):
        return list(self.own) + (["AppleLanguages", "NSGlobalThing"] if self.fallbacks else [])

    def value(self, key):
        return self.own.get(key, "system")

    def setValue(self, key, value):
        self.own[key] = value

    def sync(self):
        pass


@no_conversion_on_windows
def test_qsettings_are_copied_when_the_system_adds_its_own_keys():
    old, new = _FallbackSettings({"library/last_folder": "/photos", "ui/width": 335}), _FallbackSettings({})
    assert legacy.migrate_qsettings(new, old) == 2
    assert new.own == {"library/last_folder": "/photos", "ui/width": 335}
    assert new.fallbacks and old.fallbacks  # left as they were
    assert legacy.migrate_qsettings(new, old) == 0  # the new settings now hold the app's keys
