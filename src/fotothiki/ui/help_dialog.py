"""The Keyboard shortcuts dialog (Help): every shortcut of the app, in two columns, and the app's version.

The data is plain tuples so a test can compare it with what the dialog shows. ``OR`` and ``PLUS`` are not
key caps but faint separators drawn between caps; caps without a separator sit side by side.
"""

from __future__ import annotations

import sys

from PySide6.QtCore import QEvent, QSize, Qt
from PySide6.QtGui import QColor, QKeyEvent, QPainter
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, COPYRIGHT, COPYRIGHT_URL, LENSFUN_URL, LICENSE_ID, __version__, theme
from .icons import icon

OR, PLUS = "or", "+"

Row = tuple[tuple[str, ...], str]
Group = tuple[str, tuple[Row, ...]]


def shortcut_groups(mac: bool | None = None) -> tuple[tuple[Group, ...], tuple[Group, ...]]:
    """The (left column, right column) groups; ``mac=None`` means the platform we run on."""
    if mac is None:
        mac = sys.platform == "darwin"
    mod = "⌘" if mac else "Ctrl"
    left: tuple[Group, ...] = (
        ("Everywhere", (
            (("F1",), "Show this list"),
            ((mod, PLUS, "Shift", PLUS, "E"), "Export the open photo, the selection or the folder"),
            ((mod, PLUS, "C"), "Copy the six sliders of the open or selected photo"),
            ((mod, PLUS, "X"), "Cut the selected or open photos (to move them)"),
            ((mod, PLUS, "V"), "Paste cut photos or a folder into the open folder, otherwise edit settings"),
            (("F2",), "Rename the photo"),
            (("F",), "Full view: the photo alone in the window (from the grid too)"),
            (("T",), "Tag the selected photos, or the open photo"),
            (("Shift", PLUS, "T"), "Put the same tags as last time on them"),
        )),
        ("Grid", (
            (("←", "↑", "→", "↓"), "Move to another photo"),
            (("Shift", PLUS, "arrows"), "Select several photos"),
            ((mod, PLUS, "A"), "Select all photos"),
            (("Enter",), "Open the photo, like a double-click"),
            (("Delete", OR, "Backspace"), "Move the photo or photos to the Trash"),
        )),
        ("Photo", (
            (("←", "→"), "Previous / next photo"),
            (("Esc", OR, "G"), "Back to the grid"),
            (("Click",), "Switch between Fit and the last zoom"),
            (("Drag",), "Move the picture when zoomed in"),
            (("\\",), "Hold to see the photo before edits"),
        )),
        ("People tool", (
            (("Click",), "Name the face in the frame"),
            (("Enter", OR, "Esc"), "Close the tool; the names are kept"),
        )),
    )
    right: tuple[Group, ...] = (
        ("Sliders", (
            (("Double-click",), "Put the slider back"),
            (("←", "→"), "One step, after clicking an Edit slider"),
            (("Shift", PLUS, "←", "→"), "Ten steps, like Page Down / Up"),
        )),
        ("Crop tool", (
            (("Enter", OR, "Esc"), "Close the tool; the crop is kept"),
        )),
        ("Remove tool", (
            (("[", "]"), "Smaller / larger brush and selected spot"),
            (("Delete", OR, "Backspace"), "Delete the selected spot"),
            (("Space", PLUS, "Drag"), "Move the picture when zoomed in"),
            (("Wheel", OR, "two fingers"), "Move the picture when zoomed in"),
            (("Enter", OR, "Esc"), "Close the tool; the spots are kept"),
        )),
        ("Zoom", (
            ((mod, PLUS, "＋"), "Zoom in, one step"),
            ((mod, PLUS, "−"), "Zoom out, one step"),
            ((mod, PLUS, "0"), "Fit the photo in the window"),
            ((mod, PLUS, "Wheel"), "Zoom around the pointer (or pinch)"),
        )),
        ("Find duplicates", (
            (("Double-click", OR, "Enter"), "Look at a pair side by side"),
            (("1", OR, "2"), "Keep only the left / right photo"),
            (("B",), "Keep both"),
            (("←", "→"), "Previous / next pair"),
            (("Esc",), "Back to the list"),
        )),
    )
    return left, right


class Shade(QWidget):
    """A translucent black cover over the window behind a modal dialog."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setGeometry(parent.rect())
        parent.installEventFilter(self)

    def eventFilter(self, obj, event) -> bool:
        if obj is self.parent() and event.type() == QEvent.Type.Resize:
            self.setGeometry(obj.rect())  # the window can still be resized under a modal dialog
        return False

    def paintEvent(self, _event) -> None:
        colour = QColor(theme.HELP_SHADE)
        colour.setAlpha(theme.HELP_SHADE_ALPHA)
        QPainter(self).fillRect(self.rect(), colour)


def _keys(parts: tuple[str, ...]) -> QWidget:
    box = QWidget()
    row = QHBoxLayout(box)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(theme.HELP_KEY_GAP)
    for part in parts:
        label = QLabel(part)
        if part in (OR, PLUS):
            label.setStyleSheet(f"color: {theme.TEXT_FAINT}; font-size: {theme.FONT_SMALL_PX}px;")
        else:
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setMinimumWidth(theme.HELP_KEY_MIN_W)
            label.setFixedHeight(theme.HELP_KEY_H)
            label.setStyleSheet(
                f"color: {theme.TEXT}; font-size: {theme.FONT_SMALL_PX}px; padding: 0 {theme.HELP_KEY_PAD}px;"
                f"background: {theme.BG_FIELD}; border: 1px solid {theme.LINE_STRONG};"
                f"border-radius: {theme.HELP_KEY_RADIUS}px;")
        row.addWidget(label)
    row.addStretch(1)
    return box


class HelpDialog(QDialog):
    """Frameless, modal list of the shortcuts. Esc, F1 and the close button close it."""

    def __init__(self, parent: QWidget | None = None, mac: bool | None = None):
        super().__init__(parent)
        self.setObjectName("helpDialog")
        self.setWindowTitle("Keyboard shortcuts")
        self.setModal(True)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)  # rounded corners
        self.setFixedWidth(theme.HELP_W)
        self.setStyleSheet(
            f"#helpFrame {{ background: {theme.BG_PANEL}; border: 1px solid {theme.LINE_STRONG};"
            f" border-radius: {theme.HELP_RADIUS}px; }}"
            f"#helpFrame QLabel, #helpFrame QWidget {{ background: transparent; }}"
            f"#helpFrame #helpLine {{ background: {theme.LINE}; }}"
            f"#helpFrame QToolButton {{ border: none; border-radius: {theme.RADIUS}px; }}"
            f"#helpFrame QToolButton:hover {{ background: {theme.BG_HOVER}; }}")
        self.rows: list[tuple[str, tuple[str, ...], str]] = []
        self._descriptions: list[QLabel] = []

        left, right = shortcut_groups(mac)
        frame = QFrame()
        frame.setObjectName("helpFrame")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(frame)

        title = QLabel("Keyboard shortcuts")
        title.setStyleSheet(
            f"font-weight: bold; font-size: {theme.FONT_PX + theme.HELP_TITLE_EXTRA_PX}px; color: {theme.TEXT};")
        owner = COPYRIGHT.replace(
            "Guru-host", f'<a href="{COPYRIGHT_URL}" style="color: {theme.TEXT_DIM};">Guru-host</a>')
        self.version_label = QLabel(f"{APP_NAME} version {__version__} · {LICENSE_ID} · {owner}<br>"
                                    f'Lens profiles from the <a href="{LENSFUN_URL}" style="color: {theme.TEXT_DIM};">'
                                    "Lensfun</a> database, CC BY-SA 3.0")
        self.version_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.version_label.setTextFormat(Qt.TextFormat.RichText)
        self.version_label.setOpenExternalLinks(True)  # Guru-host opens in the browser
        self.version_label.setStyleSheet(f"color: {theme.TEXT_FAINT}; font-size: {theme.FONT_SMALL_PX}px;")
        self.version_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.LinksAccessibleByMouse
            | Qt.TextInteractionFlag.LinksAccessibleByKeyboard)
        self.close_button = QToolButton()
        self.close_button.setIcon(icon("x", theme.TEXT_DIM))
        self.close_button.setIconSize(QSize(theme.HELP_CLOSE_ICON_PX, theme.HELP_CLOSE_ICON_PX))
        self.close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_button.setToolTip("Close")
        self.close_button.clicked.connect(self.reject)
        self._header = QWidget()
        header = QHBoxLayout(self._header)
        header.setContentsMargins(*theme.HELP_HEAD_MARGINS)
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.version_label)
        header.addSpacing(theme.HELP_COL_GAP)
        header.addWidget(self.close_button)
        line = QFrame()
        line.setObjectName("helpLine")
        line.setFixedHeight(1)

        # Each description gets one fixed width, so its wrapped height is known and nothing is cut off.
        margins = theme.HELP_BODY_MARGINS
        column_w = (theme.HELP_W - 2 - margins[0] - margins[2] - theme.HELP_COLUMNS_GAP) // 2
        self._desc_w = column_w - theme.HELP_KEYS_W - theme.HELP_COL_GAP
        body = QHBoxLayout()
        body.setContentsMargins(*margins)
        body.setSpacing(theme.HELP_COLUMNS_GAP)
        body.addWidget(self._column(left), 1)
        body.addWidget(self._column(right), 1)

        layout = QVBoxLayout(frame)
        layout.setContentsMargins(1, 1, 1, 1)
        layout.setSpacing(0)
        layout.addWidget(self._header)
        layout.addWidget(line)
        layout.addLayout(body)
        self._fit_descriptions()

    def _column(self, groups: tuple[Group, ...]) -> QWidget:
        box = QWidget()
        grid = QGridLayout(box)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(theme.HELP_COL_GAP)
        grid.setVerticalSpacing(theme.HELP_ROW_GAP)
        grid.setColumnMinimumWidth(0, theme.HELP_KEYS_W)
        grid.setColumnStretch(1, 1)
        r = 0
        for name, rows in groups:
            if r:
                grid.setRowMinimumHeight(r, theme.HELP_GROUP_GAP)
                r += 1
            head = QLabel(name)
            head.setStyleSheet(f"color: {theme.TEXT}; font-weight: bold; font-size: {theme.FONT_EDIT_PX}px;")
            grid.addWidget(head, r, 0, 1, 2)
            r += 1
            for parts, text in rows:
                self.rows.append((name, parts, text))
                grid.addWidget(_keys(parts), r, 0, Qt.AlignmentFlag.AlignTop)
                what = QLabel(text)
                what.setWordWrap(True)
                what.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: {theme.FONT_EDIT_PX}px;"
                                   f" padding-top: {theme.HELP_DESC_PAD_TOP}px;")
                self._descriptions.append(what)
                grid.addWidget(what, r, 1, Qt.AlignmentFlag.AlignTop)
                r += 1
        grid.setRowStretch(r, 1)
        return box

    def _fit_descriptions(self) -> None:
        for label in self._descriptions:
            label.ensurePolished()
            label.setFixedWidth(self._desc_w)
            label.setMinimumHeight(label.heightForWidth(self._desc_w))

    def descriptions(self) -> list[QLabel]:
        return list(self._descriptions)

    def showEvent(self, event) -> None:
        self._fit_descriptions()  # the font may differ once the style is final
        super().showEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_F1:
            self.reject()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() < self._header.height():
            handle = self.windowHandle()
            if handle is not None:
                handle.startSystemMove()
                return
        super().mousePressEvent(event)
