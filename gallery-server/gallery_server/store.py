"""Photo names, slugs and files on disk."""
from __future__ import annotations

import logging
import re
import secrets
import shutil
import string
import sys
from pathlib import Path

log = logging.getLogger("gallery_server.store")
KINDS = ("full", "view", "thumb")
MAX_FULL_BYTES = 60 * 1024 * 1024
SLUG_LENGTH = 11
_SLUG_CHARS = string.ascii_letters + string.digits
_SLUG_RE = re.compile(r"[A-Za-z0-9]{11}")
_NAME_RE = re.compile(r"[A-Za-z0-9 ._()+-]{1,120}")


def new_slug() -> str:
    return "".join(secrets.choice(_SLUG_CHARS) for _ in range(SLUG_LENGTH))


def valid_slug(slug: str) -> bool:
    return _SLUG_RE.fullmatch(slug) is not None


def valid_name(name: str) -> bool:
    return (
        _NAME_RE.fullmatch(name) is not None
        and name.endswith(".jpg")
        and not name.startswith(".")
    )


_EDITION_RE = re.compile(r"[0-9a-f]{16,32}")
_FILE_RE = re.compile(r"(.+\.jpg)(?:\.g([0-9a-f]{16,32}))?")


def valid_edition(edition: str) -> bool:
    return _EDITION_RE.fullmatch(edition) is not None


def photo_path(photos_dir: Path, slug: str, kind: str, name: str, edition: str | None = None) -> Path:
    """Where a photo's file is. A photo shared by a client that sends an edition keeps each edition's files
    under their own names (``<name>.g<edition>``: it never ends in ``.jpg``, so no photo name can clash);
    which edition is shown is decided by the database, in one step for all three kinds."""
    assert kind in KINDS and valid_slug(slug) and valid_name(name)
    assert edition is None or valid_edition(edition)
    return photos_dir / slug / kind / (name if edition is None else f"{name}.g{edition}")


def split_file_name(file_name: str) -> tuple[str, str | None] | None:
    """(photo name, edition or None) for a file in a kind folder; None for anything else."""
    found = _FILE_RE.fullmatch(file_name)
    if found is None or not valid_name(found.group(1)):
        return None
    return found.group(1), found.group(2)


def remove_photo_files(photos_dir: Path, slug: str, name: str) -> bool:
    """Delete a photo's files. True when none is left; failures are logged."""
    ok = True
    for kind in KINDS:
        folder = photos_dir / slug / kind
        try:
            files = [f for f in folder.iterdir() if (split_file_name(f.name) or ("",))[0] == name]
        except FileNotFoundError:
            continue
        except OSError as e:
            ok = False
            log.warning("could not list %s/%s: %s", slug, kind, e)
            continue
        for path in files:  # the live file, an earlier edition's and one only staged
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError as e:
                ok = False
                log.warning("could not remove %s/%s/%s: %s", slug, kind, path.name, e)
    return ok


def remove_gallery_files(photos_dir: Path, slug: str) -> bool:
    """Remove a gallery's directory. True only when it no longer exists afterwards;
    failures are logged and can be retried."""
    if not valid_slug(slug):
        return False
    path = photos_dir / slug

    def on_error(func, p, exc):
        log.warning("could not remove %s: %s", p, exc)
    try:
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=lambda f, p, e: on_error(f, p, e))
        else:
            shutil.rmtree(path, onerror=lambda f, p, e: on_error(f, p, e[1]))
    except FileNotFoundError:
        pass
    except OSError as e:
        log.warning("could not remove gallery %s: %s", slug, e)
    return not path.exists() and not path.is_symlink()
