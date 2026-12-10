from PySide6.QtCore import QSize

from fotothiki.__main__ import app_icon


def test_app_icon_has_every_size_and_they_are_real_files(qapp):
    icon = app_icon()
    sizes = {s.width() for s in icon.availableSizes()}
    assert sizes == {16, 24, 32, 48, 64, 128, 256, 512, 1024}
    for px in sizes:
        pixmap = icon.pixmap(QSize(px, px))
        assert not pixmap.isNull() and pixmap.width() == px
