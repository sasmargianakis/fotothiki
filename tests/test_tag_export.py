"""Exported files carry the photo's tags as XMP keywords when the user asks; shared galleries never do."""

import inspect
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

import pytest
from PIL import Image

from conftest import wait_until
from fotothiki.core import export as core_export
from fotothiki.core import galleries as core_galleries
from fotothiki.core import share, sidecar
from fotothiki.core.develop import EditSettings
from fotothiki.core.export import FIT_CROP, ExportJob, ExportTarget, export_photo, plan_outputs, run_export, xmp_packet
from fotothiki.core.presets import Preset
from fotothiki.state import AppState, ExportPrefs
from fotothiki.ui import export_dialog as export_dialog_module
from fotothiki.ui import galleries_page, share_dialog
from fotothiki.ui.main_window import MainWindow

NS = {"rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#", "dc": "http://purl.org/dc/elements/1.1/"}
SPECIAL = ["Tom & Jerry's <best> \"day\"", "café ☀ 海", "a]]>b", "tab\tand\x00null"]


@pytest.fixture(autouse=True)
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("FOTOTHIKI_CONFIG_DIR", str(tmp_path / "cfg"))


def original() -> Preset:
    from fotothiki.core.presets import original_preset

    return original_preset()


def make_photo(path: Path, colour=(120, 90, 60)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (160, 100), colour).save(path, "JPEG", quality=92)
    return path


def keywords_of(path: Path) -> list[str] | None:
    """The ``dc:subject`` keywords of an exported file read back as another program would: None without XMP."""
    with Image.open(path) as image:
        raw = image.info.get("xmp")
    if raw is None:
        return None
    text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
    root = ET.fromstring(text[text.index("<x:xmpmeta"):text.index("</x:xmpmeta>") + len("</x:xmpmeta>")])
    return [li.text or "" for li in root.findall(".//dc:subject/rdf:Bag/rdf:li", NS)]


def export(tmp_path, photo, fmt, keywords=()):
    out = tmp_path / "out" / ("a" + core_export.FORMATS[fmt])
    export_photo(photo, EditSettings(), [ExportTarget(photo, original(), out)], fmt, 85, FIT_CROP, keywords=keywords)
    return out


# ---- the packet -------------------------------------------------------------------------------------
def test_no_keywords_no_packet():
    assert xmp_packet([]) is None
    assert xmp_packet(["", "  ", "\x00"]) is None


def test_the_packet_is_well_formed_and_escaped():
    packet = xmp_packet(SPECIAL)
    assert packet.startswith(b'<?xpacket begin="\xef\xbb\xbf"') and packet.endswith(b'<?xpacket end="w"?>')
    text = packet.decode("utf-8")
    assert "Tom &amp; Jerry's &lt;best&gt;" in text and "<best>" not in text
    root = ET.fromstring(text[text.index("<x:xmpmeta"):text.index("</x:xmpmeta>") + len("</x:xmpmeta>")])
    found = [li.text for li in root.findall(".//dc:subject/rdf:Bag/rdf:li", NS)]
    assert found == ["Tom & Jerry's <best> \"day\"", "café ☀ 海", "a]]>b", "tab\tandnull"]


def test_a_keyword_appears_once_and_too_many_are_cut_from_the_end():
    packet = xmp_packet(["a", "a", "b"])
    assert packet.count(b"<rdf:li>") == 2
    many = [f"keyword number {i:05d} " + "x" * 40 for i in range(2000)]
    big = xmp_packet(many)
    assert len(big) <= core_export.XMP_MAX_BYTES and big.count(b"<rdf:li>") < 2000
    assert b"keyword number 00000" in big


# ---- the files --------------------------------------------------------------------------------------
@pytest.mark.parametrize("fmt", ["jpeg", "webp"])
def test_keywords_are_in_the_exported_file(tmp_path, fmt):
    photo = make_photo(tmp_path / "p.jpg")
    out = export(tmp_path, photo, fmt, ["kayak camping", "sunset"])
    assert keywords_of(out) == ["kayak camping", "sunset"]
    with Image.open(out) as image:  # the picture is still a picture
        assert image.size == (160, 100)


@pytest.mark.parametrize("fmt", ["jpeg", "webp"])
def test_special_characters_survive(tmp_path, fmt):
    photo = make_photo(tmp_path / "p.jpg")
    out = export(tmp_path, photo, fmt, SPECIAL)
    assert keywords_of(out) == ["Tom & Jerry's <best> \"day\"", "café ☀ 海", "a]]>b", "tab\tandnull"]


@pytest.mark.parametrize("fmt", ["jpeg", "webp"])
def test_no_keywords_no_xmp(tmp_path, fmt):
    photo = make_photo(tmp_path / "p.jpg")
    assert keywords_of(export(tmp_path, photo, fmt)) is None
    assert keywords_of(export(tmp_path, photo, fmt, [])) is None


def test_every_size_of_a_photo_carries_them(tmp_path):
    from fotothiki.core.presets import custom_width_preset

    photo = make_photo(tmp_path / "p.jpg")
    targets = plan_outputs([photo], [original(), custom_width_preset(100)], tmp_path / "out", "jpeg")
    run_export([ExportJob(photo, EditSettings(), targets, ("beach",))], "jpeg", 80, FIT_CROP, workers=1)
    assert [keywords_of(t.path) for t in targets] == [["beach"], ["beach"]]


def test_a_batch_gives_each_photo_its_own_tags(tmp_path):
    a, b, c = (make_photo(tmp_path / f"{n}.jpg") for n in "abc")
    jobs = [ExportJob(p, EditSettings(), plan_outputs([p], [original()], tmp_path / "out", "jpeg"), kw)
            for p, kw in ((a, ("one",)), (b, ()), (c, ("two", "three")))]
    jobs = [ExportJob(j.photo, j.settings, [ExportTarget(j.photo, original(), tmp_path / "out" / f"{j.photo.stem}.jpg")],
                      j.keywords) for j in jobs]
    report = run_export(jobs, "jpeg", 80, FIT_CROP, workers=1)
    assert not report.failed
    got = {p.stem: keywords_of(tmp_path / "out" / f"{p.stem}.jpg") for p in (a, b, c)}
    assert got == {"a": ["one"], "b": None, "c": ["two", "three"]}


# ---- the dialog -------------------------------------------------------------------------------------
@pytest.fixture
def env(qapp, state, tmp_path):
    folder = tmp_path / "photos"
    photos = {n: make_photo(folder / f"{n}.jpg", colour=(40 + 60 * i, 90, 120)) for i, n in enumerate("abc")}
    sidecar.save_tags(photos["a"], ["kayak camping", "Tom & Jerry"])
    sidecar.save_tags(photos["b"], ["sunset"])
    window = MainWindow(state)
    window.resize(1300, 800)
    window.show()
    state.open_folder(folder)
    wait_until(qapp, lambda: not window.content.catalog.loading and window.content.grid.model().rowCount() == 3)
    state.set_sort(key="name", descending=False)
    yield window, folder, photos
    window.shutdown()


def run_dialog(qapp, window, folder, fmt="jpeg", keywords=False):
    dialog = window.make_export_dialog()
    dialog.set_scope("folder")
    for key, row in dialog.size_rows.items():
        row.setChecked(key == "original")
    dialog.custom_row.setChecked(False)
    dialog.format_control.setCurrentIndex(0 if fmt == "jpeg" else 1)
    dialog.keywords_row.setChecked(keywords)
    dialog.set_destination(folder.parent / "export_out")
    dialog.start_export()
    wait_until(qapp, lambda: dialog.page == "done")
    dialog.close()
    return folder.parent / "export_out" / "original"


@pytest.mark.parametrize("fmt", ["jpeg", "webp"])
def test_the_dialog_writes_each_photos_tags_when_ticked(qapp, env, fmt):
    window, folder, _photos = env
    out = run_dialog(qapp, window, folder, fmt, keywords=True)
    ext = core_export.FORMATS[fmt]
    assert keywords_of(out / f"a{ext}") == ["kayak camping", "Tom & Jerry"]
    assert keywords_of(out / f"b{ext}") == ["sunset"]
    assert keywords_of(out / f"c{ext}") is None  # untagged: no packet at all


def test_the_dialog_writes_none_when_not_ticked(qapp, env):
    window, folder, _photos = env
    out = run_dialog(qapp, window, folder, "jpeg", keywords=False)
    assert [keywords_of(out / f"{n}.jpg") for n in "abc"] == [None, None, None]


def test_the_box_is_off_at_first_has_its_tooltip_and_is_remembered(qapp, state, env, settings):
    window, _folder, _photos = env
    assert ExportPrefs().tags_as_keywords is False and state.export_prefs().tags_as_keywords is False
    dialog = window.make_export_dialog()
    assert not dialog.keywords_row.isChecked() and dialog.keywords_row.text() == "Write tags as keywords"
    assert dialog.keywords_row.toolTip() == "So other programs and phones can search exported photos by your tags."
    dialog.keywords_row.setChecked(True)
    assert dialog.prefs().tags_as_keywords is True
    assert AppState(settings).export_prefs().tags_as_keywords is True
    again = window.make_export_dialog()
    assert again.keywords_row.isChecked()
    again.keywords_row.setChecked(False)
    assert AppState(settings).export_prefs().tags_as_keywords is False
    dialog.close()
    again.close()


# ---- shared galleries -------------------------------------------------------------------------------
def test_shared_gallery_files_never_carry_tags_even_with_the_box_ticked(qapp, state, tmp_path):
    photo = make_photo(tmp_path / "p.jpg")
    sidecar.save_tags(photo, ["private holiday"])
    state.set_export_prefs(ExportPrefs(tags_as_keywords=True))  # the user ticked it for exports
    files = share.render_share_files(photo, EditSettings(), core_galleries.SIZE_LARGE, datetime(2026, 1, 2, 3, 4, 5))
    for name in ("full", "view", "thumb"):
        data = getattr(files, name)
        assert b"private holiday" not in data and b"dc:subject" not in data and b"xpacket" not in data
        import io

        with Image.open(io.BytesIO(data)) as image:
            assert "xmp" not in image.info


def test_the_sharing_code_has_no_way_to_ask_for_keywords():
    assert inspect.signature(share.ShareRun).parameters["render"].default is share.render_share_files
    for module in (share, core_galleries, share_dialog, galleries_page):
        source = inspect.getsource(module)
        for word in ("keywords", "tags_as_keywords", "export_prefs", "xmp_packet", "load_tags"):
            assert word not in source, f"{module.__name__} mentions {word}"
    assert "export_prefs" in inspect.getsource(export_dialog_module)  # the one place the choice is read
