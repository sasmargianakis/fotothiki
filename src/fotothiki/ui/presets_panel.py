"""The Presets panel: the library in groups with a search field, the preset on the open photo marked, and Import /
Export at the bottom. A click puts a preset on the open photo; resting the pointer on one shows it there for a
moment (``EditSession.set_preview``), never saved. Everything else (import, export, delete, "apply to the selected
photos") goes out as signals to ``PresetActions``."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QMenu, QPushButton, QVBoxLayout, QWidget

from .. import theme
from ..core import lrpresets
from ..core.lrpresets import Entry
from ..editing import EditSession
from ..preset_library import DeletedPresets, PresetLibrary
from ..state import AppState
from .edit_panel import panel_style
from .preset_list import APPLIED_ROLE, COUNT_ROLE, PresetList, count_text

EMPTY_TEXT = ("No presets yet. Import a .zip, .rar or .7z file, a folder, or preset files "
              "(.lrtemplate, .xmp) from Lightroom.")
DROP_HINT = "You can also drop files or a folder on this panel."


def not_carried_text(skipped: tuple[str, ...]) -> str:
    return "Not carried over from Lightroom: " + ", ".join(skipped) if skipped else ""


def deleted_text(deleted: DeletedPresets) -> str:
    if deleted.count == 1:
        return f"Deleted “{deleted.files[0][0].name}”"
    return f"Deleted {deleted.count} presets"


class PresetsPanel(QFrame):
    importRequested = Signal()
    importDropped = Signal(list)                 # paths dropped on the panel
    exportRequested = Signal(str, object)        # scope: "preset" (an Entry), "group" (its name) or "all" (None)
    deleteRequested = Signal(str, object)        # scope: "preset" (an Entry) or "group" (its name)
    applyToSelectionRequested = Signal(object)   # Entry

    def __init__(self, session: EditSession, library: PresetLibrary, state: AppState, parent: QWidget | None = None):
        super().__init__(parent)
        self._session = session
        self._library = library
        self._state = state
        self._applied: Entry | None = None       # the preset the owner clicked last (to mark one of equal names)
        self._noted_name: str | None = None
        self._undo: DeletedPresets | None = None
        self.setObjectName("presetsPanel")
        self.setFixedWidth(theme.EDIT_PANEL_W)
        self.setAcceptDrops(True)
        self.setStyleSheet(panel_style("presetsPanel") + self._extra_style())

        title = QLabel("Presets")
        title.setStyleSheet(f"font-weight: bold; font-size: {theme.FONT_PX + 1}px;")

        self.current = QLabel()
        self.current.setObjectName("current")
        self.current.setTextFormat(Qt.TextFormat.PlainText)
        self.current.setWordWrap(True)
        self.remove_button = QPushButton("Remove preset")
        self.remove_button.setObjectName("removeButton")
        self.remove_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.remove_button.setFixedHeight(theme.FLOAT_BAR_BTN_H)
        self.remove_button.clicked.connect(self.remove_preset)
        self.current_row = QWidget()
        row = QHBoxLayout(self.current_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        row.addWidget(self.current, 1)
        row.addWidget(self.remove_button)

        self.list = PresetList()
        self.list.clicked.connect(self.apply_entry)
        self.list.hovered.connect(self._on_hovered)
        self.list.contextRequested.connect(self._on_context)
        self.empty = QLabel(EMPTY_TEXT)
        self.empty.setObjectName("empty")
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.message = QLabel()
        self.message.setObjectName("message")
        self.message.setWordWrap(True)
        self.message.hide()

        self.undo_strip = QFrame()
        self.undo_strip.setObjectName("undoStrip")
        strip = QHBoxLayout(self.undo_strip)
        strip.setContentsMargins(10, 4, 6, 4)
        self.undo_label = QLabel()
        self.undo_button = QPushButton("Undo")
        self.undo_button.setObjectName("undoButton")
        self.undo_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.undo_button.setFixedHeight(theme.FLOAT_BAR_BTN_H)
        self.undo_button.clicked.connect(self.undo_delete)
        strip.addWidget(self.undo_label, 1)
        strip.addWidget(self.undo_button)
        self.undo_strip.hide()
        self._undo_timer = QTimer(self)
        self._undo_timer.setSingleShot(True)
        self._undo_timer.setInterval(theme.PRESET_UNDO_MS)
        self._undo_timer.timeout.connect(self._forget_undo)

        self.import_button = QPushButton("Import presets…")
        self.import_button.setObjectName("importButton")
        self.export_button = QPushButton("Export…")
        self.export_button.setObjectName("exportButton")
        for button in (self.import_button, self.export_button):
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFixedHeight(theme.CONTROL_H - 4)
        self.import_button.clicked.connect(self.importRequested)
        self.export_button.clicked.connect(lambda: self.exportRequested.emit("all", None))
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addWidget(self.import_button, 1)
        buttons.addWidget(self.export_button)
        hint = QLabel(DROP_HINT)
        hint.setObjectName("hint")
        hint.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.EDIT_PAD, 20, theme.EDIT_PAD, 16)
        layout.setSpacing(12)
        layout.addWidget(title)
        layout.addWidget(self.current_row)
        layout.addWidget(self.list, 1)
        layout.addWidget(self.empty, 1)
        layout.addWidget(self.message)
        layout.addWidget(self.undo_strip)
        layout.addLayout(buttons)
        layout.addWidget(hint)

        session.settingsChanged.connect(self._sync)
        library.changed.connect(self.refresh)
        library.deleted.connect(self._on_deleted)
        self.refresh()

    @staticmethod
    def _extra_style() -> str:
        return (
            f"#presetsPanel QLineEdit {{ background: {theme.BG_FIELD}; border: 1px solid {theme.LINE_STRONG};"
            f" border-radius: {theme.RADIUS}px; padding: 0 8px; selection-background-color: {theme.BG_SELECTED}; }}"
            f"#presetsPanel QLineEdit:focus {{ border-color: {theme.TEXT_DIM}; }}"
            f"#presetsPanel #current {{ color: {theme.TEXT_DIM}; font-size: {theme.FONT_EDIT_PX}px; }}"
            f"#presetsPanel #empty, #presetsPanel #hint {{ color: {theme.TEXT_FAINT};"
            f" font-size: {theme.FONT_EDIT_PX}px; }}"
            f"#presetsPanel #message {{ color: {theme.STATUS_WARN}; font-size: {theme.FONT_EDIT_PX}px; }}"
            f"#presetsPanel #undoStrip {{ background: {theme.BG_FLOAT}; border: 1px solid {theme.LINE_STRONG};"
            f" border-radius: {theme.RADIUS}px; }}"
            f"#presetsPanel #undoStrip QLabel {{ font-size: {theme.FONT_EDIT_PX}px; }}"
            f"#presetsPanel #importButton, #presetsPanel #exportButton {{ font-size: {theme.FONT_EDIT_PX}px;"
            f" font-weight: normal; }}"
        )

    # ---- the list ------------------------------------------------------------------------------
    def refresh(self) -> None:
        entries = self._library.entries
        self.list.set_entries(entries)
        self.list.setVisible(bool(entries))
        self.empty.setVisible(not entries)
        self.export_button.setEnabled(bool(entries))
        self._noted_name = None
        self._sync(self._session.settings)

    def _sync(self, settings) -> None:
        """Mark the preset on the open photo, show its name and what it leaves out."""
        name = settings.preset if self._session.photo is not None else ""
        self.current_row.setVisible(bool(name))
        self.current.setText(f"On this photo: {name}")
        found = self.list.model.find_named(name) if name else []
        if self._applied is not None and self._applied.name == name and self._applied in found:
            found = [self._applied]
        notes: dict = {}
        if found:
            try:
                skipped = lrpresets.load(found[0]).skipped
            except (OSError, lrpresets.PresetError):
                skipped = ()
            if skipped:
                notes[found[0].path] = not_carried_text(skipped)
        self.list.set_applied({e.path for e in found}, notes)
        if name != self._noted_name:
            self._noted_name = name
            if found:
                self.list.reveal(found[0])

    def applied_entries(self) -> list[Entry]:
        """The presets marked as the one on the photo."""
        model = self.list.model
        return [e for e in model.find_named(self._session.settings.preset)
                if model.index_of(e).data(APPLIED_ROLE)]

    # ---- putting a preset on the photo ------------------------------------------------------------
    def _load(self, entry: Entry) -> lrpresets.Preset | None:
        try:
            return lrpresets.load(entry)
        except (OSError, lrpresets.PresetError):
            self.message.setText(f"“{entry.name}” can't be read any more. Import it again, or delete it.")
            self.message.show()
            return None

    def apply_entry(self, entry: Entry) -> None:
        """A click: the preset goes on the open photo (through the session, so saving and Reset behave as for
        any edit)."""
        self.message.hide()
        self._session.set_preview(None)
        if self._session.photo is None:
            return
        preset = self._load(entry)
        if preset is None:
            return
        self._applied = entry
        self._session.set_settings(lrpresets.apply(self._session.settings, preset))
        self._sync(self._session.settings)

    def remove_preset(self) -> None:
        """Take the preset's colours and name off; a white balance the user set stays."""
        settings, presets = self._session.settings, []
        for entry in self._library.entries:
            if entry.name == settings.preset:
                try:
                    presets.append(lrpresets.load(entry))
                except (OSError, lrpresets.PresetError):
                    pass
        self._session.set_settings(lrpresets.remove_preset(settings, presets))

    def _on_hovered(self, entry: Entry | None) -> None:
        if entry is None or self._session.photo is None:
            self._session.set_preview(None)
            return
        try:
            preset = lrpresets.load(entry)
        except (OSError, lrpresets.PresetError):
            return
        self._session.set_preview(lrpresets.apply(self._session.settings, preset))

    def hideEvent(self, event) -> None:
        self._session.set_preview(None)
        super().hideEvent(event)

    # ---- right-click ----------------------------------------------------------------------------
    def build_menu(self, entry: Entry | None, group: str) -> QMenu:
        """The menu of a preset (``apply_selected`` when photos are selected, ``export``, ``delete``) or of a group
        (``export_group``, ``delete_group``)."""
        menu = QMenu(self)
        if entry is not None:
            selected = len(self._state.selection)
            if selected:
                action = menu.addAction(f"Apply to the selected photos ({selected})")
                action.setObjectName("apply_selected")
                action.triggered.connect(lambda _c=False: self.applyToSelectionRequested.emit(entry))
            action = menu.addAction("Export…")
            action.setObjectName("export")
            action.triggered.connect(lambda _c=False: self.exportRequested.emit("preset", entry))
            action = menu.addAction("Delete")
            action.setObjectName("delete")
            action.triggered.connect(lambda _c=False: self.deleteRequested.emit("preset", entry))
        else:
            action = menu.addAction("Export group…")
            action.setObjectName("export_group")
            action.triggered.connect(lambda _c=False: self.exportRequested.emit("group", group))
            action = menu.addAction("Delete group…")
            action.setObjectName("delete_group")
            action.triggered.connect(lambda _c=False: self.deleteRequested.emit("group", group))
        return menu

    def _on_context(self, entry, group: str, pos) -> None:
        menu = self.build_menu(entry, group)
        menu.exec(pos)
        menu.deleteLater()

    # ---- delete and Undo ----------------------------------------------------------------------------
    def _on_deleted(self, deleted: DeletedPresets) -> None:
        if not deleted.count:
            return
        self._undo = deleted
        self.undo_label.setText(deleted_text(deleted))
        self.undo_strip.show()
        self._undo_timer.start()

    def undo_delete(self) -> None:
        deleted, self._undo = self._undo, None
        self._undo_timer.stop()
        self.undo_strip.hide()
        if deleted is not None:
            self._library.restore(deleted)

    def _forget_undo(self) -> None:
        self._undo = None
        self.undo_strip.hide()

    # ---- drops ----------------------------------------------------------------------------------
    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if paths:
            event.acceptProposedAction()
            self.importDropped.emit([Path(p) for p in paths])

    # ---- for tests ------------------------------------------------------------------------------------
    def group_text(self, group: str) -> str:
        index = self.list.model.group_index(group)
        return f"{group} ({count_text(index.data(COUNT_ROLE))})" if index.isValid() else ""
