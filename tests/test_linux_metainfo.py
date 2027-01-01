"""The Linux app description (packaging/linux/make_metainfo.py) and the package metadata stay true at a release."""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import tomllib
from pathlib import Path
from xml.etree import ElementTree

import pytest

from fotothiki import __version__

REPO = Path(__file__).parents[1]
_spec = importlib.util.spec_from_file_location("make_metainfo", REPO / "packaging/linux/make_metainfo.py")
make_metainfo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(make_metainfo)


@pytest.fixture
def text() -> str:
    return make_metainfo.metainfo((REPO / "CHANGELOG.md").read_text(encoding="utf-8"))


def test_the_newest_release_is_this_version(text):
    root = ElementTree.fromstring(text)
    versions = [r.get("version") for r in root.iter("release")]
    assert versions[0] == __version__
    assert versions == sorted(versions, key=lambda v: [int(n) for n in v.split(".")], reverse=True)


def test_every_screenshot_is_in_the_repository(text):
    images = [i.text for i in ElementTree.fromstring(text).iter("image")]
    assert images
    for url in images:
        assert f"/v{__version__}/" in url
        assert (REPO / url.split(f"/v{__version__}/")[1]).is_file(), url


def test_a_changelog_without_versions_is_refused():
    with pytest.raises(ValueError):
        make_metainfo.metainfo("# Changelog\n\n## Unreleased\n")


@pytest.mark.skipif(shutil.which("appstreamcli") is None, reason="appstreamcli is not installed")
def test_appstreamcli_accepts_it(text, tmp_path):
    file = tmp_path / f"{make_metainfo.APP_ID}.metainfo.xml"
    file.write_text(text, encoding="utf-8")
    result = subprocess.run(["appstreamcli", "validate", "--no-net", str(file)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_package_names_every_desktop_system_and_the_website():
    project = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    for system in ("Linux", "macOS", "Windows"):
        assert system in project["description"]
    assert any("Microsoft :: Windows" in c for c in project["classifiers"])
    assert project["urls"]["Homepage"] == "https://fotothiki.com/"
