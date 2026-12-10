import json

import pytest

from fotothiki.core.presets import (
    custom_width_preset,
    default_presets,
    load_presets,
    original_preset,
    parse_presets,
    user_presets_path,
)


@pytest.fixture(autouse=True)
def cfg(tmp_path, monkeypatch):
    d = tmp_path / "cfg"
    monkeypatch.setenv("FOTOTHIKI_CONFIG_DIR", str(d))
    return d


def _write(cfg, data):
    cfg.mkdir(parents=True, exist_ok=True)
    text = data if isinstance(data, str) else json.dumps(data)
    (cfg / "export_presets.json").write_text(text)
    return text


def test_first_load_creates_user_file(cfg):
    presets, problem = load_presets()
    assert problem is None
    assert user_presets_path() == cfg / "export_presets.json"
    assert (cfg / "export_presets.json").exists()
    assert [p.id for p in presets] == [
        "facebook-feed", "facebook-story", "instagram-square", "instagram-portrait",
        "instagram-landscape", "instagram-story", "tiktok-vertical",
    ]
    by = {p.id: p for p in presets}
    assert by["facebook-feed"].mode == "long_edge" and by["facebook-feed"].long_edge == 2048
    assert (by["instagram-landscape"].width, by["instagram-landscape"].height) == (1080, 566)
    assert by["instagram-square"].group == "Instagram" and by["instagram-square"].name == "Square"


def test_missing_file_is_recreated(cfg):
    load_presets()
    (cfg / "export_presets.json").unlink()
    presets, problem = load_presets()
    assert problem is None and len(presets) == 7
    assert (cfg / "export_presets.json").exists()


def test_user_edits_are_honoured(cfg):
    _write(cfg, {"version": 1, "presets": [
        {"id": "mine", "group": "Me", "name": "Small", "mode": "long_edge", "long_edge": 800}]})
    presets, problem = load_presets()
    assert problem is None
    assert [p.id for p in presets] == ["mine"] and presets[0].long_edge == 800


@pytest.mark.parametrize("bad", [
    "{not json",
    "[]",
    json.dumps({"version": 1}),
    json.dumps({"version": 2, "presets": []}),
    json.dumps({"version": 1, "presets": []}),
    json.dumps({"version": 1, "presets": [{"id": "a", "name": "A", "mode": "weird"}]}),
    json.dumps({"version": 1, "presets": [{"id": "Bad Id!", "name": "A", "mode": "long_edge", "long_edge": 800}]}),
])
def test_invalid_file_gives_defaults_and_problem_and_is_untouched(cfg, bad):
    text = _write(cfg, bad)
    presets, problem = load_presets()
    assert problem and str(cfg / "export_presets.json") in problem
    assert [p.id for p in presets] == [p.id for p in default_presets()]
    assert (cfg / "export_presets.json").read_text() == text


def _p(**kw):
    d = {"id": "a", "group": "G", "name": "A", "mode": "long_edge", "long_edge": 800}
    d.update(kw)
    return d


def test_duplicate_ids_rejected():
    with pytest.raises(ValueError, match="duplicate"):
        parse_presets(json.dumps({"version": 1, "presets": [_p(), _p(name="B")]}))


@pytest.mark.parametrize("kw", [
    {"long_edge": 15}, {"long_edge": 20001}, {"long_edge": "big"}, {"long_edge": 800.5}, {"long_edge": True},
    {"mode": "exact", "width": 1080}, {"mode": "exact", "width": 10, "height": 1080},
    {"mode": "exact", "width": 1080, "height": 30000},
])
def test_value_range_validation(kw):
    with pytest.raises(ValueError):
        parse_presets(json.dumps({"version": 1, "presets": [_p(**kw)]}))


def test_range_edges_accepted():
    parse_presets(json.dumps({"version": 1, "presets": [_p(long_edge=16), _p(id="b", long_edge=20000)]}))


def test_builtin_presets():
    o = original_preset()
    assert o.id == "original" and o.mode == "original"
    c = custom_width_preset(1600)
    assert c.id == "custom-1600w" and c.mode == "width" and c.width == 1600
    for bad in (15, 20001):
        with pytest.raises(ValueError):
            custom_width_preset(bad)
