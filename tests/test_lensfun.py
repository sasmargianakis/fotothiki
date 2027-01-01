"""Lens profiles from the Lensfun database: the index, which lens a photo gets, the maths against numbers recorded from
the Lensfun library, what is remembered, and the panel and its Choose lens dialog."""

import json
import re
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from lens_support import arw, profile, raw

from fotothiki.core import lens as lensmod
from fotothiki.core import lensfun, sidecar
from fotothiki.core.develop import EditSettings
from fotothiki.core.lens import LensSettings
from fotothiki.core.lensfun import FOUND, MANY, NONE, Shot, find
from fotothiki.core.lensprofile import LENSFUN, LensProfile
from fotothiki.editing import EditSession

REPO = Path(__file__).parents[1]
DATA = REPO / "src" / "fotothiki" / "data" / "lensfun"
CANON = Shot("Canon", "Canon EOS 5D Mark III", "EF24-70mm f/2.8L II USM", 30, 3.2)
NUMBERS = Shot("NIKON CORPORATION", "NIKON D750", "24.0-70.0 mm f/2.8", 24, 4, 24)


@pytest.fixture(autouse=True)
def _no_choices(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    monkeypatch.setenv("FOTOTHIKI_CONFIG_DIR", str(tmp_path / "config"))


def named(name):
    return next(lens for lens in lensfun._index().lenses if lens.name == name)


# ---- the index --------------------------------------------------------------------------------------------
def test_the_index_is_whole_and_says_where_it_comes_from():
    data = (DATA / "index.jsonl").read_bytes()
    assert b"\r" not in data  # lenses are found by byte position
    head = json.loads(data.split(b"\n", 1)[0])
    assert "CC-BY-SA-3.0" in head["license"] and "github.com/lensfun/lensfun" in head["about"]
    index = lensfun._index()
    assert len(index.lenses) == len(head["lenses"]) == 1483 and len(head["cameras"]) == 1062
    assert index.lenses[-1].start + index.lenses[-1].length == len(data) - index.body
    for lens in index.lenses:
        assert [s["crop"] for s in lensfun._measurements(lens)] == [crop for crop, _parts in lens.crops]


def test_the_licence_and_the_credit_travel_with_it():
    licence = (DATA / "LICENSE-CC-BY-SA-3.0.txt").read_text(encoding="utf-8")
    assert licence == (REPO / "licenses" / "CC-BY-SA-3.0.txt").read_text(encoding="utf-8")
    assert "Attribution-ShareAlike 3.0 Unported" in licence
    commit = json.loads((DATA / "index.jsonl").open(encoding="utf-8").readline())["commit"]
    for text in ((DATA / "README.md"), REPO / "THIRD-PARTY-NOTICES.md", REPO / "scripts" / "build_lensfun_index.py"):
        assert commit in text.read_text(encoding="utf-8")


def test_nothing_is_loaded_before_it_is_needed():
    code = ("import sys; from fotothiki import editing; from fotothiki.core import lensfun, lens; "
            "assert not lensfun._index.cache_info().currsize; assert 'lensfunpy' not in sys.modules")
    subprocess.run([sys.executable, "-c", code], check=True, env={"PYTHONPATH": str(REPO / "src"), "PATH": "",
                                                                  "QT_QPA_PLATFORM": "offscreen"})


# ---- which lens ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("make,model,lens,focal,focal35,expected", [
    ("Canon", "Canon EOS 5D Mark II", "EF24-70mm f/2.8L USM", 35, None, "Canon EF 24-70mm f/2.8L USM"),
    ("Canon", "Canon EOS 5D Mark III", "EF24-70mm f/2.8L II USM", 35, None, "Canon EF 24-70mm f/2.8L II USM"),
    ("Canon", "Canon EOS R5", "RF24-105mm F4 L IS USM", 35, None, "Canon RF 24-105mm F4L IS USM"),
    ("Canon", "Canon EOS 90D", "EF-S24mm f/2.8 STM", 24, None, "Canon EF-S 24mm f/2.8 STM"),
    ("Canon", "Canon EOS 5D Mark III", "EF300mm f/2.8L IS II USM +1.4x III", 420, None,
     "Canon EF 300mm f/2.8L IS II USM + EF 1.4× ext. III"),
    ("NIKON CORPORATION", "NIKON Z 6", "NIKKOR Z 24-70mm f/4 S", 24, 24, "Nikkor Z 24-70mm f/4 S"),
    ("SONY", "ILCE-7C", "E 35mm F2.8 F053", 35, 35, "Tamron E 35mm F2.8 F053"),
    ("SONY", "ILCE-7M4", "24-70mm F2.8 DG DN | Art 019", 24, 24, "Sigma 24-70mm F2.8 DG DN | Art 019"),
    ("SONY", "ILCE-7M4", "24-70mm F2.8 DG DN II | Art 024", 24, 24, "Sigma 24-70mm F2.8 DG DN II | Art 024"),
    ("SONY", "ILCE-7M4", "E 28-75mm F2.8 A063", 28, 28, "Tamron 28-75mm F2.8 Di III VXD G2 (A063)"),
    ("SONY", "DSC-RX100M6", "", 9, 24, "Sony DSC-RX100 VI & compatibles"),  # built in: needs no name
    ("FUJIFILM", "X100V", "", 23, 35, "Fujifilm X100V & compatibles"),
    ("FUJIFILM", "X-T3", "XF18-55mmF2.8-4 R LM OIS", 18, 27, "Fujifilm XF 18-55mm f/2.8-4 R LM OIS"),
    ("RICOH IMAGING COMPANY, LTD.", "PENTAX K-1", "HD PENTAX-D FA 24-70mm F2.8ED SDM WR", 24, 24,
     "HD Pentax-D FA 24-70mm f/2.8 ED SDM WR"),
])
def test_a_lens_whose_name_says_enough_is_found(make, model, lens, focal, focal35, expected):
    match = find(Shot(make, model, lens, focal, 8, focal35))
    assert match.status == FOUND and match.lens.title == expected
    assert match.profile.source == LENSFUN and match.profile.lens == expected


def test_numbers_that_many_lenses_have_are_never_enough():
    match = find(NUMBERS)
    assert match.status == MANY and match.lens is None and match.profile is None and match.known
    assert {"Nikkor AF-S 24-70mm f/2.8G ED", "Nikkor AF-S 24-70mm f/2.8E ED VR"} <= {x.title for x in match.close}
    one = find(replace(NUMBERS, lens="14.0-24.0 mm f/2.8"))  # one such lens is in the database, others are not
    assert one.status == NONE and one.profile is None and len(one.close) == 1


@pytest.mark.parametrize("shot,known", [
    (Shot("SONY", "ILCE-7C", "7Artisans 25mm f/1.8", 25, 4, 25), True),   # not in the database
    (Shot("SONY", "ILCE-7C", "Sigma 18-35mm F1.8 DC HSM", 24, 4, 24), True),  # measured on a smaller sensor only
    (Shot("SONY", "ILCE-7C", "", 25, 4, 25), True),
    (Shot("Canon", "Canon EOS 5D Mark III", "EF24-70mm f/2.8L II USM", 200, 4), True),  # not a focal length it has
    (Shot("SONY", "ILCE-7M4", "E 28-75mm F2.8 A099", 28, 4, 28), True),    # another of Tamron's codes
    (Shot("NOBODY", "NO CAMERA", "EF24-70mm f/2.8L II USM", 30, 4), False),
    (Shot("NIKON CORPORATION", "NIKON Z 6", "NIKKOR Z 24-70mm f/4 S", 24, 4, 60), False),  # which part of the sensor?
    (Shot(), False),
])
def test_what_is_not_certain_gets_nothing(shot, known):
    match = find(shot)
    assert match.status != FOUND and match.profile is None and match.known is known


def test_an_aps_c_crop_of_a_full_frame_sensor_uses_the_middle_of_the_measurement():
    whole = Shot("NIKON CORPORATION", "NIKON Z 6", "NIKKOR Z 24-70mm f/4 S", 24, 4, 24)
    full, crop = find(whole).profile, find(replace(whole, focal35=36)).profile
    assert max(full.light) > max(crop.light) > 1


def test_cameras_write_strange_names_for_a_lens_they_do_not_know(tmp_path):
    for name in ("----", "0.0 mm f/0.0", ""):
        assert lensfun.shot_of(raw(tmp_path / "a.cr2", lens=name)).lens == ""


def test_an_older_nikon_names_its_lens_by_numbers_in_the_makers_note(tmp_path):
    path = raw(tmp_path / "a.nef", "NIKON CORPORATION", "NIKON D7100", "", 95, 7.1, nikon=(55, 200, 4, 5.6))
    assert lensfun.shot_of(path) == Shot("NIKON CORPORATION", "NIKON D7100", "55-200mm f/4-5.6", 95, 7.1)
    assert find(lensfun.shot_of(path)).status == MANY
    prime = raw(tmp_path / "b.nef", "NIKON CORPORATION", "NIKON D7100", "", 50, 4, nikon=(50, 50, 1.8, 1.8))
    assert lensfun.shot_of(prime).lens == "50mm f/1.8"
    data = path.read_bytes()
    for end in range(0, len(data), 7):  # cut off anywhere: a name or none, never an error
        (tmp_path / "c.nef").write_bytes(data[:end])
        assert lensfun.shot_of(tmp_path / "c.nef").lens in ("", "55-200mm f/4-5.6")


def test_only_raw_photos_are_asked_about(tmp_path):
    (tmp_path / "a.jpg").write_bytes(raw(tmp_path / "a.cr2").read_bytes())
    assert lensfun.shot_of(tmp_path / "a.jpg") is None and lensfun.shot_of(tmp_path / "gone.cr2") is None
    assert lensfun.for_photo(tmp_path / "a.cr2") == find(CANON).profile


# ---- the maths ---------------------------------------------------------------------------------------------
# Recorded from the Lensfun library (lensfunpy 1.18.0) for three points of a 6000 x 4000 photo, at 1500 x 1000, 2400 x 1600 and
# 3000 x 2000 px from its middle: where the light is found (px from the middle), the same for red and blue without the
# lines, and the light's factor. ``scripts/check_lensfun.py`` compares every lens of the database.
REFERENCE = [
    ("Canon EF 24-70mm f/2.8L II USM", 1.0, 30, 3.2, [1805.62, 2874.037, 3616.211],
     [[1802.961, 1802.922], [2884.648, 2884.641], [3605.705, 3605.76]], [1.1831, 1.7096, 3.1914]),
    ("Canon EF 24-70mm f/2.8L II USM", 1.6, 24, 2.8, [1832.369, 2895.661, 3588.682],
     [[1803.142, 1802.871], [2884.996, 2884.594], [3606.209, 3605.742]], [1.0629, 1.2117, 1.4246]),
    ("Sigma 18-35mm f/1.8 DC HSM [A]", 1.6, 21, 4, [1804.639, 2880.235, 3607.503],
     [[1803.059, 1803.13], [2884.905, 2884.904], [3606.143, 3606.01]], [1.0521, 1.112, 1.1704]),
    ("Beroflex 1:8 500mm", 1.531, 500, 8, [1802.411, 2887.806, 3614.313],
     [[1802.679, 1802.35], [2884.287, 2883.76], [3605.358, 3604.699]], None),
    ("Canon PowerShot G12 & compatibles (Standard)", 4.63, 6.1, 8, [1768.552, 2770.141, 3428.967],
     [[1803.791, 1803.316], [2885.248, 2885.163], [3605.616, 3606.291]], None),
    ("Nikon AF-S DX Nikkor 35mm f/1.8G", 1.528, 35, 8, [1806.186, 2855.165, 3534.669],
     [[1803.317, 1803.317], [2885.307, 2885.307], [3606.633, 3606.633]], [1.0303, 1.0795, 1.1238]),
]


@pytest.mark.parametrize("name,crop,focal,aperture,lines,fringes,light", REFERENCE)
def test_agrees_with_the_lensfun_library(monkeypatch, name, crop, focal, aperture, lines, fringes, light):
    monkeypatch.setattr(lensfun, "_camera", lambda _shot: lensfun._Camera("", crop))
    got = lensfun.profile(named(name), Shot(focal=focal, aperture=aperture))
    at = np.hypot([1500.0, 2400.0, 3000.0], [1000.0, 1600.0, 2000.0])
    model = lensmod._ProfileModel(6000, 4000, LensSettings(profile=got))
    assert at * model.factor(at) == pytest.approx(lines, abs=0.02)
    only = lensmod._ProfileModel(6000, 4000, LensSettings(profile=got, lines=False))
    for i, channel in enumerate((lensmod._RED, lensmod._BLUE)):
        assert at * only.factor(at, channel) == pytest.approx([row[i] for row in fringes], abs=0.02)
    if light is None:
        assert not got.has("corners")
    else:
        table = lensmod._light_table(LensSettings(profile=got))
        steps = np.minimum((at / np.hypot(3000, 2000)) ** 2 * lensmod._LIGHT_STEPS, lensmod._LIGHT_STEPS).astype(int)
        assert table[steps] == pytest.approx(light, rel=0.002)


def test_every_model_of_the_database_is_known():
    from importlib import util

    spec = util.spec_from_file_location("build_lensfun_index", REPO / "scripts" / "build_lensfun_index.py")
    build = util.module_from_spec(spec)
    spec.loader.exec_module(build)
    used = {(kind, s[kind][0]) for lens in lensfun._index().lenses for s in lensfun._measurements(lens)
            for kind in ("distortion", "tca", "vignetting") if kind in s}
    assert used == {("distortion", m) for m in ("poly3", "poly5", "ptlens")} | {("tca", "linear"), ("tca", "poly3"),
                                                                               ("vignetting", "pa")}
    r = np.linspace(0, 1, 5)
    for kind, model in used:
        assert model in build.MODELS[kind]
    assert lensfun._lines("acm", np.zeros(5), r) is None and lensfun._fringes("acm", np.zeros(12), r) is None
    assert lensfun._light("acm", np.zeros(3), r) is None  # a model of a later database: not measured, never a guess


def test_the_saved_numbers_come_back_exactly_and_draw_the_same_picture(tmp_path):
    match = find(CANON)
    data = match.profile.to_dict()
    assert data["source"] == "lensfun" and LensProfile.from_dict(json.loads(json.dumps(data))) == match.profile
    settings = EditSettings(lens=LensSettings(profile=match.profile, fringes=False))
    photo = tmp_path / "a.cr2"
    photo.write_bytes(b"x")
    sidecar.save_edits(photo, settings)
    assert sidecar.load_edits(photo) == settings


def test_a_part_that_was_not_measured_stays_out():
    whole = find(CANON).profile
    lines_only = replace(whole, red=None, blue=None, light=None, light_radii=None)
    assert LensProfile.from_dict(json.loads(json.dumps(lines_only.to_dict()))) == lines_only
    assert [lines_only.has(p) for p in ("lines", "fringes", "corners")] == [True, False, False]
    settings = LensSettings(profile=lines_only)
    assert settings.does("lines") and not settings.does("fringes") and not settings.does("corners") and settings.active()
    assert not replace(settings, lines=False).active()
    grey = np.full((160, 240, 3), 20000, np.uint16)
    assert (lensmod.correct(grey, settings, 24.0) == 20000).all()
    light_only = replace(whole, radii=None, lines=None, red=None, blue=None)
    assert LensProfile.from_dict(light_only.to_dict()) == light_only
    assert lensmod.correct(grey, LensSettings(profile=light_only), 24.0)[0, 0, 0] > 25000


@pytest.mark.parametrize("change", [
    {"red": None}, {"lines": None, "red": None, "blue": None, "light": None}, {"lines": None, "source": ""},
    {"lines": None, "source": "other"}, {"radii": None}, {"light_radii": None}])
def test_damaged_saved_numbers_are_no_profile(change):
    assert LensProfile.from_dict({**find(CANON).profile.to_dict(), **change}) is None


# ---- choosing ----------------------------------------------------------------------------------------------
def test_a_remembered_choice_counts_for_the_same_camera_and_lens_only(tmp_path):
    lens = named("Nikon AF-S Zoom-Nikkor 24-70mm f/2.8G ED")
    lensfun.remember(NUMBERS, lens)
    match = find(replace(NUMBERS, focal=50, focal35=50, aperture=8))
    assert match.status == FOUND and match.lens == lens
    assert find(replace(NUMBERS, model="NIKON D850")).status == MANY
    assert find(replace(NUMBERS, lens="24.0-120.0 mm f/4.0")).lens != lens
    other = next(x for x in find(replace(NUMBERS, model="NIKON D850")).close if x != lens)
    lensfun.remember(NUMBERS, other)  # a later choice replaces it
    assert find(NUMBERS).lens == other and len(lensfun._load_choices()) == 1
    path = tmp_path / "config" / lensfun.CHOICES_FILENAME
    for damaged in ("", "[]", '{"choices": [1, ["a"]]}', '{"choices": 5}'):
        path.write_text(damaged)
        assert find(NUMBERS).status == MANY


def test_a_photo_that_does_not_name_its_lens_is_chosen_for_alone():
    assert not lensfun.can_remember(replace(CANON, lens="")) and lensfun.can_remember(CANON)


def test_the_choices_are_what_was_measured_for_this_photo():
    found = lensfun.choices(NUMBERS)
    assert 50 < len(found) < 400 and all(p.source == LENSFUN and p.lens == x.title for x, p in found)
    assert not any(x.fixed for x, _p in found)
    assert lensfun._fits(found[0][0], lensfun._camera(NUMBERS))  # those for this camera first
    lens = named("Nikon AF-S Zoom-Nikkor 24-70mm f/2.8G ED")
    assert lensfun.search(lens, "nikon 24-70") and lensfun.search(lens, "24-70 G ed") and not lensfun.search(lens, "sigma")


# ---- the session --------------------------------------------------------------------------------------------
def test_the_files_own_profile_comes_first(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(lensfun, "find", lambda _shot: pytest.fail("Lensfun was asked"))
    s = EditSession(persist=False)
    s.set_photo(arw(tmp_path / "a.arw"))
    assert s.find_lens() is None and s.lens_profile == profile()
    s.set_lens_profile(True)
    assert s.settings.lens.profile == profile()


def test_nothing_changes_until_the_tick(qapp, tmp_path):
    s = EditSession(persist=False)
    s.set_photo(raw(tmp_path / "a.cr2"))
    assert s.find_lens().status == FOUND and s.settings.is_default() and s.lens_profile == find(CANON).profile
    s.set_lens_profile(True)
    assert s.settings.lens == LensSettings(profile=find(CANON).profile)
    s.set_lens_profile(False)
    assert s.settings.is_default()


def test_choosing_a_lens(qapp, tmp_path):
    path = raw(tmp_path / "a.nef", "NIKON CORPORATION", "NIKON D750", "24.0-70.0 mm f/2.8", 24, 4)
    s = EditSession(persist=False)
    s.set_photo(path)
    assert s.find_lens().status == MANY
    s.set_lens_profile(True)
    assert s.settings.is_default()  # nothing to tick
    (one, first), (two, second) = lensfun.choices(s.shot)[:2]
    s.choose_lens(one, first, remember=False)
    assert s.settings.is_default() and s.lens_profile == first and not lensfun._load_choices()
    s.set_lens_profile(True)
    s.set_lens(replace(s.settings.lens, corners=False))
    s.choose_lens(two, second, remember=True)  # in use already: the new numbers at once, the ticks as they were
    assert s.settings.lens == LensSettings(profile=second, corners=False)
    s.set_photo(raw(tmp_path / "b.nef", "NIKON CORPORATION", "NIKON D750", "24.0-70.0 mm f/2.8", 24, 4))
    assert s.settings.is_default() and s.find_lens().lens == two


def test_paste_gives_each_photo_its_own_lens(qapp, tmp_path):
    s = EditSession()
    s.set_photo(raw(tmp_path / "a.cr2"))
    s.set_lens_profile(True)
    s.set_lens(replace(s.settings.lens, corners=False))
    s.copy()
    other = raw(tmp_path / "b.cr2", focal=50, aperture=8)
    unsure = raw(tmp_path / "c.nef", "NIKON CORPORATION", "NIKON D750", "24.0-70.0 mm f/2.8", 24, 4)
    own = arw(tmp_path / "d.arw")
    s.paste([other, unsure, own])
    assert s.settings_of(other).lens == LensSettings(profile=find(replace(CANON, focal=50, aperture=8)).profile, corners=False)
    assert s.settings_of(unsure).lens.profile is None and s.settings_of(own).lens.profile == profile()


# ---- the panel and the dialog -----------------------------------------------------------------------------
@pytest.fixture
def panel(qapp):
    from fotothiki.ui.edit_panel import EditPanel

    panel = EditPanel(EditSession(persist=False))
    panel.set_section_open("lens", True)
    panel.show()
    yield panel
    panel.hide()
    panel.deleteLater()


def shown(panel):
    note = re.sub(r"<[^>]*>", "", panel.profile_note.text()).strip()
    return panel.profile_check.isEnabled(), panel.profile_check.isChecked(), panel.profile_name.text(), note


def test_the_index_is_opened_only_when_the_section_is_seen(panel, tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(lensfun, "find", lambda shot: asked.append(shot) or find(shot))
    panel.set_section_open("lens", False)
    panel._session.set_photo(raw(tmp_path / "a.cr2"))
    assert not asked
    panel.set_section_open("lens", True)
    assert len(asked) == 1 and shown(panel)[3].startswith("Lensfun database")
    panel.hide()
    panel._session.set_photo(raw(tmp_path / "b.cr2"))
    assert len(asked) == 1
    panel.show()
    assert len(asked) == 2


def test_panel_states(panel, tmp_path):
    s = panel._session
    s.set_photo(raw(tmp_path / "found.cr2"))
    name = "Canon EF 24-70mm f/2.8L II USM"
    assert shown(panel) == (True, False, name, "Lensfun database · Change lens…")
    panel.profile_check.setChecked(True)
    assert shown(panel) == (True, True, name, "Lensfun database · Change lens…")
    assert all(p.isEnabled() and p.isChecked() for p in panel.profile_parts.values())
    assert all(note.isHidden() for note in panel.part_notes.values())

    s.set_photo(raw(tmp_path / "many.nef", "NIKON CORPORATION", "NIKON D750", "24.0-70.0 mm f/2.8", 24, 4))
    assert shown(panel) == (False, False, "24.0-70.0 mm f/2.8", "More than one lens fits. Choose lens…")
    assert panel._profile_box.isHidden()
    s.set_photo(raw(tmp_path / "none.arw", "SONY", "ILCE-7C", "<b>7Artisans</b> 25mm f/1.8", 25, 4))
    assert "&lt;b&gt;7Artisans" in panel.profile_note.text()  # the file's own text is never markup
    s.set_photo(raw(tmp_path / "none2.arw", "SONY", "ILCE-7C", "7Artisans 25mm f/1.8", 25, 4))
    assert shown(panel) == (False, False, "", "No profile for 7Artisans 25mm f/1.8. Choose lens…")
    s.set_photo(raw(tmp_path / "unnamed.arw", "SONY", "ILCE-7C", "", 25, 4))
    assert shown(panel) == (False, False, "", "No profile for this lens. Choose lens…")
    s.set_photo(raw(tmp_path / "camera.dng", "NOBODY", "NO CAMERA", "A lens", 25, 4))
    assert shown(panel) == (False, False, "", "No profile for A lens with this camera.")

    s.set_photo(raw(tmp_path / "partly.arw", "SONY", "ILCE-7M4", "FE 16mm F1.8 G", 16, 4))
    panel.profile_check.setChecked(True)
    corners = panel.profile_parts["corners"]
    assert not corners.isEnabled() and not corners.isChecked() and not panel.part_notes["corners"].isHidden()
    assert panel.part_notes["corners"].text() == "Not measured for this lens."
    assert panel.profile_parts["lines"].isEnabled() and panel.profile_parts["lines"].isChecked()
    assert s.settings.lens.corners  # the tick itself is as it was, for a photo whose lens has it
    s.set_photo(arw(tmp_path / "own.arw"))
    assert shown(panel) == (True, False, "Test 9mm F2", "Stored in this photo by the camera")
    s.set_photo(None)
    assert shown(panel) == (False, False, "", "")


def test_the_dialog_picks_nothing_by_itself(qapp):
    from fotothiki.ui import lens_dialog as ld

    match = find(NUMBERS)
    dialog = ld.LensDialog(NUMBERS, match)
    assert dialog.windowTitle() == "Choose lens" and dialog.chosen() is None and not dialog.ok_button.isEnabled()
    first = [dialog.list.item(i).text() for i in range(len(match.close))]
    assert set(first) == {lens.title for lens in match.close}  # those whose names fit come first
    assert dialog.remember.isChecked() and dialog.note.text() == ld.REMEMBER_NOTE
    dialog.accept()
    assert dialog.result() != dialog.DialogCode.Accepted
    dialog.search.setText("nikkor 24-70 g")
    assert dialog.list.count() == 1
    dialog.list.setCurrentRow(0)
    assert dialog.ok_button.isEnabled() and dialog.chosen()[0].title == "Nikkor AF-S 24-70mm f/2.8G ED"
    dialog.search.setText("no such lens")
    assert dialog.list.item(0).text() == ld.NONE_FOUND and not dialog.ok_button.isEnabled()
    dialog.deleteLater()
    unnamed = replace(CANON, lens="")
    dialog = ld.LensDialog(unnamed, find(unnamed))
    assert not dialog.remember.isEnabled() and not dialog.remember.isChecked() and dialog.note.text() == ld.NOT_NAMED_NOTE
    dialog.deleteLater()


def test_the_parts_are_written_as_in_the_list():
    from fotothiki.ui.lens_dialog import parts_text

    whole = find(CANON).profile
    assert parts_text(whole) == "Lines, fringes, corners"
    assert parts_text(replace(whole, red=None, blue=None)) == "Lines, corners"


def test_choose_lens_from_the_panel(panel, tmp_path, monkeypatch):
    from fotothiki.ui import lens_dialog as ld

    def choose(dialog):
        dialog.search.setText("nikkor 24-70 g")
        dialog.list.setCurrentRow(0)
        dialog.accept()
        return dialog.result()

    monkeypatch.setattr(ld.LensDialog, "exec", choose)
    panel._session.set_photo(raw(tmp_path / "a.nef", "NIKON CORPORATION", "NIKON D750", "24.0-70.0 mm f/2.8", 24, 4))
    panel.profile_note.linkActivated.emit("#lens")
    assert shown(panel) == (True, False, "Nikkor AF-S 24-70mm f/2.8G ED", "Lensfun database · Change lens…")
    assert panel._session.settings.is_default() and len(lensfun._load_choices()) == 1
