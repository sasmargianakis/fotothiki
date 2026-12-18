from unittest.mock import Mock

import pytest
from storage_servers import minio_server, sftp_server, webdav_server
from storagesync_devices import Device
from test_storagesync_real_storages import storage, on_storage
from test_storagesync_thumbs import jpeg
from fotothiki.core.storagesync.layout import LayoutError
from library_api import Library


def test_read_only(storage, tmp_path, monkeypatch):
    pc = Device(tmp_path, "desktop", storage).join()
    pc.engine.publish_viewer = True
    pc.write("A/x.jpg", jpeg())
    pc.sync()
    before = on_storage(storage)
    for name in ("write", "move", "delete", "make_folder", "copy"):
        monkeypatch.setattr(storage, name, Mock(side_effect=AssertionError(name)))
    monkeypatch.setenv("LIBRARY_ID", "a" * 32)
    with pytest.raises(LayoutError):
        Library(tmp_path / "wrong", storage)
    monkeypatch.delenv("LIBRARY_ID")
    lib = Library(tmp_path / "web", storage)
    lib.browse("A")
    assert lib.image("A/x.jpg", "display")
    assert before == on_storage(storage)
    lib.close()


def test_own_key(sftp_server):
    """A key of the web app's own opens SFTP. An unknown server, another key and no server identity are refused."""
    import io
    import paramiko
    from pathlib import Path
    from fotothiki.core.storage.base import StorageError
    from library_api import _open
    s = sftp_server
    key, known = Path(s.key_file).read_text(), Path(s.known_hosts).read_text()
    config = dict(kind="sftp", server=s.host, port=s.port, user=s.user, folder=s.make_folder("own-key"), key=key, known_hosts=known)
    store = _open(config)
    assert list(store.list("")) == []
    store.close()
    other, stranger = io.StringIO(), paramiko.RSAKey.generate(2048)
    stranger.write_private_key(other)
    wrong_host = f"[{s.host}]:{s.port} ssh-rsa {stranger.get_base64()}"
    for change in (dict(key=other.getvalue()), dict(key="nonsense"), dict(known_hosts=""), dict(known_hosts=wrong_host)):
        store = _open(dict(config, **change))
        with pytest.raises(StorageError) as refused:
            list(store.list(""))
        assert "PRIVATE" not in str(refused.value)
        store.close()
