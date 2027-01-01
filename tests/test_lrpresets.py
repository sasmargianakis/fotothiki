"""Lightroom develop presets (core/lrpresets.py): reading, keeping, deleting, exporting, applying."""

import io
import tarfile
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest

from fotothiki.core import lrpresets as lp
from fotothiki.core import winnames
from fotothiki.core.crop import CropSettings
from fotothiki.core.develop import EditSettings
from fotothiki.core.grade import Grade
from fotothiki.core.sidecar import load_edits, save_edits

LRTEMPLATE = """s = {
	id = "454066DD-E7C9-41F3-A617-59EC9FEB7509",
	internalName = "Warm film",
	title = LOC "$$$/Presets/Warm=Warm film",
	type = "Develop",
	value = {
		settings = {
			Blacks2012 = -10,
			Clarity2012 = 40,
			Contrast2012 = 50,
			ConvertToGrayscale = false,
			EnableSplitToning = true,
			Exposure2012 = 0.35,
			GrainAmount = 30,
			Highlights2012 = -50,
			HueAdjustmentRed = 12,
			IncrementalTemperature = 8,
			LuminanceAdjustmentBlue = -20,
			ParametricLights = 15,
			ParametricShadowSplit = 25,
			ParametricMidtoneSplit = 50,
			ParametricHighlightSplit = 75,
			PostCropVignetteAmount = -25,
			ProcessVersion = "6.7",
			Saturation = -8,
			SaturationAdjustmentGreen = -30,
			Shadows2012 = 25,
			Sharpness = 80,
			SplitToningHighlightHue = 50,
			SplitToningHighlightSaturation = 12,
			SplitToningShadowHue = 220,
			SplitToningShadowSaturation = 9,
			ToneCurvePV2012 = {
				0,
				18,
				128,
				130,
				255,
				250,
			},
			ToneCurvePV2012Red = { 0, 0, 255, 255, },
			Vibrance = 10,
			Whites2012 = 5,
			GradientBasedCorrections = { { What = "Correction", MaskValue = 1, }, },
		},
		uuid = "25DB5F31-0C5A-4D93-9537-49DD813CE10E",
	},
	version = 0,
}
"""

XMP = """<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about="" xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/"
   crs:PresetType="Normal" crs:ProcessVersion="11.0" crs:Exposure2012="+0.50" crs:Contrast2012 = "-20"
   crs:ConvertToGrayscale="True" crs:GrayMixerRed="-15" crs:Dehaze="+12">
   <crs:Name><rdf:Alt><rdf:li xml:lang="x-default">Mono</rdf:li></rdf:Alt></crs:Name>
   <crs:ToneCurvePV2012><rdf:Seq><rdf:li>0, 10</rdf:li><rdf:li>255, 255</rdf:li></rdf:Seq></crs:ToneCurvePV2012>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>
"""

OLD = """s = { type = "Develop", value = { settings = { Exposure = 0.2, Brightness = 70, Contrast = 45,
  FillLight = 20, HighlightRecovery = 30, Shadows = 15, ToneCurve = { 0, 0, 100, 120, 255, 255 },
  WhiteBalance = "Custom", Temperature = 5200, RedHue = 10 }, }, }"""

BRUSH = 's = { title = "Soften skin", type = "LocalizedAdjustmentPreset", value = { Clarity = -50 } }'
PRINT = 's = { type = "Print", value = { colour = AgColor( 1, 1, 1 ), } }'


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setenv("FOTOTHIKI_CONFIG_DIR", str(tmp_path / "config"))
    return tmp_path / "config" / lp.LIBRARY_DIRNAME


def _zip(path: Path, files: dict) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return path


# ---- reading ---------------------------------------------------------------------------------
def test_a_presets_white_balance_shift_stays_within_lightrooms_range():
    text = LRTEMPLATE.replace("IncrementalTemperature = 8", "IncrementalTemperature = 250, IncrementalTint = -250")
    grade = lp.parse("Wide.lrtemplate", text.encode()).grade
    assert (grade["temp"], grade["tint"]) == (100, -100)


def test_lrtemplate_becomes_sliders_and_a_grade():
    preset = lp.parse("Warm film.lrtemplate", LRTEMPLATE.encode())
    assert preset.name == "Warm film"
    assert preset.edit == {"exposure": 0.35, "contrast": 30, "highlights": -40, "shadows": 20, "whites": 5,
                           "blacks": -10, "texture": 20, "vignette": -20, "grain": 21}
    assert preset.grade["curve"] == ((0, 18), (128, 130), (255, 250))
    assert preset.grade["curve_red"] == ()
    assert preset.grade["regions"] == (0, 0, 15, 0) and preset.grade["splits"] == (25, 50, 75)
    assert preset.grade["hue"][0] == 12 and preset.grade["sat"][3] == -30 and preset.grade["lum"][5] == -20
    assert (preset.grade["temp"], preset.grade["saturation"], preset.grade["vibrance"]) == (8, -8, 10)
    assert (preset.grade["shadow_hue"], preset.grade["shadow_sat"]) == (220, 9)
    assert preset.grade["gray"] is False
    assert preset.skipped == ("sharpening", "local adjustments")


def test_xmp_becomes_the_same_kind_of_preset():
    preset = lp.parse("Mono.xmp", XMP.encode())
    assert preset.edit == {"exposure": 0.5, "contrast": -12, "dehaze": 12}
    assert preset.grade == {"curve": ((0, 10), (255, 255)), "gray": True, "gray_mix": (-15, 0, 0, 0, 0, 0, 0, 0)}


def test_a_preset_from_before_lightroom_4():
    preset = lp.parse("Old.lrtemplate", OLD.encode())
    assert preset.edit == {"exposure": 0.4, "contrast": 12, "highlights": -24, "shadows": 16, "blacks": -15}
    assert preset.grade == {"curve": ((0, 0), (100, 120), (255, 255))}
    assert preset.skipped == ("white balance", "camera calibration")


@pytest.mark.parametrize("name, text, reason", [
    ("b.lrtemplate", BRUSH, "brush"),
    ("p.lrtemplate", PRINT, "print"),
    ("x.lrtemplate", "this is not lua {", "unreadable"),
    ("deep.lrtemplate", "s = " + "{" * 5000, "unreadable"),
    ("s.lrtemplate", 's = { type = "Develop", value = { settings = { Sharpness = 90 } } }', "nothing-to-use"),
    ("o.xmp", "<x:xmpmeta xmlns:x='adobe:ns:meta/'><a/></x:xmpmeta>", "not-a-preset"),
    ("e.xmp", "<!DOCTYPE x [<!ENTITY a 'b'>]><x>&a;</x>", "unreadable"),
    ("n.txt", "hello", "not-a-preset"),
])
def test_what_is_not_a_develop_preset_is_refused(name, text, reason):
    with pytest.raises(lp.PresetError) as caught:
        lp.parse(name, text.encode())
    assert caught.value.reason == reason


def test_out_of_range_values_are_clamped():
    text = 's = { type = "Develop", value = { settings = { Exposure2012 = 99, Contrast2012 = -9999, Saturation = 500 } } }'
    preset = lp.parse("x.lrtemplate", text.encode())
    assert preset.edit == {"exposure": 5.0, "contrast": -100} and preset.grade == {"saturation": 100}


# ---- applying --------------------------------------------------------------------------------
def test_a_preset_only_changes_what_it_sets():
    crop = CropSettings.from_dict({"turns": 1})
    before = EditSettings(exposure=-1.0, whites=40, glow=30, crop=crop, grade=Grade(tint=5, gray=False, saturation=40))
    after = lp.apply(before, lp.parse("Mono.xmp", XMP.encode()))
    assert (after.exposure, after.contrast, after.dehaze) == (0.5, -12, 12)
    assert (after.whites, after.glow, after.crop) == (40, 30, crop)          # not in the preset: kept
    assert after.grade == Grade(tint=5, saturation=40, gray=True, gray_mix=(-15, 0, 0, 0, 0, 0, 0, 0),
                                curve=((0, 10), (255, 255)))
    assert after.preset == "Mono"
    cleared = lp.without_preset(after)
    assert cleared.grade == Grade() and cleared.preset == "" and cleared.exposure == 0.5


def test_apply_to_files_writes_sidecars_and_can_be_taken_back(tmp_path):
    photos = [tmp_path / f"{n}.jpg" for n in "abc"]
    for photo in photos:
        photo.write_bytes(b"photo")
    crop = CropSettings.from_dict({"turns": 2})
    save_edits(photos[0], EditSettings(whites=40, crop=crop))
    preset = lp.parse("Mono.xmp", XMP.encode())
    seen = []
    result = lp.apply_to_files(preset, photos + [photos[0]], progress=seen.append)
    assert list(result.before) == photos and seen == [1, 2, 3] and not result.failed
    assert all(load_edits(p).preset == "Mono" and load_edits(p).grade.gray for p in photos)
    assert load_edits(photos[0]).crop == crop and load_edits(photos[0]).whites == 40
    assert all(p.read_bytes() == b"photo" for p in photos)                   # the photos are not touched
    again = lp.apply_to_files(preset, photos)
    assert again.unchanged == photos and not again.before
    turned = CropSettings.from_dict({"turns": 3})                            # cropped after the preset went on
    save_edits(photos[1], replace(load_edits(photos[1]), crop=turned))
    assert lp.restore_files(result.before) == []
    assert load_edits(photos[0]) == EditSettings(whites=40, crop=crop)
    assert load_edits(photos[1]) == EditSettings(crop=turned)                # the look goes, the crop stays
    assert load_edits(photos[2]) == EditSettings()
    assert not (tmp_path / ".fotothiki" / "c.jpg.json").exists()


def test_apply_to_files_can_be_cancelled_and_reports_a_damaged_sidecar(tmp_path):
    photos = [tmp_path / f"{n}.jpg" for n in "ab"]
    for photo in photos:
        photo.write_bytes(b"x")
    (tmp_path / ".fotothiki").mkdir()
    (tmp_path / ".fotothiki" / "a.jpg.json").write_text("{ damaged")
    preset = lp.parse("Mono.xmp", XMP.encode())
    result = lp.apply_to_files(preset, photos)
    assert [p for p, _ in result.failed] == [photos[0]] and list(result.before) == [photos[1]]
    assert (tmp_path / ".fotothiki" / "a.jpg.json").read_text() == "{ damaged"
    stopped = lp.apply_to_files(preset, photos, cancelled=lambda: True)
    assert stopped.cancelled and not stopped.before


# ---- the kept presets -------------------------------------------------------------------------
def test_import_a_zip_keeps_the_files_in_their_groups(library, tmp_path):
    pack = _zip(tmp_path / "My pack.zip", {
        "Pack/Film/Warm film.lrtemplate": LRTEMPLATE,
        "Pack/Film/Winter 10.lrtemplate": LRTEMPLATE,
        "Pack/Film/Winter 9.lrtemplate": LRTEMPLATE,
        "Pack/B&W/Mono.xmp": XMP,
        "Top.xmp": XMP,
        "Pack/Brushes/Soften.lrtemplate": BRUSH,
        "Pack/Print/Grid.lrtemplate": PRINT,
        "Pack/Film/._Warm film.lrtemplate": "mac junk",
        "__MACOSX/Pack/Film/Warm film.lrtemplate": "mac junk",
        "Pack/Readme.txt": "hello",
        "Pack/Film/broken.lrtemplate": "s = {",
    })
    seen = []
    report = lp.import_from([pack], progress=seen.append)
    assert len(report.added) == 5 and report.already == 0 and not report.errors
    assert dict(report.skipped) == {"brush": 1, "print": 1, "unreadable": 1}
    assert report.groups == ["B&W", "Film", "My pack"] and seen == list(range(1, 9))
    entries = lp.list_presets()
    assert [(e.group, e.name) for e in entries] == [("B&W", "Mono"), ("Film", "Warm film"), ("Film", "Winter 9"),
                                                    ("Film", "Winter 10"), ("My pack", "Top")]
    assert (library / "Film" / "Warm film.lrtemplate").read_text() == LRTEMPLATE   # the file as it was
    assert lp.load(entries[1]).edit["contrast"] == 30
    assert list(lp.groups(entries)) == ["B&W", "Film", "My pack"]

    again = lp.import_from([pack])
    assert not again.added and again.already == 5 and len(lp.list_presets()) == 5


def test_zip_names_written_as_utf8_without_the_mark_are_read_right(library, tmp_path):
    pack = _zip(tmp_path / "p.zip", {"Film/Θέρος.xmp": XMP})
    raw = bytearray(pack.read_bytes())
    for signature, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):   # take the UTF-8 mark off the name
        at = raw.index(signature) + offset
        raw[at:at + 2] = (int.from_bytes(raw[at:at + 2], "little") & ~0x800).to_bytes(2, "little")
    pack.write_bytes(raw)
    assert [e.name for e in lp.import_from([pack]).added] == ["Θέρος"]
    assert lp._mend_name("083 ●●".encode().decode("cp850")) == "083 ●●"      # mangled by the program that zipped
    assert lp._mend_name("Été") == "Été" and lp._mend_name("plain") == "plain"


def test_another_preset_of_the_same_name_gets_a_number(library, tmp_path):
    (tmp_path / "Film").mkdir()
    (tmp_path / "Film" / "Warm film.lrtemplate").write_text(LRTEMPLATE.replace("0.35", "0.6"))
    lp.import_from([_zip(tmp_path / "p.zip", {"Film/Warm film.lrtemplate": LRTEMPLATE})])
    report = lp.import_from([tmp_path / "Film"])
    assert [e.name for e in report.added] == ["Warm film (2)"]
    assert lp.load(report.added[0]).edit["exposure"] == 0.6


def test_import_from_a_folder_a_file_and_a_tar(library, tmp_path):
    folder = tmp_path / "Loose"
    (folder / "Sub").mkdir(parents=True)
    (folder / "One.lrtemplate").write_text(LRTEMPLATE)
    (folder / "Sub" / "Two.xmp").write_text(XMP)
    single = tmp_path / "Three.xmp"
    single.write_text(XMP)
    tar_path = tmp_path / "pack.tar.gz"
    with tarfile.open(tar_path, "w:gz") as archive:
        data = LRTEMPLATE.encode()
        info = tarfile.TarInfo("Tarred/Four.lrtemplate")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    report = lp.import_from([folder, single, tar_path, tmp_path / "missing.zip", tmp_path / "notes.docx"])
    assert sorted((e.group, e.name) for e in report.added) == [
        ("Imported", "Three"), ("Loose", "One"), ("Sub", "Two"), ("Tarred", "Four")]
    assert len(report.errors) == 2


def test_names_from_an_archive_cannot_leave_the_library(library, tmp_path):
    pack = _zip(tmp_path / "evil.zip", {
        "../../outside/Escape.lrtemplate": LRTEMPLATE,
        "a/../../CON/NUL.lrtemplate": LRTEMPLATE,
        "x/<bad>:name?/Big.lrtemplate": LRTEMPLATE,
    })
    report = lp.import_from([pack])
    assert len(report.added) == 3
    for entry in report.added:
        assert entry.path.resolve().parent.parent == library.resolve()
    assert not (tmp_path / "outside").exists()


def test_a_device_name_becomes_a_name_every_system_can_hold():
    # it used to become the sentence that explains the problem, quotes included, and on Windows the
    # import then went round for ever looking for a free name
    for name in ("NUL", "nul", "CON", "aux.old", "COM1"):
        safe = lp._safe_part(name, "Preset")
        assert winnames.part_reason(safe) is None and len(safe) <= len(name) + 1, safe
    assert lp._safe_part("Portrait", "Preset") == "Portrait"


def test_a_file_too_large_to_be_a_preset_is_skipped(library, tmp_path, monkeypatch):
    assert len(LRTEMPLATE.encode()) > len(XMP.encode())
    monkeypatch.setattr(lp, "MAX_PRESET_BYTES", len(XMP.encode()))
    report = lp.import_from([_zip(tmp_path / "p.zip", {"G/Big.lrtemplate": LRTEMPLATE, "G/Small.xmp": XMP})])
    assert dict(report.skipped) == {"too-large": 1} and [e.name for e in report.added] == ["Small"]


def test_rar_goes_through_an_unpacker_or_says_what_is_missing(library, tmp_path, monkeypatch):
    rar = tmp_path / "pack.rar"
    rar.write_bytes(b"Rar!")
    monkeypatch.setattr(lp.shutil, "which", lambda name: None)
    report = lp.import_from([rar])
    assert not report.added and "Unpack it yourself" in report.errors[0]

    def fake_run(command, **kwargs):
        out = Path(command[command.index("-output-directory") + 1])
        (out / "Lux").mkdir()
        (out / "Lux" / "Gold.lrtemplate").write_text(LRTEMPLATE)

        class Done:
            returncode = 0
        return Done()

    monkeypatch.setattr(lp.shutil, "which", lambda name: "/usr/bin/unar" if name == "unar" else None)
    monkeypatch.setattr(lp.subprocess, "run", fake_run)
    report = lp.import_from([rar])
    assert [(e.group, e.name) for e in report.added] == [("Lux", "Gold")] and not report.errors


def test_import_can_be_cancelled(library, tmp_path):
    pack = _zip(tmp_path / "p.zip", {f"G/{n}.xmp": XMP for n in range(5)})
    calls = []
    report = lp.import_from([pack], cancelled=lambda: len(calls) >= 2, progress=calls.append)
    assert report.cancelled and len(report.added) == 2


def test_delete_removes_only_the_apps_copies(library, tmp_path):
    lp.import_from([_zip(tmp_path / "p.zip", {"Film/A.xmp": XMP, "Film/B.xmp": XMP, "Mono/C.xmp": XMP})])
    entries = lp.list_presets()
    outside = tmp_path / "keep" / "Film" / "A.xmp"
    outside.parent.mkdir(parents=True)
    outside.write_text(XMP)
    assert lp.delete([entries[0], entries[2], lp.Entry("Film", "A", outside)]) == 2
    assert [(e.group, e.name) for e in lp.list_presets()] == [("Film", "B")]
    assert not (library / "Mono").exists() and outside.exists()
    assert lp.delete([entries[0]]) == 0                                       # already gone: nothing to do


def test_export_gives_back_the_original_files_and_imports_again(library, tmp_path, monkeypatch):
    lp.import_from([_zip(tmp_path / "p.zip", {"Film/Warm film.lrtemplate": LRTEMPLATE, "Mono/C.xmp": XMP})])
    dest = tmp_path / "out" / "presets.zip"
    dest.parent.mkdir()
    assert lp.export_zip(lp.list_presets(), dest) == 2
    with zipfile.ZipFile(dest) as archive:
        assert sorted(archive.namelist()) == ["Film/Warm film.lrtemplate", "Mono/C.xmp"]
        assert archive.read("Film/Warm film.lrtemplate").decode() == LRTEMPLATE
    assert [p.name for p in dest.parent.iterdir()] == ["presets.zip"]         # no half-written file left
    monkeypatch.setenv("FOTOTHIKI_CONFIG_DIR", str(tmp_path / "other computer"))
    report = lp.import_from([dest])
    assert sorted((e.group, e.name) for e in report.added) == [("Film", "Warm film"), ("Mono", "C")]
