"""The two dialogs of "Use the other computer's scan" on the People tab: what was found and the user's yes,
and why it could not be done.

They only show what they are given; ``PeopleList`` decides what a yes or a no does.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGridLayout, QLabel, QVBoxLayout, QWidget

from .. import theme
from ..core.otherscan import UNREACHABLE, Comparison
from .backup_dialogs import _footer, _FramelessDialog
from .backup_widgets import role_label
from .sync_dialogs import _sync_sheet

TITLE = "Use {name}'s scan"
NUMBER_GAP = 16  # between a row's number and its text


def dialog_title(name: str) -> str:
    return TITLE.format(name=name)


def _wrapped(text: str, role: str = "") -> QLabel:
    label = role_label(text, role)
    label.setWordWrap(True)
    return label


class OtherScanDialog(_FramelessDialog):
    """What taking over the other computer's scan would do. Cancel or Use it."""

    def __init__(self, name: str, comparison: Comparison, parent: QWidget | None = None):
        super().__init__(dialog_title(name), theme.SYNC_FIRST_W, parent)
        self.setStyleSheet(_sync_sheet())
        _page, box = self._page()
        def one(count: int, single: str, several: str) -> str:
            return single if count == 1 else several

        self.intro = _wrapped(f"{name} has looked at {comparison.there:,} {one(comparison.there, 'photo', 'photos')}.",
                              "body")
        box.addWidget(self.intro)
        rows = [(comparison.same, one(comparison.same, "is the same photo here", "are the same photos here"),
                 one(comparison.same, "Its faces are taken over. This computer will not look at it again.",
                     "Their faces are taken over. This computer will not look at them again."))]
        if comparison.already > 0:
            rows.append((comparison.already, "this computer has already looked at",
                         one(comparison.already, "Kept as it is.", "Kept as they are.")))
        rows += [(comparison.only_there, one(comparison.only_there, f"is only on {name}", f"are only on {name}"),
                  "Left out."),
                 (comparison.only_here, one(comparison.only_here, "is only here", "are only here"),
                  one(comparison.only_here, "This computer looks at it itself, as usual.",
                      "This computer looks at these itself, as usual."))]
        grid = QGridLayout()
        grid.setContentsMargins(0, 8, 0, 8)
        grid.setHorizontalSpacing(NUMBER_GAP)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(1, 1)
        self.row_texts: list[tuple[str, str, str]] = []
        small = f"font-size: {theme.FONT_SMALL_PX + 1}px;"
        for row, (count, text, sub) in enumerate(rows):
            number = QLabel(f"{count:,}")
            number.setStyleSheet("font-weight: bold;")
            number.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
            main = _wrapped(text, "body")
            hint = _wrapped(sub, "dim")
            hint.setStyleSheet(small)
            texts = QWidget()
            inner = QVBoxLayout(texts)
            inner.setContentsMargins(0, 0, 0, 0)
            inner.setSpacing(2)
            inner.addWidget(main)
            inner.addWidget(hint)
            grid.addWidget(number, row, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
            grid.addWidget(texts, row, 1)
            self.row_texts.append((f"{count:,}", text, sub))
        box.addLayout(grid)
        box.addWidget(_wrapped("Names do not change: the ones saved with the photos on this computer stay as they are.",
                               "body"))
        box.addSpacing(2)
        box.addWidget(_wrapped(f"Nothing is changed on {name} or in the library.", "dim"))
        box.addSpacing(12)
        self.cancel_button = self._button("Cancel")
        self.cancel_button.clicked.connect(self.reject)
        self.use_button = self._button("Use it", primary=True)
        self.use_button.setDefault(True)
        self.use_button.clicked.connect(self.accept)
        box.addLayout(_footer(right=(self.cancel_button, self.use_button)))
        self._fit()

    def texts(self) -> list[str]:
        """Every text on the page, top to bottom (for tests)."""
        return [label.text() for label in self.current_page().findChildren(QLabel)]


class OtherScanProblemDialog(_FramelessDialog):
    """Why the other computer's scan cannot be used. Close, and Try again when it could not be reached."""

    def __init__(self, name: str, code: str, message: str, parent: QWidget | None = None):
        super().__init__(dialog_title(name), theme.SYNC_FIRST_W, parent)
        self.setStyleSheet(_sync_sheet())
        _page, box = self._page()
        self.code = code
        self.message_label = _wrapped(message, "body")
        box.addWidget(self.message_label)
        box.addSpacing(12)
        self.close_button = self._button("Close")
        self.close_button.clicked.connect(self.reject)
        self.retry_button = None
        right: tuple[QWidget, ...] = (self.close_button,)
        if code == UNREACHABLE:
            self.retry_button = self._button("Try again", primary=True)
            self.retry_button.setDefault(True)
            self.retry_button.clicked.connect(self.accept)
            right = (self.close_button, self.retry_button)
        box.addLayout(_footer(right=right))
        self._fit()
