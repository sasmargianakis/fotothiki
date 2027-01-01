"""Use lens profile: reading the camera's data, the maths on made-up pictures, and every place that draws a photo."""

import json
from dataclasses import replace

import numpy as np
import pytest
from lens_support import FRINGES, LIGHT, LINES, arw, from_lensfun, profile, tags
from PIL import Image

from fotothiki.core import export, lens, lensprofile, preview, sidecar, thumbnails
from fotothiki.core.decode import load_source
from fotothiki.core.develop import EditSettings
from fotothiki.core.lens import LensSettings
from fotothiki.core.lensprofile import LensProfile
from fotothiki.editing import EditSession

PROFILE = profile()
ON = LensSettings(profile=PROFILE)
W, H = 480, 320


# ---- reading ------------------------------------------------------------------------------------
def test_reads_a_sony_file(tmp_path):
    got = lensprofile.read(arw(tmp_path / "a.ARW"))
    assert got == PROFILE and got.lens == "Test 9mm F2" and not got.preview_straight
    assert len(got.radii) == 11 and len(got.light_radii) == 16  # the light has a count of its own
    assert got.radii[0] == 0.05 and got.lines[0] == pytest.approx(1 + 1100 / 2**14)
    assert got.red[3] == pytest.approx(1 + 1200 / 2**21) and got.blue[3] == pytest.approx(1 - 1500 / 2**21)
    assert got.light[0] == 1.0 and got.light[-1] == pytest.approx(2 ** (2 ** (9000 / 2**13 - 1) - 0.5))


@pytest.mark.parametrize("value,straight", [(0, False), (1, True), (17, True), (255, False)])
def test_knows_whether_the_camera_straightened_its_preview(value, straight):
    assert profile(corrected=value).preview_straight is straight


def test_a_camera_without_a_lens_name_shows_its_own(tmp_path):
    assert lensprofile.read(arw(tmp_path / "a.arw", lens="----")).lens == "SONY DSC-TEST"


@pytest.mark.parametrize("bad", [
    {"lines": (0,) * 12, "fringes": (22, *(0,) * 22), "light": (11, *(0,) * 16)},  # as an A6000 without a known lens
    {"lines": (11, *(0,) * 11), "fringes": (22, *(0,) * 22), "light": (16, *(0,) * 16)},
    {"lines": (12, *LINES[1:])},                  # says more values than there are
    {"lines": (-1, *LINES[1:])},
    {"lines": (1, *LINES[1:])},
    {"fringes": (20, *FRINGES[1:])},              # not two halves for these lines
    {"fringes": FRINGES[:12]},
    {"light": (5000, *LIGHT[1:])},
    {"lines": (11, *(32000, -32000) * 5, 0)},     # folds over itself
    {"lines": (11, *(-16384,) * 11)},
    {"light": (16, *(32767,) * 16)},
    {"lines": (11,)},
])
def test_damaged_or_empty_data_is_no_profile(tmp_path, bad):
    assert lensprofile.read(arw(tmp_path / "a.arw", tags(**bad))) is None


@pytest.mark.parametrize("tag", [0x7032, 0x7035, 0x7037])
def test_a_missing_or_strange_tag_is_no_profile(tmp_path, tag):
    sub = tags()
    text = {**sub, tag: ("s", "not numbers at all")}
    unsigned = {**sub, tag: ("H", tuple(v & 0xFFFF for v in (*sub[tag][1][:-1], -900)))}
    del sub[tag]
    for i, data in enumerate((sub, text, unsigned)):
        got = lensprofile.read(arw(tmp_path / f"{i}.arw", data))
        assert got is None


def test_a_file_cut_off_anywhere_is_no_profile_or_the_whole_one(tmp_path):
    whole = arw(tmp_path / "a.arw").read_bytes()
    cut = tmp_path / "cut.arw"
    for length in range(0, len(whole)):
        cut.write_bytes(whole[:length])
        got = lensprofile.read(cut)
        assert got is None or replace(got, lens="") == replace(PROFILE, lens="")
    rng = np.random.default_rng(1)
    for _ in range(300):  # and with bytes changed, whatever comes out can be drawn
        data = bytearray(whole)
        for at in rng.integers(0, len(data), 6):
            data[at] = int(rng.integers(0, 256))
        cut.write_bytes(data)
        got = lensprofile.read(cut)
        assert got is None or LensProfile.from_dict(got.to_dict()) == got


def test_only_sony_arw_files(tmp_path):
    assert lensprofile.read(arw(tmp_path / "a.arw", make="OTHER")) is None
    assert lensprofile.read(arw(tmp_path / "a.nef")) is None
    assert lensprofile.read(tmp_path / "missing.arw") is None and lensprofile.read(None) is None


# ---- the saved numbers ------------------------------------------------------------------------------
def test_the_numbers_come_back_from_json_exactly():
    s = replace(ON, fringes=False)
    again = LensSettings.from_dict(json.loads(json.dumps(s.to_dict())))
    assert again == s and again.to_dict() == s.to_dict()
    assert "lines" not in s.to_dict() and s.to_dict()["fringes"] is False


def test_nothing_new_is_saved_without_a_profile(tmp_path):
    assert LensSettings(on=True, amount=80).to_dict() == {"on": True, "amount": 80, "trim": True}
    assert list(EditSettings().to_dict()["lens"]) == ["on", "amount", "trim"]
    # ticks alone, without numbers, mean nothing
    assert LensSettings.from_dict({"lines": False, "corners": False}) == LensSettings()
    photo = tmp_path / "a.jpg"
    sidecar.save_edits(photo, EditSettings(contrast=5, lens=ON.with_profile(None)))
    assert "lens" not in json.loads(sidecar.sidecar_path(photo).read_text())["edits"]


@pytest.mark.parametrize("change", [
    {"radii": None}, {"lines": [1.0]}, {"red": "x"}, {"blue": [float("nan")] * 11}, {"light": [True] * 16},
    {"radii": list(reversed(PROFILE.radii))}, {"light": [100.0] * 16}, {"red": [1.2] * 11},
])
def test_unusable_saved_numbers_leave_the_photo_uncorrected(change):
    data = ON.to_dict()
    data["profile"].update(change)
    assert LensSettings.from_dict(data) == LensSettings()


def test_the_two_corrections_are_never_both_on():
    assert not ON.with_profile(PROFILE).on and not LensSettings(on=True).with_profile(PROFILE).on
    both = {**ON.to_dict(), "on": True}  # as the versions without profiles draw it
    assert LensSettings.from_dict(both) == LensSettings(on=True)


# ---- the maths ----------------------------------------------------------------------------------------
def _seen_through(p: LensProfile, scene, w=W, h=H):
    """The photo this lens makes of ``scene(x, y)`` (0..1, at places of the corrected, unzoomed picture)."""
    half = np.hypot(w, h) / 2
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float64)
    dx, dy = xx + 0.5 - w / 2, yy + 0.5 - h / 2
    rs = np.hypot(dx, dy) / half
    r = np.linspace(0, 1.5, 6000)
    out = np.empty((h, w, 3))
    for c, fringe in enumerate((p.red, None, p.blue)):
        k = lensprofile.smooth(p.radii, p.lines, r)
        if fringe is not None:
            k = k * lensprofile.smooth(p.radii, fringe, r)
        there = np.interp(rs, r * k, r) / np.maximum(rs, 1e-9)
        out[..., c] = scene(w / 2 + dx * there, h / 2 + dy * there)
    out /= lensprofile.smooth(p.light_radii, p.light, rs)[..., None]
    return (out * 50000).round().astype(np.uint16)


def _line(x, y):
    return 0.1 + 0.8 * np.exp(-((x - 70.0) / 2.0) ** 2)


def _centres(photo, c):
    v = photo[20:-20, :160, c].astype(np.float64)
    v = np.maximum(v - np.median(v, axis=1, keepdims=True) * 1.5, 0)
    return (v * np.arange(160)).sum(1) / v.sum(1)


BIG = profile(fringes=(22, *(20000,) * 11, *(-20000,) * 11))  # fringes of a few pixels on this small picture


def test_the_three_corrections_undo_what_the_lens_did():
    photo = _seen_through(BIG, _line)
    bent = _centres(photo, 1)
    assert np.ptp(bent) > 3 and np.abs(_centres(photo, 0) - _centres(photo, 2)).max() > 1.5
    done = lens.correct(photo, LensSettings(profile=BIG), None)
    assert done.shape == photo.shape and done.dtype == np.uint16
    assert np.ptp(_centres(done, 1)) < 0.4
    assert np.abs(_centres(done, 0) - _centres(done, 2)).max() < 0.25
    flat = _seen_through(BIG, lambda x, y: np.full_like(x, 0.5))
    assert flat[2, 2, 1] < 0.8 * flat[H // 2, W // 2, 1]
    flat = lens.correct(flat, LensSettings(profile=BIG), None)
    assert abs(flat.astype(int) - 25000).max() < 120  # even, right into the corners: no empty edge in any channel


def test_each_tick_does_only_its_own_part():
    photo = _seen_through(BIG, _line)
    only = {name: lens.correct(photo, replace(LensSettings(profile=BIG), **{k: k == name for k in
                                                                            ("lines", "fringes", "corners")}), None)
            for name in ("lines", "fringes", "corners")}
    apart = {name: np.abs(_centres(p, 0) - _centres(p, 2)).max() for name, p in only.items()}
    bend = {name: np.ptp(_centres(p, 1)) for name, p in only.items()}
    assert bend["lines"] < 0.4 and bend["fringes"] > 3 and bend["corners"] > 3
    assert apart["fringes"] < 0.25 and apart["lines"] > 1.5 and apart["corners"] > 1.5
    corner = {name: p[3, 3, 1] / photo[3, 3, 1] for name, p in only.items()}
    assert corner["corners"] > 1.2 and corner["fringes"] < 1.05
    none = LensSettings(profile=BIG, lines=False, fringes=False, corners=False)
    assert not none.active() and lens.correct(photo, none, None) is photo


def test_white_stays_white():
    white = np.full((H, W, 3), 65535, np.uint16)
    assert lens.correct(white, ON, None).min() == 65535


@pytest.mark.parametrize("size", [(481, 319), (320, 480), (37, 23), (9, 200)])
def test_odd_sizes_are_covered(size):
    w, h = size
    out = lens.correct(np.full((h, w, 3), 20000, np.uint16), replace(ON, corners=False), None)
    assert out.shape == (h, w, 3) and out.min() >= 19990 and out.max() <= 20010


def test_bands_and_threads_do_not_change_the_picture(monkeypatch):
    photo = np.random.default_rng(0).integers(0, 65535, (H, W, 3), dtype=np.uint16)
    many = lens.correct(photo, ON, None)
    monkeypatch.setattr(lens, "_BAND_CELLS", 1000)
    monkeypatch.setattr(lens, "_WORKERS", 1)
    assert np.abs(lens.correct(photo, ON, None).astype(int) - many).max() <= 1


@pytest.mark.parametrize("settings", [ON, replace(ON, lines=False)])
def test_points_go_there_and_back(settings):
    for x, y in [(3.0, 5.0), (240.0, 160.0), (470.0, 20.0), (100.0, 300.0)]:
        sx, sy = lens.to_source(x, y, (W, H), settings, None)
        assert -0.01 <= sx <= W + 0.01 and -0.01 <= sy <= H + 0.01
        assert lens.from_source(sx, sy, (W, H), settings, None) == pytest.approx((x, y), abs=0.01)
    far = lens.to_source(3.0, 5.0, (W, H), settings, None)
    assert bool(np.hypot(far[0] - 3.0, far[1] - 5.0) > 2) == settings.lines


def test_a_point_is_where_the_pixels_went():
    x, y = 60.0, 40.0
    sx, sy = lens.to_source(x, y, (W, H), ON, None)
    yy, xx = np.mgrid[0:H, 0:W]
    dot = 0.8 * np.exp(-(((xx + 0.5 - sx) / 3) ** 2 + ((yy + 0.5 - sy) / 3) ** 2))
    done = lens.correct((np.dstack([dot] * 3) * 50000).astype(np.uint16), replace(ON, corners=False), None)[..., 1]
    done = done.astype(np.float64)
    assert (done * (xx + 0.5)).sum() / done.sum() == pytest.approx(x, abs=0.2)
    assert (done * (yy + 0.5)).sum() / done.sum() == pytest.approx(y, abs=0.2)


def test_faces_stay_where_a_straightened_preview_had_them():
    assert ON.moves_faces() and LensSettings(on=True).moves_faces()
    straight = LensSettings(profile=profile(corrected=17))
    assert not straight.moves_faces() and replace(straight, lines=False).moves_faces()
    assert not LensSettings().moves_faces()


# ---- the same picture everywhere ------------------------------------------------------------------------
@pytest.fixture
def photo(tmp_path):
    """A photo with something to see in every corner. A PNG: the saved numbers are all that drawing needs."""
    yy, xx = np.mgrid[0:600, 0:900]
    rgb = np.dstack([128 + 100 * np.sin(xx / 40), 128 + 100 * np.sin(yy / 30), 128 + 100 * np.sin((xx + yy) / 50)])
    path = tmp_path / "a.png"
    Image.fromarray(rgb.astype(np.uint8)).save(path)
    return path


def _apart(a, b):
    a, b = (np.asarray(i.convert("RGB").resize((300, 200), Image.Resampling.BOX), dtype=int) for i in (a, b))
    return np.abs(a - b)[3:-3, 3:-3].mean()


@pytest.mark.parametrize("used", [PROFILE, from_lensfun()], ids=["file", "lensfun"])
def test_export_thumbnail_and_a_preview_without_the_file_agree(photo, used):
    edits = EditSettings(exposure=0.3, lens=LensSettings(profile=used))
    exported = export.render_photo(photo, edits)
    assert exported.size == (900, 600)
    plain = export.render_photo(photo, replace(edits, lens=LensSettings()))
    assert _apart(exported, plain) > 5
    assert _apart(exported, thumbnails.render_edited(photo, edits)) < 1
    stored = preview.read(preview.make(photo, 600))  # what a phone gets, with the numbers from the settings file
    assert _apart(exported, thumbnails.render_edited(photo.with_name("raw.png"), edits, source=stored)) < 1.5


def test_a_photo_without_the_tick_keeps_its_codes():
    assert sidecar.settings_token(EditSettings(contrast=10)) == sidecar.settings_token(
        EditSettings.from_dict({"contrast": 10, "lens": {"fringes": False}}))
    assert sidecar.settings_token(EditSettings(lens=ON)) != sidecar.settings_token(
        EditSettings(lens=replace(ON, corners=False))) != ""


# ---- the session: ticks, reset, copy and paste -------------------------------------------------------------
def test_tick_reset_and_paste_use_each_photos_own_numbers(qapp, tmp_path):
    a, b = arw(tmp_path / "a.arw"), arw(tmp_path / "b.arw", tags(lines=(11, *(-300,) * 11)), lens="Other")
    empty, jpg = arw(tmp_path / "c.arw", {}), tmp_path / "d.jpg"
    Image.new("RGB", (30, 20)).save(jpg)
    before = {p: p.read_bytes() for p in (a, b, empty, jpg)}
    s = EditSession()
    s.set_photo(a)
    assert s.lens_profile == PROFILE and s.settings.is_default()  # off until ticked
    s.set_lens(LensSettings(on=True))
    s.set_lens_profile(True)
    assert s.settings.lens == ON
    s.set_lens(replace(s.settings.lens, fringes=False))
    s.copy()
    s.paste([b, empty, jpg])
    own = sidecar.load_edits(b).lens
    assert own.profile == lensprofile.read(b) != PROFILE and own.lines and not own.fringes
    assert sidecar.load_edits(empty).is_default() and sidecar.load_edits(jpg).is_default()
    s.set_photo(b)
    assert s.settings.lens == own
    s.reset()
    s.flush()
    assert not sidecar.sidecar_path(b).exists()
    s.paste([b])  # the open photo too
    assert s.settings.lens == own
    s.set_photo(empty)
    s.set_lens_profile(True)
    assert s.lens_profile is None and s.settings.is_default()
    assert {p: p.read_bytes() for p in before} == before


def test_saved_numbers_serve_where_the_file_is_not_at_hand(qapp, tmp_path):
    away = tmp_path / "away.arw"
    sidecar.save_edits(away, EditSettings(lens=ON))
    s = EditSession()
    s.set_photo(away)
    assert s.lens_profile == PROFILE
    s.set_lens_profile(False)
    assert s.settings.is_default() and s.lens_profile == PROFILE  # it can be ticked again
    s.set_lens_profile(True)
    assert s.settings.lens == ON


def test_auto_and_spots_work_on_the_corrected_picture(qapp, photo):
    s = EditSession(persist=False)
    s.set_photo(photo)
    s.set_source(photo, load_source(photo))
    s.set_lens(ON)
    corrected = lens.correct(s.source.linear, ON, None)
    assert np.array_equal(s.corrected_source().linear, corrected)
    assert np.array_equal(s._lens_small(s.source), corrected)


def test_paste_keeps_the_numbers_out_of_with_look():
    assert EditSettings().with_look(EditSettings(lens=replace(ON, lines=False))).lens == LensSettings()


# ---- the panel ---------------------------------------------------------------------------------------------
def test_panel_states(qapp, tmp_path):
    from fotothiki.ui import edit_panel as ep

    s = EditSession(persist=False)
    panel = ep.EditPanel(s)
    parts = panel.profile_parts.values()

    def state():
        return panel.profile_check.isEnabled(), panel.profile_check.isChecked(), panel.profile_note.text()

    assert state() == (False, False, "") and panel._profile_box.isHidden()
    s.set_photo(arw(tmp_path / "a.arw"))
    assert state() == (True, False, ep.PROFILE_STORED) and panel.profile_name.text() == "Test 9mm F2"
    assert all(p.isChecked() and not p.isEnabled() for p in parts) and panel.lens_check.isEnabled()
    panel.profile_check.setChecked(True)
    assert s.settings.lens == ON and all(p.isEnabled() for p in parts)
    assert not panel.lens_check.isEnabled() and not panel.lens_amount.isEnabled() and not panel.lens_trim.isEnabled()
    panel.profile_parts["corners"].setChecked(False)
    assert s.settings.lens == replace(ON, corners=False)
    panel.reset_button.click()
    assert s.settings.is_default() and not panel.profile_check.isChecked()
    panel.lens_check.setChecked(True)
    assert not panel.profile_check.isEnabled() and s.settings.lens == LensSettings(on=True)
    s.set_photo(arw(tmp_path / "none.arw", {}))  # what Lensfun says then: test_lensfun.py
    assert state() == (False, False, "") and panel._profile_box.isHidden()
    s.set_photo(tmp_path / "x.jpg")
    assert state() == (False, False, ep.PROFILE_NOT_RAW)
    panel.deleteLater()
