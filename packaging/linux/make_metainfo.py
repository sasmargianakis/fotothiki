#!/usr/bin/env python3
"""Write the AppStream description of the app, which Linux software catalogues read.

    python3 packaging/linux/make_metainfo.py <output.xml>

The versions and dates come from CHANGELOG.md, and the pictures from the tag of the newest version, so nothing here
has to be edited for a release. Standard library only: it runs in the AppImage build.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from xml.sax.saxutils import escape

REPO = Path(__file__).resolve().parents[2]
APP_ID = "com.fotothiki.Fotothiki"
SOURCE = "https://github.com/sasmargianakis/fotothiki"
RAW = "https://raw.githubusercontent.com/sasmargianakis/fotothiki"

SUMMARY = "Edit RAW photos and organise them in folders"
PARAGRAPHS = (
    "Fotothiki takes photos from the camera card to the delivered client gallery. Your photos stay ordinary files in "
    "ordinary folders: there is no catalogue, no account and no subscription.",
    "It is a free alternative to Lightroom for everyday work, and is used every day in a photography business.",
)
FEATURES = (
    "Develop RAW and JPEG photos with light sliders, one-click Auto and effects",
    "Import Lightroom develop presets and apply them to a photo, a selection or a folder",
    "Crop, straighten, remove spots and merge panoramas",
    "Tag photos, name people and find duplicates; faces are recognised on your computer only",
    "Export several sizes at once and share galleries on a server of your own",
    "Encrypted backup to SFTP storage, and sync between your computers (with restic, Unison and OpenSSH)",
)
SCREENSHOTS = (
    ("browse.jpg", "Browsing a folder of photos"),
    ("edit.jpg", "The Edit panel with light sliders"),
    ("crop.jpg", "The Crop tool with social-media shapes"),
    ("sync.jpg", "The preview of a sync between two computers"),
)


def releases(changelog: str) -> list[tuple[str, str]]:
    """(version, date) of every published version in the changelog, newest first."""
    return re.findall(r"^## (\d+\.\d+\.\d+) \((\d{4}-\d{2}-\d{2})\)$", changelog, re.M)


def metainfo(changelog: str) -> str:
    versions = releases(changelog)
    if not versions:
        raise ValueError("no version with a date in CHANGELOG.md")
    newest = versions[0][0]
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<component type="desktop-application">',
        f"  <id>{APP_ID}</id>",
        "  <name>Fotothiki</name>",
        f"  <summary>{escape(SUMMARY)}</summary>",
        "  <metadata_license>CC0-1.0</metadata_license>",
        "  <project_license>GPL-3.0-or-later</project_license>",
        '  <developer id="com.fotothiki">',
        "    <name>Stylianos Asmargianakis, Guru-host</name>",
        "  </developer>",
        "  <description>",
        *(f"    <p>{escape(p)}</p>" for p in PARAGRAPHS),
        "    <ul>",
        *(f"      <li>{escape(f)}</li>" for f in FEATURES),
        "    </ul>",
        "  </description>",
        '  <launchable type="desktop-id">fotothiki.desktop</launchable>',
        "  <provides>",
        "    <binary>fotothiki</binary>",
        "  </provides>",
        "  <categories>",
        "    <category>Graphics</category>",
        "    <category>Photography</category>",
        "  </categories>",
        "  <keywords>",
        *(f"    <keyword>{k}</keyword>" for k in ("photo", "RAW", "photography", "Lightroom", "backup", "gallery")),
        "  </keywords>",
        '  <url type="homepage">https://fotothiki.com/</url>',
        '  <url type="help">https://fotothiki.com/docs/</url>',
        '  <url type="faq">https://fotothiki.com/docs/faq/</url>',
        f'  <url type="bugtracker">{SOURCE}/issues</url>',
        f'  <url type="vcs-browser">{SOURCE}</url>',
        "  <screenshots>",
    ]
    for i, (name, caption) in enumerate(SCREENSHOTS):
        lines += [
            '    <screenshot type="default">' if i == 0 else "    <screenshot>",
            f"      <caption>{escape(caption)}</caption>",
            f"      <image>{RAW}/v{newest}/docs/images/{name}</image>",
            "    </screenshot>",
        ]
    lines += [
        "  </screenshots>",
        '  <content_rating type="oars-1.1" />',
        "  <releases>",
        *(f'    <release version="{v}" date="{d}">\n      <url>{SOURCE}/releases/tag/v{v}</url>\n    </release>'
          for v, d in versions),
        "  </releases>",
        "</component>",
    ]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: make_metainfo.py <output.xml>")
    text = metainfo((REPO / "CHANGELOG.md").read_text(encoding="utf-8"))
    Path(sys.argv[1]).write_text(text, encoding="utf-8")
