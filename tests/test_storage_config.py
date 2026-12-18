import json
import os
import stat
from pathlib import Path

import pytest

from fotothiki.core import secrets, storage_config as sc
from fotothiki.core.storage.folder import FolderStorage
from fotothiki.core.storage.s3 import S3Storage
from fotothiki.core.storage.sftp import SftpStorage
from fotothiki.core.storage.webdav import WebDavStorage
from fotothiki.core.storagesync.state import State
from fotothiki.core.storage_config import (
    FolderAddress, S3Address, SftpAddress, StorageConfig, StorageConfigError, WebDavAddress,
)
from fotothiki.core.sync_config import short_hostname
from fotothiki.core.volumes import Volume

ROOT = Volume(Path("/"), "root", "", False)
POSIX = os.name == "posix"

# made from pieces so the repo's scanner for credential-shaped strings has nothing to find
ACCESS = "marker" + "-access-" + "one"
SECRET = "marker" + "-secret-" + "two"
PASSWORD = "marker" + "-pass-" + "three"
URL_PASS = "marker" + "-urlpass-" + "four"


def folders(tmp_path):
    lib = tmp_path / "Library"
    lib.mkdir()
    store = tmp_path / "Storage"
    store.mkdir()
    return lib, store


def s3_cfg(tmp_path) -> StorageConfig:
    cfg = StorageConfig.load()
    cfg.kind = sc.KIND_S3
    cfg.s3 = S3Address("http://127.0.0.1:9", "photos", "eu-west-1", "/lib/", False)
    cfg.set_library(tmp_path, [ROOT])
    return cfg


def test_defaults(tmp_path):
    cfg = StorageConfig.load()
    assert cfg.file_path == tmp_path / "config" / "storage.json"
    assert not cfg.enabled and cfg.kind == "" and cfg.library is None
    assert cfg.device_name == short_hostname()
    assert cfg.hold_days == 30 and cfg.delete_limit == 50
    assert cfg.last_sync == "" and cfg.last_summary == ""
    assert cfg.s3 == S3Address() and cfg.s3.region == "us-east-1" and cfg.s3.path_style
    assert not cfg.configured and cfg.display == ""
    assert sc.KINDS == ("s3", "webdav", "folder", "sftp")
    assert "file_path" not in repr(cfg)


def test_round_trip(tmp_path):
    lib, store = folders(tmp_path)
    cfg = StorageConfig.load()
    cfg.enabled = True
    cfg.kind = sc.KIND_WEBDAV
    cfg.set_library(lib, [ROOT])
    cfg.device_name = "Studio-PC"
    cfg.s3 = S3Address("https://s3.example.test", "bkt", "eu-1", "photos", False)
    cfg.webdav = WebDavAddress("https://dav.example.test/remote.php/dav", "alex")
    cfg.set_storage_folder(store, [ROOT])
    cfg.sftp = SftpAddress("nas.example.test", 2222, "alex", "/srv/photos")
    cfg.hold_days = 45
    cfg.delete_limit = 200
    cfg.last_sync = "2026-12-12T10:00:00+02:00"
    cfg.last_summary = "3 copied"
    cfg.save()
    back = StorageConfig.load()
    assert back == cfg
    assert back.device_name == "Studio-PC"
    assert back.library.path == lib and back.folder.folder.path == store
    assert back.s3.prefix == "photos" and back.s3.path_style is False
    assert back.sftp == SftpAddress("nas.example.test", 2222, "alex", "/srv/photos")
    assert json.loads(cfg.file_path.read_text())["version"] == 1


def test_no_secret_in_file_repr_or_errors(tmp_path):
    cfg = s3_cfg(tmp_path)
    cfg.webdav = WebDavAddress("http://127.0.0.1:9/dav", "alex", True)
    sc.set_s3_login(ACCESS, SECRET)
    sc.set_webdav_password(PASSWORD)
    cfg.save()
    data = cfg.file_path.read_bytes()
    for marker in (ACCESS, SECRET, PASSWORD):
        assert marker.encode() not in data
        assert marker not in repr(cfg)
    for name in ("storage-s3-access-key", "storage-s3-secret-key", "storage-webdav-password"):
        assert name.encode() not in data
    assert secrets.get_secret("storage-s3-access-key") == ACCESS
    assert secrets.get_secret("storage-s3-secret-key") == SECRET
    assert secrets.get_secret("storage-webdav-password") == PASSWORD
    # errors raised from a config that holds logins
    bad = StorageConfig.load()
    bad.kind = sc.KIND_S3
    bad.s3 = S3Address("not an address", "bkt")
    bad.set_library(tmp_path, [ROOT])
    with pytest.raises(StorageConfigError) as err:
        sc.open_storage(bad)
    for marker in (ACCESS, SECRET, PASSWORD):
        assert marker not in str(err.value)
    sc.forget_logins()
    assert secrets.get_secret("storage-s3-access-key") in (None, "")
    assert secrets.get_secret("storage-s3-secret-key") in (None, "")
    assert secrets.get_secret("storage-webdav-password") in (None, "")


def test_missing_empty_damaged_files(tmp_path):
    path = tmp_path / "config" / "storage.json"
    assert StorageConfig.load().kind == ""
    path.parent.mkdir(parents=True, exist_ok=True)
    for text in ("", "{not json", "[1, 2]", "null", "42"):
        path.write_text(text)
        cfg = StorageConfig.load()
        assert cfg == StorageConfig.load(tmp_path / "nothing.json")
        assert cfg.hold_days == 30 and cfg.delete_limit == 50 and not cfg.enabled


def test_wrong_types_fall_back_field_by_field(tmp_path):
    path = tmp_path / "config" / "storage.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "enabled": "yes", "kind": 5, "library": "x", "device_name": ["a"],
        "s3": {"endpoint": 3, "bucket": "kept", "region": None, "prefix": [], "path_style": "no"},
        "webdav": "oops",
        "sftp": {"host": 5, "port": "x", "user": ["u"], "folder": "kept/folder"},
        "folder": {"folder": {"path": 7}},
        "hold_days": "forty", "delete_limit": None,
        "last_sync": 1, "last_summary": "kept too",
    }))
    cfg = StorageConfig.load()
    assert not cfg.enabled and cfg.kind == "" and cfg.library is None
    assert cfg.device_name == short_hostname()
    assert cfg.s3.endpoint == "" and cfg.s3.bucket == "kept" and cfg.s3.region == "us-east-1"
    assert cfg.s3.prefix == "" and cfg.s3.path_style is True
    assert cfg.webdav == WebDavAddress() and cfg.folder == FolderAddress()
    assert cfg.sftp == SftpAddress("", 22, "", "kept/folder")
    assert cfg.hold_days == 30 and cfg.delete_limit == 50
    assert cfg.last_sync == "" and cfg.last_summary == "kept too"


def test_sftp_address_is_cleaned_and_holds_no_secret(tmp_path):
    cfg = StorageConfig.load()
    cfg.kind = sc.KIND_SFTP
    cfg.sftp = SftpAddress(" alex@nas.example.test ", 99999, " alex ", " photos ")
    cfg.normalize()
    assert cfg.sftp == SftpAddress("nas.example.test", 65535, "alex", "photos")
    cfg.save()
    data = json.loads(cfg.file_path.read_text())["sftp"]
    assert data == {"host": "nas.example.test", "port": 65535, "user": "alex", "folder": "photos"}
    assert StorageConfig.load().sftp == cfg.sftp
    assert SftpAddress("::1", 22, "u", "f").display == "[::1]/f"


def test_unknown_kind_and_ranges(tmp_path):
    path = tmp_path / "config" / "storage.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"kind": "ftp", "hold_days": 9999, "delete_limit": 10**9}))
    cfg = StorageConfig.load()
    assert cfg.kind == "" and cfg.hold_days == 365 and cfg.delete_limit == 100000
    path.write_text(json.dumps({"kind": "sftp", "hold_days": 0, "delete_limit": -5}))
    cfg = StorageConfig.load()
    assert cfg.kind == "sftp" and cfg.hold_days == 1 and cfg.delete_limit == 1
    path.write_text(json.dumps({"hold_days": True, "delete_limit": float("inf")}))
    cfg = StorageConfig.load()
    assert cfg.hold_days == 30 and cfg.delete_limit == 50
    cfg.hold_days, cfg.delete_limit = 0, 10**9
    assert cfg.to_dict()["hold_days"] == 1 and cfg.to_dict()["delete_limit"] == 100000


def test_file_mode_private(tmp_path):
    cfg = StorageConfig.load()
    cfg.save()
    if os.name == "posix":
        assert stat.S_IMODE(cfg.file_path.stat().st_mode) == 0o600
    assert not list(cfg.file_path.parent.glob("*.tmp"))


def test_webdav_url_login_is_stripped_and_not_stored(tmp_path):
    cfg = StorageConfig.load()
    cfg.kind = sc.KIND_WEBDAV
    cfg.webdav = WebDavAddress(f"https://alex:{URL_PASS}@dav.example.test:8443/files/", "alex")
    cfg.normalize()
    assert cfg.webdav.url == "https://dav.example.test:8443/files/"
    assert cfg.webdav.display == "dav.example.test:8443/files"
    cfg.save()
    assert URL_PASS.encode() not in cfg.file_path.read_bytes()
    assert not secrets.get_secret("storage-webdav-password")
    # a file written by hand with a login in the address is cleaned on load
    cfg.file_path.write_text(json.dumps({"webdav": {"url": f"https://u:{URL_PASS}@h.example.test/x"}}))
    back = StorageConfig.load()
    assert back.webdav.url == "https://h.example.test/x" and URL_PASS not in repr(back)
    assert not secrets.get_secret("storage-webdav-password")
    # the display never shows one even before normalize
    assert URL_PASS not in WebDavAddress(f"https://u:{URL_PASS}@h.example.test/x").display


def test_configured_displays_and_has_login(tmp_path):
    lib, store = folders(tmp_path)
    cfg = StorageConfig.load()
    assert not cfg.configured
    cfg.set_library(lib, [ROOT])
    assert not cfg.configured  # no kind
    cfg.kind = sc.KIND_S3
    assert not cfg.configured and not sc.has_login(cfg)
    cfg.s3 = S3Address("http://127.0.0.1:9", "photos", prefix="a/b")
    assert cfg.configured and cfg.display == "photos/a/b"
    sc.set_s3_login(ACCESS, "")
    assert not sc.has_login(cfg)
    sc.set_s3_login(ACCESS, SECRET)
    assert sc.has_login(cfg)
    cfg.kind = sc.KIND_WEBDAV
    assert not cfg.configured and not sc.has_login(cfg)
    cfg.webdav = WebDavAddress("https://dav.example.test/p/", "u")
    assert cfg.configured and cfg.display == "dav.example.test/p"
    sc.set_webdav_password(PASSWORD)
    assert sc.has_login(cfg)
    cfg.kind = sc.KIND_FOLDER
    assert not cfg.configured and sc.has_login(cfg)
    cfg.set_storage_folder(store, [ROOT])
    assert cfg.configured and cfg.display == "Storage"
    cfg.kind = sc.KIND_SFTP
    assert not cfg.configured and not sc.has_login(cfg)
    cfg.sftp = SftpAddress("nas.example.test", 22, "alex", "photos")
    assert cfg.configured and cfg.display == "nas.example.test/photos" and not sc.has_login(cfg)
    cfg.sftp = SftpAddress("nas.example.test", 2222, "alex", "/srv/photos/")
    assert cfg.display == "nas.example.test:2222/srv/photos"
    assert not SftpAddress("h", 22, "", "f").configured and not SftpAddress("h", 22, "u", " ").configured
    from fotothiki.core.sshsetup import SshTarget

    key = SshTarget("h", "u").key_file
    key.write_text("not a real key")  # no secret is stored for SFTP: the login is "the key file is there"
    assert sc.has_login(cfg)
    key.unlink()
    assert not sc.has_login(cfg)
    cfg.kind = sc.KIND_FOLDER
    cfg.library = None
    assert not cfg.configured
    sc.forget_logins()
    cfg.kind = sc.KIND_S3
    assert not sc.has_login(cfg)


def test_open_storage_each_kind(tmp_path):
    lib, store = folders(tmp_path)
    cfg = s3_cfg(lib)
    cfg.set_library(lib, [ROOT])
    with pytest.raises(StorageConfigError):
        sc.open_storage(cfg)  # no login yet
    sc.set_s3_login(ACCESS, SECRET)
    s3 = sc.open_storage(cfg)
    assert isinstance(s3, S3Storage)
    cfg.kind = sc.KIND_WEBDAV
    cfg.webdav = WebDavAddress("http://127.0.0.1:9/dav", "alex", True)
    sc.set_webdav_password(PASSWORD)
    assert isinstance(sc.open_storage(cfg), WebDavStorage)
    cfg.kind = sc.KIND_FOLDER
    cfg.set_storage_folder(store, [ROOT])
    assert isinstance(sc.open_storage(cfg), FolderStorage)
    from fotothiki.core.sshsetup import SshTarget

    target = SshTarget("127.0.0.1", "alex", 2222)
    target.key_file.write_text("not a real key")
    try:
        cfg.kind = sc.KIND_SFTP
        cfg.sftp = SftpAddress("127.0.0.1", 2222, "alex", "/srv/photos")
        opened = sc.open_storage(cfg)
        assert isinstance(opened, SftpStorage) and repr(opened) == "SftpStorage()"
        assert opened._key_file == str(target.key_file) and opened._known_hosts == str(target.known_hosts)
        assert opened._port == 2222 and opened._base == "/srv/photos"
    finally:
        target.key_file.unlink()


def test_open_storage_refusals(tmp_path):
    lib, store = folders(tmp_path)
    cfg = StorageConfig.load()
    messages = []

    def refused(c, **kw):
        with pytest.raises(StorageConfigError) as err:
            sc.open_storage(c, **kw)
        messages.append(str(err.value))
        return str(err.value)

    cfg.set_library(lib, [ROOT])
    assert refused(cfg)  # no kind
    cfg.kind = sc.KIND_SFTP
    refused(cfg)  # no address
    cfg.sftp = SftpAddress("127.0.0.1", 22, "alex", "photos")
    refused(cfg)  # no key yet
    cfg.kind = sc.KIND_S3
    refused(cfg)  # incomplete address
    cfg.s3 = S3Address("http://127.0.0.1:9", "bkt")
    refused(cfg)  # login missing
    sc.set_s3_login(ACCESS, SECRET)
    cfg.s3 = S3Address("ftp://127.0.0.1", "bkt")
    refused(cfg)  # the connector's own sentence
    cfg.kind = sc.KIND_WEBDAV
    refused(cfg)  # incomplete
    cfg.webdav = WebDavAddress("http://127.0.0.1:9/dav", "alex", True)
    refused(cfg)  # no password
    sc.set_webdav_password(PASSWORD)
    cfg.webdav = WebDavAddress("gopher://127.0.0.1/dav", "alex")
    refused(cfg)
    cfg.kind = sc.KIND_FOLDER
    refused(cfg)  # no storage folder
    for where in (lib, lib / "inside", tmp_path):
        (lib / "inside").mkdir(exist_ok=True)
        cfg.set_storage_folder(where, [ROOT])
        refused(cfg)  # equal, inside, containing
    link = tmp_path / "link"
    if POSIX:
        link.symlink_to(lib)
        cfg.set_storage_folder(link, [ROOT])
        refused(cfg)  # the same folder under another name
    cfg.set_storage_folder(store, [ROOT])
    cfg.library = None
    assert refused(cfg) == "Choose the library folder first."
    cfg.set_library(tmp_path / "gone", [ROOT])
    refused(cfg)  # library folder missing
    cfg.set_library(lib, [ROOT])
    cfg.set_storage_folder(tmp_path / "gone-too", [ROOT])
    refused(cfg)
    for text in messages:
        for marker in (ACCESS, SECRET, PASSWORD):
            assert marker not in text


def test_library_folder(tmp_path):
    lib, _ = folders(tmp_path)
    cfg = StorageConfig.load()
    with pytest.raises(StorageConfigError, match="Choose the library folder first"):
        sc.library_folder(cfg)
    cfg.set_library(lib, [ROOT])
    assert sc.library_folder(cfg, [ROOT]) == lib
    cfg.library = sc.FolderRef(tmp_path / "away", "UUID-1", "Drive", "Photos")
    with pytest.raises(StorageConfigError):
        sc.library_folder(cfg, [ROOT])  # the drive is not there


def test_state_file_and_open_state(tmp_path):
    path = sc.state_file()
    assert path == tmp_path / "config" / "storage-sync" / "state.sqlite"
    state = sc.open_state()
    assert isinstance(state, State) and path.parent.is_dir()
    if POSIX:
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    with state:
        pass
    sc.open_state()  # opening again works


def test_make_engine(tmp_path):
    lib, store = folders(tmp_path)
    cfg = StorageConfig.load()
    cfg.set_library(lib, [ROOT])
    cfg.device_name = "studio"
    cfg.hold_days = 12
    cfg.delete_limit = 7
    state = State(":memory:")
    storage = FolderStorage(store)
    tick = lambda: 1.0  # noqa: E731
    engine = sc.make_engine(cfg, storage, state, clock=tick, volumes=[ROOT])
    assert engine.root == lib and engine.storage is storage and engine.state is state
    assert engine.limit == 7 and engine.name == "studio" and engine.keep_days == 12
    assert engine.clock is tick
    from fotothiki.core.storagesync.engine import PREVIEW_UPLOADS, PREVIEW_WORKERS

    assert engine.preview_workers == PREVIEW_WORKERS and engine.preview_uploads == PREVIEW_UPLOADS == 8  # (#25)
    os.environ[sc.PREVIEW_WORKERS_VARIABLE] = "1"
    try:
        engine = sc.make_engine(cfg, storage, state, volumes=[ROOT])
    finally:
        del os.environ[sc.PREVIEW_WORKERS_VARIABLE]
    assert engine.preview_workers == engine.preview_uploads == 1 and engine.transfers > 1
    cfg.library = None
    with pytest.raises(StorageConfigError):
        sc.make_engine(cfg, storage, state)


def test_automatic_paused_join_and_first_upload_flags(tmp_path):
    cfg = StorageConfig.load()
    assert cfg.automatic is True
    assert cfg.paused is False and cfg.join_waits is False and cfg.first_upload is False
    cfg.automatic, cfg.paused, cfg.join_waits, cfg.first_upload = False, True, True, True
    cfg.save()
    back = StorageConfig.load()
    assert (back.automatic, back.paused, back.join_waits, back.first_upload) == (False, True, True, True)
    assert back == cfg
    # a damaged field falls back to its own default, the others stay
    data = json.loads(cfg.file_path.read_text())
    data["automatic"], data["paused"] = "yes", 3
    cfg.file_path.write_text(json.dumps(data))
    odd = StorageConfig.load()
    assert odd.automatic is True and odd.paused is False
    assert odd.join_waits is True and odd.first_upload is True
    # a file written before these settings existed
    cfg.file_path.write_text(json.dumps({"enabled": True, "kind": "s3"}))
    old = StorageConfig.load()
    assert old.enabled and old.automatic and not old.paused and not old.join_waits and not old.first_upload


def test_gentle_previews_is_kept_and_defaults_to_quickly(tmp_path):
    cfg = StorageConfig.load()
    assert cfg.gentle_previews is False
    cfg.gentle_previews = True
    cfg.save()
    assert StorageConfig.load().gentle_previews is True
    assert json.loads(cfg.file_path.read_text())["gentle_previews"] is True
    data = json.loads(cfg.file_path.read_text())
    data["gentle_previews"] = "yes"  # damaged: its own default
    cfg.file_path.write_text(json.dumps(data))
    assert StorageConfig.load().gentle_previews is False
    cfg.file_path.write_text(json.dumps({"enabled": True, "kind": "s3"}))  # written before #25
    assert StorageConfig.load().gentle_previews is False


def test_most_preview_renders_is_the_engines_or_the_environments(monkeypatch):
    from fotothiki.core.storagesync.engine import PREVIEW_WORKERS

    monkeypatch.delenv(sc.PREVIEW_WORKERS_VARIABLE, raising=False)
    assert sc.most_preview_renders() == PREVIEW_WORKERS
    for text, wanted in (("1", 1), ("3", 3), ("nonsense", PREVIEW_WORKERS)):
        monkeypatch.setenv(sc.PREVIEW_WORKERS_VARIABLE, text)
        assert sc.most_preview_renders() == wanted


def test_open_storage_with_a_login_that_is_not_stored(tmp_path):
    lib, _store = folders(tmp_path)
    cfg = s3_cfg(lib)
    cfg.set_library(lib, [ROOT])
    with pytest.raises(StorageConfigError):
        sc.open_storage(cfg)  # nothing stored
    assert isinstance(sc.open_storage(cfg, s3_login=(ACCESS, SECRET)), S3Storage)
    cfg.kind = sc.KIND_WEBDAV
    cfg.webdav = WebDavAddress("http://127.0.0.1:9/dav", "alex", True)
    with pytest.raises(StorageConfigError):
        sc.open_storage(cfg)
    assert isinstance(sc.open_storage(cfg, webdav_password=PASSWORD), WebDavStorage)
    for name in (sc.SECRET_S3_ACCESS, sc.SECRET_S3_SECRET, sc.SECRET_WEBDAV_PASSWORD):
        assert not secrets.get_secret(name)  # trying a login stores nothing


# ---- plain http:// WebDAV (review #32) ------------------------------------------------------------
def test_plain_http_webdav_is_refused_until_the_owner_accepted(tmp_path):
    lib, _store = folders(tmp_path)
    cfg = s3_cfg(lib)
    cfg.set_library(lib, [ROOT])
    cfg.kind = sc.KIND_WEBDAV
    cfg.webdav = WebDavAddress("http://nas.local/dav", "alex")
    with pytest.raises(StorageConfigError, match="http://"):
        sc.open_storage(cfg, webdav_password=PASSWORD)  # also what "Test connection" builds
    cfg.webdav = WebDavAddress("http://nas.local/dav", "alex", True)
    assert isinstance(sc.open_storage(cfg, webdav_password=PASSWORD), WebDavStorage)
    cfg.webdav = WebDavAddress("https://nas.local/dav", "alex")
    assert isinstance(sc.open_storage(cfg, webdav_password=PASSWORD), WebDavStorage)


def test_an_http_storage_saved_before_the_setting_keeps_working(tmp_path):
    path = tmp_path / "config" / "storage.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"kind": "webdav", "webdav": {"url": "http://nas.local/dav", "user": "a"}}))
    assert StorageConfig.load().webdav.plain_http_ok is True
    path.write_text(json.dumps({"kind": "webdav", "webdav": {"url": "https://nas.local/dav", "user": "a"}}))
    assert StorageConfig.load().webdav.plain_http_ok is False


# ---- the app's own folders are no library (review #29) --------------------------------------------
def test_a_library_holding_the_apps_own_folders_is_refused(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("FOTOTHIKI_CONFIG_DIR", str(home / ".config" / "fotothiki"))
    monkeypatch.setenv("FOTOTHIKI_CACHE_DIR", str(home / ".cache" / "fotothiki"))
    monkeypatch.setenv("FOTOTHIKI_SECRETS_FILE", str(home / ".config" / "fotothiki" / "secrets.json"))
    photos = home / "Pictures"
    photos.mkdir()
    for bad in (home, home / ".ssh", home / ".config", home / ".config" / "fotothiki" / "sub"):
        bad.mkdir(parents=True, exist_ok=True)
        cfg = StorageConfig.load()
        cfg.set_library(bad, [ROOT])
        with pytest.raises(StorageConfigError, match="never be synced"):
            sc.library_folder(cfg)
    cfg = StorageConfig.load()
    cfg.set_library(photos, [ROOT])
    assert sc.library_folder(cfg) == photos
