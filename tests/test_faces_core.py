"""The face maths, the names in the sidecar, the record and the guessing: no models needed, except the
last tests, which are skipped where the models or ONNX Runtime are not installed."""

from pathlib import Path

import numpy as np
import pytest

from fotothiki.core import faceindex, facematch, faces, facetags, sidecar
from fotothiki.core.develop import EditSettings
from fotothiki.core.faces import Face
from fotothiki.core.facetags import FaceTag
from fotothiki.core.library import PhotoInfo

from people_support import BOX_A, BOX_B, make_photo, vector


# ---- geometry ---------------------------------------------------------------------------------
def test_iou():
    assert faces.iou((0, 0, 1, 1), (0, 0, 1, 1)) == pytest.approx(1.0)
    assert faces.iou((0, 0, 1, 1), (2, 2, 1, 1)) == 0.0
    assert faces.iou((0, 0, 2, 2), (1, 1, 2, 2)) == pytest.approx(1 / 7)


def test_similarity_transform_recovers_a_turn_scale_and_shift():
    rng = np.random.default_rng(1)
    src = rng.uniform(0, 100, (5, 2))
    angle, scale, shift = 0.4, 1.7, np.array([12.0, -30.0])
    rot = np.array([[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]])
    dst = scale * src @ rot.T + shift
    matrix = faces.similarity_transform(src, dst)
    assert np.allclose(matrix[:, :2], scale * rot, atol=1e-9)
    assert np.allclose(matrix[:, 2], shift, atol=1e-9)
    # never a mirror image, even when that would fit the points better
    mirrored = src * [-1, 1]
    assert np.linalg.det(faces.similarity_transform(src, mirrored)[:, :2]) > 0


def test_align_puts_the_eyes_where_the_model_expects_them():
    image = np.zeros((400, 600, 3), dtype=np.uint8)
    points = np.array([[200, 150], [300, 170], [245, 215], [205, 265], [285, 280]], dtype=float)
    for x, y in points[:2]:  # a white dot on each eye
        image[int(y) - 3:int(y) + 4, int(x) - 3:int(x) + 4] = 255
    out = faces.align(image, points)
    assert out.shape == (112, 112, 3)
    bright = np.argwhere(out[:, :, 0] > 128)
    left = bright[bright[:, 1] < 56].mean(axis=0)
    right = bright[bright[:, 1] >= 56].mean(axis=0)
    assert np.allclose(left[::-1], [38.3, 51.7], atol=4) and np.allclose(right[::-1], [73.5, 51.5], atol=4)


def test_tiles_cover_the_picture_and_overlap():
    assert faces._tile_starts(640) == [0] and faces._tile_starts(500) == [0]
    for length in (641, 853, 1280, 1281, 2000):
        starts = faces._tile_starts(length)
        assert starts[0] == 0 and starts[-1] == length - 640
        assert all(b - a <= 480 for a, b in zip(starts, starts[1:]))


def test_nms_keeps_the_best_of_overlapping_finds():
    def find(x, y, w, score):
        return np.array([x, y, w, w], dtype=float), np.zeros((5, 2)), score

    kept = faces._nms([find(0, 0, 100, 0.9), find(5, 5, 100, 0.95), find(300, 0, 50, 0.85),
                       find(20, 20, 30, 0.99)])  # the last lies inside the first two: the same face, smaller
    assert sorted(round(k[2], 2) for k in kept) == [0.85, 0.99]


# ---- names in the sidecar ------------------------------------------------------------------------
def test_tags_round_trip_and_bad_entries_are_dropped(tmp_path):
    photo = make_photo(tmp_path / "a.jpg")
    tags = [FaceTag(BOX_A, "Maria"), FaceTag(BOX_B, rejected=("Maria", "Nikos")),
            FaceTag((0.4, 0.4, 0.1, 0.1), hidden=True), FaceTag((0.5, 0.5, 0.1, 0.1))]  # the last says nothing
    facetags.save(photo, tags)
    assert facetags.load(photo) == tags[:3]
    sidecar.save_faces(photo, [{"box": [0, 0, 2, 1], "name": "x"}, {"name": "y"}, "junk",
                               {"box": [0.1, 0.1, 0.2, 0.2], "name": "  Ok   name "}])
    assert facetags.load(photo) == [FaceTag((0.1, 0.1, 0.2, 0.2), "Ok name")]
    facetags.save(photo, [])
    assert not sidecar.sidecar_path(photo).exists() and not sidecar.sidecar_path(photo).parent.exists()


def test_edits_and_faces_share_the_file(tmp_path):
    photo = make_photo(tmp_path / "a.jpg")
    sidecar.save_edits(photo, EditSettings(exposure=1))
    facetags.save(photo, [FaceTag(BOX_A, "Maria")])
    assert sidecar.load_edits(photo).exposure == 1 and facetags.load(photo)[0].name == "Maria"
    sidecar.save_edits(photo, EditSettings())  # no edits any more: the name keeps the file
    assert sidecar.load_edits(photo).is_default() and facetags.load(photo)[0].name == "Maria"
    facetags.save(photo, [])
    assert not sidecar.sidecar_path(photo).exists()
    sidecar.save_edits(photo, EditSettings(contrast=5))
    facetags.save(photo, [])  # taking the last name off leaves the edits
    assert sidecar.load_edits(photo).contrast == 5


def test_match_pairs_each_tag_with_its_face():
    tags = [FaceTag(BOX_B, "Nikos"), FaceTag(BOX_A, "Maria"), FaceTag((0.8, 0.8, 0.1, 0.1), "Far", manual=True)]
    near_a = (BOX_A[0] + 0.01, BOX_A[1], BOX_A[2], BOX_A[3])
    assert facetags.match(tags, [near_a, BOX_B]) == {1: 0, 0: 1}


def test_renamed_merges_and_never_refuses_the_own_name():
    tags = [FaceTag(BOX_A, "Maria"), FaceTag(BOX_B, "Mary", rejected=("Maria",))]
    out = facetags.renamed(tags, "Maria", "Mary")
    assert out == [FaceTag(BOX_A, "Mary"), FaceTag(BOX_B, "Mary")]


# ---- the record -------------------------------------------------------------------------------------
def _info(path: Path) -> PhotoInfo:
    st = path.stat()
    return PhotoInfo(path, path.stem, "JPG", st.st_mtime_ns, st.st_size)


def _face(box, person, variant=0) -> Face:
    return Face(box=box, score=0.9, points=(), embedding=vector(person, variant))


def test_index_put_tag_and_snapshot(tmp_path):
    index = faceindex.FaceIndex(tmp_path / "faces.sqlite")
    photo = make_photo(tmp_path / "a.jpg")
    info = _info(photo)
    assert not index.known(photo, info.size, info.mtime_ns) and index.tags_stamp(photo) is None
    index.put(info, [(_face(BOX_A, 1), FaceTag(BOX_A, "Maria")), (_face(BOX_B, 2), None)], tags_ns=7)
    assert index.known(photo, info.size, info.mtime_ns) and index.tags_stamp(photo) == 7
    rows = index.faces(photo)
    assert [(r.name, r.box) for r in rows] == [("Maria", BOX_A), ("", BOX_B)]
    index.set_face(rows[1].id, "", ("Maria",), True)
    assert [r.name for r in index.faces(photo)] == ["Maria"] and len(index.faces(photo, hidden=True)) == 2
    assert index.tags(photo) == [FaceTag(BOX_A, "Maria"), FaceTag(BOX_B, rejected=("Maria",), hidden=True)]
    snap = index.snapshot()
    assert snap.names == ("Maria",) and snap.embeddings.shape == (1, 128) and snap.paths[int(snap.photo_ids[0])] == photo
    assert index.people() == {"Maria": 1}
    index.close()
    again = faceindex.FaceIndex(tmp_path / "faces.sqlite")  # it is on disk
    assert again.people() == {"Maria": 1}
    again.close()


def test_index_follows_moves_and_forgets(tmp_path):
    index = faceindex.FaceIndex(tmp_path / "faces.sqlite")
    a, b = make_photo(tmp_path / "x" / "a.jpg"), make_photo(tmp_path / "x" / "b.jpg", colour=(1, 2, 3))
    for photo in (a, b):
        index.put(_info(photo), [(_face(BOX_A, 1), FaceTag(BOX_A, "Maria"))], 0)
    index.relink([(a, tmp_path / "y" / "a2.jpg")])
    assert sorted(index.photos_named("Maria")) == sorted([tmp_path / "y" / "a2.jpg", b])
    index.relink_folder(tmp_path / "x", tmp_path / "z")
    assert tmp_path / "z" / "b.jpg" in index.photos_named("Maria")
    assert index.prune({str(tmp_path / "z" / "b.jpg")}, [tmp_path / "y", tmp_path / "z"]) == 1
    assert index.photos_named("Maria") == [tmp_path / "z" / "b.jpg"]
    index.forget([tmp_path / "z" / "b.jpg"])
    assert index.photo_count() == 0 and index.people() == {}
    index.close()


def test_index_adopts_a_photo_moved_outside_the_app(tmp_path):
    index = faceindex.FaceIndex(tmp_path / "faces.sqlite")
    photo = make_photo(tmp_path / "a.jpg")
    info = _info(photo)
    index.put(info, [(_face(BOX_A, 1), FaceTag(BOX_A, "Maria"))], 0)
    copy = tmp_path / "copy.jpg"
    copy.write_bytes(photo.read_bytes())
    import os
    os.utime(copy, ns=(info.mtime_ns, info.mtime_ns))
    assert not index.adopt(copy, info.size, info.mtime_ns)  # the first is still there: this is a copy
    photo.unlink()
    assert index.adopt(copy, info.size, info.mtime_ns)
    assert index.photos_named("Maria") == [copy]
    index.close()


def test_retag_brings_names_in_from_the_sidecar(tmp_path):
    index = faceindex.FaceIndex(tmp_path / "faces.sqlite")
    photo = make_photo(tmp_path / "a.jpg")
    index.put(_info(photo), [(_face(BOX_A, 1), None), (_face(BOX_B, 2), FaceTag(BOX_B, "Old"))], 0)
    assert index.retag(photo, [FaceTag(BOX_A, "Maria")], 5)
    assert [(r.name) for r in index.faces(photo)] == ["Maria", ""] and index.tags_stamp(photo) == 5
    # a frame drawn on another computer has no face here: the photo must be looked at again
    assert not index.retag(photo, [FaceTag((0.8, 0.8, 0.1, 0.1), "Far", manual=True)], 6)
    index.close()


def test_a_broken_record_is_made_anew(tmp_path):
    file = tmp_path / "faces.sqlite"
    file.write_bytes(b"this is not a database")
    index = faceindex.FaceIndex(file)
    assert index.photo_count() == 0
    index.close()


# ---- guessing ------------------------------------------------------------------------------------------
def _snapshot(tmp_path, faces_by_photo):
    index = faceindex.FaceIndex(tmp_path / "faces.sqlite")
    for i, entries in enumerate(faces_by_photo):
        photo = make_photo(tmp_path / f"p{i}.jpg", colour=(i, i, i))
        index.put(_info(photo), [(_face((0.1 * j + 0.05, 0.1, 0.08, 0.1), person, variant),
                                  FaceTag((0.1 * j + 0.05, 0.1, 0.08, 0.1), name, tuple(refused)) if name or refused else None)
                                 for j, (person, variant, name, refused) in enumerate(entries)], 0)
    return index


def test_guesses_follow_the_named_faces(tmp_path):
    index = _snapshot(tmp_path, [
        [(1, 0, "Maria", ())], [(2, 0, "Nikos", ())],
        [(1, 1, "", ()), (2, 1, "", ()), (3, 0, "", ())],  # Maria, Nikos and a stranger
        [(1, 2, "", ("Maria",))],  # looks like Maria, but the user said no
    ])
    snap = index.snapshot()
    found = facematch.guesses(snap)
    by_name = sorted(g.name for g in found.values())
    assert by_name == ["Maria", "Nikos"] and all(g.score > facematch.GUESS_MIN for g in found.values())
    people = facematch.photos_by_person(snap, found)
    assert people["Maria"].confirmed == [tmp_path / "p0.jpg"]
    assert [p for p, _ in people["Maria"].guesses] == [tmp_path / "p2.jpg"]
    index.close()


def test_a_photo_with_a_named_face_is_not_also_a_guess(tmp_path):
    index = _snapshot(tmp_path, [[(1, 0, "Maria", ()), (1, 1, "", ())], [(1, 2, "", ())]])
    snap = index.snapshot()
    people = facematch.photos_by_person(snap, facematch.guesses(snap))
    assert people["Maria"].confirmed == [tmp_path / "p0.jpg"]
    assert [p for p, _ in people["Maria"].guesses] == [tmp_path / "p1.jpg"]
    index.close()


def test_score_wants_a_steady_resemblance():
    faces_ = np.stack([vector(1, 0)])
    one_lucky = np.stack([vector(1, 0), vector(5), vector(6), vector(7)])
    steady = np.stack([vector(1, 1), vector(1, 2), vector(1, 3), vector(7)])
    assert facematch._scores(faces_, steady)[0] > facematch._scores(faces_, one_lucky)[0]


# ---- the real models (skipped where they are not installed) ---------------------------------------------
needs_models = pytest.mark.skipif(not faces.available(), reason=faces.problem())


@needs_models
def test_no_faces_in_a_plain_picture():
    engine = faces.engine()
    picture = np.full((900, 1400, 3), 120, dtype=np.uint8)
    assert engine.detect(picture) == [] and engine.analyse(picture) == []


@needs_models
def test_embedding_is_128_numbers_of_unit_length():
    engine = faces.engine()
    rng = np.random.default_rng(2)
    vector_ = engine.embed_aligned(rng.integers(0, 255, (112, 112, 3), dtype=np.uint8))
    assert vector_.shape == (128,) and vector_.dtype == np.float32
    assert float(np.linalg.norm(vector_)) == pytest.approx(1.0, abs=1e-5)


@needs_models
def test_a_drawn_frame_gets_numbers_even_where_no_face_is_found():
    engine = faces.engine()
    picture = np.full((600, 800, 3), 90, dtype=np.uint8)
    face = engine.face_at(picture, (0.3, 0.3, 0.2, 0.25))
    assert face.box == (0.3, 0.3, 0.2, 0.25) and len(face.points) == 5 and face.embedding.shape == (128,)
