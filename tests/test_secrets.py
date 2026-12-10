import json
import os
import stat
import sys

import pytest

from fotothiki.core import secrets


@pytest.fixture(autouse=True)
def _reset_fallback(monkeypatch):
    monkeypatch.setattr(secrets, "_force_file", False)


def test_file_backend_round_trip(tmp_path):
    assert secrets.backend() == "file"
    assert secrets.get_secret("repo") is None
    secrets.set_secret("repo", 'pa"ss\\word é')
    assert secrets.get_secret("repo") == 'pa"ss\\word é'
    secrets.set_secret("repo", "second")
    assert secrets.get_secret("repo") == "second"


def test_file_is_private_json(tmp_path):
    secrets.set_secret("a", "1")
    secrets.set_secret("b", "2")
    path = tmp_path / "secrets.json"
    assert json.loads(path.read_text()) == {"a": "1", "b": "2"}
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".secrets-")] == []


def test_delete_and_missing(tmp_path):
    secrets.set_secret("a", "1")
    secrets.set_secret("b", "2")
    secrets.delete_secret("a")
    assert secrets.get_secret("a") is None
    assert secrets.get_secret("b") == "2"
    secrets.delete_secret("never-there")  # no error


def test_corrupt_file_reads_as_empty(tmp_path):
    (tmp_path / "secrets.json").write_text("{not json")
    assert secrets.get_secret("a") is None
    secrets.set_secret("a", "1")
    assert secrets.get_secret("a") == "1"


def test_backend_choice(monkeypatch):
    monkeypatch.delenv("FOTOTHIKI_SECRETS_FILE")
    monkeypatch.setattr(secrets.os.path, "exists", lambda p: True)
    monkeypatch.setattr(sys, "platform", "darwin")
    assert secrets.backend() == "keychain"
    assert secrets.backend_label() == "the macOS Keychain"

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(secrets.shutil, "which", lambda name: "/usr/bin/secret-tool")
    assert secrets.backend() == "secret-service"
    assert secrets.backend_label() == "the system keyring"

    monkeypatch.setattr(secrets.shutil, "which", lambda name: None)
    assert secrets.backend() == "file"
    assert "private file" in secrets.backend_label()


def test_env_override_beats_platform(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    assert secrets.backend() == "file"  # FOTOTHIKI_SECRETS_FILE is set by conftest


def test_failing_system_store_falls_back_to_file(monkeypatch, tmp_path):
    monkeypatch.delenv("FOTOTHIKI_SECRETS_FILE")
    monkeypatch.setenv("FOTOTHIKI_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(secrets.shutil, "which", lambda name: "/usr/bin/secret-tool")

    def boom(argv, stdin):
        raise OSError("no D-Bus session")

    monkeypatch.setattr(secrets, "_run", boom)
    secrets.set_secret("repo", "pw")
    assert secrets.backend() == "file"
    assert secrets.get_secret("repo") == "pw"
    assert (tmp_path / "cfg" / "secrets.json").exists()


def test_secret_service_commands_keep_value_off_argv(monkeypatch):
    monkeypatch.delenv("FOTOTHIKI_SECRETS_FILE")
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(secrets.shutil, "which", lambda name: "/usr/bin/secret-tool")
    calls = []

    class Done:
        returncode = 0
        stdout = "stored"
        stderr = ""

    def fake(argv, stdin):
        calls.append((argv, stdin))
        return Done()

    monkeypatch.setattr(secrets, "_run", fake)
    secrets.set_secret("repo", "hunter2")
    assert secrets.get_secret("repo") == "stored"
    store, lookup = calls
    assert store[0][:2] == ["secret-tool", "store"] and "hunter2" not in " ".join(store[0])
    assert store[1] == "hunter2"
    assert lookup[0] == ["secret-tool", "lookup", "service", "fotothiki", "account", "repo"]


def test_keychain_line_quoting():
    line = secrets.keychain_add_line("repo", 'a"b\\c d')
    assert line == 'add-generic-password -U -s fotothiki -a "repo" -w "a\\"b\\\\c d"\n'
    assert secrets.keychain_find_line("repo") == 'find-generic-password -s fotothiki -a "repo" -w\n'
    assert secrets.keychain_delete_line("repo") == 'delete-generic-password -s fotothiki -a "repo"\n'


def test_keychain_hex_encoding_round_trip():
    # `security -w` prints non-ASCII as hex, so such values are stored as hex and decoded on read.
    for value in ("plain", "é€", "tab\t", "hex:abc"):
        enc = secrets._keychain_encode(value)
        assert enc.isascii() and enc.isprintable()
        assert secrets._keychain_decode(enc) == value
    assert secrets._keychain_encode("plain") == "plain"
