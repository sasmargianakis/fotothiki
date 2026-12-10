"""One icon family (Phosphor) in theme colours. Icons are vector, so they stay sharp on HiDPI."""

from __future__ import annotations

import qtawesome as qta
from PySide6.QtGui import QIcon

from .. import theme

# Only Phosphor is used. QtAwesome would otherwise load every font family it ships when the first icon is made,
# so the app bundles (which carry the Phosphor files only, see packaging/fotothiki.spec) tell it to load just that
# one. With a full QtAwesome install this only saves start-up time.
_bundled = getattr(qta, "_BUNDLED_FONTS", None)
if _bundled:
    _phosphor = tuple(entry for entry in _bundled if entry and entry[0] == "ph")
    if _phosphor:
        qta._BUNDLED_FONTS = _phosphor


def icon(name: str, color: str = theme.TEXT_DIM, color_on: str | None = None) -> QIcon:
    """Phosphor icon ``name`` (without the ``ph.`` prefix) for the normal, hover, disabled and checked states."""
    on = color_on or color
    return qta.icon(
        f"ph.{name}",
        color=color,
        color_active=theme.TEXT if color == theme.TEXT_DIM else color,
        color_disabled=theme.TEXT_FAINT,
        color_on=on,
        color_on_active=on,
        color_on_disabled=on if color_on else theme.TEXT_FAINT,
    )
