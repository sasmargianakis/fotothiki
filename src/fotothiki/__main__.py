"""Entry point: ``python -m fotothiki [FOLDER]``."""

from __future__ import annotations

import argparse
import os
import sys
from importlib import resources
from pathlib import Path

from PySide6.QtCore import QSettings, QSize, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from . import APP_NAME, ORG_NAME, __version__, theme
from .core import legacy, paths
from .state import AppState
from .ui.main_window import MainWindow


def app_icon() -> QIcon:
    """The app icon at every size it is drawn in (``data/icon-<px>.png``; ``icon.png`` is 1024 px), so Qt
    picks a sharp one for the title bar, the taskbar and the dock. The artwork is ``packaging/icon.svg``."""
    data = resources.files("fotothiki.data")
    icon = QIcon()
    for px in (16, 24, 32, 48, 64, 128, 256, 512):
        icon.addFile(str(data / f"icon-{px}.png"), QSize(px, px))
    icon.addFile(str(data / "icon.png"), QSize(1024, 1024))
    return icon


def main() -> int:
    parser = argparse.ArgumentParser(prog="fotothiki", description=APP_NAME)
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    parser.add_argument("--fetch-models", action="store_true",
                        help="download the face models (needed for People) into the user's cache folder, then exit")
    parser.add_argument("folder", nargs="?", type=Path, help="folder to add and open")
    args, qt_args = parser.parse_known_args()
    if args.fetch_models:  # before any window: works on a computer without a display
        from .core import models

        return models.main()

    # Settings and cache an earlier version made under its old name (LR Light) are moved to the new names
    # now, before anything creates the new folders or reads either of them.
    paths.config_dir()
    paths.cache_dir()

    app = QApplication([sys.argv[0], *qt_args])
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setOrganizationName(ORG_NAME)
    app.setDesktopFileName("fotothiki")  # lets Linux desktops match the window to its launcher
    app.setWindowIcon(app_icon())
    app.setStyle("Fusion")
    app.setStyleSheet(theme.base_stylesheet())

    settings_file = os.environ.get("FOTOTHIKI_SETTINGS_FILE")
    settings = QSettings(settings_file, QSettings.Format.IniFormat) if settings_file else None
    if settings is None and not legacy.disabled():  # first start after the rename: bring the old settings along
        legacy.migrate_qsettings(QSettings(ORG_NAME, ORG_NAME), QSettings(legacy.OLD_QSETTINGS_ORG, legacy.OLD_QSETTINGS_ORG))
    state = AppState(settings)
    window = MainWindow(state)
    if args.folder is not None and args.folder.is_dir():
        window.open_root(args.folder.resolve())
    else:
        last = state.last_folder()
        if last is not None:
            state.open_folder(last)
    window.show()
    app.aboutToQuit.connect(window.shutdown)
    quit_after = os.environ.get("FOTOTHIKI_QUIT_AFTER_MS")  # smoke tests: leave through the normal close path
    if quit_after and quit_after.isdigit():
        QTimer.singleShot(int(quit_after), window.close)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
