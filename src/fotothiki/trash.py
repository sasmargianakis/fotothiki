"""Moving things to the system Trash (the recycle bin).

This is the one place where the app takes away something the user made, and only on the user's own
Delete. Files only ever go to the Trash, never away for good: when the Trash cannot take a file (a drive
with no trash folder, a read-only folder) the move fails and the file stays where it is. Nothing here falls
back to a permanent delete. Tests replace ``move_to_trash`` so they never touch the real Trash.
"""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QFile

from .core.sidecar import sidecar_path


def move_to_trash(path: Path | str) -> bool:
    """Move a file or a whole folder to the Trash. True when it is there now; False when it could not be
    moved (it is then still where it was)."""
    result = QFile.moveToTrash(str(path))
    # Some bindings return (ok, path in the trash) because of the out parameter.
    return bool(result[0] if isinstance(result, tuple) else result)


def trash_sidecar(photo: Path) -> bool:
    """Move a photo's edits file to the Trash too (and remove the emptied ``.fotothiki`` folder). True when
    there is none left next to the photo's old place; False when it could not be moved and is still there: its
    settings would wait for the next photo given that name, so the caller tells the owner."""
    try:
        sidecar = sidecar_path(photo)
        if not os.path.lexists(sidecar):
            return True
        if not move_to_trash(sidecar):
            return False
    except OSError:
        return False
    try:
        sidecar.parent.rmdir()
    except OSError:
        pass
    return True
