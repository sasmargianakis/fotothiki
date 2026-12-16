"""Sizes as people read them. No Qt in this module."""

from __future__ import annotations


def human_size(n: int) -> str:
    """"7 B", "4.2 KB", "1.5 GB": decimal units, as the Backup and Sync pages show them."""
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1000 or unit == "TB":
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1000
    return f"{n} B"
