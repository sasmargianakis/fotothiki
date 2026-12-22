"""Full-width bar above everything: history arrows, search, add folder."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLineEdit, QPushButton, QToolButton, QWidget

from .. import theme
from ..state import AppState
from .icons import icon
from .tag_suggest import TagSuggest, footer_text, matching_tags
from .widgets import transparent

_SIDE_W = 440


class TopBar(QFrame):
    addFolderRequested = Signal()
    exportRequested = Signal()
    importRequested = Signal()
    shareRequested = Signal()

    def __init__(self, state: AppState, parent: QWidget | None = None, tags=None):
        super().__init__(parent)
        self._state = state
        self._tags = tags  # TagManager | None: offers its tags under the search field
        self._suggest: TagSuggest | None = None
        self.setObjectName("topBar")
        self.setFixedHeight(theme.TOP_BAR_H)
        self.setStyleSheet(
            f"#topBar {{ background: {theme.BG_APP}; border-bottom: 1px solid {theme.LINE}; }}"
            f"QToolButton {{ border: none; border-radius: {theme.RADIUS}px; }}"
            f"QToolButton:hover:enabled {{ background: {theme.BG_HOVER}; }}"
            f"QLineEdit {{ background: {theme.BG_FIELD}; border: 1px solid {theme.LINE};"
            f" border-radius: {theme.CONTROL_H // 2}px; padding: 0 14px; selection-background-color: {theme.BG_SELECTED}; }}"
            f"QLineEdit:focus {{ border-color: {theme.LINE_STRONG}; }}"
            f"QPushButton {{ background: {theme.BG_PANEL}; border: 1px solid {theme.LINE_STRONG};"
            f" border-radius: {theme.RADIUS}px; padding: 0 12px; }}"
            f"QPushButton:hover:enabled {{ background: {theme.BG_HOVER}; }}"
            f"QPushButton:disabled {{ color: {theme.TEXT_FAINT}; border-color: {theme.LINE}; }}"
        )

        self._back = self._arrow("arrow-left", "Back", state.go_back)
        self._forward = self._arrow("arrow-right", "Forward", state.go_forward)
        left = transparent(QWidget())
        left.setFixedWidth(_SIDE_W)
        left_layout = QHBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(4)
        left_layout.addWidget(self._back)
        left_layout.addWidget(self._forward)
        left_layout.addStretch()

        self._search = QLineEdit()
        self._search.setFixedHeight(theme.CONTROL_H)
        self._search.setMaximumWidth(640)
        self._search.setClearButtonEnabled(True)
        self._search.addAction(QAction(icon("magnifying-glass"), "", self._search),
                               QLineEdit.ActionPosition.LeadingPosition)
        self._search.textChanged.connect(self._on_text)
        self._search.textChanged.connect(state.set_search)
        self._search.textChanged.connect(self._update_suggestions)
        self._search.installEventFilter(self)

        add = QPushButton(icon("folder-plus", theme.TEXT), "Add folder")
        add.setIconSize(QSize(theme.ICON_PX - 2, theme.ICON_PX - 2))
        add.setFixedHeight(theme.CONTROL_H)
        add.setCursor(Qt.CursorShape.PointingHandCursor)
        add.clicked.connect(self.addFolderRequested)
        self.import_button = QPushButton(icon("download-simple", theme.TEXT), "Import")
        self.import_button.setIconSize(QSize(theme.ICON_PX - 2, theme.ICON_PX - 2))
        self.import_button.setFixedHeight(theme.CONTROL_H)
        self.import_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.import_button.setToolTip("Import photos from a camera card")
        self.import_button.clicked.connect(self.importRequested)
        self.export_button = QPushButton(icon("export", theme.TEXT), "Export")
        self.export_button.setIconSize(QSize(theme.ICON_PX - 2, theme.ICON_PX - 2))
        self.export_button.setFixedHeight(theme.CONTROL_H)
        self.export_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.export_button.setToolTip("Export photos (Ctrl+Shift+E)" if sys.platform == "win32" else "Export photos (Ctrl/Cmd+Shift+E)")
        self.export_button.setEnabled(False)
        self.export_button.clicked.connect(self.exportRequested)
        self.share_button = QPushButton(icon("link", theme.TEXT), "Share")
        self.share_button.setIconSize(QSize(theme.ICON_PX - 2, theme.ICON_PX - 2))
        self.share_button.setFixedHeight(theme.CONTROL_H)
        self.share_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.share_button.setToolTip("Share photos as a web gallery")
        self.share_button.setEnabled(False)
        self.share_button.clicked.connect(self.shareRequested)
        right = transparent(QWidget())
        right.setFixedWidth(_SIDE_W)
        right_layout = QHBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(8)
        right_layout.addStretch()
        right_layout.addWidget(self.import_button)
        right_layout.addWidget(self.export_button)
        right_layout.addWidget(self.share_button)
        right_layout.addWidget(add)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 0, 14, 0)
        layout.addWidget(left)
        layout.addStretch(1)
        layout.addWidget(self._search, 4)
        layout.addStretch(1)
        layout.addWidget(right)

        state.searchChanged.connect(self._on_state_search)
        state.historyChanged.connect(self._update_history)
        state.folderChanged.connect(self._update_placeholder)
        self._update_history()
        self._update_placeholder(state.folder)
        self._on_text(self._search.text())

    def set_export_enabled(self, enabled: bool) -> None:
        self.export_button.setEnabled(enabled)
        self.share_button.setEnabled(enabled)

    @staticmethod
    def _arrow(name: str, tooltip: str, slot) -> QToolButton:
        button = QToolButton()
        button.setIcon(icon(name, theme.TEXT))
        button.setIconSize(QSize(theme.ICON_PX, theme.ICON_PX))
        button.setFixedSize(theme.CONTROL_H, theme.CONTROL_H)
        button.setToolTip(tooltip)
        button.clicked.connect(slot)
        return button

    def _update_history(self) -> None:
        self._back.setEnabled(self._state.can_go_back())
        self._forward.setEnabled(self._state.can_go_forward())

    def _update_placeholder(self, folder: Path | None) -> None:
        self._search.setPlaceholderText(f"Search {folder.name or folder}" if folder else "Search")

    def _on_state_search(self, text: str) -> None:
        if self._search.text() != text:
            self._search.setText(text)

    def _on_text(self, text: str) -> None:
        font = self._search.font()
        font.setItalic(not text)
        self._search.setFont(font)

    # ---- the tags offered while typing ----------------------------------------------------------
    @property
    def suggest(self) -> TagSuggest | None:
        """The popup under the search field (None until it was needed, or without a tag manager)."""
        return self._suggest

    def suggestions_open(self) -> bool:
        return self._suggest is not None and not self._suggest.isHidden()

    def _suggest_widget(self) -> TagSuggest:
        if self._suggest is None:
            self._suggest = TagSuggest(self.window())
            self._suggest.chosen.connect(self.open_tag)
        return self._suggest

    def _where(self) -> str | None:
        state = self._state
        if state.person is not None or state.shown_tags or state.folder is None:
            return None
        return state.folder.name or str(state.folder)

    def _update_suggestions(self, text: str = "") -> None:
        text = self._search.text()
        rows = matching_tags(self._tags, text) if self._tags is not None and self._search.hasFocus() else []
        if not rows:
            self.hide_suggestions()
            return
        popup = self._suggest_widget()
        popup.set_rows(rows, footer_text(text, self._where()))
        popup.place(self._search)
        popup.show()
        popup.raise_()
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)  # a click anywhere else closes it

    def hide_suggestions(self) -> None:
        if self._suggest is not None and not self._suggest.isHidden():
            self._suggest.hide()
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)

    def open_tag(self, name: str) -> None:
        """Show the photos with this tag and clear the search text."""
        self.hide_suggestions()
        self._search.clear()
        self._state.show_tag(name)

    def eventFilter(self, obj, event) -> bool:
        kind = event.type()
        if obj is self._search:
            if kind == QEvent.Type.FocusOut:
                self.hide_suggestions()
            elif kind == QEvent.Type.FocusIn:
                self._update_suggestions()
            elif kind == QEvent.Type.KeyPress and self.suggestions_open():
                return self._on_key(event)
        elif kind == QEvent.Type.MouseButtonPress and self.suggestions_open():
            point = event.globalPosition().toPoint()
            popup = self._suggest
            if not popup.rect().contains(popup.mapFromGlobal(point)) \
                    and not self._search.rect().contains(self._search.mapFromGlobal(point)):
                self.hide_suggestions()
        return super().eventFilter(obj, event)

    def _on_key(self, event) -> bool:
        popup = self._suggest
        key = event.key()
        if key == Qt.Key.Key_Down:
            popup.step(1)
            return True
        if key == Qt.Key.Key_Up:
            popup.step(-1)
            return True
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            name = popup.current_name()
            if name is not None:
                self.open_tag(name)
                return True
            self.hide_suggestions()  # the file-name search goes on as it was
            return False
        if key == Qt.Key.Key_Escape:
            self.hide_suggestions()
            return True
        return False
