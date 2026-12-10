"""The Shared galleries page: the server and the usual settings at the top, then every gallery with its
dates, counts and buttons. It shows what ``GalleryManager`` knows and asks it to act; it never reaches the
network itself."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, theme
from ..core import galleries as g
from ..galleries import NONE, OK, UNKNOWN, UNREACHABLE, GalleryManager
from ..state import AppState
from .backup_widgets import ElidedLabel, role_label, set_role
from .icons import icon
from .widgets import DropdownPicker, IconWidget, transparent


def _style_sheet() -> str:
    t = theme
    rules = [
        ("QScrollArea", "border: none; background: transparent;"),
        ("#pageTitle", f"font-size: {t.FONT_TITLE_PX}px;"),
        ('QLabel[role="section"]', f"color: {t.TEXT_DIM}; font-weight: bold; font-size: {t.FONT_EDIT_PX}px;"),
        ('QLabel[role="dim"]', f"color: {t.TEXT_DIM};"),
        ('QLabel[role="faint"]', f"color: {t.TEXT_FAINT}; font-size: {t.FONT_SMALL_PX + 1}px;"),
        ('QLabel[role="ok"]', f"color: {t.STATUS_OK};"),
        ('QLabel[role="warn"]', f"color: {t.STATUS_WARN};"),
        ('QLabel[role="warnsmall"]', f"color: {t.STATUS_WARN}; font-size: {t.FONT_SMALL_PX + 1}px;"),
        ("QFrame#card", f"background: {t.BG_PANEL}; border: 1px solid {t.LINE}; border-radius: {t.RADIUS}px;"),
        ("QFrame#hairline", f"background: {t.LINE}; border: none;"),
        ("#cardPicker", f"background: {t.BG_FIELD}; border: 1px solid {t.LINE_STRONG}; border-radius: {t.RADIUS}px;"),
        ("QPushButton", f"background: transparent; border: 1px solid {t.LINE_STRONG}; border-radius: {t.RADIUS}px;"
                        f" padding: 0 10px; min-height: {t.SMALL_BTN_H}px;"),
        ("QPushButton:hover:enabled", f"background: {t.BG_HOVER};"),
        ("QPushButton:disabled", f"color: {t.TEXT_FAINT}; border-color: {t.LINE};"),
        ("QPushButton#primary", f"background: {t.ICON_ACTIVE_BG}; color: {t.ICON_ACTIVE_FG};"
                                f" border-color: {t.ICON_ACTIVE_BG}; font-weight: bold;"),
        ("QPushButton#primary:hover:enabled", f"background: {t.TEXT};"),
        ('QLabel[role="title"]', f"font-size: {t.FONT_PX + 1}px;"),
    ]
    return "\n".join(f"#galleriesPage {sel} {{ {decl} }}" for sel, decl in rules)


class CoverThumb(QWidget):
    """A gallery's cover picture, cropped to fill, with rounded corners; a grey block while there is none."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedSize(theme.GALLERY_THUMB_W, theme.GALLERY_THUMB_H)
        self._pixmap: QPixmap | None = None

    def set_path(self, path: str | None) -> None:
        pixmap = QPixmap(path) if path else QPixmap()
        self._pixmap = pixmap if not pixmap.isNull() else None
        self.update()

    def has_picture(self) -> bool:
        return self._pixmap is not None

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(self.rect()), theme.RADIUS - 2, theme.RADIUS - 2)
        p.setClipPath(clip)
        p.fillRect(self.rect(), QColor(theme.BG_PLACEHOLDER))
        if self._pixmap is not None:
            scaled = self._pixmap.scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                         Qt.TransformationMode.SmoothTransformation)
            p.drawPixmap((self.width() - scaled.width()) // 2, (self.height() - scaled.height()) // 2, scaled)


class TitleLink(ElidedLabel):
    """A gallery's title: cut with an ellipsis when it is long, and a click opens the gallery."""

    clicked = Signal()

    def __init__(self, text: str, parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setProperty("role", "title")
        self.setToolTip("Open in your browser")

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()


class GalleryRow(QFrame):
    def __init__(self, gallery: dict[str, Any], today, stale: bool, can_add: bool, thumb: str | None,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.gallery = gallery
        self.slug = gallery.get("slug", "")
        self.setObjectName("row")
        self.setMinimumHeight(theme.GALLERY_ROW_H)
        box = QHBoxLayout(self)
        box.setContentsMargins(theme.CARD_PAD - 2, 8, theme.CARD_PAD - 4, 8)
        box.setSpacing(12)

        self.cover = CoverThumb()
        self.cover.set_path(thumb)
        if stale:
            effect = QGraphicsOpacityEffect(self.cover)
            effect.setOpacity(theme.GALLERY_DIM_OPACITY)
            self.cover.setGraphicsEffect(effect)
        box.addWidget(self.cover)

        texts = QVBoxLayout()
        texts.setSpacing(3)
        self.title_button = TitleLink(gallery.get("title", ""))
        self.title_button.clicked.connect(self.open_in_browser)
        self.details = ElidedLabel(g.details_text(gallery))
        self.details.setProperty("role", "faint")
        texts.addStretch(1)
        texts.addWidget(self.title_button)
        texts.addWidget(self.details)
        texts.addStretch(1)
        box.addLayout(texts, 1)

        main, sub, warn = g.expiry_texts(gallery, today())
        expiry = QVBoxLayout()
        expiry.setSpacing(3)
        self.expiry_main = role_label(main, "warn" if warn else "dim")
        self.expiry_sub = role_label(sub, "warnsmall" if warn else "faint")
        expiry.addStretch(1)
        expiry.addWidget(self.expiry_main)
        expiry.addWidget(self.expiry_sub)
        expiry.addStretch(1)
        holder = transparent(QWidget())
        holder.setFixedWidth(theme.GALLERY_EXPIRY_W)
        holder.setLayout(expiry)
        box.addWidget(holder)
        if stale:
            for label in (self.expiry_main, self.expiry_sub):
                set_role(label, "faint")
            set_role(self.title_button, "dim")
            set_role(self.details, "faint")

        self.copy_button = QPushButton("Copy link")
        self.keep_button = QPushButton("Keep longer")
        self.add_button = QPushButton("Add photos")
        self.delete_button = QPushButton("Delete")
        for button in (self.copy_button, self.keep_button, self.add_button, self.delete_button):
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            box.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.keep_button.setEnabled(not stale)
        self.delete_button.setEnabled(not stale)
        self.add_button.setEnabled(can_add and not stale)
        self.add_button.setToolTip("" if can_add else "Select photos in the grid first")
        self.copy_button.clicked.connect(self.copy_link)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(theme.COPIED_MS)
        self._timer.timeout.connect(lambda: self.copy_button.setText("Copy link"))

    def set_can_add(self, can_add: bool, stale: bool) -> None:
        self.add_button.setEnabled(can_add and not stale)
        self.add_button.setToolTip("" if can_add else "Select photos in the grid first")

    def open_in_browser(self) -> None:
        url = self.gallery.get("url", "")
        if url:
            QDesktopServices.openUrl(QUrl(url))

    def copy_link(self) -> None:
        QApplication.clipboard().setText(self.gallery.get("url", ""))
        self.copy_button.setText("Copied ✓")
        self._timer.start()


class GalleriesPage(QWidget):
    addPhotosRequested = Signal(str)  # slug: share the selected photos into that gallery
    connectRequested = Signal()       # open the Connect dialog

    def __init__(self, state: AppState, manager: GalleryManager, parent: QWidget | None = None):
        super().__init__(parent)
        self._state, self._manager = state, manager
        self._looked = False
        self.rows: list[GalleryRow] = []
        self.setObjectName("galleriesPage")
        transparent(self)
        self.setStyleSheet(_style_sheet())

        column = transparent(QWidget())
        column.setMaximumWidth(theme.GALLERIES_MAX_W)
        column.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        body = QVBoxLayout(column)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(theme.CARD_GAP)

        title = QLabel("Shared galleries")
        title.setObjectName("pageTitle")
        title.setMinimumHeight(theme.CONTROL_H)
        self.count_label = role_label("", "dim")
        head = QHBoxLayout()
        head.addWidget(title)
        head.addStretch(1)
        head.addWidget(self.count_label)
        body.addLayout(head)

        body.addWidget(self._build_server_card())
        self.note_label = role_label("", "warn")
        self.note_label.setWordWrap(True)
        self.note_label.hide()
        body.addWidget(self.note_label)

        self.list_section = role_label("Galleries", "section")
        body.addSpacing(theme.SECTION_GAP - theme.CARD_GAP)
        body.addWidget(self.list_section)
        self.list_card = QFrame()
        self.list_card.setObjectName("card")
        self._list_box = QVBoxLayout(self.list_card)
        self._list_box.setContentsMargins(0, 0, 0, 0)
        self._list_box.setSpacing(0)
        body.addWidget(self.list_card)
        self.empty_label = role_label("Nothing shared yet. Select photos and press Share.", "dim")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setMinimumHeight(theme.CARD_ROW_H * 2)
        self.hint_label = role_label("Clicking a title opens the gallery in your browser. “Add photos” shares the "
                                     "selected photos into that gallery.", "faint")
        self.hint_label.setWordWrap(True)
        body.addWidget(self.hint_label)
        body.addStretch(1)

        content = transparent(QWidget())
        row = QHBoxLayout(content)
        row.setContentsMargins(theme.PAGE_PAD, theme.PAGE_PAD, theme.PAGE_PAD, theme.PAGE_PAD)
        row.addWidget(column, 1, Qt.AlignmentFlag.AlignTop)
        row.addStretch(0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setWidget(content)
        self.scroll.viewport().setAutoFillBackground(False)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.scroll)

        manager.changed.connect(self._on_changed)
        manager.thumbReady.connect(self._on_thumb)
        state.selectionChanged.connect(self._on_selection)
        self.refresh_view()

    # ---- construction ------------------------------------------------------------------------------------
    def _build_server_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        row = QHBoxLayout(card)
        row.setContentsMargins(theme.CARD_PAD - 2, 10, theme.CARD_PAD - 4, 10)
        row.setSpacing(12)
        row.addWidget(IconWidget(icon("hard-drives", theme.TEXT_DIM), theme.ICON_PX))
        self.server_label = QLabel("")
        self.status_label = role_label("", "ok")
        row.addWidget(self.server_label)
        row.addWidget(self.status_label)
        row.addStretch(1)
        self.days_label = role_label("Delete after", "dim")
        self.days_picker = DropdownPicker()
        self.days_picker.setItems([g.plural(d, "day") for d in g.DAY_CHOICES], 0)
        self.days_picker.setFixedWidth(theme.GALLERY_PICKER_W)
        self.days_picker.currentChanged.connect(self._on_days)
        self.size_label = role_label("Photo size", "dim")
        self.size_picker = DropdownPicker()
        self.size_picker.setItems(["Large", "Full size"], 0)
        self.size_picker.setFixedWidth(theme.GALLERY_PICKER_W)
        self.size_picker.currentChanged.connect(self._on_size)
        self.change_button = QPushButton("Change server…")
        self.change_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.change_button.clicked.connect(self.connectRequested)
        self.connect_button = QPushButton("Connect…")
        self.connect_button.setObjectName("primary")
        self.connect_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.connect_button.clicked.connect(self.connectRequested)
        for widget in (self.days_label, self.days_picker, self.size_label, self.size_picker, self.change_button,
                       self.connect_button):
            row.addWidget(widget)
        row.insertSpacing(row.indexOf(self.size_label), 10)
        row.insertSpacing(row.indexOf(self.change_button), 10)
        return card

    # ---- showing ---------------------------------------------------------------------------------------------
    def refresh(self) -> None:
        """The page was opened: look at the server (the first call is what makes it do so)."""
        self._looked = True
        self._manager.refresh()
        self.refresh_view()

    def _on_changed(self) -> None:
        self.refresh_view()

    def _can_add(self) -> bool:
        return bool(self._state.selection)

    def refresh_view(self) -> None:
        m = self._manager
        cfg = m.config
        configured = m.connection != NONE
        for widget in (self.days_label, self.days_picker, self.size_label, self.size_picker, self.change_button):
            widget.setVisible(configured)
        self.connect_button.setVisible(not configured)
        self.server_label.setText(cfg.host if configured else "No gallery server yet")
        status = {OK: ("● Connected", "ok"), UNKNOWN: ("Checking…" if m.refreshing else "Not connected", "dim"),
                  UNREACHABLE: ("Can't reach the server", "warn")}.get(m.connection, ("Not connected", "warn"))
        self.status_label.setText(status[0] if configured else "")
        set_role(self.status_label, status[1])
        for picker, index in ((self.days_picker, g.DAY_CHOICES.index(cfg.default_days)),
                              (self.size_picker, g.SIZES.index(cfg.default_size))):
            blocked = picker.blockSignals(True)
            picker.setCurrentIndex(index)
            picker.blockSignals(blocked)

        galleries = m.galleries if configured else []
        self.count_label.setText(g.gallery_counts_text(galleries, None if m.stale else m.used_bytes) if configured else "")
        note = ""
        if configured and m.stale and m.connection == UNREACHABLE:
            note = "Can't reach the server. Showing what was here last time."
        elif configured and m.stale and m.connection != UNKNOWN:
            note = "The key was not accepted. Use Change server… to enter it again."
        self.note_label.setText(note)
        self.note_label.setVisible(bool(note))

        self.list_section.setVisible(configured)
        self.list_card.setVisible(configured)
        self.hint_label.setVisible(configured and bool(galleries))
        self._rebuild_rows(galleries if configured else [])

    def _rebuild_rows(self, galleries: list[dict[str, Any]]) -> None:
        while self._list_box.count():
            widget = self._list_box.takeAt(0).widget()
            if widget is self.empty_label:
                widget.hide()  # kept for the next time the list is empty
            elif widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self.rows = []
        if not galleries:
            self._list_box.addWidget(self.empty_label)
            self.empty_label.show()
            return
        stale = self._manager.stale
        for i, gallery in enumerate(galleries):
            if i:
                line = QFrame()
                line.setObjectName("hairline")
                line.setFixedHeight(1)
                self._list_box.addWidget(line)
            thumb = self._manager.thumb_path(gallery)
            row = GalleryRow(gallery, self._manager.today, stale, self._can_add(), str(thumb) if thumb else None)
            row.keep_button.clicked.connect(lambda _c=False, s=row.slug: self._manager.keep_longer(s))
            row.add_button.clicked.connect(lambda _c=False, s=row.slug: self.addPhotosRequested.emit(s))
            row.delete_button.clicked.connect(lambda _c=False, r=row: self._delete(r))
            self._list_box.addWidget(row)
            self.rows.append(row)

    def _on_thumb(self, slug: str) -> None:
        for row in self.rows:
            if row.slug == slug:
                path = self._manager.thumb_path(row.gallery)
                row.cover.set_path(str(path) if path else None)

    def _on_selection(self) -> None:
        for row in self.rows:
            row.set_can_add(self._can_add(), self._manager.stale)

    # ---- acting ------------------------------------------------------------------------------------------------
    def _on_days(self, index: int) -> None:
        self._manager.set_defaults(days=g.DAY_CHOICES[index])

    def _on_size(self, index: int) -> None:
        self._manager.set_defaults(size=g.SIZES[index])

    def confirm_delete(self, title: str) -> bool:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(APP_NAME)
        box.setText(f"Delete “{title}” from the server?")
        box.setInformativeText("The link will stop working for everyone. This can't be undone.")
        delete = box.addButton("Delete", QMessageBox.ButtonRole.DestructiveRole)
        box.setDefaultButton(box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole))
        box.exec()
        return box.clickedButton() is delete

    def _delete(self, row: GalleryRow) -> None:
        if self.confirm_delete(row.gallery.get("title", "")):
            self._manager.delete(row.slug)

    # ---- for tests ---------------------------------------------------------------------------------------------
    def row_texts(self) -> list[tuple[str, str, str, str]]:
        """(title, details, expiry line, grey line) of every row."""
        return [(r.title_button.text(), r.details.text(), r.expiry_main.text(), r.expiry_sub.text()) for r in self.rows]
