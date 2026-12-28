"""Shared galleries in the window: the entry points, the Connect and Share dialogs, the bar and the page.

Everything talks to a fake gallery server on a local port (gallery_support.py) through the real client, with
the retry pauses removed.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
from gallery_support import KEY, FakeGalleryServer
from PIL import Image
from PySide6.QtWidgets import QApplication, QDialog

from conftest import wait_until
from fotothiki.core import galleries as g
from fotothiki.core import share
from fotothiki.core.galleries import GalleryConfig
from fotothiki.core.galleryclient import GalleryClient
from fotothiki.galleries import FINISHED, IDLE, RUNNING, GalleryManager
from fotothiki.ui.main_window import MainWindow

TODAY = date(2026, 12, 4)


def quick_client(address, key):
    return GalleryClient(address, key, backoff=(0, 0), sleep=lambda _s: None, timeout=5, upload_timeout=5)


def make_photos(folder: Path, count: int = 6) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for i in range(count):
        path = folder / f"IMG_{i}.jpg"
        Image.new("RGB", (400, 300), (i * 20, 90, 160)).save(path)
        paths.append(path)
    return paths


@pytest.fixture
def server():
    fake = FakeGalleryServer()
    fake.today = TODAY
    yield fake
    fake.close()


@pytest.fixture
def make_env(qapp, state, tmp_path, server):
    made = []

    def build(configured: bool = True, days: int = 30, size: str = "large"):
        folder = tmp_path / "03-12-2026 Harbour walk"
        paths = make_photos(folder)
        if configured:
            g.save_config(GalleryConfig(server.url, days, size))
            g.set_key(server.url, KEY)
        manager = GalleryManager(client_factory=quick_client, today=lambda: TODAY)
        window = MainWindow(state, galleries=manager)
        window.resize(1300, 800)
        window.show()
        state.open_folder(folder)
        wait_until(qapp, lambda: not window.content.catalog.loading and window.content.grid.model().rowCount() == 6)
        state.set_sort(key="name", descending=False)
        made.append(window)
        return window, manager, paths

    yield build
    for window in made:
        window.galleries.cancel()
    for widget in qapp.topLevelWidgets():  # a dialog or window left on screen would take the keys of later tests
        if isinstance(widget, QDialog):
            widget.close()
    for window in made:
        window.shutdown()
        window.hide()


@pytest.fixture
def env(make_env):
    return make_env()


def settle(qapp, manager):
    wait_until(qapp, lambda: not manager.refreshing)


def add_gallery(server, title="Harbour walk", **extra):
    values = dict(date_from="2026-12-03", date_to="2026-12-03", expires_on="2027-01-03")
    values.update(extra)
    return server.add_gallery(title, **values)


def run_share(qapp, window, manager, paths, **kw):
    state = window._state
    state.set_selection(paths)
    dialog = window.make_share_dialog(**kw)
    dialog.show()
    dialog.start_share()
    wait_until(qapp, lambda: manager.job_state == FINISHED)
    return dialog


# ---- entry points ------------------------------------------------------------------------------------------
def test_top_bar_button_follows_the_export_button(qapp, make_env, state):
    window, _manager, _ = make_env()
    assert window.top_bar.share_button.isEnabled()
    assert window.top_bar.share_button.text() == "Share"
    assert window.top_bar.export_button.text() == "Export"
    window.top_bar.set_export_enabled(False)
    assert not window.top_bar.share_button.isEnabled()


def test_grid_menu_has_share_right_after_export_and_emits(qapp, env, monkeypatch):
    from fotothiki.ui.share_dialog import ShareDialog

    monkeypatch.setattr(ShareDialog, "exec", lambda self: 0)  # the signal opens the dialog; do not block here
    window, _manager, paths = env
    grid = window.content.grid
    menu = grid.build_context_menu(grid.model().index(0))
    names = [a.objectName() for a in menu.actions() if not a.isSeparator()]
    assert names == ["straighten", "apply_preset", "export", "share", "tags", "reveal", "rename", "cut", "move_new", "trash"]
    share_action = next(a for a in menu.actions() if a.objectName() == "share")
    assert share_action.text() == "Share as gallery…"
    seen = []
    grid.shareRequested.connect(lambda: seen.append(1))
    share_action.trigger()
    assert seen == [1]


def test_rail_page_opens_and_closes(qapp, env, state):
    window, _manager, _ = env
    button = window.left_rail.button("galleries")
    assert button.toolTip() == "Shared galleries"
    button.click()
    assert state.page == "galleries"
    assert window.content._pages.currentWidget() is window.content.galleries_page
    assert not window.bottom_bar.isVisible()
    button.click()
    assert state.page == "library"


def test_first_share_asks_to_connect_and_stops_when_that_is_cancelled(qapp, make_env, monkeypatch):
    window, manager, _ = make_env(configured=False)
    calls = []
    monkeypatch.setattr(window, "show_connect_dialog", lambda: calls.append("connect") or False)
    monkeypatch.setattr(window, "make_share_dialog", lambda *a, **k: calls.append("share"))
    window.top_bar.share_button.click()
    assert calls == ["connect"]


def test_after_a_successful_connect_the_share_dialog_opens(qapp, make_env, monkeypatch):
    from fotothiki.ui.share_dialog import ShareDialog

    window, manager, paths = make_env(configured=False)
    opened = []
    monkeypatch.setattr(window, "show_connect_dialog", lambda: True)
    monkeypatch.setattr(ShareDialog, "exec", lambda self: opened.append(self.page))
    window.show_share_dialog()
    assert opened == ["form"]


# ---- the Connect dialog -----------------------------------------------------------------------------------------
def connect(qapp, window, address, key):
    dialog = window.make_connect_dialog()
    dialog.show()
    dialog.address.setText(address)
    dialog.key.setText(key)
    dialog.save()
    wait_until(qapp, lambda: not dialog._checking)
    return dialog


def test_connect_saves_only_when_the_server_accepts(qapp, make_env, server, config_dir):
    window, manager, _ = make_env(configured=False)
    dialog = connect(qapp, window, server.url, KEY)
    assert dialog.status_text() == "✓ Connected: 2.1 GB used, 412 GB free"
    assert dialog.saved
    assert manager.configured and manager.config.address == server.url
    saved = (config_dir / "galleries.json").read_text()
    assert server.url in saved and KEY not in saved
    assert g.get_key(server.url) == KEY
    dialog.close()


def test_connect_with_a_wrong_key_says_so_and_saves_nothing(qapp, make_env, server, config_dir):
    window, manager, _ = make_env(configured=False)
    dialog = connect(qapp, window, server.url, "not-the-key")
    assert dialog.status_text() == "The key was not accepted."
    assert not dialog.saved and not manager.configured
    assert not (config_dir / "galleries.json").exists()
    dialog.close()


def test_connect_to_nothing_says_it_cannot_reach_the_server(qapp, make_env, server):
    window, manager, _ = make_env(configured=False)
    address = server.url
    server.close()
    dialog = connect(qapp, window, address, KEY)
    assert dialog.status_text() == "Can't reach the server."
    assert not manager.configured
    dialog.close()


def test_connect_refuses_plain_http_to_another_host_and_an_empty_key(qapp, make_env):
    window, manager, _ = make_env(configured=False)
    dialog = connect(qapp, window, "http://galleries.example.com", KEY)
    assert dialog.status_text() == "The address must start with https://"
    dialog.address.setText("https://galleries.example.com")
    dialog.key.setText("")
    dialog.save()
    assert dialog.status_text() == "Paste the key for this server."
    dialog.close()


def test_connect_keeps_the_saved_key_when_the_field_is_left_empty(qapp, env, server):
    window, manager, _ = env
    dialog = connect(qapp, window, server.url, "")
    assert dialog.saved and g.get_key(server.url) == KEY
    dialog.close()


def test_a_changed_address_with_an_empty_key_makes_no_request(qapp, env, server):
    window, manager, _ = env
    other = FakeGalleryServer()
    try:
        dialog = window.make_connect_dialog()
        dialog.show()
        dialog.address.setText(other.url)
        dialog.key.setText("")
        dialog.address.editingFinished.emit()
        assert dialog.key.placeholderText() == "Paste the key"
        dialog.save()
        assert dialog.status_text() == "Paste the key for this server."
        assert not dialog._checking and other.calls == [] and server.agents == set()
        dialog.address.setText(server.url)
        dialog.address.editingFinished.emit()
        assert dialog.key.placeholderText() == "Saved on this computer"
        dialog.close()
    finally:
        other.close()


def test_the_saved_pair_is_the_checked_pair_even_if_the_fields_change(qapp, make_env, server):
    window, manager, _ = make_env(configured=False)
    dialog = window.make_connect_dialog()
    dialog.show()
    dialog.address.setText(server.url)
    dialog.key.setText(KEY)
    dialog.save()
    assert dialog.address.isReadOnly() and dialog.key.isReadOnly()
    dialog.address.setText("https://elsewhere.example.com")  # still editable by code; the pair must not follow
    dialog.key.setText("another")
    wait_until(qapp, lambda: not dialog._checking)
    assert dialog.saved and manager.config.address == server.url
    assert g.get_key(server.url) == KEY and g.get_key("https://elsewhere.example.com") == ""
    dialog.close()


def test_a_failed_check_makes_the_fields_editable_again(qapp, make_env, server):
    window, manager, _ = make_env(configured=False)
    dialog = connect(qapp, window, server.url, "not-the-key")
    assert not dialog.address.isReadOnly() and not dialog.key.isReadOnly()
    dialog.close()


def test_a_foreign_check_result_is_ignored(qapp, make_env, server):
    window, manager, _ = make_env(configured=False)
    dialog = window.make_connect_dialog()
    dialog.show()
    dialog.address.setText(server.url)
    dialog.key.setText(KEY)
    server.gate = None
    dialog._checking = True  # as if a check were running
    dialog._pending = (server.url, KEY)
    dialog._token = object()
    manager.checkFinished.emit(object(), True, "Connected: x", {})  # someone else's
    manager.checkFinished.emit(None, True, "Connected: x", {})
    assert dialog._checking and not dialog.saved and not manager.configured
    dialog.close()


# ---- the Share dialog ---------------------------------------------------------------------------------------------
def test_dialog_defaults_title_scope_size_and_dates(qapp, env, state):
    window, manager, paths = env
    state.set_selection(paths[:3])
    dialog = window.make_share_dialog()
    assert dialog.scope() == "selection" and len(dialog.photos()) == 3
    assert dialog.title_text() == "Harbour walk"  # the folder's date is taken off
    assert dialog.mode() == "new" and dialog.size_key() == "large" and dialog.days() == 30
    assert dialog.delete_date.text() == "on Sunday 3 January 2027"
    assert dialog.share_button.text() == "Share 3 photos"
    assert dialog.summary.text().startswith("3 photos · about ") and dialog.summary.text().endswith(" MB to upload")
    dialog.set_scope("folder")
    assert dialog.share_button.text() == "Share 6 photos"
    assert dialog.scope_rows["folder"].detail() == "6"
    dialog.set_days(7)
    assert dialog.delete_date.text() == "on Friday 11 December 2026"
    dialog.title_edit.setText("   ")
    assert dialog.title_text() == "Photos"
    dialog.shutdown()


def test_dialog_takes_its_defaults_from_the_settings(qapp, make_env):
    window, manager, _ = make_env(days=90, size="full")
    assert manager.config.default_days == 90
    dialog = window.make_share_dialog()
    assert dialog.days() == 90 and dialog.size_key() == "full"


def test_add_mode_swaps_the_title_for_a_gallery_and_shows_its_date(qapp, env, server):
    window, manager, paths = env
    first = add_gallery(server, "Harbour walk", expires_on="2027-01-03")
    add_gallery(server, "Agia Roumeli", expires_on="2026-12-05")
    manager.refresh()
    settle(qapp, manager)
    window._state.set_selection(paths)
    dialog = window.make_share_dialog(add_to=first["slug"])
    dialog.show()
    assert dialog.mode() == "add"
    assert dialog.title_edit.isHidden() and not dialog.gallery_picker.isHidden()
    assert dialog.days_picker.isHidden()
    assert dialog.chosen_gallery()["slug"] == first["slug"]
    assert dialog.delete_date.text() == "Deletes on Sunday 3 January 2027"
    assert dialog.share_button.text() == "Add 6 photos"
    dialog.gallery_picker.setCurrentIndex(1 - dialog.gallery_picker.currentIndex())
    assert dialog.delete_date.text() == "Deletes on Saturday 5 December 2026"
    request = dialog.build_request()
    assert request.slug and request.adding
    dialog.set_mode("new")
    assert not dialog.title_edit.isHidden() and dialog.share_button.text() == "Share 6 photos"
    dialog.shutdown()


def test_add_mode_without_galleries_cannot_share(qapp, env):
    window, manager, paths = env
    window._state.set_selection(paths)
    dialog = window.make_share_dialog()
    dialog.set_mode("add")
    assert not dialog.share_button.isEnabled()
    dialog.shutdown()


def test_sharing_uploads_and_shows_the_link(qapp, env, server):
    window, manager, paths = env
    dialog = run_share(qapp, window, manager, paths[:3])
    assert dialog.page == "done"
    slug = manager.result.slug
    assert sorted(server.complete_names(slug)) == ["IMG_0.jpg", "IMG_1.jpg", "IMG_2.jpg"]
    assert server.galleries[slug]["title"] == "Harbour walk"
    assert dialog.link_field.text() == server.galleries[slug]["url"]
    assert dialog.done_title.text().endswith("“Harbour walk” is online: 3 photos.")
    assert dialog.done_when.text() == "It will be deleted on Sunday 3 January 2027."
    assert dialog.link_field.isReadOnly()
    # the three files are real JPEGs of three sizes
    import io
    sizes = [Image.open(io.BytesIO(server.photos[slug]["IMG_0.jpg"][k])).size for k in ("full", "view", "thumb")]
    assert sizes == [(400, 300), (400, 300), (400, 300)]
    dialog.close()


def test_copy_link_puts_it_on_the_clipboard_for_a_moment(qapp, env):
    window, manager, paths = env
    dialog = run_share(qapp, window, manager, paths[:2])
    dialog.copy_button.click()
    assert QApplication.clipboard().text() == manager.result.url
    assert dialog.copy_button.text() == "Copied ✓"
    wait_until(qapp, lambda: dialog.copy_button.text() == "Copy link")
    dialog.done_button.click()
    assert manager.job_state == IDLE  # Done clears the result


def test_uploading_page_text_and_cancel_of_a_new_gallery_removes_it(qapp, env, server):
    import threading

    server.gate, server.gate_after = threading.Event(), 0
    window, manager, paths = env
    window._state.set_selection(paths[:3])
    dialog = window.make_share_dialog()
    dialog.show()
    dialog.start_share()
    assert dialog.page == "uploading"
    wait_until(qapp, lambda: len(server.galleries) == 1)
    assert dialog.upload_label.text().startswith("Uploading 1 of 3 · ")
    dialog.stop_button.click()
    assert dialog.stop_button.text() == "Stopping…"
    server.gate.set()
    wait_until(qapp, lambda: manager.job_state == IDLE)
    assert server.galleries == {}  # nothing was complete, so the new gallery is not kept
    assert not dialog.isVisible()


def test_hide_closes_the_dialog_and_the_bar_takes_over(qapp, env, server):
    import threading

    server.gate, server.gate_after = threading.Event(), 3
    window, manager, paths = env
    bar = window.content.gallery_bar
    window._state.set_selection(paths[:3])
    dialog = window.make_share_dialog()
    dialog.show()
    dialog.start_share()
    wait_until(qapp, lambda: manager.progress[0] >= 1)
    assert bar.isHidden()  # the dialog is on screen
    dialog.hide_button.click()
    assert not dialog.isVisible() and manager.job_state == RUNNING
    assert not bar.isHidden()
    assert bar.texts() == "Uploading 2 of 3…"
    assert not bar.cancel_button.isHidden() and bar.copy_button.isHidden()
    server.gate.set()
    wait_until(qapp, lambda: manager.job_state == FINISHED)
    assert bar.texts() == "“Harbour walk” is online."
    assert not bar.copy_button.isHidden() and bar.cancel_button.isHidden()
    bar.copy_button.click()
    assert QApplication.clipboard().text() == manager.result.url
    assert bar.copy_button.text() == "Copied ✓"
    bar.close_button.click()
    assert bar.isHidden() and manager.job_state == IDLE


def test_bar_cancel_stops_the_upload(qapp, env, server):
    import threading

    server.gate, server.gate_after = threading.Event(), 3
    window, manager, paths = env
    window._state.set_selection(paths)
    manager.start_share(window.make_share_dialog().build_request())
    bar = window.content.gallery_bar
    wait_until(qapp, lambda: manager.progress[0] >= 1)
    bar.cancel_button.click()
    server.gate.set()
    wait_until(qapp, lambda: manager.job_state == IDLE)
    assert bar.isHidden()
    assert len(server.complete_names(next(iter(server.galleries)))) >= 1  # a photo was whole: the gallery stays


def test_outage_stops_with_a_message_and_try_again_finishes(qapp, env, server):
    window, manager, paths = env
    window._state.set_selection(paths)
    dialog = window.make_share_dialog()
    dialog.show()
    server.fail_puts = 6  # more than the client retries for one file (the test client retries twice)
    dialog.start_share()
    wait_until(qapp, lambda: manager.job_state == FINISHED)
    assert dialog.page == "problem"
    assert dialog.problem_title.text() == "Stopped: can't reach the server. 0 of 6 photos are online."
    assert not dialog.retry_button.isHidden()
    bar = window.content.gallery_bar
    server.fail_puts = 0
    dialog.retry_button.click()
    wait_until(qapp, lambda: manager.job_state == FINISHED and manager.result.state == share.DONE)
    assert dialog.page == "done"
    assert len(server.complete_names(manager.result.slug)) == 6
    dialog.close()
    assert bar.isHidden()


def test_bar_shows_a_stopped_upload_with_try_again(qapp, env, server):
    window, manager, paths = env
    window._state.set_selection(paths[:2])
    server.fail_puts = 100
    manager.start_share(window.make_share_dialog().build_request())
    wait_until(qapp, lambda: manager.job_state == FINISHED)
    bar = window.content.gallery_bar
    assert bar.texts() == "Stopped: can't reach the server. 0 of 2 photos are online."
    assert not bar.retry_button.isHidden()
    server.fail_puts = 0
    bar.retry_button.click()
    wait_until(qapp, lambda: manager.result is not None and manager.result.state == share.DONE)
    assert bar.texts() == "“Harbour walk” is online."


def test_closing_a_stopped_empty_new_gallery_takes_it_off_the_server(qapp, env, server):
    window, manager, paths = env
    window._state.set_selection(paths[:2])
    server.fail_puts = 100
    manager.start_share(window.make_share_dialog().build_request())
    wait_until(qapp, lambda: manager.job_state == FINISHED)
    assert len(server.galleries) == 1
    window.content.gallery_bar.close_button.click()
    wait_until(qapp, lambda: server.galleries == {} and manager.record.slugs() == [])


def test_sharing_again_into_the_gallery_replaces_photos(qapp, env, server):
    window, manager, paths = env
    first = run_share(qapp, window, manager, paths[:2])
    slug = manager.result.slug
    first.close()
    wait_until(qapp, lambda: manager.gallery(slug) is not None)  # the list refreshes after an upload
    before = len(server.put_log)
    dialog = run_share(qapp, window, manager, paths[:2], add_to=slug)
    assert dialog.page == "done"
    assert dialog.done_title.text().endswith("2 photos added to “Harbour walk”.")
    assert sorted(server.complete_names(slug)) == ["IMG_0.jpg", "IMG_1.jpg"]
    assert len(server.put_log) == before + 6
    dialog.close()


# ---- the Shared galleries page --------------------------------------------------------------------------------
def open_page(qapp, window, manager):
    window._state.set_page("galleries")
    settle(qapp, manager)
    return window.content.galleries_page


def test_page_lists_galleries_with_the_texts_of_the_mockup(qapp, env, server):
    window, manager, paths = env
    add_gallery(server, "Agia Roumeli", date_from="2026-11-05", date_to="2026-11-05", expires_on="2026-12-05",
                views=3, photo_downloads=1, photos_count=74)
    add_gallery(server, "Harbour walk", photos_count=128, views=5, zip_downloads=2, photo_downloads=14)
    server.used = 2_100_000_000
    page = open_page(qapp, window, manager)
    assert page.server_label.text() == server.url.split("://")[1]
    assert page.status_label.text() == "● Connected"
    assert page.count_label.text() == "2 galleries · 2.1 GB on the server"
    assert page.row_texts() == [
        ("Harbour walk", "128 photos · 3 Dec 2026 · opened 5 times, 2 zip downloads, 14 photos saved",
         "Deletes on 3 Jan 2027", "in 30 days"),
        ("Agia Roumeli", "74 photos · 5 Nov 2026 · opened 3 times, 1 photo saved", "Deletes tomorrow", "5 Dec 2026"),
    ]


def test_page_defaults_are_saved_in_the_settings(qapp, env, config_dir):
    window, manager, _ = env
    page = open_page(qapp, window, manager)
    page.days_picker.setCurrentIndex(g.DAY_CHOICES.index(60))
    page.size_picker.setCurrentIndex(1)
    saved = json.loads((config_dir / "galleries.json").read_text())
    assert saved["default_days"] == 60 and saved["default_size"] == "full"
    assert manager.config.default_days == 60


def test_page_empty_and_no_server(qapp, make_env, server):
    window, manager, _ = make_env()
    page = open_page(qapp, window, manager)
    assert page.rows == [] and page.empty_label.text() == "Nothing shared yet. Select photos and press Share."
    assert not page.empty_label.isHidden()
    manager._config = GalleryConfig()
    manager._connection = "none"
    page.refresh_view()
    assert page.server_label.text() == "No gallery server yet"
    assert not page.connect_button.isHidden() and page.change_button.isHidden()


def test_keep_longer_adds_the_default_days_to_the_expiry(qapp, env, server):
    window, manager, _ = env
    made = add_gallery(server, expires_on="2026-12-20")
    page = open_page(qapp, window, manager)
    page.rows[0].keep_button.click()
    wait_until(qapp, lambda: server.galleries[made["slug"]]["expires_on"] == "2027-01-19")
    wait_until(qapp, lambda: page.rows and page.rows[0].expiry_main.text() == "Deletes on 19 Jan 2027")


def test_keep_longer_counts_from_today_when_it_is_already_late(qapp, env, server):
    window, manager, _ = env
    made = add_gallery(server, expires_on="2026-12-01")
    page = open_page(qapp, window, manager)
    page.rows[0].keep_button.click()
    wait_until(qapp, lambda: server.galleries[made["slug"]]["expires_on"] == "2027-01-03")


def test_delete_asks_first_and_then_deletes(qapp, env, server, monkeypatch):
    window, manager, _ = env
    made = add_gallery(server)
    page = open_page(qapp, window, manager)
    asked = []
    monkeypatch.setattr(page, "confirm_delete", lambda title: asked.append(title) or False)
    page.rows[0].delete_button.click()
    assert asked == ["Harbour walk"] and made["slug"] in server.galleries
    monkeypatch.setattr(page, "confirm_delete", lambda title: asked.append(title) or True)
    page.rows[0].delete_button.click()
    wait_until(qapp, lambda: server.galleries == {})
    wait_until(qapp, lambda: page.rows == [])


def test_add_photos_is_enabled_only_with_a_selection_and_names_the_gallery(qapp, env, server, monkeypatch):
    from fotothiki.ui.share_dialog import ShareDialog

    monkeypatch.setattr(ShareDialog, "exec", lambda self: 0)  # the signal opens the dialog; do not block here
    window, manager, paths = env
    made = add_gallery(server)
    window._state.set_selection([])
    page = open_page(qapp, window, manager)
    assert not page.rows[0].add_button.isEnabled()
    window._state.set_selection(paths[:2])
    assert page.rows[0].add_button.isEnabled()
    seen = []
    page.addPhotosRequested.connect(seen.append)
    page.rows[0].add_button.click()
    assert seen == [made["slug"]]


def test_add_photos_opens_the_dialog_in_add_mode(qapp, env, server, monkeypatch):
    from fotothiki.ui.share_dialog import ShareDialog

    window, manager, paths = env
    made = add_gallery(server)
    window._state.set_selection(paths[:2])
    page = open_page(qapp, window, manager)
    seen = []
    monkeypatch.setattr(ShareDialog, "exec", lambda self: seen.append((self.mode(), self.chosen_gallery()["slug"])))
    page.rows[0].add_button.click()
    assert seen == [("add", made["slug"])]


def test_copy_link_on_a_row(qapp, env, server):
    window, manager, _ = env
    made = add_gallery(server)
    page = open_page(qapp, window, manager)
    page.rows[0].copy_button.click()
    assert QApplication.clipboard().text() == made["url"]
    assert page.rows[0].copy_button.text() == "Copied ✓"


def test_cover_thumbnails_are_fetched_and_cached(qapp, env, server, cache_dir):
    import io

    window, manager, _ = env
    buffer = io.BytesIO()
    Image.new("RGB", (64, 48), (200, 50, 50)).save(buffer, "JPEG")
    made = add_gallery(server, photos_count=1, cover="c.jpg")
    server.photos[made["slug"]]["c.jpg"] = {"thumb": buffer.getvalue(), "view": b"", "full": b""}
    page = open_page(qapp, window, manager)
    wait_until(qapp, lambda: page.rows and page.rows[0].cover.has_picture())
    assert list((cache_dir / "galleries").glob("*.jpg"))


def test_page_shows_the_last_list_dimmed_when_the_server_is_away(qapp, make_env, server):
    window, manager, _ = make_env()
    add_gallery(server, "Harbour walk", photos_count=3)
    page = open_page(qapp, window, manager)
    assert [r[0] for r in page.row_texts()] == ["Harbour walk"]
    server.close()
    window._state.set_page("library")
    page = open_page(qapp, window, manager)
    assert page.status_label.text() == "Can't reach the server"
    assert page.note_label.text() == "Can't reach the server. Showing what was here last time."
    assert [r[0] for r in page.row_texts()] == ["Harbour walk"]
    assert manager.stale
    assert not page.rows[0].keep_button.isEnabled() and not page.rows[0].delete_button.isEnabled()
    assert page.rows[0].copy_button.isEnabled()


def test_a_wrong_key_on_the_page(qapp, env, server):
    window, manager, _ = env
    g.set_key(manager.config.address, "not-the-key")
    page = open_page(qapp, window, manager)
    assert page.status_label.text() == "Not connected"
    assert "key was not accepted" in page.note_label.text()


def test_change_server_asks_for_the_connect_dialog(qapp, env, monkeypatch):
    window, manager, _ = env
    page = window.content.galleries_page
    calls = []
    monkeypatch.setattr(window, "show_connect_dialog", lambda: calls.append(1) or False)
    page.change_button.click()
    assert calls == [1]


def test_web_choice(qapp, env, monkeypatch):
    from fotothiki.ui import web_share
    from PySide6.QtWidgets import QMessageBox
    window, manager, paths = env
    monkeypatch.setattr(web_share, "connection", lambda: "configured")
    monkeypatch.setattr(web_share.web_share, "submit", lambda config, request: ("accepted", 0))
    monkeypatch.setattr(QMessageBox, "information", lambda *args: None)
    window._state.set_selection(paths)
    dialog = window.make_share_dialog()
    dialog.show()
    assert dialog.sender_choice.isVisible() and dialog.sender_choice.currentIndex() == 0
    dialog.sender_choice.setCurrentIndex(1)
    dialog.start_share()
    wait_until(qapp, lambda: not dialog.isVisible())
    assert manager.job_state == IDLE
