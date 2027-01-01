import os
import sys

import numpy as np
import pytest
from PIL import Image

from conftest import wait_until
from fotothiki.core import sidecar
from fotothiki.core.crop import CropSettings
from fotothiki.core.decode import load_source
from fotothiki.core.develop import EditSettings
from fotothiki.core.grade import Grade
from fotothiki.editing import EditSession


def photos(tmp_path, n=3):
    out = []
    for i in range(n):
        p = tmp_path / f"p{i}.jpg"
        Image.new("RGB", (60, 40), (80, 80, 80)).save(p)
        out.append(p)
    return out


def test_update_emits_then_saves_after_debounce(qapp, tmp_path):
    a, _, _ = photos(tmp_path)
    s = EditSession()
    s.set_photo(a)
    seen, saved = [], []
    s.settingsChanged.connect(seen.append)
    s.editsSaved.connect(saved.append)
    s.update(exposure=0.5)
    s.update(shadows=30)
    assert seen[-1] == EditSettings(exposure=0.5, shadows=30)
    assert not sidecar.sidecar_path(a).exists()
    wait_until(qapp, lambda: sidecar.sidecar_path(a).exists())
    assert saved == [a] and sidecar.load_edits(a) == seen[-1]


def test_photo_switch_flushes(qapp, tmp_path):
    a, b, _ = photos(tmp_path)
    s = EditSession()
    s.set_photo(a)
    s.update(contrast=20)
    s.set_photo(b)
    assert sidecar.load_edits(a).contrast == 20
    assert s.settings == EditSettings()
    s.set_photo(a)
    assert s.settings.contrast == 20


def test_reset_removes_sidecar(qapp, tmp_path):
    a, _, _ = photos(tmp_path)
    s = EditSession()
    s.set_photo(a)
    s.update(contrast=20)
    s.flush()
    s.reset()
    s.flush()
    assert not (tmp_path / ".fotothiki").exists()


def test_copy_paste_to_several(qapp, tmp_path):
    a, b, c = photos(tmp_path)
    s = EditSession()
    assert not s.can_paste()
    s.set_photo(a)
    s.update(exposure=1.0, blacks=-10)
    s.copy()
    assert s.can_paste()
    saved = []
    s.editsSaved.connect(saved.append)
    s.paste([b, c, a])
    want = EditSettings(exposure=1.0, blacks=-10)
    assert sidecar.load_edits(b) == want and sidecar.load_edits(c) == want
    assert set(saved) == {a, b, c}
    s.copy(b)  # from a path's sidecar
    assert s.can_paste()


def test_auto_uses_source(qapp, tmp_path):
    a, _, _ = photos(tmp_path)
    from fotothiki.core.decode import load_source
    s = EditSession()
    s.set_photo(a)
    s.set_source(a, load_source(a))
    s.auto()
    assert s.settings.exposure > 0


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="cannot make a folder read-only")
def test_read_only_folder_reports_once_and_keeps_edits(qapp, tmp_path):
    folder = tmp_path / "ro"
    folder.mkdir()
    a = photos(folder, 1)[0]
    folder.chmod(0o555)
    try:
        s = EditSession()
        s.set_photo(a)
        msgs = []
        s.saveFailed.connect(msgs.append)
        s.update(contrast=10)
        s.flush()
        s.update(contrast=11)
        s.flush()
        assert len(msgs) == 1 and "read-only" in msgs[0]
        assert s.settings.contrast == 11
    finally:
        folder.chmod(0o755)


# ---- crop ---------------------------------------------------------------------------------
def cropped_session(tmp_path, size=(4000, 6000)):
    import numpy as np
    from fotothiki.core.decode import Source
    a, b, _ = photos(tmp_path)
    s = EditSession()
    s.set_photo(a)
    s.set_source(a, Source(np.zeros((size[1] // 100, size[0] // 100, 3), dtype=np.uint16), False, size))
    return s, a, b


def test_reset_keeps_the_crop_and_reset_crop_keeps_the_sliders(qapp, tmp_path):
    s, a, _ = cropped_session(tmp_path)
    s.set_crop_aspect("ig-portrait")
    s.update(contrast=20)
    crop = s.crop
    s.reset()
    assert s.crop == crop and s.settings.contrast == 0
    s.update(contrast=20)
    s.reset_crop()
    assert s.crop.is_default() and s.settings.contrast == 20


def test_auto_keeps_the_crop(qapp, tmp_path):
    s, a, _ = cropped_session(tmp_path)
    s.set_crop_aspect("ig-square")
    crop = s.crop
    s.auto()
    assert s.crop == crop


def test_paste_takes_the_sliders_but_keeps_each_photos_crop(qapp, tmp_path):
    s, a, b = cropped_session(tmp_path)
    s.set_crop_aspect("ig-square")
    s.update(exposure=0.5)
    s.copy()
    s.set_photo(b)
    s.update(crop=CropSettings(w=0.5, h=0.5, aspect="free"))
    s.set_photo(a)
    own = s.crop
    s.paste([a, b])
    assert s.crop == own and s.settings.exposure == 0.5
    saved_b = sidecar.load_edits(b)
    assert saved_b.exposure == 0.5 and saved_b.crop == CropSettings(w=0.5, h=0.5, aspect="free")


def test_swap_leaves_free_and_locked(qapp, tmp_path):
    s, _, _ = cropped_session(tmp_path)
    s.set_crop_aspect("ig-portrait")
    s.swap_crop_orientation()
    assert s.crop.aspect == "free" and s.crop_locked


def test_unlocking_a_platform_shape_makes_it_free(qapp, tmp_path):
    s, _, _ = cropped_session(tmp_path)
    s.set_crop_aspect("ig-portrait")
    s.set_crop_locked(False)
    assert s.crop.aspect == "free" and not s.crop_locked


def test_crop_survives_the_sidecar(qapp, tmp_path):
    s, a, _ = cropped_session(tmp_path)
    s.set_crop_aspect("ig-portrait")
    s.set_crop_angle(3.5)
    s.rotate(1)
    s.flip(False)
    crop = s.crop
    s.flush()
    assert sidecar.load_edits(a).crop == crop


# ---- spots ---------------------------------------------------------------------------------
def spot_session(tmp_path, n=2):
    import numpy as np

    from fotothiki.core.decode import load_source

    paths = []
    for i in range(n):
        p = tmp_path / f"s{i}.jpg"
        noise = np.random.default_rng(i).integers(90, 170, (240, 320, 3), dtype=np.uint8)
        Image.fromarray(noise).save(p, quality=95)
        paths.append(p)
    s = EditSession()
    s.set_photo(paths[0])
    s.set_source(paths[0], load_source(paths[0]))
    return s, paths


def test_a_new_spot_gets_what_its_tool_needs(qapp, tmp_path):
    from fotothiki.core import retouch

    s, _paths = spot_session(tmp_path)
    assert s.brush_tool == retouch.HEAL and s.spots == ()
    assert s.add_spot([(0.5, 0.5)]) == 0 and s.selected_spot == 0
    heal = s.spots[0]
    assert heal.tool == retouch.HEAL and heal.source is not None and heal.fill is None
    assert heal.size == s.brush_size and heal.feather == s.brush_feather / 100

    s.set_brush_tool(retouch.REMOVE)
    assert s.selected_spot is None  # a spot of another tool is let go, not changed
    assert s.add_spot([(0.3, 0.3), (0.4, 0.35)]) == 1
    remove = s.spots[1]
    assert remove.tool == retouch.REMOVE and remove.fill is not None and remove.source is None
    s.set_brush_tool(retouch.CLONE)
    s.set_brush_feather(0)
    assert s.add_spot([(0.7, 0.7)]) == 2 and s.spots[2].feather == 0.0 and s.spots[2].source is not None
    assert s.add_spot([]) is None and len(s.spots) == 3


def test_no_spot_before_the_photo_is_decoded_and_not_more_than_the_limit(qapp, tmp_path):
    from fotothiki.core import retouch

    s, paths = spot_session(tmp_path)
    s.set_photo(paths[1])  # its pixels have not arrived yet
    assert s.add_spot([(0.5, 0.5)]) is None and s.spots == ()
    s.set_photo(paths[0])
    assert s.add_spot([(0.5, 0.5)]) is None  # the decode is asked for again on every switch
    s2, _ = spot_session(tmp_path)
    s2.set_brush_tool(retouch.CLONE)
    s2.set_brush_size(1)
    for i in range(retouch.MAX_SPOTS):
        assert s2.add_spot([(0.1 + 0.8 * i / retouch.MAX_SPOTS, 0.5)]) == i
    assert s2.add_spot([(0.5, 0.2)]) is None and len(s2.spots) == retouch.MAX_SPOTS


def test_the_controls_follow_the_selected_spot_and_change_it(qapp, tmp_path):
    from fotothiki.core import retouch

    s, _paths = spot_session(tmp_path)
    s.set_brush_size(20)
    s.set_brush_feather(80)
    s.add_spot([(0.3, 0.5)])
    s.set_brush_tool(retouch.REMOVE)
    s.set_brush_size(50)
    s.add_spot([(0.7, 0.5)])
    heal, remove = s.spots
    assert (heal.size, remove.size) == (20, 50)

    s.select_spot(0)
    assert (s.brush_tool, s.brush_size, s.brush_feather) == (retouch.HEAL, 20, 80)
    s.set_brush_size(30)
    s.set_brush_feather(10)
    assert s.spots[0].size == 30 and s.spots[0].feather == 0.1 and s.spots[1] == remove
    assert s.spots[0].source == heal.source  # a chosen source is kept

    s.select_spot(1)
    assert (s.brush_tool, s.brush_size, s.brush_feather) == (retouch.REMOVE, 50, 10)
    s.set_brush_size(60)
    assert s.spots[1].size == 60 and s.spots[1].fill != remove.fill  # a new outline is filled again
    s.set_brush_feather(90)
    assert s.spots[1].feather == remove.feather  # Remove has no feather
    s.select_spot(7)
    assert s.selected_spot is None


def test_moving_refilling_and_deleting_spots(qapp, tmp_path):
    from fotothiki.core import retouch

    s, _paths = spot_session(tmp_path)
    s.set_brush_tool(retouch.REMOVE)
    s.add_spot([(0.5, 0.5)])
    first = s.spots[0]
    s.refill_spot()
    again = s.spots[0]
    assert again.fill.seed == first.fill.seed + 1 and again.points == first.points

    s.move_spot(0, again, 0.1, 0.0, final=False)  # while dragging the old fill travels along
    assert s.spots[0].points[0] == pytest.approx((0.6, 0.5)) and s.spots[0].fill.data == again.fill.data
    s.move_spot(0, again, 0.2, 0.0)               # let go: filled for the new place, same try
    assert s.spots[0].points[0] == pytest.approx((0.7, 0.5)) and s.spots[0].fill.seed == again.fill.seed
    assert s.spots[0].fill.x0 != again.fill.x0

    s.set_brush_tool(retouch.HEAL)
    s.add_spot([(0.2, 0.2)])
    s.set_spot_source(1, (0.3, 0.1))
    assert s.spots[1].source == (0.3, 0.1)
    s.set_spot_source(0, (0.3, 0.1))  # a Remove spot has no source
    assert s.spots[0].source is None
    s.refill_spot()                   # nor has a Heal spot a fill
    assert s.spots[1].fill is None

    s.delete_spot()
    assert len(s.spots) == 1 and s.spots[0].tool == retouch.REMOVE and s.selected_spot is None
    s.delete_spot()  # nothing selected
    assert len(s.spots) == 1
    s.update(exposure=0.4)
    s.reset_spots()
    assert s.spots == () and s.settings.exposure == 0.4


def test_spots_stay_with_their_photo(qapp, tmp_path):
    s, (a, b) = spot_session(tmp_path)
    s.add_spot([(0.5, 0.5)])
    s.update(exposure=0.5)
    spots = s.spots
    s.reset()  # the sliders only
    assert s.spots == spots and s.settings.exposure == 0.0
    s.update(exposure=0.5)
    s.copy()
    s.paste([a, b])
    assert s.spots == spots
    saved_b = sidecar.load_edits(b)
    assert saved_b.exposure == 0.5 and saved_b.spots == ()  # a spot made for one photo is not pasted on another
    assert sidecar.load_edits(a).spots == spots
    s.set_photo(b)
    assert s.spots == () and s.selected_spot is None
    s.set_photo(a)
    assert s.spots == spots  # read back from beside the photo


def test_lens_set_reset_paste_and_undo_path(qapp, tmp_path):
    from fotothiki.core.lens import LensSettings

    a, b, _ = photos(tmp_path)
    s = EditSession()
    s.set_photo(a)
    seen = []
    s.settingsChanged.connect(seen.append)
    on = LensSettings(on=True, amount=80, trim=False)
    s.set_lens(on)
    assert s.settings.lens == on and seen[-1].lens == on
    s.update(contrast=20)
    s.reset()  # the Light sliders and the lens correction
    assert s.settings.lens_is_default() and s.settings.contrast == 0
    s.set_lens(on)
    s.reset_effects()
    assert s.settings.lens == on
    s.flush()
    assert sidecar.load_edits(a).lens == on
    s.copy()
    s.paste([b])
    assert sidecar.load_edits(b).lens == on


def test_session_works_on_the_corrected_source(qapp, tmp_path):
    import numpy as np
    from fotothiki.core.decode import Source
    from fotothiki.core.lens import LensSettings

    a, _, _ = photos(tmp_path)
    s = EditSession(persist=False)
    s.set_photo(a)
    lin = np.zeros((80, 120, 3), np.uint16)
    lin[:, :4] = 60000  # a bright stripe at the left edge, which the trimmed correction pushes out
    src = Source(linear=lin, scene_referred=False, full_size=(120, 80))
    s.set_source(a, src)
    assert s.corrected_source() is src  # no correction: the raw source itself
    s.set_lens(LensSettings(on=True))
    fixed = s.corrected_source()
    assert fixed is not src and fixed.linear.shape == lin.shape
    assert s.corrected_source() is fixed  # cached
    s.set_lens(LensSettings(on=True, amount=50))
    assert s.corrected_source() is not fixed
    assert s.auto_straighten() is not None  # measures the corrected picture without trouble


def test_an_edit_that_arrives_while_the_photo_is_open_is_kept(qapp, tmp_path):
    """A sync installs another device's crop while the photo is open: the open editor takes it, and a later change
    here is saved on top of it, not over it (#25)."""
    a, _, _ = photos(tmp_path)
    sidecar.save_edits(a, EditSettings(exposure=0.3))
    s = EditSession()
    s.set_photo(a)
    seen = []
    s.settingsChanged.connect(seen.append)
    crop = CropSettings(turns=1)
    sidecar.save_edits(a, EditSettings(exposure=0.3, crop=crop))  # what the sync brought
    s.reload()  # the window says the files changed
    assert s.settings == EditSettings(exposure=0.3, crop=crop) and seen[-1] == s.settings
    s.update(shadows=20)
    s.flush()
    assert sidecar.load_edits(a) == EditSettings(exposure=0.3, shadows=20, crop=crop)


def test_unsaved_changes_are_combined_with_an_edit_that_arrived(qapp, tmp_path):
    """The change here is not saved yet when the incoming one lands, and nobody said so: the save keeps both;
    a setting changed on both sides keeps this computer's value."""
    a, _, _ = photos(tmp_path)
    sidecar.save_edits(a, EditSettings(exposure=0.3, contrast=10))
    s = EditSession()
    s.set_photo(a)
    s.update(exposure=1.0)
    crop = CropSettings(turns=2)
    sidecar.save_edits(a, EditSettings(exposure=-1.0, contrast=10, crop=crop))
    s.flush()
    assert sidecar.load_edits(a) == EditSettings(exposure=1.0, contrast=10, crop=crop)
    assert s.settings == sidecar.load_edits(a)


def test_a_settings_file_that_cannot_be_read_is_not_merged_from(qapp, tmp_path):
    a, _, _ = photos(tmp_path)
    sidecar.save_edits(a, EditSettings(exposure=0.3))
    s = EditSession()
    s.set_photo(a)
    sidecar.sidecar_path(a).write_text("{ damaged", encoding="utf-8")
    s.reload()
    assert s.settings == EditSettings(exposure=0.3)  # nothing taken from it


# ---- white balance ----------------------------------------------------------------------------
FILM = dict(curve=((0, 12), (255, 250)), sat=(0, 5, 0, 0, 0, -20, 0, 0), shadow_hue=40, shadow_sat=10)


def test_white_balance_keeps_the_rest_of_the_grade_and_resets(qapp, tmp_path):
    a, b, _ = photos(tmp_path)
    preset = EditSettings(preset="Film", grade=Grade(temp=20, **FILM))
    sidecar.save_edits(a, preset)
    s = EditSession()
    s.set_photo(a)
    s.set_white_balance(tint=-7)
    assert s.settings == EditSettings(preset="Film", grade=Grade(temp=20, tint=-7, **FILM))
    s.set_white_balance(temp=500)
    assert s.settings.grade.temp == 300  # clamped like a loaded file
    s.flush()
    assert sidecar.load_edits(a) == s.settings
    s.copy()
    s.paste([b])
    assert sidecar.load_edits(b) == s.settings
    s.set_white_balance(temp=0, tint=0)  # As shot
    assert s.settings == EditSettings(preset="Film", grade=Grade(**FILM))
    s.set_white_balance(temp=5)
    s.reset()
    s.flush()
    assert s.settings == EditSettings() and not sidecar.sidecar_path(a).exists()
    with pytest.raises(TypeError):
        s.set_white_balance(gray=True)


def test_auto_leaves_the_white_balance(qapp, tmp_path):
    a, _, _ = photos(tmp_path)
    s = EditSession(persist=False)
    s.set_photo(a)
    s.set_white_balance(temp=30, tint=4)
    s.auto(load_source(a))
    assert (s.settings.grade.temp, s.settings.grade.tint) == (30, 4) and not s.settings.tone_is_default()


def test_picking_ends_with_a_pick_or_another_photo_and_goes_on_after_a_refusal(qapp, tmp_path):
    a, b, _ = photos(tmp_path)
    s = EditSession(persist=False)
    s.set_picking(True)
    assert not s.picking  # nothing to pick from
    s.set_photo(a)
    s.set_source(a, load_source(a))
    seen, refused = [], []
    s.pickingChanged.connect(seen.append)
    s.pickRefused.connect(refused.append)
    s.set_picking(True)
    assert not s.pick_neutral(np.zeros((5, 5, 3), np.uint16))
    assert s.picking and "dark" in refused[0] and s.settings == EditSettings()
    assert s.pick_neutral(np.full((5, 5, 3), (9000, 9000, 12000), np.uint16))
    assert not s.picking and s.settings.grade.temp > 0
    s.set_picking(True)
    s.set_photo(b)
    assert seen == [True, False, True, False] and s.settings == EditSettings()


def test_an_unsaved_white_balance_is_combined_with_a_grade_that_arrived(qapp, tmp_path):
    a, _, _ = photos(tmp_path)
    s = EditSession()
    s.set_photo(a)
    s.set_white_balance(temp=15)
    sidecar.save_edits(a, EditSettings(preset="Film", grade=Grade(tint=3, **FILM)))
    s.flush()
    assert sidecar.load_edits(a) == EditSettings(preset="Film", grade=Grade(temp=15, tint=3, **FILM))
