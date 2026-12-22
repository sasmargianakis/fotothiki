"""SFTP backend tests: an in-process fake server (``sftp_fake.py``) for what a real one cannot be made to do (cut
connections, a rename that overwrites, no ``posix-rename``, another host key), the invariant that no login, host or key
leaks into a message, and OpenSSH (in Docker) for the real thing."""

import gc
import io
import os
import sys
import threading
import time
from pathlib import Path

import paramiko
import pytest
from sftp_fake import FakeSftp
from storage_servers import sftp_server  # noqa: F401  (a session fixture)

from fotothiki.core.storage import sftp as sftp_module
from fotothiki.core.storage.base import (
    AREA,
    CHUNK,
    AlreadyThere,
    BadPath,
    ChangedMeanwhile,
    NotFound,
    Offline,
    Stamp,
    StorageError,
    WrongLogin,
)
from fotothiki.core.storage.folder import PART_SUFFIX
from fotothiki.core.storage.sftp import ASIDE_SUFFIX, PAUSES, STAGING_FOLDER, HostNotTrusted, SftpStorage

# made from pieces so the repo's scanner for credential-shaped strings has nothing to find
USER = "anna-" + "marker-do-not-leak"
KEY_DIR_MARKER = "keydir-" + "marker-do-not-leak"
HOST = "127.0.0.1"


def server_path(path):
    """A folder as the server speaks of it: what Windows OpenSSH calls "/C:/dir"; on Linux and macOS, str(path)."""
    text = path.as_posix() if sys.platform == "win32" else str(path)
    return "/" + text if sys.platform == "win32" and not text.startswith("/") else text


def folder_link(link, target):
    """A link to a folder: a symlink; on Windows a junction (a symlink there needs a privilege most users lack)."""
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def put(store, path, data=b"data", **kwargs):
    return store.write(path, io.BytesIO(data), len(data), **kwargs)


def get(store, path, **kwargs):
    return b"".join(store.read(path, **kwargs))


def names(store, folder="", recursive=False):
    """What a listing holds, without our own area (``.fotothiki-storage``) that the first write makes."""
    found = (e.path for e in store.list(folder, recursive=recursive))
    return sorted(path for path in found if path != AREA and not path.startswith(AREA + "/"))


def texts(error):
    """Everything an exception and the exceptions chained to it can show."""
    seen, found, pending = set(), [], [error]
    while pending:
        item = pending.pop()
        if item is None or id(item) in seen:
            continue
        seen.add(id(item))
        found += [str(item), repr(item), repr(item.args), str(getattr(item, "message", ""))]
        pending += [item.__cause__, item.__context__]
    return "\n".join(found)


# Keys and the fake server


@pytest.fixture(scope="session")
def keys(tmp_path_factory):
    """Keys made for this run: the client's, another client key, the server's, another server key."""
    folder = tmp_path_factory.mktemp(KEY_DIR_MARKER)
    made = {}
    for name in ("client", "stranger"):
        key = paramiko.ECDSAKey.generate()
        path = folder / name
        key.write_private_key_file(str(path))
        made[name] = (key, str(path))
    made["host"] = paramiko.RSAKey.generate(2048)
    made["other-host"] = paramiko.RSAKey.generate(2048)
    return made


class Rig:
    """A fake server on a folder, a known_hosts file that trusts it, and a way to make storages for it."""

    def __init__(self, tmp_path, keys):
        self.keys = keys
        self.root = tmp_path / "srv"
        self.lib = self.root / "lib"
        self.lib.mkdir(parents=True)
        self.fake = FakeSftp(self.root, keys["client"][0], user=USER, host_key=keys["host"])
        self.known_hosts = str(tmp_path / "known_hosts")
        self.trust(keys["host"])
        self.pauses_seen: list[float] = []
        self.stores: list[SftpStorage] = []

    def trust(self, key):
        hosts = paramiko.HostKeys()
        hosts.add(f"[{HOST}]:{self.fake.port}", key.get_name(), key)
        hosts.save(self.known_hosts)

    def storage(self, **kwargs):
        kwargs.setdefault("key_file", self.keys["client"][1])
        kwargs.setdefault("pause", self.pauses_seen.append)
        kwargs.setdefault("connect_timeout", 5)
        kwargs.setdefault("read_timeout", 10)
        made = SftpStorage(
            HOST, self.fake.port, USER, server_path(self.lib), kwargs.pop("key_file"), self.known_hosts, **kwargs
        )
        self.stores.append(made)
        return made

    def staging(self):
        return self.lib / STAGING_FOLDER


@pytest.fixture
def rig(tmp_path, keys):
    made = Rig(tmp_path, keys)
    yield made
    for store in made.stores:
        store.close()
    made.fake.stop()


def wait_until(check, seconds=5.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return False


# Who the server is, and the login


def test_an_unknown_host_is_refused_before_any_login(rig):
    open(rig.known_hosts, "w").close()
    store = rig.storage()
    with pytest.raises(HostNotTrusted) as caught:
        store.stat("a.jpg")
    assert caught.value.code == "denied"
    assert rig.fake.login_attempts == 0
    assert rig.fake.requests == 0


def test_a_missing_known_hosts_file_trusts_nobody(rig):
    os.unlink(rig.known_hosts)
    with pytest.raises(HostNotTrusted):
        rig.storage().stat("a.jpg")
    assert rig.fake.login_attempts == 0


def test_a_changed_host_key_is_refused_before_any_login(rig, keys):
    rig.trust(keys["other-host"])  # the file knows this address by another key
    with pytest.raises(HostNotTrusted) as caught:
        rig.storage().stat("a.jpg")
    assert caught.value.code == "denied"
    assert rig.fake.login_attempts == 0


def test_the_two_refusals_say_different_things(rig, keys):
    open(rig.known_hosts, "w").close()
    with pytest.raises(HostNotTrusted) as unknown:
        rig.storage().stat("a.jpg")
    rig.trust(keys["other-host"])
    with pytest.raises(HostNotTrusted) as changed:
        rig.storage().stat("a.jpg")
    assert unknown.value.message != changed.value.message
    assert "not trusted yet" in unknown.value.message
    assert "no longer" in changed.value.message


def test_a_refused_key_is_a_wrong_login(rig, keys):
    with pytest.raises(WrongLogin) as caught:
        rig.storage(key_file=keys["stranger"][1]).stat("a.jpg")
    assert caught.value.code == "auth"
    assert rig.fake.login_attempts >= 1


def test_a_key_file_that_cannot_be_read_is_a_wrong_login(rig, tmp_path):
    broken = tmp_path / "not-a-key"
    broken.write_text("this is not a key\n")
    with pytest.raises(WrongLogin):
        rig.storage(key_file=str(broken)).stat("a.jpg")
    with pytest.raises(WrongLogin):
        rig.storage(key_file=str(tmp_path / "nothing-here")).stat("a.jpg")
    assert rig.fake.login_attempts == 0


def test_the_right_key_and_host_work(rig):
    store = rig.storage()
    put(store, "a/b.jpg", b"hello")
    assert get(store, "a/b.jpg") == b"hello"
    assert (rig.lib / "a" / "b.jpg").read_bytes() == b"hello"


def test_constructor_arguments_are_checked(rig):
    key, known = rig.keys["client"][1], rig.known_hosts
    with pytest.raises(ValueError):
        SftpStorage("", 22, "u", "/x", key, known)
    with pytest.raises(ValueError):
        SftpStorage(HOST, 0, "u", "/x", key, known)
    with pytest.raises(ValueError):
        SftpStorage(HOST, 22, " ", "/x", key, known)
    with pytest.raises(ValueError):
        SftpStorage(HOST, 22, "u", "/x\x00y", key, known)


def test_no_host_user_key_or_library_text_is_in_any_error_or_repr(rig, keys):
    caught = []

    def collect(call):
        with pytest.raises(StorageError) as error:
            call()
        caught.append(error.value)

    store = rig.storage()
    put(store, "taken.jpg")
    # answers of a working server
    collect(lambda: put(store, "taken.jpg", only_if_absent=True))
    collect(lambda: put(store, "taken.jpg", only_if_stamp=Stamp(1, "1")))
    collect(lambda: list(store.read("missing.jpg")))
    collect(lambda: store.move("missing.jpg", "x.jpg"))
    collect(lambda: store.copy("missing.jpg", "x.jpg"))
    collect(lambda: store.write("short.jpg", io.BytesIO(b"1"), 5))
    collect(lambda: put(store, "../x"))
    collect(lambda: put(store, "taken.jpg/under"))
    # a plain failure of the server
    rig.fake.fail_with["mkdir"] = paramiko.SFTP_FAILURE
    collect(lambda: put(store, "new-folder/x.jpg"))
    rig.fake.fail_with.clear()
    # a server that does not trust us, and one we do not trust
    collect(lambda: rig.storage(key_file=keys["stranger"][1]).stat("a"))
    rig.trust(keys["other-host"])
    collect(lambda: rig.storage().stat("a"))
    open(rig.known_hosts, "w").close()
    collect(lambda: rig.storage().stat("a"))
    # a server that is gone
    rig.trust(keys["host"])
    down = rig.storage()
    down.stat("a")
    rig.fake.stop()
    collect(lambda: down.stat("a"))
    collect(lambda: rig.storage().stat("a"))
    reprs = [repr(s) for s in rig.stores]
    forbidden = [USER, KEY_DIR_MARKER, HOST, str(rig.fake.port), str(rig.lib), server_path(rig.lib), "paramiko", "known_hosts"]
    forbidden += [keys["client"][0].get_base64()[:40], keys["host"].get_base64()[:40]]
    for error in caught:
        shown = texts(error)
        for word in forbidden:
            assert word not in shown, (word, shown)
        assert error.__cause__ is None
    for shown in reprs:
        for word in forbidden:
            assert word not in shown
        assert shown == "SftpStorage()"


# Lost connections


def test_a_connection_dropped_in_a_call_is_retried_and_works(rig):
    store = rig.storage()
    put(store, "a.jpg", b"hello")
    rig.fake.drop_at_request = rig.fake.requests + 1
    entry = store.stat("a.jpg")
    assert entry.size == 5
    assert rig.pauses_seen == [PAUSES[0]]
    assert rig.fake.connections == 2


def test_a_connection_that_stays_down_is_offline_after_the_pauses(rig):
    store = rig.storage()
    store.stat("a.jpg")
    rig.fake.stop()
    with pytest.raises(Offline) as caught:
        store.stat("a.jpg")
    assert caught.value.code == "offline"
    if sys.platform == "win32":  # Windows shows the dead connection before the call, so the call is not repeated
        assert rig.pauses_seen in ([PAUSES[0], *PAUSES], list(PAUSES))
    else:
        assert rig.pauses_seen == [PAUSES[0], *PAUSES]  # the call is repeated once, then the connecting itself is


def test_a_server_that_comes_back_is_used_again(rig):
    store = rig.storage()
    put(store, "a.jpg", b"hello")
    rig.fake.down = True
    rig.fake.drop_connections()
    wait_until(lambda: store._ssh is None or not store._ssh.get_transport().is_active())
    with pytest.raises(Offline):
        store.stat("a.jpg")
    rig.fake.down = False
    assert store.stat("a.jpg").size == 5


def test_a_read_that_loses_the_connection_goes_on_where_it_got_to(rig):
    store = rig.storage()
    data = os.urandom(6 * 1024 * 1024 + 123)
    put(store, "big.bin", data)
    pieces = []
    reader = store.read("big.bin")
    pieces.append(next(reader))
    rig.fake.drop_at_request = rig.fake.requests + 1  # the first request of the next window
    pieces.extend(reader)
    assert b"".join(pieces) == data
    assert rig.pauses_seen  # it did drop, and it did wait
    assert rig.fake.connections == 2
    assert store._busy == 0


def test_an_upload_that_is_dropped_is_not_repeated_and_leaves_nothing_under_its_name(rig):
    store = rig.storage()
    data = os.urandom(CHUNK + 300_000)
    rig.fake.drop_after_bytes = 100_000
    with pytest.raises(Offline):
        put(store, "big.bin", data)
    assert not (rig.lib / "big.bin").exists()
    assert rig.pauses_seen == []  # an upload is not safe to repeat by itself
    assert store.stat("big.bin") is None
    assert [p for p in rig.staging().glob("*")] == []  # nothing is kept without a resume key


def test_a_server_that_keeps_less_than_it_was_sent_stores_nothing(rig):
    store = rig.storage()
    put(store, "a.bin", b"the old content")
    rig.fake.keep_only = 100_000
    for path in ("new.bin", "a.bin"):
        with pytest.raises(StorageError) as caught:
            put(store, path, os.urandom(300_000))
        assert "did not keep all" in caught.value.message
    with pytest.raises(StorageError):
        put(store, "c.bin", os.urandom(100_001), only_if_absent=True)
    rig.fake.keep_only = None
    assert names(store) == ["a.bin"] and get(store, "a.bin") == b"the old content"
    assert [p for p in rig.staging().glob("*")] == []


def test_the_apps_own_kind_of_key_logs_in(rig, tmp_path):
    """The app's key is made by ``ssh-keygen`` (ed25519, OpenSSH's own file format), not by paramiko."""
    import shutil

    from fotothiki.core import sshsetup

    if shutil.which("ssh-keygen") is None:
        pytest.skip("ssh-keygen is not installed")
    key_file = tmp_path / "app-ssh" / "id_ed25519"
    public = sshsetup.ensure_key(key_file)
    rig.fake.authorized = paramiko.PKey.from_type_string(
        public.split()[0], __import__("base64").b64decode(public.split()[1])
    )
    store = rig.storage(key_file=str(key_file))
    put(store, "a.txt", b"with the app's key")
    assert get(store, "a.txt") == b"with the app's key"


def test_an_upload_dropped_over_an_existing_file_leaves_the_old_one_whole(rig):
    store = rig.storage()
    put(store, "a.bin", b"the old content")
    rig.fake.drop_after_bytes = 50_000
    with pytest.raises(Offline):
        put(store, "a.bin", os.urandom(300_000))
    assert get(store, "a.bin") == b"the old content"


# Resuming


def test_resume_continues_from_the_bytes_there_and_the_result_is_identical(rig):
    store = rig.storage()
    data = os.urandom(CHUNK + 700_000)
    rig.fake.drop_after_bytes = 400_000
    with pytest.raises(Offline):
        put(store, "big.bin", data, resume_key="job-1")
    assert not (rig.lib / "big.bin").exists()
    offset = store.resume_offset("job-1", "big.bin", len(data))
    assert 0 < offset < len(data)
    assert len(list(rig.staging().glob(f"*{PART_SUFFIX}"))) == 1
    assert store.resume_offset("job-2", "big.bin", len(data)) == 0  # another key
    assert store.resume_offset("job-1", "other.bin", len(data)) == 0  # another path
    assert store.resume_offset("job-1", "big.bin", len(data) + 1) == 0  # another size
    before = rig.fake.written
    source = io.BytesIO(data)
    source.seek(offset)
    seen = []
    stamp = store.write("big.bin", source, len(data), resume_key="job-1", progress=seen.append)
    assert rig.fake.written - before == len(data) - offset  # only the rest was sent
    assert (rig.lib / "big.bin").read_bytes() == data
    assert stamp == store.stat("big.bin").stamp
    assert seen[-1] == len(data) and seen == sorted(seen) and seen[0] >= offset
    assert list(rig.staging().glob("*")) == []
    assert store.resume_offset("job-1", "big.bin", len(data)) == 0  # used up


def test_a_staged_file_of_the_wrong_size_is_not_continued(rig):
    store = rig.storage()
    data = os.urandom(200_000)
    staged = rig.lib / store._staged_name("job", "a.bin", len(data))
    staged.parent.mkdir(parents=True)
    staged.write_bytes(b"X" * (len(data) + 5))  # longer than the file will be
    assert store.resume_offset("job", "a.bin", len(data)) == 0
    put(store, "a.bin", data, resume_key="job")
    assert (rig.lib / "a.bin").read_bytes() == data


def test_a_source_that_does_not_stand_where_the_staged_file_ends_starts_again(rig):
    store = rig.storage()
    data = os.urandom(150_000)
    staged = rig.lib / store._staged_name("job", "a.bin", len(data))
    staged.parent.mkdir(parents=True)
    staged.write_bytes(b"X" * 60_000)
    assert store.resume_offset("job", "a.bin", len(data)) == 60_000
    put(store, "a.bin", data, resume_key="job")  # the caller did not use resume_offset: the source is at 0
    assert (rig.lib / "a.bin").read_bytes() == data
    assert list(rig.staging().glob("*")) == []


def test_a_short_source_with_a_key_keeps_nothing_and_stores_nothing(rig):
    store = rig.storage()
    with pytest.raises(StorageError):
        store.write("a.bin", io.BytesIO(b"12345"), 10, resume_key="job")
    assert not (rig.lib / "a.bin").exists()
    assert list(rig.staging().glob("*")) == []


def test_only_if_absent_refused_with_a_key_removes_the_staged_file(rig):
    store = rig.storage()
    put(store, "a.bin", b"first")
    with pytest.raises(AlreadyThere):
        put(store, "a.bin", b"second", only_if_absent=True, resume_key="job")
    assert list(rig.staging().glob("*")) == []
    assert get(store, "a.bin") == b"first"


def test_abort_unfinished_removes_parts_but_not_a_kept_old_version(rig):
    store = rig.storage()
    put(store, "a.bin")
    (rig.staging() / f"left{PART_SUFFIX}").write_bytes(b"x")
    (rig.staging() / f"kept{ASIDE_SUFFIX}").write_bytes(b"old")
    listed = sorted(e.path for e in store.list(STAGING_FOLDER))
    assert listed == [f"{STAGING_FOLDER}/kept{ASIDE_SUFFIX}"]  # a part is never listed
    assert store.abort_unfinished("elsewhere") == 0
    assert store.abort_unfinished() == 1
    assert [p.name for p in rig.staging().glob("*")] == [f"kept{ASIDE_SUFFIX}"]
    assert store.abort_unfinished(AREA) == 0  # nothing left to remove


# Replacing


def test_replace_without_posix_rename_works_and_leaves_nothing_aside(rig):
    rig.fake.offer_posix_rename = False
    store = rig.storage()
    put(store, "a.bin", b"old one")
    put(store, "a.bin", b"new one!")
    assert get(store, "a.bin") == b"new one!"
    assert list(rig.staging().glob("*")) == []
    put(store, "b.bin", b"B")
    store.move("b.bin", "a.bin", overwrite=True)
    assert get(store, "a.bin") == b"B" and store.stat("b.bin") is None
    assert list(rig.staging().glob("*")) == []


def test_replace_without_posix_rename_puts_the_old_file_back_when_the_second_step_fails(rig):
    rig.fake.offer_posix_rename = False
    store = rig.storage()
    put(store, "a.bin", b"the old content")
    calls = []

    def fail_first_move_in(old, new):
        if new.endswith("/lib/a.bin") and not calls:
            calls.append(new)
            return True
        return False

    rig.fake.fail_rename = fail_first_move_in
    with pytest.raises(StorageError) as caught:
        put(store, "a.bin", b"the new content")
    assert calls
    assert get(store, "a.bin") == b"the old content"
    assert list(rig.staging().glob("*")) == []
    assert "kept" not in caught.value.message  # the old version is back where it was


def test_replace_without_posix_rename_keeps_the_old_version_aside_when_it_cannot_be_put_back(rig):
    rig.fake.offer_posix_rename = False
    store = rig.storage()
    put(store, "a.bin", b"the old content")
    rig.fake.fail_rename = lambda old, new: new.endswith("/lib/a.bin")  # neither the new one nor the old comes in
    with pytest.raises(StorageError) as caught:
        put(store, "a.bin", b"the new content")
    kept = list(rig.staging().glob(f"*{ASIDE_SUFFIX}"))
    assert len(kept) == 1 and kept[0].read_bytes() == b"the old content"
    assert "kept" in caught.value.message
    assert store.abort_unfinished() == 0  # an old version is never swept away
    assert [p.suffix for p in rig.staging().glob("*")] == [ASIDE_SUFFIX]


def test_replace_over_a_folder_is_refused_with_and_without_posix_rename(rig):
    for offered in (True, False):
        rig.fake.offer_posix_rename = offered
        store = rig.storage()
        put(store, f"d{offered}/inner.bin")
        with pytest.raises(StorageError):
            put(store, f"d{offered}", b"x")
        assert store.stat(f"d{offered}").is_dir
        assert get(store, f"d{offered}/inner.bin") == b"data"


def test_only_if_stamp_replaces_only_the_version_that_was_seen(rig):
    store = rig.storage()
    put(store, "a.bin", b"first")
    old = os.stat(rig.lib / "a.bin")
    os.utime(rig.lib / "a.bin", (old.st_atime, old.st_mtime - 100))
    seen = store.stat("a.bin").stamp
    stamp = put(store, "a.bin", b"second", only_if_stamp=seen)
    assert stamp != seen and get(store, "a.bin") == b"second"
    with pytest.raises(ChangedMeanwhile):
        put(store, "a.bin", b"third", only_if_stamp=seen)
    assert get(store, "a.bin") == b"second"
    assert store.abilities.refuses_changed_write is False  # look, then replace


# A server whose rename overwrites


def test_a_server_whose_rename_overwrites_is_found_out_and_looked_before(rig):
    rig.fake.rename_overwrites = True
    store = rig.storage()
    abilities = store.check_abilities()
    assert abilities.refuses_existing_write is False
    assert abilities.refuses_existing_move is False
    assert abilities.one_step_move is True and abilities.resumes_uploads is True
    assert not list((rig.lib / ".fotothiki-storage" / "scratch").glob("*"))  # the scratch folder is gone again
    put(store, "a.bin", b"first")
    put(store, "b.bin", b"other")
    for _ in range(3):  # in sequence the answer is always "taken", although the server would overwrite
        with pytest.raises(AlreadyThere):
            put(store, "a.bin", b"second", only_if_absent=True)
        with pytest.raises(AlreadyThere):
            store.move("b.bin", "a.bin")
        with pytest.raises(AlreadyThere):
            store.copy("b.bin", "a.bin")
    assert get(store, "a.bin") == b"first" and get(store, "b.bin") == b"other"
    assert list(rig.staging().glob("*")) == []


def test_before_check_abilities_the_backend_is_cautious_and_still_refuses(rig):
    rig.fake.rename_overwrites = True
    store = rig.storage()
    assert store.abilities.refuses_existing_write is False
    put(store, "a.bin", b"first")
    with pytest.raises(AlreadyThere):
        put(store, "a.bin", b"second", only_if_absent=True)
    assert get(store, "a.bin") == b"first"


def test_a_server_that_refuses_is_found_out(rig):
    store = rig.storage()
    abilities = store.check_abilities()
    assert abilities.refuses_existing_write is True and abilities.refuses_existing_move is True
    assert abilities.refuses_changed_write is False
    assert abilities.real_folders is True and abilities.date_step == 1.0


# Folders, names and the library's own place


def test_a_relative_folder_is_below_the_logins_home(rig, tmp_path):
    # the fake serves absolute paths, so "relative" is shown by a folder that is given with a trailing slash
    store = rig.storage()
    other = SftpStorage(HOST, rig.fake.port, USER, server_path(rig.lib) + "/", rig.keys["client"][1], rig.known_hosts)
    rig.stores.append(other)
    put(store, "a.bin", b"x")
    assert get(other, "a.bin") == b"x"


def test_a_missing_library_folder_is_not_found_and_nothing_is_made_above_it(rig):
    store = SftpStorage(
        HOST, rig.fake.port, USER, server_path(rig.root / "nothing-here"), rig.keys["client"][1], rig.known_hosts
    )
    rig.stores.append(store)
    with pytest.raises(NotFound):
        put(store, "a.bin")
    assert not (rig.root / "nothing-here").exists()


def test_a_library_folder_that_is_a_link_to_the_real_one_works(rig):
    folder_link(rig.root / "alias", rig.lib)
    store = SftpStorage(HOST, rig.fake.port, USER, server_path(rig.root / "alias"), rig.keys["client"][1], rig.known_hosts)
    rig.stores.append(store)
    put(store, "a/b.bin", b"x")
    assert names(store, "", recursive=True) == ["a", "a/b.bin"]
    assert (rig.lib / "a" / "b.bin").read_bytes() == b"x"


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need a privilege on Windows, and a junction is not seen as a link")
def test_links_on_the_server_are_never_followed_listed_or_read(rig):
    store = rig.storage()
    secret = rig.root / "secret.txt"
    secret.write_text("secret")
    outside = rig.root / "outside"
    outside.mkdir()
    (outside / "inner.txt").write_text("inner")
    put(store, "real.txt", b"real")
    (rig.lib / "link-file").symlink_to(secret)
    (rig.lib / "link-dir").symlink_to(outside, target_is_directory=True)
    (rig.lib / "link-in").symlink_to(rig.lib / "real.txt")
    (rig.lib / "link-broken").symlink_to(rig.root / "no-such-thing")
    assert names(store) == ["real.txt"]
    assert names(store, recursive=True) == ["real.txt"]
    for link in ("link-file", "link-dir", "link-in", "link-broken"):
        assert store.stat(link) is None
        with pytest.raises(NotFound):
            list(store.read(link))
        assert names(store, link) == []
        assert store.delete(link) is False
        assert os.path.islink(rig.lib / link)
        with pytest.raises(StorageError):
            store.move(link, "moved.txt")
        assert store.remove_folder(link) is True  # not a folder as far as the storage is concerned
        assert os.path.islink(rig.lib / link)
    with pytest.raises(BadPath):
        store.stat("link-dir/inner.txt")
    with pytest.raises(BadPath):
        list(store.read("link-dir/inner.txt"))
    with pytest.raises(BadPath):
        names(store, "link-dir/inner.txt")
    with pytest.raises(StorageError):  # a link where a folder should be is in the way
        put(store, "link-dir/new.txt")
    with pytest.raises(StorageError):  # a link where a folder should be is in the way
        store.make_folder("link-dir/sub")
    with pytest.raises(StorageError):  # a link where a folder should be is in the way
        store.move("real.txt", "link-dir/moved.txt")
    with pytest.raises(StorageError):  # a link where a folder should be is in the way
        store.copy("real.txt", "link-dir/copied.txt")
    assert sorted(os.listdir(outside)) == ["inner.txt"]
    # writing over a link replaces the link, never what it points at
    put(store, "link-file", b"new")
    assert secret.read_text() == "secret"
    assert not os.path.islink(rig.lib / "link-file") and (rig.lib / "link-file").read_bytes() == b"new"


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need a privilege on Windows, and a junction is not seen as a link")
def test_a_folder_that_holds_a_link_is_never_removed(rig):
    store = rig.storage()
    store.make_folder("d")
    (rig.lib / "d" / "link").symlink_to(rig.root / "somewhere")
    assert store.remove_folder("d") is False
    assert os.path.islink(rig.lib / "d" / "link")
    os.unlink(rig.lib / "d" / "link")
    assert store.remove_folder("d") is True


def test_a_plain_failure_of_the_server_is_our_own_sentence(rig):
    store = rig.storage()
    rig.fake.fail_with["mkdir"] = paramiko.SFTP_FAILURE
    with pytest.raises(StorageError) as caught:
        store.make_folder("new")
    assert type(caught.value) is StorageError
    assert caught.value.code == "failed"
    # the whole sentence is ours: a server's own text can hold its folders and the login's name
    assert caught.value.message == "The storage could not finish this for 'new'."
    assert caught.value.__cause__ is None
    rig.fake.fail_with.clear()
    store.make_folder("new")
    assert (rig.lib / "new").is_dir()


# Reading


def test_reads_with_start_and_end_across_piece_and_window_borders(rig):
    store = rig.storage()
    data = os.urandom(5 * 1024 * 1024 + 4321)
    put(store, "big.bin", data)
    window = sftp_module.WINDOW
    cases = [
        (0, 5),
        (32768 - 3, 32768 + 3),
        (CHUNK - 1, CHUNK + 1),
        (2 * CHUNK, 3 * CHUNK),
        (window - 3, window + 3),
        (window, window + 1),
        (3, len(data) - 3),
        (len(data) - 5, None),
        (len(data) - 5, len(data) + 99),
        (0, None),
        (window + 17, None),
    ]
    for start, end in cases:
        pieces = list(store.read("big.bin", start=start, end=end))
        assert all(0 < len(piece) <= CHUNK for piece in pieces), (start, end)
        assert b"".join(pieces) == data[start:end], (start, end)
    assert store._busy == 0


def test_a_big_read_comes_back_in_pieces_of_at_most_chunk_without_holding_the_file(rig):
    store = rig.storage()
    data = os.urandom(3 * CHUNK + 5)
    put(store, "big.bin", data)
    sizes = [len(piece) for piece in store.read("big.bin")]
    assert max(sizes) <= CHUNK and sum(sizes) == len(data) and len(sizes) >= 4


def test_an_abandoned_read_gives_its_channel_back(rig):
    store = rig.storage(max_channels=1)
    put(store, "big.bin", os.urandom(2 * CHUNK))
    reader = store.read("big.bin")
    next(reader)
    assert store._busy == 1
    reader.close()
    assert store._busy == 0
    assert store.stat("big.bin").size == 2 * CHUNK  # the only channel is free again
    reader = store.read("big.bin")
    next(reader)
    del reader  # dropped without close: the generator's cleanup runs when it is collected
    gc.collect()
    assert store._busy == 0
    assert get(store, "big.bin")[:3] is not None
    assert store._busy == 0


def test_an_exhausted_read_keeps_its_channel_for_the_next_call(rig):
    store = rig.storage()
    put(store, "a.bin", b"0123456789")
    assert get(store, "a.bin") == b"0123456789"
    assert store._busy == 0 and len(store._idle) == 1
    assert get(store, "a.bin", start=2, end=5) == b"234"
    assert rig.fake.connections == 1


def test_a_read_of_a_missing_file_gives_the_channel_back(rig):
    store = rig.storage(max_channels=1)
    for _ in range(3):
        with pytest.raises(NotFound):
            list(store.read("nothing.bin"))
    assert store._busy == 0


def test_several_threads_use_one_storage_at_once(rig):
    store = rig.storage()  # eight channels at most: twelve threads have to take turns
    errors = []
    barrier = threading.Barrier(12)

    def work(n):
        try:
            barrier.wait()
            for round_ in range(6):
                data = bytes([n]) * (1000 + round_ * 40_000)
                put(store, f"t{n}/f{round_}.bin", data)
                assert get(store, f"t{n}/f{round_}.bin") == data
                assert store.stat(f"t{n}/f{round_}.bin").size == len(data)
                assert [e.path for e in store.list(f"t{n}")] == [f"t{n}/f{round_}.bin"]
                store.copy(f"t{n}/f{round_}.bin", f"c{n}/f{round_}.bin")
                assert store.delete(f"t{n}/f{round_}.bin") is True
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert store._busy == 0
    assert len(store._idle) <= sftp_module.IDLE_CHANNELS
    assert rig.fake.connections == 1  # one connection carried it all
    assert list(rig.staging().glob("*")) == []


def test_a_copy_that_is_cut_leaves_nothing_under_the_name_or_in_staging(rig):
    store = rig.storage()
    data = os.urandom(CHUNK + 300_000)
    put(store, "a.bin", data)
    rig.fake.drop_after_bytes = 100_000
    with pytest.raises(Offline):
        store.copy("a.bin", "b.bin")
    assert not (rig.lib / "b.bin").exists()
    assert get(store, "a.bin") == data
    assert list(rig.staging().glob("*")) == []


# OpenSSH in Docker


def test_check_abilities_on_openssh_finds_exactly_one_winner(sftp_server):
    store = sftp_server.storage()
    try:
        abilities = store.check_abilities()
        assert abilities.refuses_existing_write is True
        assert abilities.refuses_existing_move is True
        assert abilities.refuses_changed_write is False
        assert abilities.one_step_move is True and abilities.resumes_uploads is True
        again = f"{sftp_module.SCRATCH_FOLDER}/again"
        store.make_folder(again)
        assert store._beaten_together(again) is False  # eight renames onto one name: one winner every round
        store._remove_scratch(again)
        assert [e.path for e in store.list("", recursive=True) if not e.is_dir] == []  # the scratch files are gone
    finally:
        store.close()


def test_openssh_replace_uses_posix_rename_and_keeps_the_date_of_the_new_file(sftp_server):
    store = sftp_server.storage()
    try:
        put(store, "a.bin", b"old")
        channel = store._take()
        try:
            assert channel.has_posix_rename is True
        finally:
            store._give(channel)
        stamp = put(store, "a.bin", b"newer")
        assert store.stat("a.bin").stamp == stamp and stamp.size == 5
        assert float(stamp.tag) == store.stat("a.bin").modified
    finally:
        store.close()


def test_openssh_links_leading_out_of_the_folder_are_not_followed(sftp_server):
    store = sftp_server.storage()
    client, sftp = sftp_server.connect()
    try:
        outside = f"{sftp_server.folder}/outside-{os.urandom(3).hex()}"
        sftp.mkdir(outside)
        with sftp.open(f"{outside}/inner.txt", "w") as handle:
            handle.write(b"inner")
        with sftp.open(f"{outside}.txt", "w") as handle:
            handle.write(b"secret")
        library = store._base
        put(store, "real.txt", b"real")
        sftp.symlink(f"{outside}.txt", f"{library}/link-file")  # an absolute target outside the folder
        sftp.symlink("../" + outside.rsplit("/", 1)[1], f"{library}/link-dir")  # a relative one
        sftp.symlink("real.txt", f"{library}/link-in")  # one that stays inside
        assert names(store) == ["real.txt"]
        for link in ("link-file", "link-dir", "link-in"):
            assert store.stat(link) is None
            with pytest.raises(NotFound):
                list(store.read(link))
            assert store.delete(link) is False
        with pytest.raises(BadPath):
            list(store.read("link-dir/inner.txt"))
        with pytest.raises(StorageError):
            put(store, "link-dir/new.txt")
        assert sorted(sftp.listdir(outside)) == ["inner.txt"]
        put(store, "link-file", b"mine")
        with sftp.open(f"{outside}.txt") as handle:
            assert handle.read() == b"secret"
    finally:
        client.close()
        store.close()


def test_openssh_remove_folder_never_removes_a_folder_that_holds_anything(sftp_server):
    store = sftp_server.storage()
    client, sftp = sftp_server.connect()
    try:
        library = store._base
        for name in ("plain", "odd-name", "linked", "backslash", "decomposed"):
            store.make_folder(name)
        put(store, "plain/a.bin")
        sftp.symlink("nowhere", f"{library}/linked/link")
        disk = sftp_server.disk_path(library)
        owner = sftp_server.exec(f"stat -c %u {disk}").strip()
        # names the app cannot use: not valid UTF-8, a backslash, not NFC (decomposed)
        sftp_server.exec(f"cd {disk}/odd-name && touch \"$(printf 'bad\\377name.jpg')\" && chown -R {owner} .")
        sftp_server.exec(f"cd {disk}/backslash && touch 'back\\slash.jpg' && chown -R {owner} .")
        sftp_server.exec(f"cd {disk}/decomposed && touch \"$(printf 'cafe\\314\\201.jpg')\" && chown -R {owner} .")
        for name in ("plain", "odd-name", "linked", "backslash", "decomposed"):
            assert store.remove_folder(name) is False, name
            assert store.stat(name).is_dir
        assert names(store, "odd-name") == []  # such a name is not listed, and nothing falls over
        assert names(store, "backslash") == []
        assert names(store, "decomposed") == []
        assert names(store, "", recursive=True).count("plain/a.bin") == 1
        sftp_server.exec(f"rm -f {disk}/odd-name/* {disk}/backslash/* {disk}/decomposed/*")
        sftp.remove(f"{library}/linked/link")
        for name in ("odd-name", "linked", "backslash", "decomposed"):
            assert store.remove_folder(name) is True
            assert store.stat(name) is None
    finally:
        client.close()
        store.close()


def test_openssh_leftover_parts_are_not_listed_and_abort_unfinished_removes_them(sftp_server):
    store = sftp_server.storage()
    try:
        put(store, "a.bin")
        put(store, "b.bin", resume_key=None)
        with pytest.raises(StorageError):
            store.write("c.bin", io.BytesIO(b"1"), 5, resume_key="kept")  # ends early: nothing is kept
        client, sftp = sftp_server.connect()
        try:
            staging = f"{store._base}/{STAGING_FOLDER}"
            for n in range(3):
                with sftp.open(f"{staging}/leftover-{n}{PART_SUFFIX}", "w") as handle:
                    handle.write(b"x")
            assert not any(path.endswith(PART_SUFFIX) for path in names(store, "", recursive=True))
            assert store.abort_unfinished() == 3
            assert sftp.listdir(staging) == []
        finally:
            client.close()
    finally:
        store.close()


def test_openssh_a_dropped_connection_is_noticed_and_replaced(sftp_server):
    store = sftp_server.storage()
    try:
        put(store, "a.bin", b"hello")
        assert store._ssh is not None
        store._ssh.get_transport().close()  # as if the server had hung up
        assert wait_until(lambda: not store._ssh.get_transport().is_active())
        put(store, "b.bin", b"world")  # an upload, which is not repeated: it must have been given a live connection
        assert get(store, "a.bin") == b"hello" and get(store, "b.bin") == b"world"
    finally:
        store.close()


def _local(path):
    """A server path ("/C:/dir" on Windows) as this computer's own."""
    return path[1:] if sys.platform == "win32" and path[:1] == "/" and path[2:3] == ":" else path


def _case_blind(folder) -> bool:
    probe = folder / "CaseProbe"
    probe.write_bytes(b"")
    try:
        return (folder / "caseprobe").exists()
    finally:
        probe.unlink()


def test_parent_spelling_on_a_case_blind_channel(tmp_path, monkeypatch):
    if not _case_blind(tmp_path):
        pytest.skip("needs a case-insensitive test volume")
    (tmp_path / "Trips/Day").mkdir(parents=True)
    (tmp_path / "Trips/Day/A.jpg").write_bytes(b"photo")

    class LocalChannel:
        gen = 1
        has_posix_rename = True
        normalize = staticmethod(lambda p: server_path(Path(os.path.realpath(_local(p)))))
        lstat = staticmethod(lambda p: os.lstat(_local(p)))
        posix_rename = staticmethod(lambda a, b: os.rename(_local(a), _local(b)))

        def scan(self, path):
            return [(os.fsencode(name), None) for name in os.listdir(_local(path))]

    storage = SftpStorage("fake", 22, "test", server_path(tmp_path), tmp_path / "key", tmp_path / "hosts")
    monkeypatch.setattr(storage, "_run", lambda work, **kw: work(LocalChannel()))
    storage.move("Trips/Day/A.jpg", "trips/Day/A.jpg")
    assert storage.respell_folder("Trips/Day", "trips/Day")
    assert storage.respell_folder("Trips", "trips")
    assert "trips" in os.listdir(tmp_path) and (tmp_path / "trips/Day/A.jpg").read_bytes() == b"photo"


def test_41_a_rename_that_only_changes_case_works_on_a_case_blind_server(rig):
    """A server on a disk that ignores case (a Mac) finds "photo.jpg" when only "Photo.jpg" is there: the move to the
    new spelling is the same file and must not be refused as "already there" (review #41)."""
    if not _case_blind(rig.lib):
        pytest.skip("needs a case-blind disk for the fake server")
    store = rig.storage()
    put(store, "album/Photo.jpg", b"photo")
    store.move("album/Photo.jpg", "album/photo.jpg")
    assert sorted(os.listdir(rig.lib / "album")) == ["photo.jpg"]
    assert get(store, "album/photo.jpg") == b"photo"
    store.move("album/Photo.jpg", "album/photo.jpg")  # tried again after the rename: nothing to do, no error
    assert sorted(os.listdir(rig.lib / "album")) == ["photo.jpg"]
    put(store, "album/Other.jpg", b"other")
    put(store, "album/x.jpg", b"x")
    with pytest.raises(AlreadyThere):  # a really different file keeps its name
        store.move("album/x.jpg", "album/Other.jpg")
