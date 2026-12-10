"""The Effects rail button, the Effects panel and what it does to the edit session."""

from __future__ import annotations

from conftest import wait_until
from fotothiki.core.develop import EditSettings
from fotothiki.editing import EditSession
from PySide6.QtWidgets import QLabel

from fotothiki.ui.edit_panel import EditPanel
from fotothiki.ui.effects_panel import EffectsPanel
from fotothiki.ui.main_window import MainWindow


def _shown(widget, window) -> bool:
    return widget.isVisibleTo(window)


def _window_with_photo(qapp, state, tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "p.jpg").touch()
    window = MainWindow(state)
    state.add_root(root)
    state.open_folder(root)
    wait_until(qapp, lambda: not window.content.catalog.loading)
    return window, root / "p.jpg"


def test_effects_button_swaps_with_the_edit_panel(qapp, state, tmp_path):
    window, photo = _window_with_photo(qapp, state, tmp_path)
    window.show()
    state.open_photo(photo)
    state.set_edit_panel_open(True)
    assert _shown(window.edit_panel, window) and not _shown(window.effects_panel, window)
    effects = window.right_rail.button("effects")
    effects.click()
    assert state.side_panel == "effects" and effects.isChecked()
    assert _shown(window.effects_panel, window) and not _shown(window.edit_panel, window)
    assert not window.right_rail.button("edit").isChecked()
    effects.click()  # a second click closes it
    assert not state.edit_panel_open and not _shown(window.effects_panel, window)
    window.right_rail.button("edit").click()
    assert state.side_panel == "edit" and _shown(window.edit_panel, window)


def test_effects_button_leaves_crop_and_opens_from_the_grid(qapp, state, tmp_path):
    window, photo = _window_with_photo(qapp, state, tmp_path)
    window.show()
    window.right_rail.button("effects").click()
    assert state.view_mode == "single" and state.current_photo == photo
    assert _shown(window.effects_panel, window)
    window.right_rail.button("crop").click()
    assert state.crop_mode and not _shown(window.effects_panel, window)
    window.right_rail.button("effects").click()
    assert not state.crop_mode and _shown(window.effects_panel, window)


def test_sliders_change_the_session_and_reset_puts_them_back(qapp, tmp_path):
    photo = tmp_path / "p.jpg"
    photo.touch()
    session = EditSession(persist=False)
    session.set_photo(photo)
    session.update(exposure=0.5)
    panel = EffectsPanel(session)
    assert not panel.reset_button.isEnabled()
    panel.row("vignette").slider.setValue(-40)
    panel.row("grain").slider.setValue(25)
    assert (session.settings.vignette, session.settings.grain) == (-40, 25)
    assert panel.row("vignette").value.text() == "-40" and panel.row("grain").value.text() == "25"
    assert panel.reset_button.isEnabled()
    panel.reset_button.click()
    assert session.settings.effects_is_default() and session.settings.exposure == 0.5
    assert panel.row("vignette").slider.value() == 0


def test_edit_reset_and_auto_leave_the_effects_alone(qapp, tmp_path):
    photo = tmp_path / "p.jpg"
    photo.touch()
    session = EditSession(persist=False)
    session.set_photo(photo)
    session.update(contrast=30, texture=20)
    session.reset()
    assert session.settings == EditSettings(texture=20)


def test_paste_carries_the_effects(qapp, tmp_path):
    a, b = tmp_path / "a.jpg", tmp_path / "b.jpg"
    a.touch()
    b.touch()
    session = EditSession(persist=False)
    session.set_photo(a)
    session.update(contrast=10, dehaze=35)
    session.copy()
    session.set_photo(b)
    session.paste([b])
    assert (session.settings.contrast, session.settings.dehaze) == (10, 35)


def _lens_panel(tmp_path):
    photo = tmp_path / "p.jpg"
    photo.touch()
    session = EditSession(persist=False)
    session.set_photo(photo)
    return session, EditPanel(session)


def test_lens_controls_drive_the_session_and_follow_the_checkbox(qapp, tmp_path):
    from fotothiki.core.lens import LensSettings

    session, panel = _lens_panel(tmp_path)
    assert panel.lens_check.isEnabled() and not panel.lens_check.isChecked()
    assert not panel.lens_amount.isEnabled() and not panel.lens_trim.isEnabled()
    assert panel.lens_trim.isChecked() and panel.lens_amount.slider.value() == 100
    panel.lens_check.setChecked(True)
    assert session.settings.lens == LensSettings(on=True, amount=100, trim=True)
    assert panel.lens_amount.isEnabled() and panel.lens_trim.isEnabled()
    panel.lens_amount.slider.setValue(40)
    panel.lens_trim.setChecked(False)
    assert session.settings.lens == LensSettings(on=True, amount=40, trim=False)
    assert panel.lens_amount.value.text() == "40" and panel.reset_button.isEnabled()
    panel.reset_button.click()  # Light and lens both
    assert session.settings.lens_is_default() and panel.lens_amount.slider.value() == 100
    assert not panel.lens_check.isChecked() and not panel.lens_amount.isEnabled()
    session.set_photo(None)
    assert not panel.lens_check.isEnabled()


def test_edit_panel_sections_fold_and_scroll(qapp, tmp_path):
    _session, panel = _lens_panel(tmp_path)
    panel.resize(theme_width(), 400)
    panel.show()
    try:
        for name in ("light", "details", "lens"):
            assert panel.section_open(name)
            panel.set_section_open(name, False)
            assert not panel.section_open(name)
        for name in ("light", "details", "lens"):
            panel.set_section_open(name, True)
        bar = panel._scroll.verticalScrollBar()
        assert bar.maximum() > 0  # too tall for 400 px: the body scrolls
        assert not panel._scroll.horizontalScrollBar().isVisible()
    finally:
        panel.close()  # a shown top-level panel left open would catch later tests' mouse moves
        panel.deleteLater()


def theme_width():
    from fotothiki import theme

    return theme.EDIT_PANEL_W


def test_image_details_show_exif_and_the_decoded_size(qapp, tmp_path):
    from PIL import Image
    from fotothiki.core.decode import Source
    import numpy as np

    photo = tmp_path / "g.jpg"
    exif = Image.Exif()
    exif[0x010F], exif[0x0110] = "GoPro", "HERO11 Black"
    sub = exif.get_ifd(0x8769)
    sub[0x829D], sub[0x829A], sub[0x8827] = 2.5, 1 / 480, 100
    sub[0xA405] = 16
    Image.new("RGB", (60, 40), (90, 90, 90)).save(photo, exif=exif)
    session = EditSession(persist=False)
    panel = EditPanel(session)
    assert panel._no_photo.isVisibleTo(panel)
    session.set_photo(photo)
    assert not panel._no_photo.isVisibleTo(panel)
    texts = [w.text() for w in panel._content.findChildren(QLabel)]
    assert "f/2.5" in texts and "ISO 100" in texts and any("GoPro" in t for t in texts)
    session.set_source(photo, Source(linear=np.zeros((40, 60, 3), np.uint16), scene_referred=False,
                                     full_size=(5568, 4872)))
    texts = [w.text() for w in panel._content.findChildren(QLabel)]
    assert any("5568" in t for t in texts)
