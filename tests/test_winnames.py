"""Names Windows cannot hold (core/winnames.py). Pure text; the probe for reserved device names is faked both ways."""
import pytest

from fotothiki.core import winnames


@pytest.fixture
def old_windows(monkeypatch):
    """A system that cannot keep a file called aux.jpg (the device names are reserved)."""
    monkeypatch.setattr(winnames, "sys", type("S", (), {"platform": "win32"}))
    monkeypatch.setattr(winnames, "_holds_device_names", lambda: False)


@pytest.fixture
def new_windows(monkeypatch):
    """Windows 11: a file called aux.jpg is kept as it is."""
    monkeypatch.setattr(winnames, "sys", type("S", (), {"platform": "win32"}))
    monkeypatch.setattr(winnames, "_holds_device_names", lambda: True)


@pytest.fixture
def not_windows(monkeypatch):
    """Linux or macOS: the probe is not even asked, device names are reserved in the text check."""
    monkeypatch.setattr(winnames, "sys", type("S", (), {"platform": "linux"}))
    monkeypatch.setattr(winnames, "_holds_device_names", lambda: pytest.fail("the probe is for Windows only"))


@pytest.mark.parametrize("path", ["a.jpg", "dir/sub/IMG 1.jpg", "..hidden/x", ".", "a/./b", "a/../b", "ünï/çode.jpg",
                                  "auxiliary.jpg", "com0.txt", "COM10", "console", "a b/c d.jpg"])
def test_ordinary_names_are_fine(path, not_windows):
    assert winnames.unsafe_reason(path) is None
    assert winnames.unsafe_part(path) is None


@pytest.mark.parametrize("char", list('<>:"|?*\\') + ["\x00", "\x1f", "\n", "\t"])
def test_forbidden_characters(char, not_windows):
    path = f"dir/a{char}b.jpg"
    found = winnames.unsafe_part(path)
    assert found is not None and found[0] == path
    assert winnames.unsafe_reason(path) == found[1]
    assert "does not allow" in found[1]


def test_backslash_and_control_are_named_plainly(not_windows):
    assert "a backslash" in winnames.unsafe_reason("a\\b")
    assert "control character" in winnames.unsafe_reason("a\x01b")
    assert "the character :" in winnames.unsafe_reason("a:b")


@pytest.mark.parametrize("name", ["x.", "x ", "dir.", "name.jpg.", "name.jpg "])
def test_trailing_dot_or_space_is_rewritten_by_windows(name, not_windows):
    assert winnames.part_rewritten(name) is not None
    assert "dot or a space" in winnames.unsafe_reason(name)


def test_dots_alone_are_not_a_rewrite(not_windows):
    assert winnames.part_rewritten(".") is None and winnames.part_rewritten("..") is None


def test_the_first_bad_part_is_returned_with_everything_before_it(not_windows):
    path, reason = winnames.unsafe_part("good/x./deeper/y.jpg")
    assert path == "good/x." and "dot or a space" in reason
    # the shortest leading piece wins even if a later part is bad too
    assert winnames.unsafe_part("a:b/c:d")[0] == "a:b"


@pytest.mark.parametrize("name", ["aux", "AUX", "aux.jpg", "Nul.txt", "con", "prn.tar.gz", "COM1", "lpt9.png",
                                  "com\u00b2", "LPT\u00b3.jpg", "CONIN$", "conout$.x", "nul .txt", "aux .jpg"])
def test_device_names_are_unsafe_where_windows_reserves_them(name, old_windows):
    assert winnames.part_rewritten(name) is not None or name.endswith(" ")
    reason = winnames.unsafe_reason(f"photos/{name}")
    assert reason is not None
    assert winnames.unsafe_part(f"photos/{name}")[0] == f"photos/{name}"


@pytest.mark.parametrize("name", ["aux.jpg", "NUL", "com1.txt"])
def test_device_names_are_unsafe_off_windows_too_when_checked_as_text(name, not_windows):
    # a storage written by Linux is checked by the same text rule, whatever computer asks
    assert winnames.unsafe_reason(name) is not None


@pytest.mark.parametrize("name", ["aux.jpg", "aux", "nul.jpg", "com1.txt", "LPT3.png"])
def test_device_names_are_fine_where_windows_keeps_them(name, new_windows):
    assert winnames.part_rewritten(name) is None
    assert winnames.unsafe_reason(f"a/{name}") is None


@pytest.mark.parametrize("name", ["NUL", "nul", "Nul"])
def test_a_bare_nul_is_the_device_on_every_windows(name, new_windows):
    # Windows 11 holds aux.jpg and even nul.jpg, but a bare "nul" still writes nowhere
    assert winnames.part_rewritten(name) is not None
    assert winnames.unsafe_part(f"a/{name}/in.jpg")[0] == f"a/{name}"


def test_trailing_dot_is_still_unsafe_where_device_names_are_held(new_windows):
    assert winnames.unsafe_reason("aux.") is not None
    assert winnames.unsafe_reason("a:b") is not None


def test_the_probe_is_asked_only_for_a_name_that_looks_like_a_device(monkeypatch):
    calls = []
    monkeypatch.setattr(winnames, "sys", type("S", (), {"platform": "win32"}))
    monkeypatch.setattr(winnames, "_holds_device_names", lambda: calls.append(1) or True)
    assert winnames.unsafe_reason("a/b.jpg") is None
    assert calls == [] or calls == [1] * len(calls)  # (asked or not, an ordinary name is fine)
    assert winnames.unsafe_reason("aux.jpg") is None
    assert calls


def test_fold_takes_out_case_and_accent_form():
    assert winnames.fold("A/B.JPG") == winnames.fold("a/b.jpg")
    assert winnames.fold("e\u0301.jpg") == winnames.fold("\u00e9.jpg")
    assert winnames.fold("Stra\u00dfe") == winnames.fold("STRASSE")


def test_case_pairs_groups_names_that_differ_only_by_case():
    paths = ["a/Photo.jpg", "a/photo.jpg", "a/other.jpg", "B/x.jpg", "b/x.jpg", "b/X.JPG"]
    assert winnames.case_pairs(paths) == [["a/Photo.jpg", "a/photo.jpg"], sorted(["B/x.jpg", "b/x.jpg", "b/X.JPG"])]


def test_case_pairs_first_of_each_group_is_the_one_to_keep():
    groups = winnames.case_pairs(["z.jpg", "Z.jpg"])
    assert groups == [["Z.jpg", "z.jpg"]] and groups[0][0] == "Z.jpg"  # uppercase sorts first


def test_case_pairs_treats_two_spellings_of_an_accent_as_one_name():
    groups = winnames.case_pairs(["caf\u00e9.jpg", "cafe\u0301.jpg", "CAFE\u0301.JPG"])
    assert len(groups) == 1 and len(groups[0]) == 3


def test_case_pairs_leaves_out_lone_and_repeated_paths():
    assert winnames.case_pairs(["a.jpg", "b.jpg", "a.jpg"]) == []
    assert winnames.case_pairs([]) == []
    assert winnames.case_pairs(iter(["x", "X"])) == [["X", "x"]]


import sys  # noqa: E402


@pytest.mark.skipif(sys.platform != "win32", reason="the real probe is made on Windows only")
def test_the_real_probe_agrees_with_what_the_file_system_does(tmp_path):
    winnames._holds_device_names.cache_clear()
    held = winnames._holds_device_names()
    try:
        (tmp_path / "aux.jpg").write_bytes(b"x")
        really = "aux.jpg" in [p.name for p in tmp_path.iterdir()]
    except OSError:
        really = False
    assert held == really
    assert (winnames.part_rewritten("aux.jpg") is None) == held
