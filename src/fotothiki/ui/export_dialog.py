"""The export dialog: what to export, which sizes, format and destination, then progress and the result.

The batch itself is ``core.export.run_export`` on one worker thread (which fans out to its own pool).
Its progress callback runs on engine threads, so it only ever emits a Qt signal; widgets are touched
on the GUI thread alone. The dialog refuses to go away while the worker runs: closing it cancels the
batch and the dialog closes once the worker has stopped.
"""

from __future__ import annotations

import threading
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QObject, QPointF, QRectF, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QButtonGroup,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from ..catalog import PhotoCatalog
from ..core.export import FIT_BORDER, FIT_CROP, ExportJob, ExportReport, default_destination, plan_outputs, run_export
from ..core.presets import MAX_PX, MIN_PX, Preset, custom_width_preset, load_presets, original_preset, user_presets_path
from ..core.sidecar import load_edits, load_tags
from ..editing import EditSession
from ..originals import Batch, Originals, left_out
from ..state import AppState, ExportPrefs
from .icons import icon
from .widgets import REVEAL_TEXT, SegmentedControl, transparent

DIALOG_W = 640
LEFT_W = 252
ROW_H = 28
SCOPES = ("this", "selection", "folder")
FORMAT_KEYS = ("jpeg", "webp")
FIT_KEYS = (FIT_CROP, FIT_BORDER)
QUALITY_DEFAULT = {"jpeg": 90, "webp": 85}


def plural(count: int, one: str, many: str | None = None) -> str:
    return f"{count} {one if count == 1 else (many or one + 's')}"


def summary_text(photos: int, sizes: int) -> str:
    if photos == 0:
        return "No photos to export"
    if sizes == 0:
        return "Tick at least one size"
    return f"{plural(photos, 'photo')} × {plural(sizes, 'size')} = {plural(photos * sizes, 'file')}"


def preset_detail(preset: Preset) -> str:
    if preset.mode == "original":
        return "full resolution"
    if preset.mode == "long_edge":
        return f"{preset.long_edge} px long edge"
    if preset.mode == "exact":
        return f"{preset.width} × {preset.height}"
    return f"{preset.width} px wide"


# ---------------------------------------------------------------------------
# Small painted widgets
# ---------------------------------------------------------------------------
class OptionRow(QAbstractButton):
    """A radio button or check box with a label and a dim, right-aligned detail; painted from the theme
    so it looks the same on every platform."""

    def __init__(self, text: str, detail: str = "", kind: str = "check", parent: QWidget | None = None):
        super().__init__(parent)
        self._kind = kind
        self._detail = detail
        self.setText(text)
        self.setCheckable(True)
        self.setFixedHeight(ROW_H)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def detail(self) -> str:
        return self._detail

    def setDetail(self, text: str) -> None:
        self._detail = text
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(160, ROW_H)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        enabled = self.isEnabled()
        if enabled and self.underMouse():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.BG_HOVER))
            p.drawRoundedRect(QRectF(self.rect()), 4, 4)
        d = 16
        box = QRectF(6.5, (self.height() - d) / 2 + 0.5, d - 1, d - 1)
        checked = self.isChecked()
        if enabled:
            edge = QColor(theme.ACCENT if checked and self._kind == "radio" else theme.LINE_STRONG)
            if self.hasFocus():
                edge = QColor(theme.TEXT)
        else:
            edge = QColor(theme.LINE)
        p.setPen(QPen(edge, 1.3))
        if self._kind == "radio":
            p.setBrush(QColor(theme.BG_FIELD))
            p.drawEllipse(box)
            if checked:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(theme.ACCENT if enabled else theme.TEXT_FAINT))
                p.drawEllipse(box.center(), 3.5, 3.5)
        else:
            fill = (theme.ICON_ACTIVE_BG if enabled else theme.TEXT_FAINT) if checked else theme.BG_FIELD
            if checked:
                p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(fill))
            p.drawRoundedRect(box, 4, 4)
            if checked:
                p.setPen(QPen(QColor(theme.ICON_ACTIVE_FG), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                              Qt.PenJoinStyle.RoundJoin))
                x, y = box.left(), box.top()
                p.drawPolyline([QPointF(x + 3.6, y + 7.6), QPointF(x + 6.4, y + 10.4), QPointF(x + 11.8, y + 4.8)])

        small = QFont(self.font())
        small.setPixelSize(theme.FONT_SMALL_PX + 1)
        text_left = 6 + d + 10
        right = self.width() - 8
        detail_w = 0
        if self._detail:
            fm_small = QFontMetrics(small)
            detail = fm_small.elidedText(self._detail, Qt.TextElideMode.ElideMiddle, int(self.width() * 0.5))
            detail_w = fm_small.horizontalAdvance(detail)
            p.setFont(small)
            p.setPen(QColor(theme.TEXT_DIM if enabled else theme.TEXT_FAINT))
            p.drawText(QRectF(right - detail_w, 0, detail_w, self.height()),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, detail)
        p.setFont(self.font())
        label = QFontMetrics(self.font()).elidedText(self.text(), Qt.TextElideMode.ElideRight,
                                                     max(10, right - detail_w - 12 - text_left))
        p.setPen(QColor(theme.TEXT if enabled else theme.TEXT_FAINT))
        p.drawText(QRectF(text_left, 0, right - text_left, self.height()),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, label)


class _FitScrollArea(QScrollArea):
    """A scroll area as tall as its content, up to ``MAX_H``; only a very long presets file scrolls."""

    MAX_H = 440

    def sizeHint(self) -> QSize:
        inner = self.widget()
        height = inner.sizeHint().height() if inner is not None else 0
        return QSize(super().sizeHint().width(), min(height + 2, self.MAX_H))

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()


class PathField(QFrame):
    """A read-only box showing a path, elided in the middle; the tooltip carries the full path."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("pathField")
        self.setFixedHeight(theme.CONTROL_H)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._path = ""

    def path(self) -> str:
        return self._path

    def setPath(self, path: Path | str) -> None:
        self._path = str(path)
        self.setToolTip(self._path)
        self.update()

    def shown_text(self) -> str:
        fm = QFontMetrics(self.font())
        return fm.elidedText(self._path, Qt.TextElideMode.ElideMiddle, max(10, self.width() - 24))

    def paintEvent(self, event) -> None:
        super().paintEvent(event)  # background and border from the style sheet
        p = QPainter(self)
        p.setFont(self.font())
        p.setPen(QColor(theme.TEXT))
        p.drawText(QRectF(12, 0, self.width() - 24, self.height()),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self.shown_text())


def _style_sheet() -> str:
    t = theme
    rules = [
        ("QWidget", "background: transparent;"),
        ("#dlgHeader", f"border-bottom: 1px solid {t.LINE};"),
        ("#dlgFooter", f"border-top: 1px solid {t.LINE};"),
        ("#dlgTitle", f"font-size: {t.FONT_TITLE_PX}px;"),
        ('QLabel[role="section"]', f"color: {t.TEXT_DIM}; font-weight: bold; font-size: {t.FONT_EDIT_PX}px;"),
        ('QLabel[role="group"]', f"color: {t.TEXT_DIM}; font-size: {t.FONT_SMALL_PX + 1}px; padding-top: 8px;"),
        ('QLabel[role="dim"]', f"color: {t.TEXT_DIM};"),
        ('QLabel[role="note"]', f"color: {t.TEXT_FAINT}; font-size: {t.FONT_SMALL_PX}px;"),
        ('QLabel[role="headline"]', f"font-size: {t.FONT_TITLE_PX}px;"),
        ("QSpinBox", f"background: {t.BG_FIELD}; border: 1px solid {t.LINE_STRONG}; border-radius: {t.RADIUS}px;"
                     f" padding: 0 8px; min-height: {t.CONTROL_H - 2}px; selection-background-color: {t.BG_SELECTED};"),
        ("QSpinBox:focus", f"border-color: {t.TEXT_DIM};"),
        ("QSpinBox:disabled", f"color: {t.TEXT_FAINT}; border-color: {t.LINE};"),
        ("QSpinBox#customWidth", f"min-height: {t.CONTROL_H - 8}px; padding: 0 6px;"),
        ("#pathField", f"background: {t.BG_FIELD}; border: 1px solid {t.LINE_STRONG}; border-radius: {t.RADIUS}px;"),
        ("QPushButton", f"background: transparent; border: 1px solid {t.LINE_STRONG}; border-radius: {t.RADIUS}px;"
                        f" padding: 0 18px; min-height: {t.CONTROL_H - 2}px;"),
        ("QPushButton:hover:enabled", f"background: {t.BG_HOVER};"),
        ("QPushButton:disabled", f"color: {t.TEXT_FAINT}; border-color: {t.LINE};"),
        ("QPushButton#primary", f"background: {t.ICON_ACTIVE_BG}; color: {t.ICON_ACTIVE_FG};"
                                f" border-color: {t.ICON_ACTIVE_BG}; font-weight: bold;"),
        ("QPushButton#primary:hover:enabled", f"background: {t.TEXT};"),
        ("QPushButton#primary:disabled", f"background: {t.BG_SELECTED}; color: {t.TEXT_FAINT};"
                                         f" border-color: {t.BG_SELECTED};"),
        ("QPushButton#link", f"border: none; padding: 0 4px; min-height: 22px; color: {t.TEXT_DIM};"
                             f" font-size: {t.FONT_SMALL_PX + 1}px; text-decoration: underline;"),
        ("QPushButton#link:hover:enabled", f"background: transparent; color: {t.TEXT};"),
        ("QToolButton", f"background: transparent; border: 1px solid {t.LINE_STRONG}; border-radius: {t.RADIUS}px;"),
        ("QToolButton:hover:enabled", f"background: {t.BG_HOVER};"),
        ("QToolButton#close", "border: none;"),
        ("QProgressBar", f"background: {t.BG_FIELD}; border: 1px solid {t.LINE}; border-radius: 4px;"
                         " height: 8px; max-height: 8px;"),
        ("QProgressBar::chunk", f"background: {t.ICON_ACTIVE_BG}; border-radius: 3px;"),
        ("QScrollArea", "border: none;"),
        ("QScrollArea#failures", f"background: {t.BG_FIELD}; border: 1px solid {t.LINE}; border-radius: {t.RADIUS}px;"),
    ]
    body = "\n".join(f"#dlgFrame {sel} {{ {decl} }}" for sel, decl in rules)
    return f"#dlgFrame {{ background: {t.BG_PANEL}; border: 1px solid {t.LINE_STRONG}; }}\n{body}"


def build_header(title_text: str, on_close) -> QWidget:
    """The dialog header: the title at the left, a close button at the right. Shared by Export and Import."""
    header = QWidget()
    header.setObjectName("dlgHeader")
    header.setFixedHeight(52)
    row = QHBoxLayout(header)
    row.setContentsMargins(22, 0, 12, 0)
    title = QLabel(title_text)
    title.setObjectName("dlgTitle")
    close = QToolButton()
    close.setObjectName("close")
    close.setIcon(icon("x", theme.TEXT_DIM))
    close.setIconSize(QSize(theme.ICON_PX - 4, theme.ICON_PX - 4))
    close.setFixedSize(theme.CONTROL_H, theme.CONTROL_H)
    close.setToolTip("Close")
    close.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    close.clicked.connect(on_close)
    row.addWidget(title)
    row.addStretch(1)
    row.addWidget(close)
    return header


def drag_window_by_header(dialog: QDialog, header: QWidget, event) -> bool:
    """Let the frameless dialog be moved by its header. True when the press started a move."""
    if event.button() == Qt.MouseButton.LeftButton and event.position().y() < header.height():
        handle = dialog.windowHandle()
        if handle is not None:
            handle.startSystemMove()
            return True
    return False


def _section(text: str) -> QLabel:
    label = QLabel(text)
    label.setProperty("role", "section")
    return label


def _label(text: str, role: str) -> QLabel:
    label = QLabel(text)
    label.setProperty("role", role)
    return label


# ---------------------------------------------------------------------------
# Worker plumbing
# ---------------------------------------------------------------------------
class _Relay(QObject):
    """Lives on the GUI thread; worker threads emit its signals, which Qt queues to the GUI thread."""

    progress = Signal(int, int, object)  # done, total, path
    finished = Signal(object)            # ExportReport


# ---------------------------------------------------------------------------
# The dialog
# ---------------------------------------------------------------------------
class ExportDialog(QDialog):
    PAGE_FORM, PAGE_RUNNING, PAGE_DONE = 0, 1, 2

    def __init__(self, state: AppState, catalog: PhotoCatalog, session: EditSession, parent: QWidget | None = None):
        super().__init__(parent)
        self._state, self._catalog, self._session = state, catalog, session
        self.setObjectName("exportDialog")
        self.setWindowTitle("Export")
        self.setModal(True)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setFixedWidth(DIALOG_W)
        self.setStyleSheet(_style_sheet())

        prefs = state.export_prefs()
        self._quality = {"jpeg": prefs.quality_jpeg, "webp": prefs.quality_webp}
        self._fmt = prefs.fmt
        self._destination = default_destination(state.folder) if state.folder is not None else Path.home() / "export"
        self._loading = True

        self.originals: Originals | None = None
        self._batch: Batch | None = None
        self._missing: dict[Path, str] = {}
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._running = False
        self._close_result: int | None = None
        self._planned = 0
        self._report: ExportReport | None = None
        self._relay = _Relay(self)
        self._relay.progress.connect(self._on_progress)
        self._relay.finished.connect(self._on_finished)

        self._presets, self._problem = load_presets()

        frame = QFrame()
        frame.setObjectName("dlgFrame")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(frame)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(1, 1, 1, 1)
        layout.setSpacing(0)
        layout.addWidget(self._build_header())
        self.stack = QStackedWidget()
        layout.addWidget(self.stack)
        self.stack.addWidget(self._build_form(prefs))
        self.stack.addWidget(self._build_running())
        self.stack.addWidget(self._build_done())

        self._loading = False
        self._refresh()

    # ---- construction -----------------------------------------------------------------
    def _build_header(self) -> QWidget:
        self._header = build_header("Export", self.reject)
        return self._header

    def _build_form(self, prefs: ExportPrefs) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        body = QWidget()
        columns = QHBoxLayout(body)
        columns.setContentsMargins(22, 18, 22, 20)
        columns.setSpacing(28)
        columns.addWidget(self._build_left(prefs))
        columns.addWidget(self._build_right(prefs), 1)
        outer.addWidget(body, 1)

        footer = QWidget()
        footer.setObjectName("dlgFooter")
        row = QHBoxLayout(footer)
        row.setContentsMargins(22, 14, 22, 14)
        row.setSpacing(10)
        self.summary = QLabel()
        self.summary.setProperty("role", "dim")
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_button.clicked.connect(self.reject)
        self.export_button = QPushButton("Export")
        self.export_button.setObjectName("primary")
        self.export_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.export_button.setDefault(True)
        self.export_button.clicked.connect(self.start_export)
        row.addWidget(self.summary, 1)
        row.addWidget(self.cancel_button)
        row.addWidget(self.export_button)
        outer.addWidget(footer)
        return page

    def _build_left(self, prefs: ExportPrefs) -> QWidget:
        column = QWidget()
        column.setFixedWidth(LEFT_W)
        v = QVBoxLayout(column)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        v.addWidget(_section("What to export"))
        v.addSpacing(6)
        self.scope_rows: dict[str, OptionRow] = {}
        group = QButtonGroup(self)
        for key, text in (("this", "This photo"), ("selection", "Selected photos"), ("folder", "Whole folder")):
            row = OptionRow(text, kind="radio")
            group.addButton(row)
            group.setExclusive(True)
            row.toggled.connect(self._refresh)
            v.addWidget(row)
            self.scope_rows[key] = row
        self._scope_group = group
        self._init_scope()

        v.addSpacing(20)
        self.shape_label = _label("When the shape doesn't match", "section")
        v.addWidget(self.shape_label)
        v.addSpacing(6)
        self.shape = SegmentedControl(["Crop to fill", "Fit with border"],
                                      FIT_KEYS.index(prefs.fit) if prefs.fit in FIT_KEYS else 0)
        self.shape.currentChanged.connect(self._refresh)
        v.addWidget(self.shape)

        v.addSpacing(20)
        v.addWidget(_section("Format"))
        v.addSpacing(6)
        format_row = QHBoxLayout()
        format_row.setSpacing(10)
        self.format_control = SegmentedControl(["JPEG", "WebP"], FORMAT_KEYS.index(self._fmt))
        self.format_control.setFixedWidth(128)
        self.format_control.currentChanged.connect(self._on_format)
        quality_label = _label("Quality", "dim")
        self.quality = QSpinBox()
        self.quality.setRange(1, 100)
        self.quality.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.quality.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.quality.setFixedWidth(60)
        self.quality.setValue(self._quality[self._fmt])
        self.quality.valueChanged.connect(self._on_quality)
        self.quality.setToolTip("1 to 100; higher is larger and sharper")
        format_row.addWidget(self.format_control)
        format_row.addStretch(1)
        format_row.addWidget(quality_label)
        format_row.addWidget(self.quality)
        v.addLayout(format_row)
        v.addSpacing(6)
        self.keywords_row = OptionRow("Write tags as keywords")
        self.keywords_row.setObjectName("keywordsRow")
        self.keywords_row.setChecked(prefs.tags_as_keywords)
        self.keywords_row.setToolTip("So other programs and phones can search exported photos by your tags.")
        self.keywords_row.toggled.connect(self._refresh)
        v.addWidget(self.keywords_row)

        v.addSpacing(20)
        v.addWidget(_section("Save to"))
        v.addSpacing(6)
        dest_row = QHBoxLayout()
        dest_row.setSpacing(8)
        self.path_field = PathField()
        self.path_field.setPath(self._destination)
        self.browse_button = QToolButton()
        self.browse_button.setIcon(icon("folder-open", theme.TEXT))
        self.browse_button.setIconSize(QSize(theme.ICON_PX - 2, theme.ICON_PX - 2))
        self.browse_button.setFixedSize(theme.CONTROL_H, theme.CONTROL_H)
        self.browse_button.setToolTip("Choose another folder")
        self.browse_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.browse_button.clicked.connect(self.browse)
        dest_row.addWidget(self.path_field, 1)
        dest_row.addWidget(self.browse_button)
        v.addLayout(dest_row)
        v.addStretch(1)
        return column

    def _build_right(self, prefs: ExportPrefs) -> QWidget:
        column = QWidget()
        v = QVBoxLayout(column)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addWidget(_section("Sizes — tick one or more"))
        v.addSpacing(6)

        inner = QWidget()
        inner_layout = QVBoxLayout(inner)
        inner_layout.setContentsMargins(0, 0, 0, 0)
        inner_layout.setSpacing(0)
        self.size_rows: dict[str, OptionRow] = {}
        ticked = set(prefs.preset_ids)

        def add(preset: Preset) -> None:
            row = OptionRow(preset.name, preset_detail(preset))
            row.setChecked(preset.id in ticked)
            row.toggled.connect(self._refresh)
            inner_layout.addWidget(row)
            self.size_rows[preset.id] = row

        add(original_preset())
        groups: dict[str, list[Preset]] = {}
        for preset in self._presets:
            if preset.id != "original":
                groups.setdefault(preset.group, []).append(preset)
        for group, items in groups.items():
            if group:
                inner_layout.addWidget(_label(group, "group"))
            for preset in items:
                add(preset)
        inner_layout.addWidget(_label("Custom", "group"))

        custom = QWidget()
        custom_row = QHBoxLayout(custom)
        custom_row.setContentsMargins(0, 0, 8, 0)
        custom_row.setSpacing(6)
        self.custom_row = OptionRow("Width")
        self.custom_row.setFixedWidth(100)
        self.custom_row.setChecked(prefs.custom_on)
        self.custom_row.toggled.connect(self._refresh)
        self.custom_width = QSpinBox()
        self.custom_width.setObjectName("customWidth")
        self.custom_width.setRange(MIN_PX, MAX_PX)
        self.custom_width.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.custom_width.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.custom_width.setFixedWidth(68)
        self.custom_width.setValue(prefs.custom_width)
        self.custom_width.setToolTip(f"{MIN_PX} to {MAX_PX} pixels; the height follows the photo")
        self.custom_width.valueChanged.connect(self._on_custom_width)
        px = _label("px", "dim")
        auto = _label("height automatic", "dim")
        auto.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        small = auto.font()
        small.setPixelSize(theme.FONT_SMALL_PX + 1)
        auto.setFont(small)
        custom_row.addWidget(self.custom_row)
        custom_row.addWidget(self.custom_width)
        custom_row.addWidget(px)
        custom_row.addStretch(1)
        custom_row.addWidget(auto)
        inner_layout.addWidget(custom)
        inner_layout.addStretch(1)

        self._sizes_scroll = _FitScrollArea()
        self._sizes_scroll.setWidgetResizable(True)
        self._sizes_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._sizes_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._sizes_scroll.setWidget(inner)
        inner.setProperty("transparent", True)
        v.addWidget(self._sizes_scroll, 1)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 6, 0, 0)
        self.problem_label = _label(self._problem or "", "note")
        self.problem_label.setWordWrap(True)
        self.problem_label.setVisible(bool(self._problem))
        self.edit_presets_button = QPushButton("Edit presets…")
        self.edit_presets_button.setObjectName("link")
        self.edit_presets_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.edit_presets_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.edit_presets_button.setToolTip("Opens the presets file in your default editor. "
                                            "Changes apply the next time this dialog opens.")
        self.edit_presets_button.clicked.connect(self.edit_presets)
        v.addWidget(self.problem_label)
        footer.addStretch(1)
        footer.addWidget(self.edit_presets_button)
        v.addLayout(footer)
        return column

    def _build_running(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(22, 24, 22, 20)
        v.setSpacing(10)
        self.running_title = _label("Exporting…", "headline")
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(8)
        self.count_label = QLabel("")
        self.file_label = _label("", "dim")
        v.addWidget(self.running_title)
        v.addSpacing(8)
        v.addWidget(self.progress)
        v.addWidget(self.count_label)
        v.addWidget(self.file_label)
        v.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        self.stop_button = QPushButton("Cancel")
        self.stop_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_button.clicked.connect(self.cancel_run)
        row.addWidget(self.stop_button)
        v.addSpacing(30)
        v.addLayout(row)
        return page

    def _build_done(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(22, 24, 22, 20)
        v.setSpacing(10)
        self.done_title = _label("", "headline")
        self.done_path = PathField()
        self.failed_title = QLabel("")
        self.failures = QScrollArea()
        self.failures.setObjectName("failures")
        self.failures.setWidgetResizable(True)
        self.failures.setFixedHeight(130)
        self._failure_list = QWidget()
        self._failure_layout = QVBoxLayout(self._failure_list)
        self._failure_layout.setContentsMargins(12, 8, 12, 8)
        self._failure_layout.setSpacing(4)
        self.failures.setWidget(self._failure_list)
        v.addWidget(self.done_title)
        v.addWidget(self.done_path)
        v.addSpacing(6)
        v.addWidget(self.failed_title)
        v.addWidget(self.failures)
        v.addStretch(1)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.reveal_button = QPushButton(REVEAL_TEXT)
        self.reveal_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reveal_button.clicked.connect(self.reveal)
        self.done_button = QPushButton("Done")
        self.done_button.setObjectName("primary")
        self.done_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.done_button.clicked.connect(self.accept)
        row.addWidget(self.reveal_button)
        row.addStretch(1)
        row.addWidget(self.done_button)
        v.addSpacing(16)
        v.addLayout(row)
        return page

    # ---- scope ---------------------------------------------------------------------------
    def this_photo(self) -> Path | None:
        """The current photo in single view, otherwise the first selected one."""
        if self._state.view_mode == "single" and self._state.current_photo is not None:
            return self._state.current_photo
        selection = self._state.selection
        return selection[0] if selection else None

    def _init_scope(self) -> None:
        this, selection = self.this_photo(), self._state.selection
        folder = [p.path for p in self._catalog.all_photos]
        self._folder_paths = folder
        self.scope_rows["this"].setDetail(this.stem if this is not None else "")
        self.scope_rows["selection"].setDetail(str(len(selection)) if selection else "")
        self.scope_rows["folder"].setDetail(str(len(folder)))
        self.scope_rows["this"].setEnabled(this is not None)
        self.scope_rows["selection"].setEnabled(bool(selection))
        self.scope_rows["folder"].setEnabled(bool(folder))
        if self._state.view_mode == "single":
            default = "this"
        elif len(selection) >= 2:
            default = "selection"
        elif len(selection) == 1:
            default = "this"
        else:
            default = "folder"
        if not self.scope_rows[default].isEnabled():
            default = next((k for k in SCOPES if self.scope_rows[k].isEnabled()), default)
        self.scope_rows[default].setChecked(True)

    def scope(self) -> str:
        return next((k for k in SCOPES if self.scope_rows[k].isChecked()), "folder")

    def set_scope(self, scope: str) -> None:
        self.scope_rows[scope].setChecked(True)

    def photos(self) -> list[Path]:
        scope = self.scope()
        if scope == "this":
            this = self.this_photo()
            return [this] if this is not None else []
        if scope == "selection":
            return list(self._state.selection)
        return list(self._folder_paths)

    # ---- sizes, format, destination ----------------------------------------------------------
    def selected_presets(self) -> list[Preset]:
        chosen: list[Preset] = []
        original = self.size_rows["original"]
        if original.isChecked():
            chosen.append(original_preset())
        for preset in self._presets:
            row = self.size_rows.get(preset.id)
            if preset.id != "original" and row is not None and row.isChecked():
                chosen.append(preset)
        if self.custom_row.isChecked():
            chosen.append(custom_width_preset(self.custom_width.value()))
        unique: dict[str, Preset] = {}
        for preset in chosen:
            unique.setdefault(preset.id, preset)
        return list(unique.values())

    def file_count(self) -> int:
        return len(self.photos()) * len(self.selected_presets())

    def fmt(self) -> str:
        return FORMAT_KEYS[self.format_control.currentIndex()]

    def fit(self) -> str:
        return FIT_KEYS[self.shape.currentIndex()]

    def destination(self) -> Path:
        return self._destination

    def set_destination(self, path: Path) -> None:
        self._destination = Path(path)
        self.path_field.setPath(self._destination)

    def browse(self) -> None:
        start = str(self._destination if self._destination.is_dir() else self._destination.parent)
        chosen = QFileDialog.getExistingDirectory(self, "Save exported photos to", start)
        if chosen:
            self.set_destination(Path(chosen))

    def edit_presets(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(user_presets_path())))

    def reveal(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._destination)))

    def _on_format(self, _index: int) -> None:
        old = self._fmt
        self._quality[old] = self.quality.value()
        self._fmt = self.fmt()
        self.quality.blockSignals(True)
        self.quality.setValue(self._quality[self._fmt])
        self.quality.blockSignals(False)
        self._refresh()

    def _on_quality(self, value: int) -> None:
        self._quality[self._fmt] = value
        self._refresh()

    def _on_custom_width(self, _value: int) -> None:
        if not self._loading:
            self.custom_row.setChecked(True)  # typing a number implies using it
        self._refresh()

    def prefs(self) -> ExportPrefs:
        quality = dict(self._quality)
        quality[self._fmt] = self.quality.value()
        return ExportPrefs(
            preset_ids=tuple(i for i, row in self.size_rows.items() if row.isChecked()),
            custom_width=self.custom_width.value(),
            custom_on=self.custom_row.isChecked(),
            fit=self.fit(),
            fmt=self.fmt(),
            quality_jpeg=quality["jpeg"],
            quality_webp=quality["webp"],
            tags_as_keywords=self.keywords_row.isChecked(),
        )

    def _refresh(self, *_args) -> None:
        if self._loading:
            return
        photos, presets = len(self.photos()), self.selected_presets()
        files = photos * len(presets)
        self.summary.setText(summary_text(photos, len(presets)))
        self.export_button.setText(f"Export {plural(files, 'file')}" if files else "Export")
        self.export_button.setEnabled(files > 0)
        exact = any(p.mode == "exact" for p in presets)
        self.shape.setEnabled(exact)
        self.shape_label.setEnabled(exact)
        self.shape_label.setStyleSheet("" if exact else f"color: {theme.TEXT_FAINT};")
        self.shape.setToolTip("" if exact else "Only matters for sizes with a fixed width and height")
        self._state.set_export_prefs(self.prefs())

    # ---- running -------------------------------------------------------------------------------------
    @property
    def page(self) -> str:
        return ("form", "running", "done")[self.stack.currentIndex()]

    def is_running(self) -> bool:
        return self._running

    def build_jobs(self, photos: list[Path], presets: list[Preset]) -> list[ExportJob]:
        targets = plan_outputs(photos, presets, self._destination, self.fmt())
        by_photo: dict[Path, list] = {}
        for target in targets:
            by_photo.setdefault(target.photo, []).append(target)
        current = self._session.photo
        with_tags = self.keywords_row.isChecked()
        return [
            ExportJob(photo, self._session.settings if photo == current else load_edits(photo), items,
                      tuple(load_tags(photo)) if with_tags else ())
            for photo, items in by_photo.items()
        ]

    def start_export(self) -> None:
        if self._running or self.page != "form":
            return
        photos, presets = self.photos(), self.selected_presets()
        if not photos or not presets:
            return
        self._session.flush()  # what is on screen is what gets exported
        jobs = self.build_jobs(photos, presets)
        self._planned = sum(len(j.targets) for j in jobs)
        fmt, fit = self.fmt(), self.fit()
        quality = self.quality.value()
        self._state.set_export_prefs(self.prefs())
        self._cancel.clear()
        self._running = True
        self.progress.setRange(0, self._planned)
        self.progress.setValue(0)
        self.count_label.setText(f"0 of {plural(self._planned, 'file')}")
        self.file_label.setText("Starting…")
        self.stop_button.setEnabled(True)
        self.stop_button.setText("Cancel")
        self.running_title.setText("Exporting…")
        self._set_page(self.PAGE_RUNNING)
        relay, cancel = self._relay, self._cancel

        def work() -> None:
            try:
                available = [job for job in jobs if job.photo not in self._missing]
                report = run_export(available, fmt, quality, fit,
                                    progress=lambda done, total, path: relay.progress.emit(done, total, path),
                                    cancel=cancel)
            except BaseException as exc:  # never leave the dialog waiting
                report = ExportReport(failed=[(photos[0], str(exc) or type(exc).__name__)], cancelled=cancel.is_set())
            report.failed.extend(self._missing.items())
            relay.finished.emit(report)

        def ready(missing: dict[Path, str]) -> None:
            self._batch = None
            self._missing = missing
            self.file_label.setText("Starting…")
            self._thread = threading.Thread(target=work, name="fotothiki-export", daemon=True)
            self._thread.start()

        if self.originals is None:
            ready({})
        else:
            self._batch = Batch(photos, self.file_label.setText, ready)
            self.originals.start(self._batch)

    def cancel_run(self) -> None:
        """Ask the batch to stop; the finished page appears once the worker has."""
        if not self._running:
            return
        self._cancel.set()
        self.stop_button.setEnabled(False)
        self.stop_button.setText("Stopping…")
        self.running_title.setText("Stopping…")
        if self._batch is not None:
            self._batch.cancelled = True
            self._batch = None
            self._on_finished(ExportReport(cancelled=True))

    def _on_progress(self, done: int, total: int, path: Path) -> None:
        if not self._running:
            return
        self.progress.setRange(0, total)
        self.progress.setValue(done)
        self.count_label.setText(f"{done} of {plural(total, 'file')}")
        self.file_label.setText(f"{path.parent.name}/{path.name}")

    def _on_finished(self, report: ExportReport) -> None:
        if self._thread is not None:
            self._thread.join()
            self._thread = None
        self._running = False
        self._report = report
        if self._close_result is not None:
            result, self._close_result = self._close_result, None
            super().done(result)
            return
        self._show_report(report)

    def _show_report(self, report: ExportReport) -> None:
        written = len(report.written)
        if report.cancelled:
            self.done_title.setText(f"Stopped — {written} of {plural(self._planned, 'file')} written")
        elif written == 0:
            self.done_title.setText("No files written")
        else:
            self.done_title.setText(f"{plural(written, 'file')} written")
        self.done_path.setPath(self._destination)
        self.reveal_button.setEnabled(self._destination.exists())
        while self._failure_layout.count():
            item = self._failure_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        failed = report.failed
        self.failed_title.setVisible(bool(failed))
        self.failures.setVisible(bool(failed))
        if failed:
            self.failed_title.setText(f"{plural(len(failed), 'photo')} could not be exported")
            if self._missing:
                line = QLabel(left_out(self._missing))
                line.setTextFormat(Qt.TextFormat.PlainText)
                line.setWordWrap(True)
                self._failure_layout.addWidget(line)
            for photo, reason in failed:
                if photo in self._missing:
                    continue
                if reason.startswith(("b'", 'b"')) and reason[-1] == reason[1]:  # rawpy reports bytes
                    reason = reason[2:-1]
                line = QLabel(f"{photo.name} — {reason}")
                line.setWordWrap(True)
                line.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                self._failure_layout.addWidget(line)
            self._failure_layout.addStretch(1)
        self._set_page(self.PAGE_DONE)

    def _set_page(self, index: int) -> None:
        """Show a page and fit the dialog to it (a stack is otherwise as tall as its tallest page)."""
        for i in range(self.stack.count()):
            page = self.stack.widget(i)
            page.setSizePolicy(QSizePolicy.Policy.Preferred,
                               QSizePolicy.Policy.Preferred if i == index else QSizePolicy.Policy.Ignored)
        self.stack.setCurrentIndex(index)
        self.adjustSize()

    def report(self) -> ExportReport | None:
        return self._report

    # ---- closing ---------------------------------------------------------------------------------------
    def done(self, result: int) -> None:
        """Every way of closing ends here: while the batch runs it is stopped first and the dialog
        stays alive until the worker has finished."""
        if self._running:
            self._close_result = result
            self.cancel_run()
            return
        super().done(result)

    def shutdown(self) -> None:
        """Stop a running batch and wait for the worker (the application is quitting)."""
        if self._batch is not None:
            self._batch.cancelled = True
            self._batch = None
        if self._thread is not None:
            self._cancel.set()
            self._thread.join()
            self._thread = None
        self._running = False

    # ---- dragging the frameless window ---------------------------------------------------------------------
    def mousePressEvent(self, event) -> None:
        if not drag_window_by_header(self, self._header, event):
            super().mousePressEvent(event)


def make_export_dialog(state: AppState, catalog: PhotoCatalog, session: EditSession,
                       parent: QWidget | None = None) -> ExportDialog:
    """The one place the dialog is constructed (tests and the screenshot script go through it)."""
    return ExportDialog(state, catalog, session, parent)
