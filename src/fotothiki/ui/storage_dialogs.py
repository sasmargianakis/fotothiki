"""The windows of storage sync that belong to the Storage view of the Sync page: the questions, what the storage
holds, the settings, checking the storage and the two "are you sure" questions (turn off, empty).

They talk to ``StorageSync`` only (and use ``core.held`` data and the thumbnail renderer to draw previews). A dialog
never opens a storage, the settings file or the sync core itself. Every sentence is the one of
``mockups/storage-sync.html`` (sections 6, 8 and 10), or says so where it had to be made up.
"""

from __future__ import annotations

import html
from datetime import datetime
from pathlib import Path

import shiboken6
from PySide6.QtCore import QObject, QRectF, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSpinBox,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from ..core import held as held_mod
from ..core import sidecar
from ..core import storage_config as sc
from ..core.develop import EditSettings
from ..core import storage_status as status_codes
from ..core.sync_config import MAX_HOLD_DAYS, MIN_HOLD_DAYS
from ..core.thumbnails import render_thumbnail
from ..relay_guard import RelayGuard
from ..storagesync import (
    Q_BIG_DELETE,
    Q_DELETED,
    Q_DELETED_ELSEWHERE,
    Q_EDITS,
    Q_FACE,
    Q_FILE,
    Q_LOST_SETTINGS,
    Q_TWO_PLACES,
    Q_WENT_BACK,
    CheckLine,
    CheckResult,
    Choice,
    HeldStats,
    KeepInfo,
    QuestionView,
    Side,
    StorageSync,
)
from . import sync_format as fmt
from .backup_dialogs import _field_label, _footer
from .backup_format import format_count, plural
from .backup_widgets import role_label, set_role
from .sync_dialogs import _Choice, _SyncDialog, _sync_sheet

THIS_COMPUTER = "This computer"


def _storage_sheet() -> str:
    t = theme
    extra = [
        ("QToolButton#nav", f"border: none; background: transparent; color: {t.TEXT_DIM};"
                            f" font-size: {t.FONT_TITLE_PX}px; padding: 0 4px;"),
        ("QToolButton#nav:hover:enabled", f"color: {t.TEXT};"),
        ("QToolButton#nav:disabled", f"color: {t.TEXT_FAINT};"),
        ("QSpinBox#limit", f"min-width: {t.SYNC_DAYS_W - 16}px; max-width: {t.SYNC_DAYS_W}px;"),
    ]
    return _sync_sheet() + "\n" + "\n".join(f"#dlgFrame {sel} {{ {decl} }}" for sel, decl in extra)


class _StorageDialog(_SyncDialog):
    def __init__(self, title: str, width: int, storage: StorageSync, parent: QWidget | None = None):
        super().__init__(title, width, storage, parent)  # type: ignore[arg-type]
        self.setStyleSheet(_storage_sheet())

    @property
    def _storage(self) -> StorageSync:
        return self._sync  # type: ignore[return-value]

    def _fit(self) -> None:
        """As the base, but as tall as the wrapped texts need at this width (the base also counts the one-line
        size guess of a wrapped label, which leaves blank bands)."""
        page = self.stack.currentWidget()
        if page is None:
            return
        layout = page.layout()
        layout.activate()
        wanted = layout.totalHeightForWidth(self.width() - 2) if layout.hasHeightForWidth() else page.sizeHint().height()
        wanted = max(wanted, layout.minimumSize().height())
        self.stack.setFixedHeight(wanted)
        self.setFixedHeight(self._header.height() + wanted + 2)

    def _link(self, text: str) -> QPushButton:
        button = self._button(text)
        button.setObjectName("link")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        return button

    def _disconnect(self, pairs) -> None:
        for signal, slot in pairs:
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass


# ---------------------------------------------------------------------------------------------
# Previews
# ---------------------------------------------------------------------------------------------
FACE_MARGIN = 0.9  # a face is shown with this much of its own size around it


def render_side_image(photo: Path, edits: dict | None, face: tuple[float, ...] | None) -> tuple[QImage, tuple | None] | None:
    """The picture of one side: the photo with its edits ``edits`` ({} or None for the photo's own saved edits), or,
    for a face, the upright photo cut around the face. Returns (image, the face's frame in it as fractions) or None
    when the photo cannot be read. Safe on a worker thread (no widgets)."""
    try:
        if face:
            pil = render_thumbnail(photo, None)
        else:
            settings = EditSettings.from_dict(edits) if edits is not None else sidecar.load_edits(photo)
            pil = render_thumbnail(photo, settings)
        pil = pil.convert("RGB")
    except Exception:  # an unreadable photo is a placeholder, not an error
        return None
    w, h = pil.size
    image = QImage(pil.tobytes(), w, h, w * 3, QImage.Format.Format_RGB888).copy()
    if not face or len(face) < 4:
        return image, None
    fx, fy, fw, fh = (float(v) for v in face[:4])
    x0, y0 = max(0.0, fx - fw * FACE_MARGIN), max(0.0, fy - fh * FACE_MARGIN)
    x1, y1 = min(1.0, fx + fw * (1 + FACE_MARGIN)), min(1.0, fy + fh * (1 + FACE_MARGIN))
    px0, py0, px1, py1 = round(x0 * w), round(y0 * h), max(round(x1 * w), round(x0 * w) + 1), max(round(y1 * h), round(y0 * h) + 1)
    crop = image.copy(px0, py0, px1 - px0, py1 - py0)
    cw, ch = max(1, crop.width()), max(1, crop.height())
    frame = ((fx * w - px0) / cw, (fy * h - py0) / ch, fw * w / cw, fh * h / ch)
    return crop, frame


class _PreviewRelay(QObject):
    ready = Signal(int, object, object)  # serial, QImage or None, face frame or None


class _PreviewJob(QRunnable):
    def __init__(self, guard: RelayGuard, serial: int, photo: Path, edits: dict | None, face: tuple | None):
        super().__init__()
        self.setAutoDelete(True)
        self._guard, self._serial, self._args = guard, serial, (photo, edits, face)

    def run(self) -> None:
        got = render_side_image(*self._args)
        self._guard.emit("ready", self._serial, got[0] if got else None, got[1] if got else None)


class PhotoBox(QWidget):
    """A picture drawn to fit its box, on the dark photo colour; a placeholder (with a word) until there is one, or
    when there will not be one. A face's frame is drawn over the picture."""

    def __init__(self, height: int, width: int | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedHeight(height)
        if width is not None:
            self.setFixedWidth(width)
        self._image: QImage | None = None
        self._frame: tuple | None = None
        self._word = ""

    @property
    def word(self) -> str:
        return self._word

    @property
    def has_image(self) -> bool:
        return self._image is not None

    def set_word(self, word: str) -> None:
        self._image, self._frame, self._word = None, None, word
        self.update()

    def set_image(self, image: QImage | None, frame: tuple | None = None) -> None:
        if image is None or image.isNull():
            self.set_word("No preview")
            return
        self._image, self._frame, self._word = image, frame, ""
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        rect = QRectF(self.rect())
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.BG_PHOTO if self._image is not None else theme.BG_PLACEHOLDER))
        p.drawRoundedRect(rect, theme.RADIUS, theme.RADIUS)
        if self._image is None:
            p.setPen(QColor(theme.TEXT_FAINT))
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._word)
            return
        iw, ih = self._image.width(), self._image.height()
        scale = min(rect.width() / iw, rect.height() / ih)
        w, h = iw * scale, ih * scale
        target = QRectF(rect.x() + (rect.width() - w) / 2, rect.y() + (rect.height() - h) / 2, w, h)
        p.drawImage(target, self._image)
        if self._frame:
            fx, fy, fw, fh = self._frame
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(theme.CROP_LINE), theme.PHOTO_OUTLINE_W))
            p.drawRect(QRectF(target.x() + fx * w, target.y() + fy * h, fw * w, fh * h))


class PreviewLoader(QObject):
    """Draws pictures on two worker threads and hands each to the box that asked, on the UI thread."""

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._relay = _PreviewRelay(self)
        self._relay.ready.connect(self._arrived)
        self._guard = RelayGuard(self._relay)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(2)
        self._serial = 0
        self._waiting: dict[int, PhotoBox] = {}

    def load(self, box: PhotoBox, photo: Path | None, edits: dict | None, face: tuple | None = None) -> None:
        """Fill ``box`` with the side's picture. No photo, or a photo that is not here: the placeholder, at once."""
        if photo is None or not Path(photo).is_file():
            box.set_word("No preview")
            return
        box.set_word("Loading…")
        self._serial += 1
        self._waiting[self._serial] = box
        self._pool.start(_PreviewJob(self._guard, self._serial, Path(photo), edits, face))

    def pending(self) -> int:
        return len(self._waiting)

    def _arrived(self, serial: int, image: object, frame: object) -> None:
        box = self._waiting.pop(serial, None)
        if box is not None and shiboken6.isValid(box):
            box.set_image(image if isinstance(image, QImage) else None, frame if isinstance(frame, tuple) else None)

    def close(self) -> None:
        self._guard.close()
        self._pool.clear()
        self._waiting.clear()


# ---------------------------------------------------------------------------------------------
# Questions
# ---------------------------------------------------------------------------------------------
def _dim(text: str) -> str:
    return f'<span style="color:{theme.TEXT_DIM}">{html.escape(text)}</span>'


def _rich(text: str, role: str = "body") -> QLabel:
    label = role_label(text, role)
    label.setTextFormat(Qt.TextFormat.RichText)
    label.setWordWrap(True)
    return label


def _when(side: Side) -> str:
    return fmt.sync_time(side.when) if side.when else ""


def _middle(device: str) -> str:
    """"This computer" in the middle of a sentence: "Edited on this computer"."""
    return "this computer" if device == THIS_COMPUTER else device


def side_head(side: Side, with_note: bool = False) -> str:
    """"<b>Laptop</b> · 3 Dec, 21:14" as rich text."""
    bits = [b for b in (_when(side), side.note if with_note else "") if b]
    tail = " " + _dim("· " + " · ".join(bits)) if bits else ""
    return f"<b>{html.escape(side.device)}</b>{tail}"


def side_sentence(view: QuestionView, side: Side) -> str:
    """The one line a side gets in the text-only questions."""
    device = html.escape(_middle(side.device))
    when = " " + _dim("· " + _when(side)) if side.when else ""
    if view.kind == Q_DELETED:
        verb = "Deleted on" if side.note.lower().startswith("deleted") else "Edited on"
        return f"{verb} <b>{device}</b>{when}"
    if view.kind == Q_TWO_PLACES:
        them = "them" if view.count > 1 else "it"
        return f"<b>{html.escape(side.device)}</b> moved {them} to <b>{html.escape(side.note)}</b>"
    bits = [b for b in (_when(side), side.note) if b]
    return f"<b>{html.escape(side.device)}</b>" + (" " + _dim("· " + " · ".join(bits)) if bits else "")


class QuestionsDialog(_StorageDialog):
    """The questions of storage sync, one at a time. "Later" goes to the next without answering."""

    def __init__(self, storage: StorageSync, parent: QWidget | None = None):
        super().__init__("Questions", theme.STORAGE_QUESTION_W, storage, parent)
        self._views: list[QuestionView] = list(storage.questions())
        self._index = 0
        self._current_id = ""
        self._previews = PreviewLoader(self)
        self.choice_buttons: list[QPushButton] = []
        self.side_boxes: list[PhotoBox] = []
        self.sides_labels: list[QLabel] = []
        self.big_list: QListWidget | None = None
        self.header_label: QLabel | None = None
        self.footer_label: QLabel | None = None
        self.text_labels: list[QLabel] = []

        row = self._header.layout()
        self.counter = role_label("", "dim")
        self.prev_button = self._nav("‹", "Previous question")
        self.next_button = self._nav("›", "Next question")
        position = row.count() - 1  # before the close button
        for w in (self.counter, self.prev_button, self.next_button):
            row.insertWidget(position, w)
            position += 1
        row.setSpacing(6)
        self.prev_button.clicked.connect(self._previous)
        self.next_button.clicked.connect(self._advance)

        _page, box = self._page()
        self._box = box
        box.setContentsMargins(22, 14, 22, 18)
        self._content = QVBoxLayout()
        self._content.setSpacing(10)
        box.addLayout(self._content)
        self.later_button = self._button("Later")
        self.later_button.clicked.connect(self.later)
        self._footer_row = QHBoxLayout()
        self._footer_row.setContentsMargins(0, 6, 0, 0)
        self._footer_row.setSpacing(10)
        self.footer_label = role_label("", "dim")
        self.footer_label.setWordWrap(True)
        self._footer_row.addWidget(self.footer_label, 1)
        self._footer_row.addWidget(self.later_button, 0, Qt.AlignmentFlag.AlignBottom)
        box.addLayout(self._footer_row)
        storage.questionsChanged.connect(self._on_changed)
        if not self._views:
            QTimer.singleShot(0, self.accept)
        self._show()

    def _nav(self, text: str, tip: str) -> QToolButton:
        button = QToolButton()
        button.setObjectName("nav")
        button.setText(text)
        button.setToolTip(tip)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        return button

    # ---- which question ------------------------------------------------------------------------
    @property
    def view(self) -> QuestionView | None:
        return self._views[self._index] if 0 <= self._index < len(self._views) else None

    def later(self) -> None:
        """Leave this question for later: the next one, or, after the last, close."""
        if self._index + 1 < len(self._views):
            self._index += 1
            self._show()
        else:
            self.accept()

    def _advance(self) -> None:
        if self._index + 1 < len(self._views):
            self._index += 1
            self._show()

    def _previous(self) -> None:
        if self._index > 0:
            self._index -= 1
            self._show()

    def _on_changed(self) -> None:
        fresh = list(self._storage.questions())  # type: ignore[attr-defined]
        if not fresh:
            self._views = []
            self.accept()
            return
        ids = [v.id for v in fresh]
        shown = self._current_id
        self._views = fresh
        if shown in ids:
            self._index = ids.index(shown)
            self._counter()  # the same question: only the count may have changed
            return
        if self._index >= len(fresh):
            self._index = 0
        self._show()

    def choose(self, choice: Choice) -> None:
        """A choice was pressed: the manager gets (the question's id, the choice's answer), then the next question."""
        view = self.view
        if view is None:
            return
        self._storage.answer(view.id, choice.answer)  # type: ignore[attr-defined]
        if self._current_id == view.id and not self._gone(view.id):
            self.later()  # the manager did not take it off the list yet

    def _gone(self, question_id: str) -> bool:
        return all(v.id != question_id for v in self._storage.questions())  # type: ignore[attr-defined]

    # ---- drawing -------------------------------------------------------------------------------
    def _counter(self) -> None:
        total = len(self._views)
        self.counter.setText(f"Question {self._index + 1} of {total}")
        self.prev_button.setVisible(total > 1)
        self.next_button.setVisible(total > 1)
        self.prev_button.setEnabled(self._index > 0)
        self.next_button.setEnabled(self._index + 1 < total)

    def _clear(self) -> None:
        while self._content.count():
            item = self._content.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
            elif item.layout() is not None:
                self._drop(item.layout())
        self.choice_buttons, self.side_boxes, self.sides_labels, self.text_labels = [], [], [], []
        self.big_list = None
        self.header_label = None

    def _drop(self, layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
            elif item.layout() is not None:
                self._drop(item.layout())

    def _show(self) -> None:
        view = self.view
        self._clear()
        if view is None:
            self._current_id = ""
            self._counter()
            return
        self._current_id = view.id
        self.setWindowTitle(view.title)
        self.title_label.setText(view.title)
        self._counter()
        builders = {
            Q_EDITS: self._edits, Q_FACE: self._face, Q_DELETED: self._sides_text, Q_FILE: self._sides_text,
            Q_TWO_PLACES: self._sides_text, Q_BIG_DELETE: self._big, Q_WENT_BACK: self._big,
            Q_LOST_SETTINGS: self._big, Q_DELETED_ELSEWHERE: self._big,
        }  # fmt: skip
        builders.get(view.kind, self._sides_text)(view)
        self.footer_label.setText(view.footer)
        self._fit()
        self.later_button.setFocus()

    def _file_line(self, view: QuestionView) -> QLabel:
        name, folder, _edits = fmt.describe_path(view.path)
        text = f"<b>{html.escape(name)}</b>"
        if folder:
            text += " " + _dim("· " + folder)
        label = _rich(text)
        self.header_label = label
        return label

    def _choice_button(self, choice: Choice) -> QPushButton:
        button = self._button(choice.label)
        if choice.danger:
            button.setObjectName("danger")
        button.setAutoDefault(False)
        button.clicked.connect(lambda _=False, c=choice: self.choose(c))
        self.choice_buttons.append(button)
        return button

    def _choice_row(self, choices) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(10)
        for choice in choices:
            row.addWidget(self._choice_button(choice))
        row.addStretch(1)
        return row

    def _edits(self, view: QuestionView) -> None:
        self._content.addWidget(self._file_line(view))
        columns = QHBoxLayout()
        columns.setSpacing(18)
        by_answer = {c.answer: c for c in view.choices}
        left, right = (view.theirs, status_codes.THEIRS), (view.mine, status_codes.MINE)
        placed = []
        for side, answer in (left, right):
            if side is None:
                continue
            column = QVBoxLayout()
            column.setSpacing(8)
            pbox = PhotoBox(theme.STORAGE_PREVIEW_H)
            self.side_boxes.append(pbox)
            self._previews.load(pbox, side.photo, side.edits)
            label = _rich(side_head(side) + (f"<br>{_dim(side.note)}" if side.note else ""))
            self.sides_labels.append(label)
            column.addWidget(pbox)
            column.addWidget(label)
            if answer in by_answer:
                column.addWidget(self._choice_button(by_answer[answer]))
                placed.append(answer)
            column.addStretch(1)
            columns.addLayout(column, 1)
        self._content.addLayout(columns)
        rest = [c for c in view.choices if c.answer not in placed]
        if rest:
            self._content.addLayout(self._choice_row(rest))

    def _face(self, view: QuestionView) -> None:
        side = view.theirs or view.mine
        top = QHBoxLayout()
        top.setSpacing(16)
        pbox = PhotoBox(theme.STORAGE_FACE_PX, theme.STORAGE_FACE_PX)
        self.side_boxes.append(pbox)
        face = (side.face if side else None) or None
        self._previews.load(pbox, side.photo if side else None, None, tuple(face) if face else None)
        text = QVBoxLayout()
        text.setSpacing(6)
        text.addWidget(self._file_line(view))
        for s in (view.theirs, view.mine):
            if s is not None:
                verb = "named this face" if s is view.theirs else "named it"
                label = _rich(f"<b>{html.escape(s.device)}</b> {verb} <b>{html.escape(s.note)}</b>")
                self.sides_labels.append(label)
                text.addWidget(label)
        if view.text:
            label = role_label(view.text, "dim")
            label.setWordWrap(True)
            self.text_labels.append(label)
            text.addWidget(label)
        text.addStretch(1)
        top.addWidget(pbox, 0, Qt.AlignmentFlag.AlignTop)
        top.addLayout(text, 1)
        self._content.addLayout(top)
        self._content.addLayout(self._choice_row(view.choices))

    def _sides_text(self, view: QuestionView) -> None:
        self._content.addWidget(self._file_line(view))
        sides = [s for s in (view.theirs, view.mine) if s is not None]
        if view.kind == Q_DELETED:
            sides.sort(key=lambda s: not s.note.lower().startswith("deleted"))  # the deletion first, as in the mockup
        for side in sides:
            label = _rich(side_sentence(view, side))
            self.sides_labels.append(label)
            self._content.addWidget(label)
        self._content.addLayout(self._choice_row(view.choices))

    def _big(self, view: QuestionView) -> None:
        head, _, rest = view.text.partition(". ")
        if rest and view.kind != Q_DELETED_ELSEWHERE:
            first = role_label(head + ".", "warn")
            first.setWordWrap(True)
            self.text_labels.append(first)
            self._content.addWidget(first)
            text = rest
        else:
            text = view.text
        body = role_label(text, "body")
        body.setWordWrap(True)
        self.text_labels.append(body)
        self._content.addWidget(body)
        if view.some:
            lst = QListWidget()
            lst.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
            lst.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            lst.setFixedHeight(theme.STORAGE_BIG_LIST_H)
            lst.setTextElideMode(Qt.TextElideMode.ElideMiddle)
            for path in view.some:
                lst.addItem(QListWidgetItem(path))
            more = view.count - len(view.some)
            if more > 0:
                item = QListWidgetItem(f"… and {format_count(more)} more")
                item.setForeground(QColor(theme.TEXT_FAINT))
                lst.addItem(item)
            lst.setFixedHeight(min(theme.STORAGE_BIG_LIST_H, lst.count() * max(lst.sizeHintForRow(0), 1) + 6))
            self.big_list = lst
            self._content.addWidget(lst)
        self._content.addLayout(self._choice_row(view.choices))

    def done(self, result: int) -> None:
        self._disconnect(((self._storage.questionsChanged, self._on_changed),))  # type: ignore[attr-defined]
        self._previews.close()
        super().done(result)


# ---------------------------------------------------------------------------------------------
# What the storage holds
# ---------------------------------------------------------------------------------------------
HELD_NAME = "the storage"
BUSY_TRY_AGAIN = "Busy, try again in a moment."
HELD_LOADING = "Looking at the storage's holding folder…"  # made up


def held_totals(files: int, size: int, days: int) -> str:
    if not files:
        return "Nothing is held."
    return f"{fmt.size_and_count(files, size)} held on the storage. Each goes by itself {days} days after it was held."


class EmptyStorageHeldDialog(_StorageDialog):
    """"Empty the storage's holding folder?" Cancel is the default button, so Enter removes nothing."""

    def __init__(self, files: int, size_text: str, days: int = 30, parent: QWidget | None = None):
        super().__init__("Empty the storage's holding folder?", theme.STORAGE_CONFIRM_W, None, parent)  # type: ignore[arg-type]
        _page, box = self._page()
        self.body_label = _rich(f"<b>{format_count(files)} files · {html.escape(size_text)}</b> held on the storage "
                                "will be removed for good.")
        self.warning_label = self._wrapped("This cannot be undone.", "warn")
        self.later_label = self._wrapped(
            "The holding folders on your devices are not touched. Left alone, each file goes by itself "
            f"{days} days after it was held.", "dim")
        for w in (self.body_label, self.warning_label, self.later_label):
            box.addWidget(w)
        box.addSpacing(14)
        self.cancel_button = self._button("Cancel", primary=True)
        self.cancel_button.setDefault(True)
        self.cancel_button.setAutoDefault(True)
        self.cancel_button.clicked.connect(self.reject)
        self.remove_button = self._button(fmt.empty_button(files))
        self.remove_button.setObjectName("danger")
        self.remove_button.setAutoDefault(False)
        self.remove_button.setDefault(False)
        self.remove_button.clicked.connect(self.accept)
        box.addLayout(_footer(right=(self.cancel_button, self.remove_button)))
        self._fit()
        self.cancel_button.setFocus()


class TurnOffDialog(_StorageDialog):
    """"Turn off storage sync on this computer?" Cancel is the default button."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__("Turn off storage sync on this computer?", theme.STORAGE_CONFIRM_W, None, parent)  # type: ignore[arg-type]
        _page, box = self._page()
        self.body_label = _rich("Syncing stops. <b>Nothing is deleted:</b> your photos stay on this computer, and the "
                                "library on the storage stays as it is for your other devices.")
        self.later_label = self._wrapped("You can turn it on again later; this computer then joins again by comparing.",
                                         "dim")
        box.addWidget(self.body_label)
        box.addWidget(self.later_label)
        box.addSpacing(14)
        self.cancel_button = self._button("Cancel")
        self.cancel_button.setDefault(True)
        self.cancel_button.setAutoDefault(True)
        self.cancel_button.clicked.connect(self.reject)
        self.turn_off_button = self._button("Turn off", primary=True)
        self.turn_off_button.setAutoDefault(False)
        self.turn_off_button.setDefault(False)
        self.turn_off_button.clicked.connect(self.accept)
        box.addLayout(_footer(right=(self.cancel_button, self.turn_off_button)))
        self._fit()
        self.cancel_button.setFocus()


def confirm_empty(parent: QWidget | None, files: int, size_text: str, days: int = 30) -> bool:
    """Ask before the storage's holding folder is emptied; True only when "Remove N files for good" was pressed."""
    dialog = EmptyStorageHeldDialog(files, size_text, days, parent)
    try:
        return dialog.exec() == EmptyStorageHeldDialog.DialogCode.Accepted
    finally:
        dialog.deleteLater()


def confirm_turn_off(parent: QWidget | None) -> bool:
    """Ask before storage sync is turned off on this computer; True only when "Turn off" was pressed."""
    dialog = TurnOffDialog(parent)
    try:
        return dialog.exec() == TurnOffDialog.DialogCode.Accepted
    finally:
        dialog.deleteLater()


class StorageHeldDialog(_StorageDialog):
    """"Held on the storage": what a sync removed or replaced on the storage, grouped by the sync that held it and the
    folder the files were in. Restore copies the selected files back to this computer; Empty now removes everything.

    There is no "Why" column: the storage's holding folder records when and by which device, not whether a file was
    deleted or replaced."""

    FILE_ROLE = Qt.ItemDataRole.UserRole + 1
    GROUP_ROLE = Qt.ItemDataRole.UserRole + 2

    def __init__(self, storage: StorageSync, parent: QWidget | None = None, now: datetime | None = None):
        super().__init__("Held on the storage", theme.SYNC_HELD_W, storage, parent)
        self._now = now or datetime.now()
        self._batches: dict[str, held_mod.Batch] = {}
        self._loaded = False
        self._busy = True
        self._pending: list[tuple[str, list[str]]] = []
        self._restored = held_mod.Restored()
        self.last_report = ""
        _page, box = self._page()
        box.setContentsMargins(22, 14, 22, 20)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(5)
        self.tree.setHeaderLabels(["File", "Was in", "Held since", "Goes on", "Size"])
        self.tree.setRootIsDecorated(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setFixedHeight(theme.SYNC_HELD_LIST_H)
        self.tree.setIndentation(14)
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(1, header.ResizeMode.Stretch)
        header.setSectionResizeMode(0, header.ResizeMode.Fixed)
        self.tree.setColumnWidth(0, 190)
        for col, width in ((2, 86), (3, 86), (4, 80)):
            header.setSectionResizeMode(col, header.ResizeMode.Fixed)
            self.tree.setColumnWidth(col, width)
        self.tree.headerItem().setTextAlignment(4, Qt.AlignmentFlag.AlignRight)
        self.tree.itemExpanded.connect(self._on_expanded)
        self.tree.itemSelectionChanged.connect(self._update_buttons)
        box.addWidget(self.tree)
        self.status_label = role_label(HELD_LOADING, "dim")
        self.status_label.setWordWrap(True)
        box.addSpacing(6)
        box.addWidget(self.status_label)
        self.report_label = role_label("", "dim")
        self.report_label.setWordWrap(True)
        self.report_label.setVisible(False)
        box.addWidget(self.report_label)
        box.addSpacing(10)
        self.restore_button = self._button("Restore")
        self.restore_button.clicked.connect(self.restore_selected)
        self.empty_button = self._button("Empty now…")
        self.empty_button.setObjectName("danger")
        self.empty_button.clicked.connect(self.empty_now)
        self.close_button = self._button("Close")
        self.close_button.clicked.connect(self.reject)
        box.addLayout(_footer(self.restore_button, right=(self.empty_button, self.close_button)))
        storage.heldLoaded.connect(self._on_loaded)
        storage.heldRestored.connect(self._on_restored)
        storage.heldEmptied.connect(self._on_emptied)
        storage.taskFinished.connect(self._on_task_finished)
        self._fit()
        self._update_buttons()
        self._reload()

    # ---- loading -------------------------------------------------------------------------------
    @property
    def days(self) -> int:
        return self._storage.config.hold_days  # type: ignore[attr-defined]

    def _totals(self) -> tuple[int, int]:
        return sum(b.count for b in self._batches.values()), sum(b.size for b in self._batches.values())

    def _reload(self) -> None:
        self._busy = True
        self._update_buttons()
        if not self._storage.load_held():  # type: ignore[attr-defined]
            self._busy = False
            self._say(BUSY_TRY_AGAIN, "warn")
            self._update_buttons()

    def _say(self, text: str, role: str = "dim") -> None:
        self.status_label.setText(text)
        set_role(self.status_label, role)
        self.status_label.setVisible(bool(text))
        self._fit()

    def _report(self, text: str, role: str = "dim") -> None:
        self.report_label.setText(text)
        set_role(self.report_label, role)
        self.report_label.setVisible(bool(text))
        self._fit()

    def _on_loaded(self, key: str, batches: list, error: str) -> None:
        if key != "storage":
            return
        self._loaded, self._busy = True, False
        self.tree.clear()
        self._batches = {b.name: b for b in batches}
        files, size = self._totals()
        if error:
            self._say(error, "warn")
        else:
            self._say(held_totals(files, size, self.days))
            self._fill(batches)
        self.title_label.setText(fmt.held_title(HELD_NAME, HeldStats(files, size)))
        self._update_buttons()

    def _fill(self, batches: list[held_mod.Batch]) -> None:
        for batch in batches:
            groups: dict[str, list[held_mod.HeldFile]] = {}
            for f in batch.files:
                groups.setdefault(held_mod.storage_original(f.rel).rpartition("/")[0], []).append(f)
            when = fmt.short_day(batch.held_on)
            ends = fmt.goes_on(batch, self.days)
            for folder in sorted(groups, key=lambda name: (-sum(x.size for x in groups[name]), name)):
                files = groups[folder]
                item = QTreeWidgetItem([plural(len(files), "file"), fmt.held_group_label(folder, files), when,
                                        fmt.short_day(ends), fmt.size_text(sum(f.size for f in files))])
                item.setTextAlignment(4, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                item.setData(0, self.GROUP_ROLE, (batch.name, folder, tuple(f.rel for f in files)))
                item.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
                item.setData(1, self.GROUP_ROLE, files)
                if fmt.is_soon(ends, self._now, theme.SYNC_SOON_DAYS):
                    item.setForeground(3, QColor(theme.STATUS_WARN))
                self.tree.addTopLevelItem(item)

    def _on_expanded(self, item: QTreeWidgetItem) -> None:
        files = item.data(1, self.GROUP_ROLE)
        if not files or item.childCount():
            return
        batch_name = item.data(0, self.GROUP_ROLE)[0]
        batch = self._batches.get(batch_name)
        soon = batch is not None and fmt.is_soon(fmt.goes_on(batch, self.days), self._now, theme.SYNC_SOON_DAYS)
        for f in files:
            original = held_mod.storage_original(f.rel)
            name, _folder, edits = fmt.describe_path(original)
            note = "older version" if f.rel != original else ("edits" if edits else "")
            child = QTreeWidgetItem([name, note, item.text(2), item.text(3), fmt.size_text(f.size)])
            child.setTextAlignment(4, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            child.setData(0, self.FILE_ROLE, (batch_name, f.rel))
            if soon:
                child.setForeground(3, QColor(theme.STATUS_WARN))
            item.addChild(child)

    def expand_all_groups(self) -> None:
        """For tests and screenshots: open every group."""
        for i in range(self.tree.topLevelItemCount()):
            self.tree.topLevelItem(i).setExpanded(True)

    # ---- selection and buttons -----------------------------------------------------------------
    def selected_targets(self) -> dict[str, list[str]]:
        """{batch: [path inside the batch]} for the selected rows: a group line stands for all its files."""
        out: dict[str, list[str]] = {}
        seen: set[tuple[str, str]] = set()
        for item in self.tree.selectedItems():
            single = item.data(0, self.FILE_ROLE)
            group = item.data(0, self.GROUP_ROLE)
            pairs = [(single[0], single[1])] if single else [(group[0], rel) for rel in group[2]] if group else []
            for batch, rel in pairs:
                if (batch, rel) not in seen:
                    seen.add((batch, rel))
                    out.setdefault(batch, []).append(rel)
        return out

    def _update_buttons(self) -> None:
        self.restore_button.setEnabled(not self._busy and bool(self.tree.selectedItems()))
        self.empty_button.setEnabled(not self._busy and self._totals()[0] > 0)

    # ---- restoring -----------------------------------------------------------------------------
    def restore_selected(self) -> None:
        targets = self.selected_targets()
        if not targets or self._busy:
            return
        self._pending = list(targets.items())
        self._restored = held_mod.Restored()
        self._restore_next()

    def _restore_next(self) -> None:
        if not self._pending:
            self._finish_restore()
            return
        batch, rels = self._pending.pop(0)
        self._busy = True
        self._update_buttons()
        self._report("Restoring…")
        if not self._storage.restore_held(batch, rels):  # type: ignore[attr-defined]
            self._pending = []
            self._busy = False
            self._report(BUSY_TRY_AGAIN, "warn")
            self._update_buttons()

    def _on_restored(self, key: str, restored: held_mod.Restored) -> None:
        if key != "storage":
            return
        self._restored.restored.extend(restored.restored)
        self._restored.clashes.extend(restored.clashes)
        self._restored.failed.extend(restored.failed)
        QTimer.singleShot(0, self._restore_next)

    def _finish_restore(self) -> None:
        r = self._restored
        text = fmt.restore_report(len(r.restored), len(r.clashes), len(r.failed))
        if r.clashes:
            shown = ", ".join(r.clashes[:3]) + (f" and {len(r.clashes) - 3} more" if len(r.clashes) > 3 else "")
            text += f" ({shown})"
        self.last_report = text
        self._report(text, "warn" if r.clashes or r.failed else "dim")
        self._reload()  # the list again, without what came back

    def _on_task_finished(self, kind: str, ok: bool, message: str) -> None:
        if kind in ("restore", "empty") and not ok:
            self._pending = []
            self._busy = False
            self._report(message, "warn")
            self._update_buttons()

    # ---- emptying ------------------------------------------------------------------------------
    def make_empty_dialog(self, files: int, size: int) -> EmptyStorageHeldDialog:
        return EmptyStorageHeldDialog(files, fmt.size_text(size), self.days, self)

    def empty_now(self) -> None:
        """Ask first; nothing is removed unless the red button is pressed."""
        files, size = self._totals()
        if not files or self._busy:
            return
        shown = list(self._batches)
        dialog = self.make_empty_dialog(files, size)
        try:
            accepted = dialog.exec() == EmptyStorageHeldDialog.DialogCode.Accepted
        finally:
            dialog.deleteLater()
        if accepted:
            self._busy = True
            self._update_buttons()
            if not self._storage.empty_held(shown):  # type: ignore[attr-defined]
                self._busy = False
                self._report(BUSY_TRY_AGAIN, "warn")
                self._update_buttons()

    def _on_emptied(self, key: str, files: int, size: int) -> None:
        if key != "storage":
            return
        self.last_report = f"Removed {plural(files, 'file')} ({fmt.size_text(size)}) for good."
        self._report(self.last_report)
        self._reload()

    def done(self, result: int) -> None:
        self._disconnect(((self._storage.heldLoaded, self._on_loaded), (self._storage.heldRestored, self._on_restored),  # type: ignore[attr-defined]
                          (self._storage.heldEmptied, self._on_emptied),  # type: ignore[attr-defined]
                          (self._storage.taskFinished, self._on_task_finished)))  # type: ignore[attr-defined]
        super().done(result)


# ---------------------------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------------------------
class StorageSettingsDialog(_StorageDialog):
    """"Storage sync settings". The values are handed to the manager when "Done" is pressed, not while typing; closing
    the window any other way changes nothing. The four links open other windows: this dialog only says so.
    "Copies for the phone" shows only on a computer that makes them (not "Previews only") several at a time."""

    loginRequested = Signal()
    testRequested = Signal()
    checkRequested = Signal()
    turnOffRequested = Signal()

    def __init__(self, storage: StorageSync, parent: QWidget | None = None):
        super().__init__("Storage sync settings", theme.SYNC_SETTINGS_W, storage, parent)
        cfg = storage.config
        _page, box = self._page()
        self.automatic = True
        self.auto_choice = _Choice("Sync automatically", "", "a minute after you stop making changes, when the app "
                                                              "opens, and every few minutes")
        self.manual_choice = _Choice("Only when I press Sync", "", "")
        self.auto_choice.detail.setWordWrap(True)
        self.auto_choice.clicked.connect(lambda: self._pick(True))
        self.manual_choice.clicked.connect(lambda: self._pick(False))
        box.addWidget(self.auto_choice)
        box.addWidget(self.manual_choice)
        self._pick(bool(cfg.automatic))

        self.gentle = bool(cfg.gentle_previews)
        self.quick_choice = self.gentle_choice = None
        most = storage.most_preview_renders()
        if most > 1 and not (cfg.keep_previews and cfg.previews_only):
            self.quick_choice = _Choice("Quickly", f" · up to {most} photos at a time",
                                        "uses more of the processor; the fan may spin up while copies are made")
            self.gentle_choice = _Choice("Gently", " · one photo at a time",
                                         "slower, and leaves the computer free for other work")
            box.addSpacing(6)
            box.addWidget(_field_label("Copies for the phone"))
            for choice, gentle in ((self.quick_choice, False), (self.gentle_choice, True)):
                choice.detail.setWordWrap(True)
                choice.clicked.connect(lambda gentle=gentle: self._pick_speed(gentle))
                box.addWidget(choice)
            self._pick_speed(self.gentle)

        self.limit = QSpinBox()
        self.limit.setObjectName("limit")
        self.limit.setRange(sc.MIN_DELETE_LIMIT, sc.MAX_DELETE_LIMIT)
        self.limit.setValue(cfg.delete_limit)
        self.limit.setFixedWidth(theme.SYNC_DAYS_W)
        self.limit_unit = QLabel(fmt_photos(cfg.delete_limit))
        self.limit.valueChanged.connect(lambda v: self.limit_unit.setText(fmt_photos(v)))
        box.addSpacing(6)
        box.addWidget(_field_label("Ask before one sync deletes more than"))
        box.addLayout(self._with_unit(self.limit, self.limit_unit))

        self.days = QSpinBox()
        self.days.setObjectName("days")
        self.days.setRange(MIN_HOLD_DAYS, MAX_HOLD_DAYS)
        self.days.setValue(cfg.hold_days)
        self.days.setFixedWidth(theme.SYNC_DAYS_W)
        self.days_unit = QLabel(fmt.days_text(cfg.hold_days))
        self.days.valueChanged.connect(lambda v: self.days_unit.setText(fmt.days_text(v)))
        box.addWidget(_field_label("Keep deleted and replaced files on the storage for"))
        box.addLayout(self._with_unit(self.days, self.days_unit))

        self.name_edit = QLineEdit(cfg.device_name)
        box.addWidget(_field_label("Name of this computer"))
        box.addWidget(self.name_edit)

        info = storage.storage()
        line = " · ".join(p for p in ((info.label, info.display) if info else ()) if p)
        box.addWidget(_field_label("Storage"))
        self.storage_label = role_label(line, "dim")
        self.storage_label.setWordWrap(True)
        self.login_button = self._link("Change the login…")
        self.test_button = self._link("Test connection")
        links = QHBoxLayout()
        links.setSpacing(16)
        links.addWidget(self.login_button)
        links.addWidget(self.test_button)
        links.addStretch(1)
        box.addWidget(self.storage_label)
        box.addLayout(links)
        self.test_note = role_label("", "dim")
        self.test_note.setWordWrap(True)
        self.test_note.setVisible(False)
        box.addWidget(self.test_note)
        storage.testFinished.connect(self._on_tested)
        storage.hostKeyQuestion.connect(self._on_tested)  # the server's identity is in question: no result
        self.check_button = self._link("Check the storage…")
        self.turn_off_button = self._link("Turn off storage sync…")
        for button in (self.check_button, self.turn_off_button):
            row = QHBoxLayout()
            row.addWidget(button)
            row.addStretch(1)
            box.addSpacing(6)
            box.addLayout(row)
        self.login_button.clicked.connect(self.loginRequested)
        self.test_button.clicked.connect(self.testRequested)
        self.test_button.clicked.connect(self.start_test)
        self.check_button.clicked.connect(self.checkRequested)
        self.turn_off_button.clicked.connect(self.turnOffRequested)
        box.addSpacing(10)
        self.done_button = self._button("Done", primary=True)
        self.done_button.clicked.connect(self.apply_and_close)
        box.addLayout(_footer(right=(self.done_button,)))
        self._fit()

    @staticmethod
    def _with_unit(spin: QSpinBox, unit: QLabel) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(spin)
        row.addWidget(unit)
        row.addStretch(1)
        return row

    def start_test(self) -> None:
        """Try the storage this computer syncs with, with the stored login. The answer shows under the links."""
        started = self._storage.test_connection(None)  # type: ignore[attr-defined]
        self.test_button.setEnabled(not started)
        self.test_note.setText("Testing…" if started else "Busy, try again in a moment.")
        set_role(self.test_note, "dim")
        self.test_note.setVisible(True)
        self._fit()

    def _on_tested(self, result) -> None:
        self.test_button.setEnabled(True)
        bad = [line for line in getattr(result, "lines", ()) if line.level == "bad"]
        if getattr(result, "ok", False):
            self.test_note.setText("The storage answers and the login is accepted.")
            set_role(self.test_note, "ok")
        else:
            text = (" ".join(p for p in (bad[0].text, bad[0].detail) if p) if bad
                    else "The server is not the one this app knows. No login was sent. Use \"Change the login…\" "
                         "to look at it." if not hasattr(result, "lines") else "The test could not finish.")
            self.test_note.setText(text)
            set_role(self.test_note, "warn")
        self.test_note.setVisible(True)
        self._fit()

    def done(self, result: int) -> None:
        try:
            self._storage.testFinished.disconnect(self._on_tested)  # type: ignore[attr-defined]
            self._storage.hostKeyQuestion.disconnect(self._on_tested)  # type: ignore[attr-defined]
        except (RuntimeError, TypeError):
            pass
        super().done(result)

    def _pick(self, automatic: bool) -> None:
        self.automatic = automatic
        self.auto_choice.set_picked(automatic)
        self.manual_choice.set_picked(not automatic)

    def _pick_speed(self, gentle: bool) -> None:
        self.gentle = gentle
        self.quick_choice.set_picked(not gentle)
        self.gentle_choice.set_picked(gentle)

    def apply(self) -> None:
        """Hand the changed values to the manager."""
        cfg = self._storage.config  # type: ignore[attr-defined]
        if self.automatic != cfg.automatic:
            self._storage.set_automatic(self.automatic)  # type: ignore[attr-defined]
        if self.gentle != cfg.gentle_previews:
            self._storage.set_gentle_previews(self.gentle)  # type: ignore[attr-defined]
        if self.limit.value() != cfg.delete_limit:
            self._storage.set_delete_limit(self.limit.value())  # type: ignore[attr-defined]
        if self.days.value() != cfg.hold_days:
            self._storage.set_hold_days(self.days.value())  # type: ignore[attr-defined]
        name = self.name_edit.text().strip()
        if name and name != cfg.device_name:
            self._storage.set_device_name(name)  # type: ignore[attr-defined]

    def apply_and_close(self) -> None:
        self.apply()
        self.accept()


def fmt_photos(n: int) -> str:
    return "photo" if n == 1 else "photos"


# ---------------------------------------------------------------------------------------------
# Check the storage
# ---------------------------------------------------------------------------------------------
CHECK_INTRO = ("Looks at every file on the storage and compares it with what the sync wrote down. It reads, and "
               "repairs what it can; it never deletes.")
CHECK_RUNNING = "Checking the storage…"
SHOWN_PATHS = 200


class _CheckRow(QWidget):
    """One line of the result: the mark, the sentence and, when it names files, "Show" that unfolds them."""

    def __init__(self, line: CheckLine, dialog: _StorageDialog):
        super().__init__()
        self.line = line
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(4)
        row = QHBoxLayout()
        row.setSpacing(8)
        warn = line.level != "ok"
        self.mark = role_label("!" if warn else "✓", "warn" if warn else "ok")
        self.text = role_label(line.text, "warn" if warn else "body")
        self.text.setWordWrap(True)
        row.addWidget(self.mark, 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(self.text, 1)
        self.show_button = dialog._link("Show")
        self.paths: QListWidget | None = None
        if line.paths:
            row.addWidget(self.show_button, 0, Qt.AlignmentFlag.AlignTop)
            self.show_button.clicked.connect(self.toggle)
        else:
            self.show_button.setVisible(False)
        col.addLayout(row)
        self._dialog = dialog

    def toggle(self) -> None:
        if self.paths is None:
            lst = QListWidget()
            lst.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
            lst.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            lst.setTextElideMode(Qt.TextElideMode.ElideMiddle)
            for path in self.line.paths[:SHOWN_PATHS]:
                lst.addItem(QListWidgetItem(path))
            extra = len(self.line.paths) - SHOWN_PATHS
            if extra > 0:
                item = QListWidgetItem(f"… and {format_count(extra)} more")
                item.setForeground(QColor(theme.TEXT_FAINT))
                lst.addItem(item)
            lst.setFixedHeight(min(theme.STORAGE_CHECK_PATHS_H, lst.count() * max(lst.sizeHintForRow(0), 1) + 6))
            self.paths = lst
            self.layout().addWidget(lst)
            lst.setVisible(False)
        opening = not self.paths.isVisible()
        self.paths.setVisible(opening)
        self.show_button.setText("Hide" if opening else "Show")
        self._dialog._fit()


class CheckDialog(_StorageDialog):
    """"Check the storage": starts the check when it opens and shows what it found."""

    def __init__(self, storage: StorageSync, parent: QWidget | None = None):
        super().__init__("Check the storage", theme.STORAGE_CHECK_W, storage, parent)
        _page, box = self._page()
        self.intro_label = self._wrapped(CHECK_INTRO, "body")
        self.status_label = role_label(CHECK_RUNNING, "dim")
        self.status_label.setWordWrap(True)
        self.card = QFrame()
        self.card.setObjectName("confirm")
        self.card_layout = QVBoxLayout(self.card)
        self.card_layout.setContentsMargins(14, 10, 14, 10)
        self.card_layout.setSpacing(8)
        self.card.setVisible(False)
        self.rows: list[_CheckRow] = []
        box.addWidget(self.intro_label)
        box.addSpacing(4)
        box.addWidget(self.status_label)
        box.addWidget(self.card)
        box.addSpacing(10)
        self.close_button = self._button("Close", primary=True)
        self.close_button.clicked.connect(self.reject)
        box.addLayout(_footer(right=(self.close_button,)))
        storage.checkFinished.connect(self._on_finished)
        self._fit()
        if not storage.check_storage():
            self._say("Busy, try again in a moment.", "warn")

    def _say(self, text: str, role: str = "dim") -> None:
        self.status_label.setText(text)
        set_role(self.status_label, role)
        self.status_label.setVisible(bool(text))
        self._fit()

    def _on_finished(self, result: CheckResult) -> None:
        if not result.ok:
            self._say(result.error or "The check could not be finished.", "warn")
            return
        self.status_label.setVisible(False)
        for line in result.lines:
            row = _CheckRow(line, self)
            self.rows.append(row)
            self.card_layout.addWidget(row)
        self.card.setVisible(bool(result.lines))
        self._fit()

    def done(self, result: int) -> None:
        self._disconnect(((self._storage.checkFinished, self._on_finished),))  # type: ignore[attr-defined]
        super().done(result)


# ---------------------------------------------------------------------------------------------
# What this computer keeps
# ---------------------------------------------------------------------------------------------
KEEP_LOADING = "Looking at the library…"  # made up
KEEP_EVERYTHING_NOTE = "every photo in full, as now"
KEEP_CHOSEN_NOTE = "pick the folders to keep here; the others stay on the storage and on your other devices"
KEEP_SENTENCE = ("Folders you don't keep are removed from this computer only after each photo is checked to be on "
                 "the storage. They stay on the storage and on your other devices, and you can keep them here again "
                 "any time.")
KEEP_PREVIEWS_NOTE = "no photo file is kept here; each shows from its preview and downloads when you open it"
PREVIEW_BYTES = 5 * 1024 * 1024  # about one preview (2000 px, lossless PNG): for the estimate only
KEEP_PREVIEWS_SENTENCE = ("Photos are removed from this computer only after each one is checked to be on the storage. "
                          "Their edits, tags and faces stay here, and you can keep them here again any time.")
KEEP_TOO_BIG = "That is more than fits on this disk."
KEEP_PATH_ROLE = Qt.ItemDataRole.UserRole + 1
CHECKED, UNCHECKED, PARTLY = (Qt.CheckState.Checked, Qt.CheckState.Unchecked, Qt.CheckState.PartiallyChecked)


class KeepDialog(_StorageDialog):
    """"What this computer keeps": everything, chosen folders, or previews only. The choice is handed to the manager
    when "Apply" is pressed (``set_kept`` with the folders that are NOT kept, the shortest list: an unchecked parent
    alone; ``set_previews_only``); Cancel and closing the window change nothing."""

    def __init__(self, storage: StorageSync, parent: QWidget | None = None):
        super().__init__("What this computer keeps", theme.STORAGE_KEEP_W, storage, parent)
        self._info: KeepInfo | None = None
        self._everything = True
        self._previews = False
        self._guard = False
        self._items: dict[str, QTreeWidgetItem] = {}
        _page, box = self._page()
        self.status_label = role_label(KEEP_LOADING, "dim")
        self.status_label.setWordWrap(True)
        box.addWidget(self.status_label)

        self.everything_choice = _Choice("Everything", "", KEEP_EVERYTHING_NOTE)
        self.chosen_choice = _Choice("Chosen folders", "", KEEP_CHOSEN_NOTE)
        self.previews_choice = _Choice("Previews only", "", KEEP_PREVIEWS_NOTE)
        for choice in (self.everything_choice, self.chosen_choice, self.previews_choice):
            choice.detail.setWordWrap(True)
        self.everything_choice.clicked.connect(lambda: self._pick(True))
        self.chosen_choice.clicked.connect(lambda: self._pick(False))
        self.previews_choice.clicked.connect(lambda: self._pick(False, previews=True))
        self.reason_label = role_label("", "dim")
        self.reason_label.setWordWrap(True)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(3)
        self.tree.setHeaderHidden(True)
        self.tree.setRootIsDecorated(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setIndentation(18)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.tree.setFixedHeight(theme.STORAGE_KEEP_TREE_H)
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, header.ResizeMode.Stretch)
        for col, width in ((1, 96), (2, 80)):
            header.setSectionResizeMode(col, header.ResizeMode.Fixed)
            self.tree.setColumnWidth(col, width)
        self.tree.itemChanged.connect(self._on_item_changed)
        self.size_label = role_label("", "dim")
        self.size_label.setWordWrap(True)
        self.warn_label = role_label(KEEP_TOO_BIG, "warn")
        self.warn_label.setWordWrap(True)
        self.loose_label = role_label("", "warn")
        self.loose_label.setWordWrap(True)
        self.loose_label.setVisible(False)
        self.sentence_label = role_label(KEEP_SENTENCE, "dim")
        self.sentence_label.setWordWrap(True)
        self.report_label = role_label("", "warn")
        self.report_label.setWordWrap(True)
        self.content = [self.everything_choice, self.chosen_choice, self.previews_choice, self.reason_label, self.tree,
                        self.size_label,
                        self.warn_label, self.loose_label, self.sentence_label]
        for w in self.content:
            box.addWidget(w)
        box.addWidget(self.report_label)
        self.report_label.setVisible(False)
        box.addSpacing(10)
        self.cancel_button = self._button("Cancel")
        self.cancel_button.clicked.connect(self.reject)
        self.apply_button = self._button("Apply", primary=True)
        self.apply_button.clicked.connect(self.apply)
        box.addLayout(_footer(right=(self.cancel_button, self.apply_button)))
        self._show_content(False)
        self.apply_button.setEnabled(False)
        storage.keepLoaded.connect(self._on_loaded)
        self._fit()
        if not storage.load_keep():  # type: ignore[attr-defined]
            self._fail(BUSY_TRY_AGAIN)

    # ---- loading -------------------------------------------------------------------------------
    def _show_content(self, on: bool) -> None:
        for w in self.content:
            w.setVisible(on)

    def _fail(self, sentence: str) -> None:
        """A sentence instead of the choices, and only Close."""
        self._show_content(False)
        self.status_label.setText(sentence)
        set_role(self.status_label, "warn")
        self.status_label.setVisible(True)
        self.apply_button.setVisible(False)
        self.cancel_button.setText("Close")
        self._fit()

    def _on_loaded(self, info: KeepInfo) -> None:
        if self._info is not None:
            return
        if info.error:
            self._fail(info.error)
            return
        self._info = info
        self.status_label.setVisible(False)
        self._fill(info.folders)
        for choice in (self.chosen_choice, self.previews_choice):
            choice.setEnabled(info.allowed)
            if not info.allowed:  # drawn faint: it cannot be picked here
                fade = QGraphicsOpacityEffect(choice)
                fade.setOpacity(0.45)
                choice.setGraphicsEffect(fade)
        self.reason_label.setText(info.reason)
        self._show_content(True)
        self.apply_button.setEnabled(True)
        if info.allowed and self._previews_now():
            self._pick(False, previews=True)
        else:
            self._pick(info.allowed is False or all(f.kept for f in info.folders))
        self._fit()

    def _fill(self, folders) -> None:
        self.tree.clear()
        self._items = {}
        self._guard = True
        for row in folders:
            parent_path, _, name = row.path.rpartition("/")
            parent = self._items.get(parent_path)
            item = QTreeWidgetItem([name or row.path, f"{format_count(row.files)} file" + ("" if row.files == 1 else "s"),
                                    fmt.size_text(row.size)])
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            item.setData(0, KEEP_PATH_ROLE, row.path)
            item.setToolTip(0, row.path)
            item.setCheckState(0, CHECKED if row.kept else UNCHECKED)
            for col in (1, 2):
                item.setTextAlignment(col, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if parent is None:
                self.tree.addTopLevelItem(item)
            else:
                parent.addChild(item)
            self._items[row.path] = item
        for item in reversed(list(self._items.values())):  # children before their parents
            self._settle(item)
        for item in self._items.values():
            self._shade(item)
        self.tree.collapseAll()
        self._guard = False

    # ---- ticking -------------------------------------------------------------------------------
    @staticmethod
    def _children(item: QTreeWidgetItem) -> list[QTreeWidgetItem]:
        return [item.child(i) for i in range(item.childCount())]

    def _settle(self, item: QTreeWidgetItem) -> None:
        """A parent shows what its children say: all kept, none kept, or partly."""
        states = {c.checkState(0) for c in self._children(item)}
        if not states:
            return
        item.setCheckState(0, CHECKED if states == {CHECKED} else UNCHECKED if states == {UNCHECKED} else PARTLY)

    def _shade(self, item: QTreeWidgetItem) -> None:
        color = QColor(theme.TEXT_DIM if item.checkState(0) == UNCHECKED else theme.TEXT)
        for col in range(3):
            item.setForeground(col, color)

    def _on_item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        if self._guard or column != 0:
            return
        self._guard = True
        try:
            state = item.checkState(0)
            if state != PARTLY:
                stack = self._children(item)
                while stack:
                    child = stack.pop()
                    child.setCheckState(0, state)
                    self._shade(child)
                    stack.extend(self._children(child))
            self._shade(item)
            up = item.parent()
            while up is not None:
                self._settle(up)
                self._shade(up)
                up = up.parent()
        finally:
            self._guard = False
        self._update_line()

    def _previews_now(self) -> bool:
        try:
            return self._storage.library().keeps == "previews"
        except Exception:
            return False

    def _pick(self, everything: bool, previews: bool = False) -> None:
        if not everything and self._info is not None and not self._info.allowed:
            return
        self._everything = everything
        self._previews = previews and not everything
        self.everything_choice.set_picked(everything)
        self.chosen_choice.set_picked(not everything and not self._previews)
        self.previews_choice.set_picked(self._previews)
        chosen = not everything and not self._previews
        self.tree.setVisible(chosen and self._info is not None)
        for w in (self.size_label, self.sentence_label):
            w.setVisible(not everything and self._info is not None)
        self.sentence_label.setText(KEEP_PREVIEWS_SENTENCE if self._previews else KEEP_SENTENCE)
        self.reason_label.setVisible(bool(self.reason_label.text()))
        self._update_line()
        self._fit()

    # ---- what is kept --------------------------------------------------------------------------
    def not_kept(self) -> list[str]:
        """The library paths of the folders that are not kept: the shortest list (an unchecked folder alone, not
        also what is below it). Empty with "Everything"."""
        if self._everything or self._previews:
            return []
        found: list[str] = []

        def walk(items) -> None:
            for item in items:
                state = item.checkState(0)
                if state == UNCHECKED:
                    found.append(item.data(0, KEEP_PATH_ROLE))
                elif state == PARTLY:
                    walk(self._children(item))

        walk([self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())])
        return found

    def kept_size(self) -> int:
        """Bytes of the library this computer would keep."""
        info = self._info
        if info is None:
            return 0
        if self._everything:
            return info.total_size
        if self._previews:
            return min(info.total_size, info.total_files * PREVIEW_BYTES)
        sizes = {f.path: f.size for f in info.folders}
        return max(0, info.total_size - sum(sizes.get(path, 0) for path in self.not_kept()))

    def too_big(self) -> bool:
        info = self._info
        return info is not None and info.free_space >= 0 and self.kept_size() > info.free_space + info.here_size

    def _update_line(self) -> None:
        info = self._info
        if info is None:
            return
        if self._previews:
            line = f"Previews: about {fmt.size_text(self.kept_size())} for {format_count(info.total_files)} files"
        else:
            line = f"Kept here: {fmt.size_text(self.kept_size())} of {fmt.size_text(info.total_size)}"
        if info.free_space >= 0:
            line += f" · Free on this disk: {fmt.size_text(info.free_space)}"
        self.size_label.setText(line)
        self.warn_label.setVisible(not self._everything and self.too_big())
        note = self.loose_note()
        changed = note != self.loose_label.text() or self.loose_label.isVisible() != bool(note)
        self.loose_label.setText(note)
        self.loose_label.setVisible(bool(note))
        if changed:
            self._fit()

    def loose_note(self) -> str:
        """Says so when a folder that is not kept has files of its own next to its sub-folders: with every
        sub-folder unticked the folder itself is unticked, and those files leave this computer with it."""
        info = self._info
        if info is None or self._everything:
            return ""
        files = {f.path: f.files for f in info.folders}
        found = []
        for path in self.not_kept():
            below = [n for p, n in files.items() if p.startswith(path + "/") and "/" not in p[len(path) + 1:]]
            loose = files.get(path, 0) - sum(below)
            if below and loose > 0:
                found.append((path, loose))
        if not found:
            return ""
        if len(found) == 1:
            path, loose = found[0]
            what = "1 file lies" if loose == 1 else f"{format_count(loose)} files lie"
            return (f"{what} directly in \u201c{path}\u201d, outside its sub-folders. With the folder unticked, "
                    "those are not kept here either.")
        total = sum(loose for _path, loose in found)
        return (f"{format_count(total)} files lie directly in {len(found)} of the unticked folders, outside their "
                "sub-folders. Those are not kept here either.")

    # ---- finishing -----------------------------------------------------------------------------
    def apply(self) -> None:
        """Hand the choice to the manager: the folders that are not kept (none, for "Everything")."""
        if self._info is None:
            return
        storage = self._storage
        if self._previews:
            done = storage.set_previews_only(True)  # type: ignore[attr-defined]
        elif self._previews_now():
            # One call: previews off and the new folder choice together, so no sync runs with the old choice.
            done = storage.set_previews_only(False, skip_folders=self.not_kept())  # type: ignore[attr-defined]
        else:
            done = storage.set_kept(self.not_kept())  # type: ignore[attr-defined]
        if done:
            self.accept()
            return
        self.report_label.setText(BUSY_TRY_AGAIN)
        self.report_label.setVisible(True)
        self._fit()

    def done(self, result: int) -> None:
        self._disconnect(((self._storage.keepLoaded, self._on_loaded),))  # type: ignore[attr-defined]
        super().done(result)


def kept_note_text(count: int) -> str:
    """What stays on this computer after folders were taken off it (made up: the singular)."""
    if count == 1:
        return "1 file stays on this computer because it is not on the storage yet. It goes after the next sync."
    return (f"{format_count(count)} files stay on this computer because they are not on the storage yet. "
            "They go after the next sync.")


class KeptNoteDialog(_StorageDialog):
    """Says that some files could not leave this computer yet. Close only."""

    def __init__(self, count: int, parent: QWidget | None = None):
        super().__init__("Some files stay on this computer", theme.STORAGE_CONFIRM_W, None, parent)  # type: ignore[arg-type]
        _page, box = self._page()
        self.body_label = _rich(html.escape(kept_note_text(count)))
        box.addWidget(self.body_label)
        box.addSpacing(14)
        self.close_button = self._button("Close", primary=True)
        self.close_button.clicked.connect(self.accept)
        box.addLayout(_footer(right=(self.close_button,)))
        self._fit()
