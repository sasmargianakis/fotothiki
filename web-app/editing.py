"""One interactive editor for the single owner. Reject stale tabs and stale source versions."""
import json
import secrets
from flask import abort
from phone_editor import Editor
from library_api import photo
from write_gate import writing


def begin(lib, path, original=False):
    item = photo(lib, path)
    if path in lib.drafts.pending() or path in lib.tags.pending():
        abort(409)
    if getattr(lib, "active", None):
        lib.active.work.cleanup()
    with writing(lib, item):
        lib.active = Editor(lib, item, original)
    lib.ticket = secrets.token_hex(16)
    return dict(json.loads(lib.active.initial()), ticket=lib.ticket)


def active(lib, data):
    if not getattr(lib, "ticket", None) or data.get("ticket") != lib.ticket:
        abort(409)
    return lib.active


def save(lib, data):
    editor = active(lib, data)
    lib.refresh()
    item = photo(lib, editor.photo.path)
    if (item.fingerprint, item.settings_hash) != (editor.photo.fingerprint, editor.photo.settings_hash):
        abort(409)
    with writing(lib, item):
        editor.save(json.dumps(data))
    with writing(lib, item):
        if not lib.drafts.publish(lib, item.path):
            abort(409)
    lib.refresh()
