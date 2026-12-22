"""Set-up only: Test connection offers to make the library's own folder on an SFTP server, and the button makes
that one folder (never a parent, never over something that is there). Against the in-process fake server."""

import sys

import pytest
from conftest import wait_until
from storage_servers import sftp_server  # noqa: F401  (a session fixture)
from test_storage_sftp import HOST, USER, Rig, folder_link, keys, server_path  # noqa: F401  (keys: a session fixture)

from fotothiki import storagesync as S
from fotothiki.core import storage_config as sc
from fotothiki.core.storage.base import NotFound, StorageError
from fotothiki.core.storage.sftp import SftpStorage
from fotothiki.drives import VolumeMonitor

SIGNALS = ("testFinished",)


@pytest.fixture
def rig(tmp_path, keys):  # noqa: F811
    made = Rig(tmp_path, keys)
    yield made
    for store in made.stores:
        store.close()
    made.fake.stop()


class Seen:
    def __init__(self, manager):
        self.results = []
        manager.testFinished.connect(self.results.append)


@pytest.fixture
def manager(qapp, rig, tmp_path, monkeypatch):
    monkeypatch.setattr(S, "_prepare_sftp", lambda cfg, password: None)

    def open_storage(cfg):
        store = SftpStorage(
            HOST, rig.fake.port, USER, cfg.sftp.folder, rig.keys["client"][1], rig.known_hosts, connect_timeout=5
        )
        rig.stores.append(store)
        return store

    m = S.StorageSync(
        VolumeMonitor(lambda: [], watch=False), sc.StorageConfig(file_path=tmp_path / "storage.json"),
        open_storage=open_storage, autostart=False, after_change_ms=10**8, every_ms=10**8, count_ms=20, first_ms=10**8,
    )  # fmt: skip
    m.seen = Seen(m)
    yield m
    m.shutdown()


def draft(folder):
    return S.Draft(kind=sc.KIND_SFTP, host=HOST, port=22, user=USER, folder=server_path(folder), password="x")


def run(qapp, manager, call):
    count = len(manager.seen.results)
    assert call()
    wait_until(qapp, lambda: len(manager.seen.results) > count)
    return manager.seen.results[-1]


def test_a_missing_folder_in_an_existing_parent_is_offered_and_nothing_is_made(qapp, rig, manager):
    target = rig.root / "newlib"
    result = run(qapp, manager, lambda: manager.test_connection(draft(target)))
    assert not result.ok and result.missing_folder == server_path(target)
    assert result.lines[-1].text == "The folder “newlib” is missing."
    assert result.lines[-1].detail == (
        "The server already has a folder called “srv”. You can make “newlib” inside it or "
        "change the path above."
    )
    assert not target.exists()


def test_making_the_folder_makes_exactly_it_and_tests_again(qapp, rig, manager):
    target = rig.root / "newlib"
    result = run(qapp, manager, lambda: manager.make_library_folder(draft(target)))
    assert result.ok and result.missing_folder == ""
    assert target.is_dir()
    assert [p.name for p in target.iterdir() if not p.name.startswith(".")] == []


def test_a_missing_parent_is_not_made_and_no_button_is_offered(qapp, rig, manager):
    target = rig.root / "gone" / "newlib"
    result = run(qapp, manager, lambda: manager.test_connection(draft(target)))
    assert not result.ok and result.missing_folder == ""
    assert result.lines[-1].text == "The folder “gone” is missing."
    assert result.lines[-1].detail == "Choose an existing parent folder or create it on the server first."
    assert not (rig.root / "gone").exists()
    run(qapp, manager, lambda: manager.make_library_folder(draft(target)))
    assert not (rig.root / "gone").exists()


def test_a_folder_that_appeared_is_never_replaced(qapp, rig, manager):
    target = rig.root / "newlib"
    target.mkdir()
    (target / "keep.txt").write_text("mine")
    store = SftpStorage(HOST, rig.fake.port, USER, server_path(target), rig.keys["client"][1], rig.known_hosts)
    rig.stores.append(store)
    with pytest.raises(StorageError):
        store.make_library_folder()
    assert (target / "keep.txt").read_text() == "mine"
    link = rig.root / "link"
    if sys.platform == "win32":  # a dangling junction cannot be made; a junction to a folder that is then removed
        (rig.root / "nowhere").mkdir()
        folder_link(link, rig.root / "nowhere")
        (rig.root / "nowhere").rmdir()
    else:
        link.symlink_to(rig.root / "nowhere")  # a dangling link is something too
    store2 = SftpStorage(HOST, rig.fake.port, USER, server_path(link), rig.keys["client"][1], rig.known_hosts)
    rig.stores.append(store2)
    with pytest.raises(StorageError):
        store2.make_library_folder()
    assert not (rig.root / "nowhere").exists()


def test_the_connector_still_never_makes_the_library_folder(rig):
    store = SftpStorage(HOST, rig.fake.port, USER, server_path(rig.root / "nothing-here"), rig.keys["client"][1],
                        rig.known_hosts)  # fmt: skip
    rig.stores.append(store)
    with pytest.raises(NotFound):
        store.make_folder("a")
    assert not (rig.root / "nothing-here").exists()
    assert store.library_folder_gap() == (server_path(rig.root / "nothing-here"), server_path(rig.root), True)
    assert not (rig.root / "nothing-here").exists()


def test_the_retest_of_the_configured_storage_offers_nothing(qapp, rig, manager):
    assert manager._config.enabled is False
    assert not manager.test_connection(None)
