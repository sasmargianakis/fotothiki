import os
from pathlib import Path
from threading import Thread
from functools import lru_cache

from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

from fotothiki import __version__
from test_owner import client
from test_library import pair, Library


def test_browser(client, pair, tmp_path, monkeypatch):
    import server
    lib, pc = pair
    with make_server("127.0.0.1", 0, server.app, ssl_context="adhoc") as site:
        origin = "https://127.0.0.1:" + str(site.server_port)
        monkeypatch.setenv("OWNER_ORIGIN", origin)
        monkeypatch.setattr(server, "library", lru_cache()(lambda: Library(tmp_path / "session", lib.raw)))
        thread = Thread(target=site.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as pw:
                shell = next(Path.home().glob(".cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell"))
                browser = pw.chromium.launch(executable_path=str(shell))
                for width in (390, 820, 1360):
                    page = browser.new_page(ignore_https_errors=True, has_touch=width<1000,
                                            viewport={"width":width, "height":844})
                    page.set_default_timeout(4500)
                    page.goto(origin)
                    assert page.request.get(origin+"/static/site.webmanifest").json()["display"] == "standalone"
                    page.fill("#password","test")
                    click = lambda name: page.get_by_role("button", name=name, exact=True).click()
                    click("Sign in")
                    page.locator(".album").first.wait_for()
                    assert page.locator("#version").text_content() == __version__
                    for logo in page.locator(".brand img").all():
                        assert logo.evaluate("img=>img.decode().then(()=>img.naturalWidth)") == 256
                    assert not page.locator(".albums.list").count()
                    click("List")
                    page.reload()
                    page.locator(".albums.list .album").first.wait_for()
                    assert page.get_by_role("button", name="List", exact=True).get_attribute("aria-pressed") == "true"
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    click("People")
                    page.get_by_placeholder("Search by name").wait_for()
                    assert not page.locator(".views").count()
                    click("Folders")
                    page.locator(".album").first.click()
                    page.locator(".tile").first.click()
                    assert "x.jpg" not in page.locator(".stage img").get_attribute("src")
                    click("Zoom")
                    click("Edit")
                    page.wait_for_selector(".editor img[src]")
                    page.locator(".editor img").evaluate("img=>img.decode()")
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    as_shot = page.get_by_role("button", name="As shot", exact=True)
                    assert as_shot.is_disabled()
                    with page.expect_response("**/edit/render") as rendered:
                        page.get_by_label("Temperature").fill("-280")
                    assert rendered.value.request.post_data_json["wb"] == [-280, 0]
                    assert page.get_by_text("Temperature  -280").count() == 1
                    if shots := os.environ.get("SCREENS"):
                        as_shot.scroll_into_view_if_needed()
                        page.wait_for_timeout(600)
                        page.screenshot(path=f"{shots}/web-{width}.png")
                    as_shot.click()
                    assert as_shot.is_disabled() and page.get_by_label("Temperature").input_value() == "0"
                    with page.expect_response("**/edit/geometry") as geometry:
                        click("↷ 90°")
                    assert geometry.value.json()["crop"]["turns"] in (1, 3)
                    click("Cancel")
                    click("Export")
                    with page.expect_download() as downloaded:
                        click("Download")
                    assert downloaded.value.suggested_filename == "x.jpg"
                    click("Back")
                    click("Close")
                    click("Account")
                    click("Sign out on this device")
                    page.wait_for_selector("#password")
                    assert page.request.get(origin+"/browse").status == 401
                    assert not page.locator(".tile").count()
                    page.close()
                browser.close()
        finally:
            site.shutdown()
            thread.join()


def test_session_poll(client, pair, tmp_path, monkeypatch):
    """A dropped connection keeps unsaved adjustments on screen. A revoked session clears the page."""
    import sqlite3
    import server
    lib, _ = pair
    with make_server("127.0.0.1", 0, server.app, ssl_context="adhoc") as site:
        origin = "https://127.0.0.1:" + str(site.server_port)
        monkeypatch.setenv("OWNER_ORIGIN", origin)
        monkeypatch.setattr(server, "library", lru_cache()(lambda: Library(tmp_path / "session", lib.raw)))
        thread = Thread(target=site.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as pw:
                shell = next(Path.home().glob(".cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell"))
                browser = pw.chromium.launch(executable_path=str(shell))
                page = browser.new_page(ignore_https_errors=True)
                page.set_default_timeout(4500)
                page.clock.install()
                page.goto(origin)
                page.fill("#password", "test")
                click = lambda name: page.get_by_role("button", name=name, exact=True).click()
                click("Sign in")
                page.locator(".album").first.click()
                page.locator(".tile").first.click()
                click("Edit")
                page.wait_for_selector(".editor")
                polls = []
                page.route("**/me", lambda route: (polls.append(1), route.abort())[1])
                page.clock.run_for(31000)
                page.wait_for_timeout(300)
                assert polls and page.locator(".editor").is_visible()
                page.unroute("**/me")
                with sqlite3.connect(tmp_path / "owner.sqlite") as db:
                    db.execute("DELETE FROM sessions")
                page.clock.run_for(31000)
                page.wait_for_selector("#password")
                assert not page.locator(".editor").count() and not page.locator(".tile").count()
                browser.close()
        finally:
            site.shutdown()
            thread.join()


def test_late_script(client, monkeypatch):
    """Cloudflare Rocket Loader runs scripts after the page was shown. The app must still open."""
    import server
    with make_server("127.0.0.1", 0, server.app, ssl_context="adhoc") as site:
        origin = "https://127.0.0.1:" + str(site.server_port)
        monkeypatch.setenv("OWNER_ORIGIN", origin)
        thread = Thread(target=site.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as pw:
                shell = next(Path.home().glob(".cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell"))
                browser = pw.chromium.launch(executable_path=str(shell))
                page = browser.new_page(ignore_https_errors=True)
                page.set_default_timeout(4500)
                source = (Path(server.__file__).parent / "static/index.html").read_text()
                tag = next(line for line in source.splitlines() if "app.js" in line)
                assert 'data-cfasync="false"' in tag
                page.route(origin + "/", lambda route: route.fulfill(content_type="text/html", body=source.replace(tag, "")))
                page.goto(origin)
                page.wait_for_timeout(200)
                assert not page.locator("#login").is_visible()
                page.add_script_tag(url="/static/app.js")
                page.wait_for_selector("#login", state="visible")
                browser.close()
        finally:
            site.shutdown()
            thread.join()
