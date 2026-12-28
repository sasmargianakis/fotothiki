"""The Panorama window and the grid's menu item: preview, Auto crop, the file, and the question afterwards."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from conftest import wait_until
from fotothiki.core import panofile
from fotothiki.core.develop import EditSettings
from fotothiki.core.sidecar import load_edits, save_edits
from fotothiki.ui.main_window import MainWindow
from fotothiki.ui.panorama_actions import PanoramaActions, question_texts
from fotothiki.ui.panorama_dialog import left_out_text, make_panorama_dialog, size_text
from test_panorama import TURNS, photo, scene, turn


def as_jpeg(linear: np.ndarray, path: Path) -> Path:
    v = linear.astype(np.float64) / 65535.0
    srgb = np.where(v <= 0.0031308, v * 12.92, 1.055 * np.power(v, 1 / 2.4) - 0.055)
    Image.fromarray(np.round(srgb * 255.0).astype(np.uint8)).save(path, quality=95)
    return path


@pytest.fixture(scope="module")
def made_up(tmp_path_factory):
    """Three overlapping photos of one wall and one photo of another, written once for the module."""
    folder = tmp_path_factory.mktemp("panorama-shots")
    wall = scene()
    for number, t in enumerate(TURNS, start=1):
        as_jpeg(photo(wall, t), folder / f"IMG_{number}.jpg")
    as_jpeg(photo(scene(seed=7), turn(5)), folder / "OTHER.jpg")
    return folder


@pytest.fixture
def shots(made_up, tmp_path):
    folder = tmp_path / "photos"
    shutil.copytree(made_up, folder)
    return folder


def three(folder: Path) -> list[Path]:
    return [folder / f"IMG_{n}.jpg" for n in (1, 2, 3)]


def open_dialog(qapp, photos):
    dialog = make_panorama_dialog(photos)
    dialog.show()
    wait_until(qapp, lambda: dialog.state != "looking")
    return dialog


def finish(qapp, dialog):
    dialog.create()
    wait_until(qapp, lambda: not dialog.is_running() and not dialog.isVisible())
    return dialog.made


# ---- texts -----------------------------------------------------------------------------------------
def test_texts():
    assert size_text(5, 14231, 4388) == "5 photos · about 14,200 × 4,400 px"
    assert left_out_text(["a.jpg"], 3) == "1 of the 3 photos shares nothing with the others and is left out: a.jpg"
    assert left_out_text(list("abcdef"), 9).endswith("are left out: a, b, c, d and 2 more")
    assert question_texts(Path("IMG_1-Pano.jpg"), 5) == (
        "The panorama IMG_1-Pano.jpg was added.",
        "Move the 5 single photos to the Trash?\n\nTheir edits go with them. They can be put back from the Trash.")


# ---- the window ------------------------------------------------------------------------------------
def test_the_window_looks_at_the_photos_and_shows_the_preview(qapp, shots):
    dialog = make_panorama_dialog(three(shots))
    dialog.show()
    assert dialog.state == "looking" and not dialog.create_button.isEnabled()
    assert not dialog.crop_row.isVisible()
    wait_until(qapp, lambda: dialog.state == "preview")
    assert dialog.create_button.isEnabled() and dialog.create_button.text() == "Create panorama"
    assert dialog.notice.isHidden() and dialog.crop_row.isChecked()
    assert re.fullmatch(r"3 photos · about [\d,]+ × [\d,]+ px", dialog.size_label.text())
    assert dialog.name_label.text() == "Saved as IMG_1-Pano.jpg next to IMG_1.jpg"
    assert dialog.used == three(shots)
    dialog.reject()
    assert sorted(p.name for p in shots.iterdir()) == ["IMG_1.jpg", "IMG_2.jpg", "IMG_3.jpg", "OTHER.jpg"]


def numbers(text: str) -> tuple[int, int]:
    w, h = re.search(r"about ([\d,]+) × ([\d,]+) px", text).groups()
    return int(w.replace(",", "")), int(h.replace(",", ""))


def test_auto_crop_off_shows_the_whole_picture_and_a_larger_size(qapp, shots):
    dialog = open_dialog(qapp, three(shots))
    cut = numbers(dialog.size_label.text())
    cut_shape = dialog.picture.shown_rect()
    dialog.crop_row.click()
    whole = numbers(dialog.size_label.text())
    assert whole[0] >= cut[0] and whole[1] > cut[1]
    whole_shape = dialog.picture.shown_rect()
    assert whole_shape.width() / whole_shape.height() < cut_shape.width() / cut_shape.height()
    dialog.reject()


def test_create_writes_the_cropped_panorama_and_closes(qapp, shots):
    before = {p.name: p.read_bytes() for p in shots.iterdir()}
    dialog = open_dialog(qapp, three(shots))
    said = numbers(dialog.size_label.text())
    made = finish(qapp, dialog)
    assert made == shots / "IMG_1-Pano.jpg" and dialog.result() == dialog.DialogCode.Accepted
    with Image.open(made) as image:
        assert image.size[0] == pytest.approx(said[0], abs=60) and image.size[1] == pytest.approx(said[1], abs=60)
        picture = np.asarray(image.convert("RGB"))
    assert picture.min(axis=2).min() > 0  # cropped: no black corner
    assert sorted(p.name for p in shots.iterdir()) == ["IMG_1-Pano.jpg", "IMG_1.jpg", "IMG_2.jpg", "IMG_3.jpg", "OTHER.jpg"]
    assert all(p.read_bytes() == before[p.name] for p in shots.iterdir() if p != made)


def test_without_auto_crop_the_whole_picture_is_written(qapp, shots):
    dialog = open_dialog(qapp, three(shots))
    dialog.crop_row.click()
    made = finish(qapp, dialog)
    with Image.open(made) as image:
        picture = np.asarray(image.convert("RGB"))
    corners = [picture[0, 0], picture[0, -1], picture[-1, 0], picture[-1, -1]]
    assert min(int(c.max()) for c in corners) < 12  # at least one corner is empty, so black


def test_a_photo_that_does_not_fit_is_named_and_the_rest_is_joined(qapp, shots):
    photos = [shots / "IMG_1.jpg", shots / "OTHER.jpg", shots / "IMG_2.jpg", shots / "IMG_3.jpg"]
    dialog = open_dialog(qapp, photos)
    assert dialog.state == "preview"
    assert not dialog.notice.isHidden()
    assert dialog.notice.text() == "1 of the 4 photos shares nothing with the others and is left out: OTHER.jpg"
    assert dialog.create_button.text() == "Create panorama from 3 photos"
    assert dialog.size_label.text().startswith("3 photos")
    assert dialog.used == three(shots)
    assert finish(qapp, dialog) == shots / "IMG_1-Pano.jpg"


def test_photos_that_do_not_overlap_make_nothing(qapp, shots):
    dialog = open_dialog(qapp, [shots / "IMG_1.jpg", shots / "OTHER.jpg"])
    assert dialog.state == "failed"
    assert dialog.picture._text == "These photos do not overlap. Nothing was made."
    assert dialog.create_button.isHidden() and dialog.cancel_button.text() == "Close"
    dialog.create()  # nothing to create
    assert not dialog.is_running()
    dialog.reject()
    assert dialog.made is None and len(list(shots.iterdir())) == 4


def test_closing_while_it_looks_waits_for_the_worker(qapp, shots):
    dialog = make_panorama_dialog(three(shots))
    dialog.show()
    dialog.reject()
    wait_until(qapp, lambda: not dialog.is_running() and not dialog.isVisible())
    assert dialog.made is None and len(list(shots.iterdir())) == 4


def test_cancel_while_the_panorama_is_made_writes_nothing(qapp, shots):
    dialog = open_dialog(qapp, three(shots))
    dialog.create()
    assert dialog.state == "making" and not dialog.crop_row.isEnabled() and dialog.create_button.isHidden()
    dialog.reject()
    wait_until(qapp, lambda: not dialog.is_running() and not dialog.isVisible())
    assert dialog.made is None
    assert sorted(p.name for p in shots.iterdir()) == ["IMG_1.jpg", "IMG_2.jpg", "IMG_3.jpg", "OTHER.jpg"]


def test_a_photo_that_cannot_be_read_is_reported(qapp, shots):
    (shots / "IMG_2.jpg").write_bytes(b"not a picture")
    dialog = open_dialog(qapp, three(shots))
    assert dialog.state == "failed" and dialog.picture._text.endswith("Nothing was made.")
    dialog.reject()


# ---- the menu item and what follows -----------------------------------------------------------------
@pytest.fixture
def asked(monkeypatch, qapp):
    """Drives the Panorama window without a person, answers the question (``asked.trash``) and records it."""

    class Log:
        trash = False
        questions: list = []
        told: list = []
        create = True

    log = Log()
    log.questions, log.told = [], []

    def run(self, photos):
        dialog = make_panorama_dialog(photos, self._window)
        dialog.show()
        wait_until(qapp, lambda: dialog.state != "looking")
        if log.create and dialog.state == "preview":
            finish(qapp, dialog)
        else:
            dialog.reject()
        return dialog.made, list(dialog.used)

    monkeypatch.setattr(PanoramaActions, "_run", run)
    monkeypatch.setattr(PanoramaActions, "_ask_trash",
                        lambda self, text, info: (log.questions.append((text, info)), log.trash)[1])
    monkeypatch.setattr(PanoramaActions, "_tell", lambda self, text, info: log.told.append((text, info)))
    return log


def make_window(qapp, state, folder):
    window = MainWindow(state)
    window.resize(1300, 800)
    window.show()
    state.open_folder(folder)
    wait_until(qapp, lambda: not window.content.catalog.loading and window.content.grid.model().rowCount() == 4)
    state.set_sort(key="name", descending=False)
    return window


def names(window):
    return [p.path.name for p in window.content.catalog.photos]


def menu_item(window, path):
    grid = window.content.grid
    menu = grid.build_context_menu(grid.model().index(grid.model().row_of(path)))
    found = [a for a in menu.actions() if a.objectName() == "panorama"]
    return menu, (found[0] if found else None)


def test_the_menu_item_is_there_for_two_or_more_photos(qapp, state, shots):
    window = make_window(qapp, state, shots)
    grid = window.content.grid
    grid.select_paths([shots / "IMG_1.jpg"])
    assert menu_item(window, shots / "IMG_1.jpg")[1] is None
    grid.select_paths(three(shots))
    menu, item = menu_item(window, shots / "IMG_1.jpg")
    assert item.text() == "Merge 3 photos into a panorama…"
    order = [a.objectName() for a in menu.actions() if a.objectName()]
    assert order[:4] == ["straighten", "apply_preset", "panorama", "export"]


def test_merging_adds_the_panorama_selects_it_and_keeps_the_photos(qapp, state, shots, asked, fake_trash):
    window = make_window(qapp, state, shots)
    window.content.grid.select_paths(three(shots))
    menu_item(window, shots / "IMG_1.jpg")[1].trigger()
    pano = shots / "IMG_1-Pano.jpg"
    assert asked.questions == [question_texts(pano, 3)]
    wait_until(qapp, lambda: not window.content.catalog.loading)
    assert names(window) == ["IMG_1-Pano.jpg", "IMG_1.jpg", "IMG_2.jpg", "IMG_3.jpg", "OTHER.jpg"]
    assert state.selection == [pano]
    assert fake_trash.moved == [] and all(p.exists() for p in three(shots))


def test_answering_trash_moves_the_single_photos_and_their_edits(qapp, state, shots, asked, fake_trash):
    save_edits(shots / "IMG_2.jpg", EditSettings(contrast=20))
    asked.trash = True
    window = make_window(qapp, state, shots)
    window.content.grid.select_paths(three(shots))
    window.panorama.merge_selection()
    wait_until(qapp, lambda: not window.content.catalog.loading)
    moved = [Path(p).name for p in fake_trash.moved]
    assert moved[:1] == ["IMG_1.jpg"] and {"IMG_1.jpg", "IMG_2.jpg", "IMG_3.jpg"} <= set(moved)
    assert "OTHER.jpg" not in moved and "IMG_1-Pano.jpg" not in moved
    assert names(window) == ["IMG_1-Pano.jpg", "OTHER.jpg"]
    assert state.selection == [shots / "IMG_1-Pano.jpg"]
    assert load_edits(shots / "IMG_2.jpg").is_default()  # its edits went with it


def test_only_the_photos_that_went_in_are_offered_for_the_trash(qapp, state, shots, asked, fake_trash):
    asked.trash = True
    window = make_window(qapp, state, shots)
    window.content.grid.select_paths([shots / "IMG_1.jpg", shots / "IMG_2.jpg", shots / "IMG_3.jpg", shots / "OTHER.jpg"])
    window.panorama.merge_selection()
    wait_until(qapp, lambda: not window.content.catalog.loading)
    assert asked.questions[0][1].startswith("Move the 3 single photos to the Trash?")
    assert (shots / "OTHER.jpg").exists() and names(window) == ["IMG_1-Pano.jpg", "OTHER.jpg"]


def test_the_panorama_gets_the_first_photos_sliders(qapp, state, shots, asked):
    save_edits(shots / "IMG_1.jpg", EditSettings(exposure=0.5, contrast=15))
    window = make_window(qapp, state, shots)
    window.content.grid.select_paths(three(shots))
    window.panorama.merge_selection()
    edits = load_edits(shots / "IMG_1-Pano.jpg")
    assert edits.exposure == 0.5 and edits.contrast == 15
    assert edits == panofile.look(EditSettings(exposure=0.5, contrast=15))


def test_closing_the_window_adds_nothing_and_asks_nothing(qapp, state, shots, asked, fake_trash):
    asked.create = False
    window = make_window(qapp, state, shots)
    window.content.grid.select_paths(three(shots))
    window.panorama.merge_selection()
    assert asked.questions == [] and fake_trash.moved == []
    assert names(window) == ["IMG_1.jpg", "IMG_2.jpg", "IMG_3.jpg", "OTHER.jpg"]
    assert state.selection == three(shots)


def test_one_shot_selected_twice_is_no_panorama(qapp, state, shots, asked):
    shutil.copy(shots / "IMG_1.jpg", shots / "IMG_1.ARW")  # only its name matters here
    window = MainWindow(state)
    state.set_selection([shots / "IMG_1.ARW", shots / "IMG_1.jpg"])
    window.panorama.merge_selection()
    assert asked.told and asked.told[0][0] == "A panorama needs at least two photos."


def test_the_question_is_a_message_box_with_keep_as_default_and_escape(qapp, state, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    window = MainWindow(state)
    seen = {}

    def fake_exec(self):
        seen["default"] = self.defaultButton().text()
        seen["escape"] = self.escapeButton().text()
        seen["buttons"] = sorted(b.text() for b in self.buttons())
        seen["text"] = self.text()
        if seen.get("press"):
            next(b for b in self.buttons() if b.text() == seen["press"]).click()
        return 0

    monkeypatch.setattr(QMessageBox, "exec", fake_exec)
    assert window.panorama._ask_trash("The panorama X-Pano.jpg was added.", "info") is False
    assert seen == {"default": "Keep the photos", "escape": "Keep the photos",
                    "buttons": ["Keep the photos", "Move to Trash"], "text": "The panorama X-Pano.jpg was added."}
    seen["press"] = "Move to Trash"
    assert window.panorama._ask_trash("text", "info") is True
    seen["press"] = "Keep the photos"
    assert window.panorama._ask_trash("text", "info") is False
