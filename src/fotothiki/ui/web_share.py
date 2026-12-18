"""Private server settings and background manifest submission."""
from PySide6.QtCore import QObject, QRunnable, Signal
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit

from ..core import secrets, web_share


def configure(parent):
    dialog = QDialog(parent)
    dialog.setWindowTitle("Web server settings")
    form = QFormLayout(dialog)
    fields = []
    for label in ("HTTPS origin", "Library root folder", "Access client ID", "Access client secret", "Share key"):
        field = QLineEdit()
        if len(fields) >= 3:
            field.setEchoMode(QLineEdit.EchoMode.Password)
        fields.append(field)
        form.addRow(label, field)
    message = QLabel("Enter all settings to replace this connection.")
    form.addRow(message)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
    buttons.rejected.connect(dialog.reject)
    buttons.accepted.connect(dialog.accept)
    form.addRow(buttons)
    while dialog.exec():
        try:
            web_share.configure(*(f.text().strip() for f in fields))
            break
        except (ValueError, OSError):
            message.setText("Check the address, folder and keys.")


def connection():
    return secrets.get_secret(web_share.KEY)


class Result(QObject):
    ready = Signal(str, int)


class Submit(QRunnable):
    def __init__(self, config, request):
        super().__init__()
        self.config, self.request = config, request
        self.result = Result()

    def run(self):
        try:
            job, count = web_share.submit(self.config, self.request)
        except Exception:
            job, count = "", -1
        self.result.ready.emit(job, count)
