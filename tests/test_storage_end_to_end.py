"""The storage sync screens with the real manager and the real sync core, on a made-up storage in memory:
set up from the dialog, the first upload, a second device joining through the summary, and a question
answered in its window. Nothing outside the test's temporary folder is touched."""

from __future__ import annotations

import os
from datetime import datetime

import pytest
from conftest import wait_until

from fotothiki import storagesync as S
from fotothiki.core import storage_config as sc
from fotothiki.core.storage.memory import MemoryStorage
from fotothiki.core.storagesync.state import State
from fotothiki.drives import VolumeMonitor
from fotothiki.ui.storage_dialogs import QuestionsDialog
from fotothiki.ui.storage_setup import JoinDialog, SetupDialog

OLD = 1_700_000_000
SECRET = "se" + "cret-" + "x" * 12


def put(root, rel, data, when=OLD):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, ns=(when * 10**9, when * 10**9))


@pytest.fixture
def computer(qapp, config_dir, tmp_path):
    made = []

    def make(name, storage):
        lib = tmp_path / name / "photos"
        lib.mkdir(parents=True)
        cfg = sc.StorageConfig(file_path=tmp_path / name / "storage.json")
        manager = S.StorageSync(
            VolumeMonitor(lambda: [], watch=False), cfg, now=lambda: datetime(2026, 12, 12, 10, 0),
            open_storage=lambda _cfg: storage, open_state=lambda: State(tmp_path / name / "state.sqlite"),
            autostart=False,
        )  # fmt: skip
        made.append(manager)
        return manager, lib

    yield make
    for manager in made:
        manager.shutdown()


def quiet(qapp, manager):
    wait_until(qapp, lambda: manager._run_thread is None and manager._task_thread is None and not manager._queued)


def set_up(qapp, manager, lib, name):
    """Fill the set-up window as the owner would and press its buttons."""
    dialog = SetupDialog(manager)
    dialog.show()
    dialog.s3_endpoint.setText("https://s3.example.test")
    dialog.s3_bucket.setText("photos")
    dialog.s3_access.setText("accessid")
    dialog.s3_secret.setText(SECRET)
    assert not dialog.next_button.isEnabled()
    dialog.start_test()
    wait_until(qapp, lambda: dialog.next_button.isEnabled())
    dialog.go_next()
    dialog.name_edit.setText(name)
    dialog._library = lib
    dialog._look()
    wait_until(qapp, lambda: dialog.main_button.isVisible() and dialog.main_button.isEnabled())
    text = dialog.main_button.text()
    dialog.start_turn_on()
    wait_until(qapp, lambda: dialog.result() == dialog.DialogCode.Accepted)
    dialog.deleteLater()
    return text


def test_set_up_first_upload_a_second_device_joins_and_a_question_is_answered(qapp, computer, tmp_path):
    storage = MemoryStorage()
    studio, studio_lib = computer("studio", storage)
    put(studio_lib, "2026/a.jpg", b"a")
    put(studio_lib, "2026/b.jpg", b"b")
    assert set_up(qapp, studio, studio_lib, "Studio PC") == "Turn on and start the upload"
    wait_until(qapp, lambda: studio.last_outcome() is not None)
    quiet(qapp, studio)
    assert studio.status().state == S.IDLE and not studio.status().joining and not studio.status().problem
    assert studio.storage().files == 2 and [d.name for d in studio.devices()] == ["Studio PC"]
    assert SECRET not in repr(studio.status()) + repr(studio.storage()) + repr(studio.last_outcome())

    # A laptop with one photo of its own and one it changed joins through the summary window.
    laptop, laptop_lib = computer("laptop", storage)
    put(laptop_lib, "2026/a.jpg", b"a")
    put(laptop_lib, "2026/b.jpg", b"another b", OLD + 500)
    put(laptop_lib, "2026/c.jpg", b"c")
    assert set_up(qapp, laptop, laptop_lib, "Laptop") == "Turn on and compare"
    wait_until(qapp, lambda: laptop.join_summary() is not None)
    quiet(qapp, laptop)
    assert laptop.join_summary() == S.JoinSummary(same=1, upload=1, upload_size=1, conflicts=1)
    assert (laptop_lib / "2026/b.jpg").read_bytes() == b"another b"  # nothing copied before Start
    join = JoinDialog(laptop)
    join.show()
    join.start_button.click()
    wait_until(qapp, lambda: laptop.last_outcome() is not None)
    quiet(qapp, laptop)
    assert laptop.status().questions == 1 and laptop.status().dot == "orange"

    # The one different photo is asked about; the owner keeps the laptop's.
    questions = QuestionsDialog(laptop)
    questions.show()
    view = laptop.questions()[0]
    assert view.kind == S.Q_FILE and view.path == "2026/b.jpg"
    mine = next(c for c in view.choices if c.label == "Keep this computer's")
    done = [laptop.last_outcome()]
    laptop.answer(view.id, mine.answer)
    wait_until(qapp, lambda: laptop.last_outcome() is not done[0])
    quiet(qapp, laptop)
    assert laptop.questions() == [] and laptop.status().dot == ""

    # The studio computer gets the laptop's photo and its version; its own goes to the holding folder.
    assert studio.sync_now()
    wait_until(qapp, lambda: (studio_lib / "2026/c.jpg").exists())
    quiet(qapp, studio)
    assert (studio_lib / "2026/b.jpg").read_bytes() == b"another b"
    held = [p for p in (studio_lib / ".fotothiki-held").rglob("b.jpg")]
    assert len(held) == 1 and held[0].read_bytes() == b"b"
    assert sorted(d.name for d in studio.devices()) == ["Laptop", "Studio PC"]
