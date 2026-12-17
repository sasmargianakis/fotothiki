"""Read access to an existing storage library, without joining as a sync device.

The caller owns and closes the connector, including on failed connections. Pass only
the reader to catalogue and cache code. Never run the sync setup probes or Engine.look
to connect a viewer: both can write to storage.
"""

from __future__ import annotations

from collections.abc import Iterator

from ..storage.base import Entry, Storage
from . import layout


class ViewerReader:
    """Open with None on first use. Supply the saved library id on every reconnect."""

    def __init__(self, storage: Storage, expected_library: str | None):
        info = layout.FormatInfo.decode(b"".join(storage.read(layout.FORMAT_FILE)))
        if expected_library is not None and info.library_id != expected_library:
            raise layout.LayoutError("The storage holds a different library.")
        self.library_id = info.library_id
        # Keep only read operations. Do not inherit Storage or forward arbitrary attributes.
        self._list = storage.list
        self._read = storage.read

    def records(self, *, indexes: bool = False) -> Iterator[Entry]:
        """List available record files. Catalogue code must check names and record dependencies."""
        folder = layout.INDEX if indexes else layout.LOG
        return (entry for entry in self._list(folder, recursive=True) if not entry.is_dir)

    def read(self, path: str) -> Iterator[bytes]:
        """Stream a requested record, image or derivative without updating sync state."""
        return self._read(path)
