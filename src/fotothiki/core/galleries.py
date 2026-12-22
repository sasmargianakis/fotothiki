"""Settings, the local record and the wording for shared galleries. No Qt.

The server's address and the defaults are in ``galleries.json`` in the settings folder; the upload key is
in the keychain (``core.secrets``) and never in that file. ``shared_galleries.json`` remembers, for every
gallery this computer made or added to, its title and link, which source photo became which uploaded name
(so sharing the same photo again replaces it), and the last list the server gave (so the page has
something to show when the server is away).
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from . import secrets
from .galleryclient import normalize_address
from .importer import date_range_text
from .paths import config_dir
from . import fsutil

CONFIG_FILE = "galleries.json"
RECORD_FILE = "shared_galleries.json"
KEY_NAME = "gallery-upload-key"

DAY_CHOICES = (7, 14, 30, 60, 90)
DEFAULT_DAYS = 30
SIZE_LARGE, SIZE_FULL = "large", "full"
SIZES = (SIZE_LARGE, SIZE_FULL)
DEFAULT_TITLE = "Photos"
TITLE_MAX = 120

_MONTHS_SHORT = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_MONTHS_LONG = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
                "October", "November", "December")
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class GalleryConfig:
    address: str = ""
    default_days: int = DEFAULT_DAYS
    default_size: str = SIZE_LARGE

    @property
    def host(self) -> str:
        return self.address.split("://", 1)[-1]


def _atomic_write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, indent=1, sort_keys=True)
        fsutil.replace(tmp, path)
    except BaseException:
        try:
            fsutil.remove_file(tmp)
        except FileNotFoundError:
            pass
        raise


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load_config() -> GalleryConfig:
    data = _read_json(config_dir() / CONFIG_FILE)
    default = GalleryConfig()
    days = data.get("default_days")
    size = data.get("default_size")
    address = data.get("address")
    return GalleryConfig(
        address=address if isinstance(address, str) else default.address,
        default_days=days if days in DAY_CHOICES else default.default_days,
        default_size=size if size in SIZES else default.default_size,
    )


def save_config(config: GalleryConfig) -> None:
    _atomic_write(config_dir() / CONFIG_FILE, {
        "address": config.address, "default_days": config.default_days, "default_size": config.default_size})


def _origin(address: str) -> str:
    try:
        return normalize_address(address)
    except ValueError:
        return ""


def key_name(address: str) -> str:
    """The keychain name of the key for one server: ``gallery-upload-key@https://host[:port]``."""
    return f"{KEY_NAME}@{_origin(address)}"


def get_key(address: str) -> str:
    """The key saved for this server's origin. The old unscoped key belongs to the address saved in
    ``galleries.json`` and is returned for that address only; never for another server."""
    origin = _origin(address)
    if not origin:
        return ""
    scoped = secrets.get_secret(key_name(origin))
    if scoped:
        return scoped
    if origin == _origin(load_config().address):
        return secrets.get_secret(KEY_NAME) or ""
    return ""


def set_key(address: str, key: str) -> None:
    """Save the key for this server only (an old unscoped entry is left where it is)."""
    origin = _origin(address)
    if not origin:
        raise ValueError("The address is not valid.")
    secrets.set_secret(key_name(origin), key)


# ---------------------------------------------------------------------------
# The local record
# ---------------------------------------------------------------------------
class Record:
    """Per gallery slug: title, url, source path -> uploaded name, and the server's last word on it.

    The upload job writes to it on its worker thread while the GUI thread syncs it with the server's list,
    so every method holds one lock."""

    def __init__(self, path: Path | None = None):
        self._path = path
        self._lock = threading.RLock()
        self._galleries: dict[str, dict[str, Any]] = {}
        self.load()

    @property
    def path(self) -> Path:
        return self._path or config_dir() / RECORD_FILE

    def load(self) -> None:
        raw = _read_json(self.path).get("galleries")
        with self._lock:
            self._galleries = {k: v for k, v in raw.items() if isinstance(v, dict)} if isinstance(raw, dict) else {}

    def save(self) -> None:
        with self._lock:
            _atomic_write(self.path, {"galleries": self._galleries})

    def slugs(self) -> list[str]:
        with self._lock:
            return list(self._galleries)

    def has(self, slug: str) -> bool:
        with self._lock:
            return slug in self._galleries

    def entry(self, slug: str) -> dict[str, Any]:
        with self._lock:
            return self._galleries.setdefault(slug, {"title": "", "url": "", "sources": {}, "info": {}})

    def remember(self, gallery: dict[str, Any]) -> None:
        """Keep what the server said about a gallery (without its photos)."""
        with self._lock:
            entry = self.entry(gallery["slug"])
            entry["title"] = gallery.get("title", entry.get("title", ""))
            entry["url"] = gallery.get("url", entry.get("url", ""))
            entry["info"] = {k: v for k, v in gallery.items() if k != "photos"}

    def sources(self, slug: str) -> dict[str, str]:
        with self._lock:
            return dict(self._galleries.get(slug, {}).get("sources", {}))

    def set_source(self, slug: str, source: Path | str, name: str) -> None:
        with self._lock:
            self.entry(slug).setdefault("sources", {})[str(source)] = name

    def clear(self) -> None:
        with self._lock:
            self._galleries = {}

    def forget(self, slug: str) -> None:
        with self._lock:
            self._galleries.pop(slug, None)

    def cached_list(self) -> list[dict[str, Any]]:
        """The last list the server gave, for the galleries still in the record."""
        with self._lock:
            out = [dict(e["info"]) for e in self._galleries.values() if e.get("info", {}).get("slug")]
        return sorted(out, key=lambda g: g.get("created_at", ""), reverse=True)

    def sync(self, galleries: list[dict[str, Any]], keep: Iterable[str] = ()) -> None:
        """Take a fresh list from the server: remember each, and drop the ones that are gone from it.
        ``keep``: slugs to hold on to anyway (a gallery the running job has just made may be newer than
        the list)."""
        live = {g["slug"] for g in galleries} | set(keep)
        with self._lock:
            for gallery in galleries:
                self.remember(gallery)
            for slug in [s for s in self._galleries if s not in live]:
                del self._galleries[slug]


# ---------------------------------------------------------------------------
# Titles, names, dates
# ---------------------------------------------------------------------------
_LEADING_DATE = re.compile(r"^(?:\d{2}-\d{2}-\d{4}|\d{4}-\d{2}-\d{2})[\s_-]*")


def title_from_folder(name: str) -> str:
    """The folder's name without a leading date (dd-mm-YYYY or YYYY-MM-DD) and the spaces, dashes and
    underscores after it; "Photos" when nothing is left."""
    text = _LEADING_DATE.sub("", name.strip()).strip()
    return (text or DEFAULT_TITLE)[:TITLE_MAX]


_BAD_NAME = re.compile(r"[^A-Za-z0-9 ._()+-]")


def upload_name(stem: str, taken: set[str]) -> str:
    """``<stem>.jpg`` made valid for the server, with ``-2``, ``-3`` ... until its lower-case form is not in
    ``taken`` (a set of lower-case names)."""
    base = _BAD_NAME.sub("_", stem).strip().lstrip(".") or "photo"
    base = base[: 120 - len(".jpg") - 5]
    name, n = base + ".jpg", 1
    while name.lower() in taken:
        n += 1
        name = f"{base}-{n}.jpg"
    return name


def short_date(day: date) -> str:
    """``3 Dec 2026``."""
    return f"{day.day} {_MONTHS_SHORT[day.month - 1]} {day.year}"


def long_date(day: date) -> str:
    """``Sunday 3 January 2027``."""
    return f"{_WEEKDAYS[day.weekday()]} {day.day} {_MONTHS_LONG[day.month - 1]} {day.year}"


def expiry_date(today: date, days: int) -> date:
    return today + timedelta(days=days)


def keep_longer_date(expires_on: date, today: date, days: int) -> date:
    return max(expires_on, today) + timedelta(days=days)


def parse_day(text: str) -> date | None:
    try:
        return date.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def size_text(n: int) -> str:
    """``2.1 GB``, ``412 MB``, ``30 KB`` (decimal units, as the rest of the app)."""
    if n >= 100_000_000_000:
        return f"{n / 1e9:.0f} GB"
    if n >= 1_000_000_000:
        return f"{n / 1e9:.1f} GB"
    if n >= 1_000_000:
        return f"{n / 1e6:.0f} MB"
    return f"{n / 1e3:.0f} KB"


def server_summary(status: dict[str, Any]) -> str:
    return f"{size_text(int(status.get('used_bytes', 0)))} used, {size_text(int(status.get('free_bytes', 0)))} free"


def details_text(gallery: dict[str, Any]) -> str:
    """``128 photos · 3 Dec 2026 · opened 5 times, 2 zip downloads, 14 photos saved`` (zero parts left out)."""
    parts = [plural(int(gallery.get("photos_count", 0)), "photo")]
    first, last = parse_day(gallery.get("date_from", "")), parse_day(gallery.get("date_to", ""))
    if first and last:
        parts.append(date_range_text(first, last))
    views = int(gallery.get("views", 0))
    if views == 0:
        parts.append("not opened yet")
    else:
        bits = [f"opened {plural(views, 'time')}"]
        zips, saved = int(gallery.get("zip_downloads", 0)), int(gallery.get("photo_downloads", 0))
        if zips:
            bits.append(plural(zips, "zip download"))
        if saved:
            bits.append(f"{plural(saved, 'photo')} saved")
        parts.append(", ".join(bits))
    return " · ".join(parts)


def expiry_texts(gallery: dict[str, Any], today: date) -> tuple[str, str, bool]:
    """(main line, grey line, warn). "Deletes on 3 Jan 2027" / "in 30 days"; orange from one day out."""
    day = parse_day(gallery.get("expires_on", ""))
    if day is None:
        return "", "", False
    left = (day - today).days
    if left <= 0:
        return "Deletes today", short_date(day), True
    if left == 1:
        return "Deletes tomorrow", short_date(day), True
    return f"Deletes on {short_date(day)}", f"in {left} days", False


def gallery_counts_text(galleries: list[dict[str, Any]], used_bytes: int | None) -> str:
    text = plural(len(galleries), "gallery", "galleries")
    return f"{text} · {size_text(used_bytes)} on the server" if used_bytes is not None else text


def with_defaults(config: GalleryConfig, days: int | None = None, size: str | None = None,
                  address: str | None = None) -> GalleryConfig:
    return replace(config,
                   default_days=days if days in DAY_CHOICES else config.default_days,
                   default_size=size if size in SIZES else config.default_size,
                   address=config.address if address is None else address)
