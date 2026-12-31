"""Browser tests for the main flows of the interface. Skipped when Playwright is not installed."""
import base64
import io
import itertools
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import time
import urllib.request
import zipfile
import zlib
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import pytest

pytest.importorskip("playwright.sync_api")

from playwright.sync_api import expect, sync_playwright  # noqa: E402

APP_DIR = Path(__file__).parent.parent
USER = "tester"
PASSWORD = "throwaway-test-password"
STARTUP_SECONDS = 30
ACTION_TIMEOUT_MS = 10_000
LOADING_BAR_DELAY_MS = 150  # from the requirement, so deliberately not read from the app
APP_NAME = "STL-Copilot"
# The request for one folder; the list of the libraries has no number
FOLDER_REQUEST = re.compile(r"/api/v1/folders/\d+\?")
PHONE = {"width": 390, "height": 844}
NARROW_PHONE = {"width": 320, "height": 640}
DOUBLE_CLICK_GUARD_MS = 500  # from the requirement, so deliberately not read from the app
API_HEADERS = {"x-stl-copilot": "1"}
# The user preferences are kept on the server, so every test starts from these
START_PREFS = {"view": "kacheln", "welcomeOff": True, "previews": "aus", "lang": "auto"}
TRIANGLE_STL = ("solid t\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 10 0 0\nvertex 0 10 0\n"
                "endloop\nendfacet\nendsolid t\n")
PROJECT_FILES = ["alpha.stl", "bravo.stl", "charlie.stl"]
LIBRARY_FILES = [
    *(f"Workshop/Bracket project/{name}" for name in PROJECT_FILES),
    "Workshop/Search/gizmo-wrench.stl",
    "Workshop/Starred/star-me.stl",
    "Workshop/Sorting/move-me.stl",
    "Workshop/Archive/old.stl",
    "Workshop/Cable clips/clip_6mm.stl",
    "Workshop/Cable clips/clip_8mm.stl",
    "Garage/Shelf/hook.stl",
]


@pytest.fixture(scope="module")
def library(tmp_path_factory):
    root = tmp_path_factory.mktemp("libraries")
    for name in LIBRARY_FILES:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(TRIANGLE_STL)
    return root


@pytest.fixture(scope="module")
def server(tmp_path_factory, library):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = {**os.environ, "DATA_DIR": str(tmp_path_factory.mktemp("data")), "LIBRARY_ROOT": str(library),
           "NAS_ROOT": str(tmp_path_factory.mktemp("nas")), "ADMIN_USER": USER, "ADMIN_PASSWORD": PASSWORD,
           "UPDATE_CHECK": "0"}
    log = tmp_path_factory.mktemp("log") / "server.log"
    with log.open("w") as output:
        process = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)],
                                   cwd=APP_DIR, env=env, stdout=output, stderr=subprocess.STDOUT)
    url = f"http://127.0.0.1:{port}"
    try:
        wait_until_serving(process, url, log)
        yield url
    finally:
        process.terminate()
        process.wait(timeout=10)


def wait_until_serving(process, url, log):
    deadline = time.monotonic() + STARTUP_SECONDS
    while time.monotonic() < deadline and process.poll() is None:
        try:
            urllib.request.urlopen(url + "/api/v1/status", timeout=1).close()
            return
        except OSError:
            time.sleep(0.05)
    pytest.fail(f"the server at {url} did not start:\n{log.read_text()}")


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch()
        yield chromium
        chromium.close()


@pytest.fixture(scope="module")
def signed_in_state(browser, server):
    """Signs in through the login form once; the tests reuse the session."""
    context = browser.new_context(base_url=server, locale="en-US")
    page = context.new_page()
    sign_in(page, PASSWORD)
    # The login form is a main landmark too, so wait for what only the overview has
    expect(heading(page, "Libraries")).to_be_visible()
    wait_for_first_scan(context)
    # Without this every later sign-in through the form opens the welcome dialog
    reset_preferences(page)
    state = context.storage_state()
    context.close()
    return state


def wait_for_first_scan(context):
    deadline = time.monotonic() + STARTUP_SECONDS
    while time.monotonic() < deadline:
        scan = context.request.get("/api/v1/scan", headers=API_HEADERS).json()
        if scan["finished"] and not scan["running"]:
            return
        time.sleep(0.05)
    pytest.fail(f"the first scan did not finish: {scan}")


@pytest.fixture
def new_page(browser, server):
    """Opens a page in a fresh browser context; keyword arguments go to the context."""
    contexts = []

    def open_page(**options):
        context = browser.new_context(base_url=server, locale="en-US", **options)
        context.set_default_timeout(ACTION_TIMEOUT_MS)
        contexts.append(context)
        return context.new_page()

    yield open_page
    for context in contexts:
        context.close()


@pytest.fixture
def page(new_page, signed_in_state):
    signed_in = new_page(storage_state=signed_in_state)
    reset_preferences(signed_in)
    return signed_in


def reset_preferences(page):
    reset = page.request.patch("/api/v1/me/prefs", data=START_PREFS, headers=API_HEADERS)
    assert reset.ok, reset.text()


def sign_in(page, password):
    page.goto("/")
    page.get_by_label("User name").fill(USER)
    page.get_by_label("Password").fill(password)
    page.get_by_role("button", name="Sign in").click()


def heading(page, name):
    """The title of the page; the cards of a parent folder have headings of the same name."""
    return page.get_by_role("main").get_by_role("heading", level=1, name=name, exact=True)


def entries(page):
    return page.get_by_role("main").get_by_role("article")


def entry(page, name):
    return entries(page).filter(has=page.get_by_role("heading", name=name, exact=True))


def entry_names(page):
    return entries(page).get_by_role("heading")


def open_entry(page, name):
    """Clicks the entry itself; its tool buttons are links too."""
    entry(page, name).get_by_role("link").filter(has=page.get_by_role("heading", name=name, exact=True)).click()


def open_folder(page, *names):
    """Walks from the overview down the named folders."""
    page.goto("/")
    for name in names:
        open_entry(page, name)
        expect(heading(page, name)).to_be_visible()


def side_link(page, name):
    return page.get_by_role("navigation", name="Libraries").get_by_role("link", name=name)


def search_box(page):
    return page.get_by_role("searchbox", name="Search names and descriptions")


def test_signing_in_leads_through_the_library_to_the_project_files(new_page, signed_in_state):
    page = new_page()
    sign_in(page, PASSWORD)
    expect(heading(page, "Libraries")).to_be_visible()
    expect(entry_names(page)).to_have_text(["Garage", "Workshop"])

    open_entry(page, "Workshop")
    open_entry(page, "Bracket project")

    expect(heading(page, "Bracket project")).to_be_visible()
    expect(entry_names(page)).to_have_text(PROJECT_FILES)


def test_wrong_password_shows_an_error_and_keeps_the_form(new_page, signed_in_state):
    page = new_page()
    sign_in(page, "wrong-password")

    expect(page.get_by_role("alert")).to_have_text("User name or password is incorrect.")
    expect(page.get_by_role("button", name="Sign in")).to_be_visible()


def expect_view(page, view):
    """The three views have no accessible difference between tiles and details, hence the classes."""
    main = page.get_by_role("main")
    expect(main.get_by_role("button", name=view, exact=True)).to_have_attribute("aria-pressed", "true")
    expect(main.get_by_role("table")).to_have_count(1 if view == "List" else 0)
    expect(main.locator("article.row")).to_have_count(len(PROJECT_FILES) if view == "List with details" else 0)
    expect(main.locator("article.card")).to_have_count(len(PROJECT_FILES) if view == "Tiles" else 0)
    if view == "List":
        expect(main.get_by_role("row")).to_contain_text(["Name", *PROJECT_FILES])
    else:
        expect(entry_names(page)).to_have_text(PROJECT_FILES)


def test_each_view_shows_its_layout_and_survives_a_reload(page):
    open_folder(page, "Workshop", "Bracket project")
    for view in ["List", "List with details", "Tiles"]:
        with page.expect_response(lambda r: r.url.endswith("/me/prefs") and r.ok):
            page.get_by_role("button", name=view, exact=True).click()
        expect_view(page, view)

        page.reload()
        expect_view(page, view)


def test_large_view_steps_to_the_next_file_and_closes_with_escape(page):
    open_folder(page, "Workshop", "Bracket project")

    open_entry(page, "alpha.stl")
    expect(page.get_by_role("dialog", name="alpha.stl").get_by_role("heading", name="alpha.stl")).to_be_visible()

    page.keyboard.press("ArrowRight")
    expect(page.get_by_role("dialog", name="bravo.stl").get_by_role("heading", name="bravo.stl")).to_be_visible()

    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(heading(page, "Bracket project")).to_be_visible()
    expect(entry_names(page)).to_have_text(PROJECT_FILES)

    # A late page change would close the next file or leave the folder
    open_entry(page, "charlie.stl")
    page.keyboard.press("ArrowLeft")
    expect(page.get_by_role("dialog", name="bravo.stl")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(heading(page, "Bracket project")).to_be_visible()
    expect(page).to_have_title(f"Bracket project · {APP_NAME}")


def test_search_lists_only_matches(page):
    page.goto("/")
    search_box(page).fill("wrench")
    expect(entry_names(page)).to_have_text(["gizmo-wrench.stl"])

    search_box(page).fill("nosuchword")
    expect(page.get_by_text("Nothing found")).to_be_visible()
    expect(entries(page)).to_have_count(0)


def test_starred_file_is_on_the_favourites_page(page):
    open_folder(page, "Workshop", "Starred")
    entry(page, "star-me.stl").get_by_role("button", name="Add to favourites").click()
    expect(entry(page, "star-me.stl").get_by_role("button", name="Remove from favourites")).to_be_visible()

    side_link(page, "Favourites").click()

    expect(heading(page, "Favourites")).to_be_visible()
    expect(entry_names(page)).to_have_text(["star-me.stl"])


def test_moved_file_is_in_the_target_folder(page, library):
    open_folder(page, "Workshop", "Sorting")
    choose_action(page, "move-me.stl", "Move")
    dialog = page.get_by_role("dialog", name=re.compile("move-me.stl"))
    dialog.get_by_label("Move to").select_option(label="Workshop / Archive")
    dialog.get_by_role("button", name="Move", exact=True).click()

    expect(entry(page, "move-me.stl")).to_have_count(0)
    assert not (library / "Workshop/Sorting/move-me.stl").exists()
    assert (library / "Workshop/Archive/move-me.stl").is_file()
    open_folder(page, "Workshop", "Archive")
    expect(entry(page, "move-me.stl")).to_be_visible()


def confirmation(page, title):
    return page.get_by_role("dialog", name=title, exact=True)


def cancel_button(dialog):
    return dialog.get_by_role("button", name="Cancel", exact=True)


def recorded_deletions(page):
    deletions = []
    page.on("request", lambda request: request.method == "DELETE" and deletions.append(request.url))
    return deletions


def api_post(page, path, data):
    response = page.request.post(f"/api/v1{path}", data=data, headers=API_HEADERS)
    assert response.ok, response.text()
    return response.json()


@pytest.fixture
def scrap_library(page, library):
    """Creates libraries that a test may delete from; what is left of them goes away afterwards."""
    created = []

    def create(name, *files):
        made = api_post(page, "/libraries/new", {"name": name})
        created.append(made["id"])
        for file in files:
            upload = page.request.put(f"/api/v1/folders/{made['folder']}/files/{file}", data=TRIANGLE_STL.encode(),
                                      headers={**API_HEADERS, "content-type": "application/octet-stream"})
            assert upload.ok, upload.text()
        return library / name

    yield create
    for library_id in created:
        # A test that deleted its library gets "not found" here, which is fine
        page.request.delete(f"/api/v1/libraries/{library_id}?files=true", headers=API_HEADERS)


def more_button(page, name):
    """The button that opens the menu of an entry, on a tile, a row or in the title of the folder."""
    return page.get_by_role("button", name=f"More actions: {name}", exact=True)


def open_menu(page):
    """The menu is a popover without a role, hence the class."""
    return page.locator(".action-menu:popover-open")


def menu_entry(page, action):
    return open_menu(page).get_by_role("button", name=action, exact=True)


def click_after_guard(button):
    """Clicks like a person who has read it; an earlier click could be half of a double click."""
    expect(button).to_be_visible()
    button.page.wait_for_timeout(DOUBLE_CLICK_GUARD_MS)
    button.click()


def choose_action(page, name, action):
    more_button(page, name).click()
    click_after_guard(menu_entry(page, action))


def choose_in_view(page, file, action):
    """The tile behind the large view has a menu button of the same name."""
    view_more(page, file).click()
    click_after_guard(menu_entry(page, action))


def ask_to_delete_file(page, name):
    choose_action(page, name, "Delete file")
    return confirmation(page, "Delete file?")


def delete_button(dialog):
    return dialog.get_by_role("button", name="Delete file", exact=True)


def theme_colour(page, name):
    return page.evaluate("""name => {
        const probe = document.body.appendChild(document.createElement('i'));
        probe.style.color = `var(${name})`;
        const colour = getComputedStyle(probe).color;
        probe.remove();
        return colour;
    }""", name)


def expect_right_of_cancel(dialog, red):
    cancel = cancel_button(dialog).bounding_box()
    assert red.bounding_box()["x"] >= cancel["x"] + cancel["width"]


def test_delete_asks_in_a_dialog_of_the_app_that_names_the_file(page, scrap_library):
    scrap_library("Scrap ask", "ask.stl")
    open_folder(page, "Scrap ask")

    dialog = ask_to_delete_file(page, "ask.stl")

    expect(dialog).to_contain_text("Permanently delete “ask.stl” from disk?")
    expect(cancel_button(dialog)).to_be_focused()
    expect_right_of_cancel(dialog, delete_button(dialog))
    assert background(delete_button(dialog)) == theme_colour(page, "--bad")


def test_confirmed_delete_removes_the_file(page, scrap_library):
    folder = scrap_library("Scrap confirm", "gone.stl")
    open_folder(page, "Scrap confirm")

    click_after_guard(delete_button(ask_to_delete_file(page, "gone.stl")))

    expect(entry(page, "gone.stl")).to_have_count(0)
    assert not (folder / "gone.stl").exists()


@pytest.mark.parametrize("way", ["button", "escape"])
def test_cancelled_delete_keeps_the_file_and_returns_the_focus(page, scrap_library, way):
    folder = scrap_library(f"Scrap cancel {way}", "keep.stl")
    open_folder(page, f"Scrap cancel {way}")
    deletions = recorded_deletions(page)
    dialog = ask_to_delete_file(page, "keep.stl")

    if way == "button":
        cancel_button(dialog).click()
    else:
        page.keyboard.press("Escape")

    expect(page.locator("dialog")).to_have_count(0)
    expect(more_button(page, "keep.stl")).to_be_focused()
    page.reload()
    expect(entry(page, "keep.stl")).to_be_visible()
    assert not deletions
    assert (folder / "keep.stl").is_file()


def test_click_outside_the_dialog_deletes_nothing_and_leaves_it_open(page, scrap_library):
    scrap_library("Scrap outside", "keep.stl")
    open_folder(page, "Scrap outside")
    deletions = recorded_deletions(page)
    dialog = ask_to_delete_file(page, "keep.stl")

    page.mouse.click(5, 5)
    page.wait_for_timeout(200)

    expect(dialog).to_be_visible()
    assert not deletions


def centre(element):
    box = element.bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def move_under_the_red_button(page, name):
    """Puts the menu entry that asks exactly where the dialog then shows its red button."""
    opener = menu_entry(page, "Delete file")
    ask_to_delete_file(page, name)
    red = delete_button(confirmation(page, "Delete file?"))
    x, y = centre(red)
    page.keyboard.press("Escape")
    expect(page.locator("dialog")).to_have_count(0)
    more_button(page, name).click()
    page.wait_for_timeout(DOUBLE_CLICK_GUARD_MS)
    opener.evaluate("""(element, [x, y]) => Object.assign(element.style, {
        position: 'fixed', zIndex: 1, left: `${x - element.offsetWidth / 2}px`, top: `${y - element.offsetHeight / 2}px`,
        width: `${element.offsetWidth}px`,
    })""", [x, y])
    assert centre(opener) == pytest.approx((x, y), abs=1)
    return x, y


@pytest.mark.parametrize("pointer, gap_ms", [("mouse", 60), ("mouse", 300), ("touch", 150)])
def test_the_second_click_of_a_double_click_deletes_nothing(new_page, signed_in_state, scrap_library, pointer, gap_ms):
    folder = scrap_library(f"Scrap double {pointer} {gap_ms}", "keep.stl")
    page = new_page(storage_state=signed_in_state, has_touch=True)
    open_folder(page, f"Scrap double {pointer} {gap_ms}")
    x, y = move_under_the_red_button(page, "keep.stl")
    deletions = recorded_deletions(page)
    press = page.mouse.click if pointer == "mouse" else page.touchscreen.tap
    dialog = confirmation(page, "Delete file?")

    press(x, y)
    expect(dialog).to_be_visible()
    page.wait_for_timeout(gap_ms)
    assert delete_button(dialog).evaluate("(red, [x, y]) => red.contains(document.elementFromPoint(x, y))", [x, y])
    press(x, y)
    page.wait_for_timeout(200)

    expect(dialog).to_be_visible()
    assert not deletions
    assert (folder / "keep.stl").is_file()


@pytest.mark.parametrize("key", ["Enter", "Space"])
def test_the_keyboard_confirms_at_once(page, scrap_library, key):
    folder = scrap_library(f"Scrap key {key}", "gone.stl")
    open_folder(page, f"Scrap key {key}")

    delete_button(ask_to_delete_file(page, "gone.stl")).press(key)

    expect(entry(page, "gone.stl")).to_have_count(0)
    assert not (folder / "gone.stl").exists()


def ask_to_delete_library(page, name):
    open_folder(page, name)
    choose_action(page, name, "Delete library and files")
    return confirmation(page, "Delete library and files?")


def library_name_field(dialog):
    return dialog.get_by_label("Type the library name to confirm:")


def delete_library_button(dialog):
    return dialog.get_by_role("button", name="Delete library and files")


@pytest.mark.parametrize("typed, accepted", [("", False), ("Scrap typed nam", False), ("scrap typed name", False),
                                             ("Scrap typed name", True), ("  Scrap typed name  ", True)])
def test_deleting_a_library_needs_its_name(page, scrap_library, typed, accepted):
    scrap_library("Scrap typed name", "inside.stl")
    dialog = ask_to_delete_library(page, "Scrap typed name")
    expect(library_name_field(dialog)).to_be_focused()
    expect(dialog).to_contain_text("Permanently delete “Scrap typed name” and all files in it (1) from disk?")

    library_name_field(dialog).fill(typed)

    expect(delete_library_button(dialog)).to_be_enabled(enabled=accepted)


def test_enter_deletes_a_library_only_while_the_name_is_right(page, scrap_library):
    folder = scrap_library("Scrap enter", "inside.stl")
    dialog = ask_to_delete_library(page, "Scrap enter")
    deletions = recorded_deletions(page)
    name_field = library_name_field(dialog)
    # One dialog for all of them: a name that was right before must not leave the button enabled
    for wrong in ["Scrap", ""]:
        name_field.fill("Scrap enter")
        expect(delete_library_button(dialog)).to_be_enabled()

        name_field.fill(wrong)

        expect(delete_library_button(dialog)).to_be_disabled()
        name_field.press("Enter")
        expect(dialog).to_be_visible()
    assert not deletions

    name_field.fill("Scrap enter")
    name_field.press("Enter")

    expect(heading(page, "Libraries")).to_be_visible()
    expect(entry(page, "Scrap enter")).to_have_count(0)
    assert len(deletions) == 1
    assert not folder.exists()


def test_a_library_name_is_shown_as_it_has_to_be_typed(page, scrap_library):
    scrap_library("Scrap two  spaces")
    dialog = ask_to_delete_library(page, "Scrap two  spaces")

    # inner_text, because expect() would fold the two spaces into one
    assert "“Scrap two  spaces”" in dialog.locator("p").inner_text()


def rename_library(page, name, new_name):
    libraries = page.request.get("/api/v1/libraries").json()
    library_id = next(library["id"] for library in libraries if library["name"] == name)
    response = page.request.patch(f"/api/v1/libraries/{library_id}", data={"name": new_name}, headers=API_HEADERS)
    assert response.ok, response.text()


def ask_to_delete_renamed_library(page, scrap_library, name, new_name):
    scrap_library(name)
    open_folder(page, name)
    rename_library(page, name, new_name)
    page.reload()
    choose_action(page, new_name, "Delete library and files")
    return confirmation(page, "Delete library and files?")


def test_an_empty_input_never_confirms_a_library_named_with_spaces(page, scrap_library):
    dialog = ask_to_delete_renamed_library(page, scrap_library, "Scrap spaces", "   ")

    for typed in ["x", "", "   "]:
        library_name_field(dialog).fill(typed)

        expect(delete_library_button(dialog)).to_be_disabled()


def test_spaces_around_a_stored_library_name_need_not_be_typed(page, scrap_library):
    dialog = ask_to_delete_renamed_library(page, scrap_library, "Scrap padded", "  Scrap padded  ")

    library_name_field(dialog).fill("Scrap padded")

    expect(delete_library_button(dialog)).to_be_enabled()


def refuse_deletions(page):
    def refuse(route):
        if route.request.method != "DELETE":
            return route.continue_()
        route.fulfill(status=409, json={"detail": "loeschen_unvollstaendig"})

    page.route(re.compile(r"/api/v1/(files|libraries)/\d+"), refuse)


REFUSED = "Not everything could be deleted. Check the permissions on the server."


def test_refused_file_deletion_shows_the_error_and_keeps_the_file(page, scrap_library):
    scrap_library("Scrap refused file", "stays.stl")
    open_folder(page, "Scrap refused file")
    refuse_deletions(page)

    click_after_guard(delete_button(ask_to_delete_file(page, "stays.stl")))

    expect(page.get_by_text(REFUSED)).to_be_visible()
    expect(entry(page, "stays.stl")).to_be_visible()


def test_refused_library_deletion_shows_the_error_and_keeps_the_library(page, scrap_library):
    scrap_library("Scrap refused library")
    dialog = ask_to_delete_library(page, "Scrap refused library")
    refuse_deletions(page)
    library_name_field(dialog).fill("Scrap refused library")

    click_after_guard(delete_library_button(dialog))

    expect(page.get_by_text(REFUSED)).to_be_visible()
    expect(heading(page, "Scrap refused library")).to_be_visible()


def open_large_view(page, folder, file):
    open_folder(page, folder)
    open_entry(page, file)
    view = page.get_by_role("dialog", name=file, exact=True)
    expect(view).to_be_visible()
    return view


@pytest.mark.parametrize("button, title", [("Delete file", "Delete file?"), ("Move", "Move “first.stl”")])
def test_escape_in_a_dialog_above_the_large_view_closes_only_the_dialog(page, scrap_library, button, title):
    scrap_library(f"Scrap escape {button}", "first.stl", "second.stl")
    view = open_large_view(page, f"Scrap escape {button}", "first.stl")
    dialog = confirmation(page, title)

    def open_dialog():
        choose_in_view(page, "first.stl", button)
        expect(dialog).to_be_visible()
        if button == "Move":
            # The move button of the dialog is disabled until a target is picked
            dialog.get_by_label("Move to").select_option("lib")

    open_dialog()
    elements = dialog.locator("select, input, button")
    count = elements.count()
    assert count >= 2
    cancel_button(dialog).click()

    for index in range(count):
        open_dialog()
        elements.nth(index).focus()
        expect(elements.nth(index)).to_be_focused()

        page.keyboard.press("Escape")

        expect(dialog).to_have_count(0)
        expect(view).to_be_visible()

    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog")).to_have_count(0)


def test_arrow_keys_in_a_dialog_do_not_step_the_large_view(page, scrap_library):
    scrap_library("Scrap arrows", "first.stl", "second.stl")
    view = open_large_view(page, "Scrap arrows", "first.stl")
    choose_in_view(page, "first.stl", "Delete file")
    expect(cancel_button(confirmation(page, "Delete file?"))).to_be_focused()

    page.keyboard.press("ArrowRight")

    expect(view).to_be_visible()


def test_escape_leaves_the_menu_alone_while_a_dialog_is_open(page):
    page.goto("/")
    button = menu_button(page)
    button.click()
    # A dialog that takes no focus, so that nothing but the Escape key could close the menu
    page.evaluate("document.body.appendChild(document.createElement('dialog')).setAttribute('open', '')")

    page.keyboard.press("Escape")

    expect(button).to_have_attribute("aria-expanded", "true")


def test_browser_back_cancels_the_open_confirmation(page, scrap_library):
    folder = scrap_library("Scrap back", "keep.stl")
    open_folder(page, "Scrap back")
    deletions = recorded_deletions(page)
    expect(ask_to_delete_file(page, "keep.stl")).to_be_visible()

    page.go_back()

    expect(heading(page, "Libraries")).to_be_visible()
    expect(page.locator("dialog")).to_have_count(0)
    assert not deletions
    assert (folder / "keep.stl").is_file()


@pytest.mark.parametrize("event", ["hashchange", "popstate"])
def test_each_navigation_event_cancels_the_open_confirmation(page, scrap_library, event):
    scrap_library(f"Scrap {event}", "keep.stl")
    open_folder(page, f"Scrap {event}")
    deletions = recorded_deletions(page)
    expect(ask_to_delete_file(page, "keep.stl")).to_be_visible()

    page.evaluate("name => dispatchEvent(new Event(name))", event)

    expect(page.locator("dialog")).to_have_count(0)
    assert not deletions


def settings_row(page, name):
    return page.locator(".item").filter(has=page.get_by_text(name, exact=True))


def library_row(page, name):
    return page.locator("details.lib").filter(has=page.get_by_text(name, exact=True))


def open_library_row(page, name):
    row = library_row(page, name)
    if row.get_attribute("open") is None:
        row.locator("summary").click()
    return row


def expect_removal_only_after_confirming(page, row, button, title, question):
    deletions = recorded_deletions(page)
    row().get_by_role("button", name=button, exact=True).click()
    dialog = confirmation(page, title)
    expect(dialog).to_contain_text(question)
    cancel_button(dialog).click()
    expect(dialog).to_have_count(0)
    assert not deletions

    row().get_by_role("button", name=button, exact=True).click()
    with page.expect_response(lambda r: r.request.method == "DELETE" and r.ok):
        click_after_guard(dialog.get_by_role("button", name=button, exact=True))

    expect(dialog).to_have_count(0)


def test_revoking_a_token_asks_in_the_dialog(page):
    api_post(page, "/tokens", {"name": "Old phone", "scope": "lesen", "days": None})
    page.goto("/#/einstellungen/api")

    expect_removal_only_after_confirming(page, lambda: settings_row(page, "Old phone"), "Revoke", "Revoke token?",
                                         "Revoke token “Old phone”?")

    expect(settings_row(page, "Old phone")).to_have_count(0)


def test_removing_a_user_asks_in_the_dialog(page):
    api_post(page, "/users", {"name": "Guest", "password": "throwaway-guest-password", "role": "leser"})
    page.goto("/#/einstellungen/benutzer")

    expect_removal_only_after_confirming(page, lambda: settings_row(page, "Guest"), "Remove", "Remove user?",
                                         "Permanently remove user “Guest”")

    expect(settings_row(page, "Guest")).to_have_count(0)


def test_removing_a_library_asks_in_the_dialog_and_keeps_the_files(page, scrap_library):
    folder = scrap_library("Scrap remove", "stays.stl")
    page.goto("/#/einstellungen/bibliotheken")

    expect_removal_only_after_confirming(page, lambda: open_library_row(page, "Scrap remove"), "Remove",
                                         "Remove library?", "Remove library “Scrap remove” from STL-Copilot?")

    expect(library_row(page, "Scrap remove")).to_have_count(0)
    assert (folder / "stays.stl").is_file()


def test_only_the_unsaved_description_uses_the_dialogs_of_the_browser():
    script = (APP_DIR / "app/static/app.js").read_text()

    assert re.findall(r"\bconfirm\(([^)]*\))", script) == ["t('unsaved')"] * 2
    assert not re.search(r"\bprompt\(", script)


def expect_dialog_fits(page):
    dialog = page.locator("dialog[open]")
    assert dialog.evaluate("element => element.scrollWidth - element.clientWidth") <= 0
    box = dialog.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= NARROW_PHONE["width"]
    # The buttons by their place, so that this works in both languages
    cancel, red = [button.bounding_box() for button in dialog.locator("button").all()]
    assert red["x"] >= cancel["x"] + cancel["width"]
    assert red["x"] + red["width"] <= box["x"] + box["width"]


@pytest.mark.parametrize("language", ["de", "en"])
def test_dialogs_fit_a_narrow_phone(new_page, signed_in_state, scrap_library, language):
    long_file = "a" * 116 + ".stl"
    long_library = f"Scrap narrow {language} " + "b" * 60
    scrap_library(long_library, long_file)
    page = new_page(storage_state=signed_in_state, viewport=NARROW_PHONE)
    page.request.patch("/api/v1/me/prefs", data={"lang": language}, headers=API_HEADERS)
    try:
        page.goto("/")
        page.locator(".card-link", has_text=long_library).click()
        page.locator("main .head .title .icon-btn").last.click()
        click_after_guard(open_menu(page).get_by_role("button").last)
        expect(page.locator("dialog[open]")).to_be_visible()
        expect_dialog_fits(page)
        page.locator("dialog[open] button").first.click()

        page.locator(".card-tools .icon-btn").last.click()
        click_after_guard(open_menu(page).get_by_role("button").last)
        expect(page.locator("dialog[open]")).to_contain_text(long_file)
        expect_dialog_fits(page)
    finally:
        page.request.patch("/api/v1/me/prefs", data={"lang": "auto"}, headers=API_HEADERS)


def test_phone_tree_opens_and_closes_with_its_button(new_page, signed_in_state):
    page = new_page(storage_state=signed_in_state, viewport=PHONE)
    page.goto("/")
    button = page.get_by_role("button", name="Libraries", exact=True)
    tree = page.get_by_role("navigation", name="Libraries")
    expect(tree).to_be_hidden()

    button.click()
    expect(tree).to_be_visible()

    # The open tree covers the button for the pointer, so it is closed from the keyboard
    button.press("Enter")
    expect(tree).to_be_hidden()


def expect_no_sideways_scroll(page):
    """The large view and the dialogs lie above the page, so each is measured on its own."""
    for area in [page.locator("html"), *page.get_by_role("dialog").all()]:
        overflow = area.evaluate("element => element.scrollWidth - element.clientWidth")
        assert overflow <= 0, f"{page.url} scrolls sideways by {overflow}px"


def test_no_page_scrolls_sideways_on_a_phone(new_page, signed_in_state):
    page = new_page(viewport=PHONE)
    page.goto("/")
    expect(page.get_by_role("button", name="Sign in")).to_be_visible()
    expect_no_sideways_scroll(page)
    page.context.add_cookies(signed_in_state["cookies"])
    reset_preferences(page)
    page.reload()

    expect(heading(page, "Libraries")).to_be_visible()
    expect_no_sideways_scroll(page)
    open_folder(page, "Workshop")
    expect_no_sideways_scroll(page)
    open_folder(page, "Workshop", "Bracket project")
    for view in ["List", "List with details", "Tiles"]:
        page.get_by_role("button", name=view, exact=True).click()
        expect_view(page, view)
        expect_no_sideways_scroll(page)

    open_entry(page, "alpha.stl")
    expect(page.get_by_role("dialog", name="alpha.stl")).to_be_visible()
    expect_no_sideways_scroll(page)
    page.keyboard.press("Escape")

    choose_action(page, "alpha.stl", "Move")
    expect(page.get_by_role("dialog", name=re.compile("alpha.stl"))).to_be_visible()
    expect_no_sideways_scroll(page)
    page.get_by_role("button", name="Cancel").click()

    search_box(page).fill("wrench")
    expect(entry_names(page)).to_have_text(["gizmo-wrench.stl"])
    expect_no_sideways_scroll(page)
    search_box(page).fill("nosuchword")
    expect(page.get_by_text("Nothing found")).to_be_visible()
    expect_no_sideways_scroll(page)
    page.goto("/#/liste?favorites=1")
    expect(heading(page, "Favourites")).to_be_visible()
    expect_no_sideways_scroll(page)


def menu_button(page):
    return page.get_by_role("button", name="Menu", exact=True)


def tree_button(page):
    return page.get_by_role("button", name="Libraries", exact=True)


def tree_link(page, name):
    """A folder in the tree of the side bar; its accessible name also holds the number of models."""
    return page.locator(".tree .node a").filter(has=page.get_by_text(name, exact=True))


def load_bar(page):
    """The bar is decoration without a role, hence the class."""
    return page.locator(".loadbar")


def hold_folder_requests(page):
    """Keeps the folder requests waiting; the test answers them when it wants to."""
    held = []
    page.route(FOLDER_REQUEST, held.append)
    return held


def wait_for_requests(page, held, count):
    for _ in range(100):
        if len(held) >= count:
            return
        page.wait_for_timeout(50)
    pytest.fail(f"{len(held)} folder requests arrived, expected {count}")


def test_phone_menu_is_named_and_closes_with_escape(new_page, signed_in_state):
    page = new_page(storage_state=signed_in_state, viewport=PHONE)
    page.goto("/")
    button = menu_button(page)
    help_link = page.get_by_role("link", name="Help")
    expect(button).to_have_attribute("aria-expanded", "false")

    button.click()
    expect(button).to_have_attribute("aria-expanded", "true")
    expect(page.locator(f"#{button.get_attribute('aria-controls')}")).to_be_visible()
    page.keyboard.press("Tab")
    page.keyboard.press("Tab")
    expect(button).to_have_attribute("aria-expanded", "true")

    page.keyboard.press("Escape")
    expect(button).to_have_attribute("aria-expanded", "false")
    expect(help_link).to_be_hidden()
    expect(button).to_be_focused()


def test_menu_closes_when_the_focus_leaves_it(page):
    page.goto("/")
    button = menu_button(page)
    button.click()
    expect(button).to_have_attribute("aria-expanded", "true")

    page.keyboard.press("Shift+Tab")

    expect(button).to_have_attribute("aria-expanded", "false")
    expect(page.get_by_role("link", name="Help")).to_be_hidden()


def test_menu_reports_that_a_click_elsewhere_closed_it(page):
    page.goto("/")
    button = menu_button(page)
    button.click()

    page.get_by_role("main").click()

    expect(button).to_have_attribute("aria-expanded", "false")


def test_slash_puts_the_focus_into_the_search_field(page):
    open_folder(page, "Workshop")
    expect(search_box(page)).to_have_attribute("aria-keyshortcuts", "/")

    page.keyboard.press("/")

    expect(search_box(page)).to_be_focused()
    expect(search_box(page)).to_have_value("")


def test_slash_is_typed_in_the_description_editor(page):
    open_folder(page, "Workshop", "Cable clips")
    page.get_by_role("button", name="Add a description").click()
    editor = page.get_by_role("textbox", name="Description")

    editor.press("/")

    expect(editor).to_be_focused()
    expect(editor).to_have_value(re.compile("/"))


def test_slash_stays_in_an_open_dialog(page):
    open_folder(page, "Workshop", "Cable clips")
    choose_action(page, "clip_8mm.stl", "Move")
    dialog = page.get_by_role("dialog")
    name = dialog.get_by_role("textbox")
    name.press("/")
    expect(name).to_have_value("/")

    dialog.get_by_role("button", name="Cancel").focus()
    # A modal dialog keeps the focus anyway, so see that the app leaves the key alone too
    page.evaluate("addEventListener('keydown', event => { window.keyWasTaken = event.defaultPrevented; })")
    page.keyboard.press("/")

    assert page.evaluate("window.keyWasTaken") is False
    expect(dialog.get_by_role("button", name="Cancel")).to_be_focused()


def test_slash_does_nothing_in_the_large_view(page):
    open_folder(page, "Workshop", "Cable clips")
    open_entry(page, "clip_8mm.stl")
    view = page.get_by_role("dialog", name="clip_8mm.stl")
    expect(view).to_be_focused()

    page.keyboard.press("/")

    expect(view).to_be_focused()


def test_tab_title_names_the_folder_and_the_open_file(page):
    page.goto("/")
    expect(heading(page, "Libraries")).to_be_visible()
    expect(page).to_have_title(APP_NAME)

    open_folder(page, "Workshop", "Cable clips")
    expect(page).to_have_title(f"Cable clips · {APP_NAME}")
    open_entry(page, "clip_8mm.stl")
    expect(page).to_have_title(f"clip_8mm.stl · {APP_NAME}")
    page.keyboard.press("ArrowLeft")
    expect(page).to_have_title(f"clip_6mm.stl · {APP_NAME}")
    page.keyboard.press("Escape")
    expect(page).to_have_title(f"Cable clips · {APP_NAME}")

    side_link(page, "Overview").click()
    expect(page).to_have_title(APP_NAME)


def test_page_that_arrives_behind_the_large_view_keeps_the_file_title(page):
    open_folder(page, "Workshop", "Cable clips")
    held = hold_folder_requests(page)
    page.get_by_role("navigation", name="Folder").get_by_role("link", name="Workshop").click()
    wait_for_requests(page, held, 1)
    open_entry(page, "clip_8mm.stl")

    held[0].continue_()

    expect(page.locator("main h1")).to_have_text("Workshop")
    expect(page).to_have_title(f"clip_8mm.stl · {APP_NAME}")
    page.keyboard.press("Escape")
    expect(page).to_have_title(f"Workshop · {APP_NAME}")


def test_tab_title_is_the_app_name_after_the_session_expired(page):
    open_folder(page, "Workshop", "Cable clips")
    expect(page).to_have_title(f"Cable clips · {APP_NAME}")
    page.context.clear_cookies()

    side_link(page, "Favourites").click()

    expect(page.get_by_role("button", name="Sign in")).to_be_visible()
    expect(page).to_have_title(APP_NAME)


def test_page_that_arrives_after_the_session_expired_leaves_the_title_alone(page):
    open_folder(page, "Workshop", "Cable clips")
    held = hold_folder_requests(page)
    page.get_by_role("navigation", name="Folder").get_by_role("link", name="Workshop").click()
    wait_for_requests(page, held, 1)
    answer = held[0].fetch()
    page.context.clear_cookies()
    entry(page, "clip_8mm.stl").get_by_role("button", name="Add to favourites").click()
    expect(page.get_by_role("button", name="Sign in")).to_be_visible()

    with page.expect_response(FOLDER_REQUEST):
        held[0].fulfill(response=answer)
    page.wait_for_timeout(200)

    expect(page).to_have_title(APP_NAME)


def pause_clock(page):
    """Stops the page's timers, so that only run_for moves them; pausing needs a time still to come."""
    page.clock.pause_at(page.evaluate("Date.now()") / 1000 + 1)


def test_slow_page_shows_the_loading_bar_until_it_arrives(page):
    page.clock.install()
    page.goto("/")
    expect(heading(page, "Libraries")).to_be_visible()
    held = hold_folder_requests(page)
    pause_clock(page)

    open_entry(page, "Workshop")

    wait_for_requests(page, held, 1)
    main = page.get_by_role("main")
    expect(main).to_have_attribute("aria-busy", "true")
    page.clock.run_for(LOADING_BAR_DELAY_MS - 1)
    expect(load_bar(page)).to_be_hidden()
    page.clock.run_for(1)
    expect(load_bar(page)).to_be_visible()
    bar, content = load_bar(page).bounding_box(), page.locator(".content").bounding_box()
    assert (bar["height"], bar["y"], bar["width"]) == (2, content["y"], content["width"])
    expect(heading(page, "Libraries")).to_be_visible()
    held[0].continue_()
    expect(heading(page, "Workshop")).to_be_visible()
    expect(main).not_to_have_attribute("aria-busy", "true")
    expect(load_bar(page)).to_be_hidden()


def test_quick_page_never_shows_the_loading_bar(page):
    page.goto("/")
    expect(heading(page, "Libraries")).to_be_visible()
    load_bar(page).evaluate("""bar => new MutationObserver(() => { if (!bar.hidden) window.barWasShown = true; })
        .observe(bar, { attributes: true })""")

    open_entry(page, "Workshop")

    expect(heading(page, "Workshop")).to_be_visible()
    page.wait_for_timeout(400)
    assert not page.evaluate("window.barWasShown")


@pytest.mark.parametrize("motion, moves", [("no-preference", True), ("reduce", False)])
def test_loading_bar_stands_still_with_reduced_motion(new_page, signed_in_state, motion, moves):
    page = new_page(storage_state=signed_in_state, reduced_motion=motion)
    page.goto("/")
    expect(heading(page, "Libraries")).to_be_visible()
    hold_folder_requests(page)
    open_entry(page, "Workshop")
    expect(load_bar(page)).to_be_visible()

    animation = load_bar(page).evaluate("bar => getComputedStyle(bar, '::before').animationName")

    assert (animation != "none") == moves


def test_last_of_two_quick_clicks_wins(page):
    page.goto("/")
    expect(heading(page, "Libraries")).to_be_visible()
    held = hold_folder_requests(page)
    open_entry(page, "Workshop")
    open_entry(page, "Garage")
    wait_for_requests(page, held, 2)

    with page.expect_response(FOLDER_REQUEST):
        held[0].continue_()
    page.wait_for_timeout(200)
    expect(page.get_by_role("main")).to_have_attribute("aria-busy", "true")
    expect(heading(page, "Libraries")).to_be_visible()
    held[1].continue_()

    expect(heading(page, "Garage")).to_be_visible()
    expect(page.get_by_role("main")).not_to_have_attribute("aria-busy", "true")
    expect(load_bar(page)).to_be_hidden()


def fail_next_folder_request(page):
    page.route(FOLDER_REQUEST, lambda request: request.abort(), times=1)


def failure_message(page):
    return page.get_by_role("main").get_by_text("The server is not responding.")


def test_failed_page_can_be_tried_again(page):
    open_folder(page, "Workshop")
    fail_next_folder_request(page)

    open_entry(page, "Cable clips")

    expect(failure_message(page)).to_be_visible()
    expect(page.get_by_role("main")).not_to_have_attribute("aria-busy", "true")
    expect(load_bar(page)).to_be_hidden()
    expect(page).to_have_title(APP_NAME)
    expect(page.get_by_role("main").get_by_role("link", name="Go to overview")).to_be_visible()
    retry = page.get_by_role("button", name="Try again")
    expect(retry).not_to_be_focused()

    retry.click()

    expect(heading(page, "Cable clips")).to_be_visible()


def test_failed_page_leads_back_to_the_overview(page):
    open_folder(page, "Workshop")
    fail_next_folder_request(page)
    open_entry(page, "Cable clips")

    page.get_by_role("link", name="Go to overview").click()

    expect(heading(page, "Libraries")).to_be_visible()


def current_links(page):
    return page.locator("[aria-current=page]")


def background(locator):
    return locator.evaluate("element => getComputedStyle(element).backgroundColor")


def test_projects_list_marks_the_side_link_and_the_filter(page):
    page.goto("/#/liste?projects=1")
    side = side_link(page, "Projects")
    chip = page.get_by_role("group", name="Filters").get_by_role("link", name="Projects")

    expect(side).to_have_attribute("aria-current", "page")
    expect(chip).to_have_attribute("aria-current", "true")
    expect(current_links(page)).to_have_count(1)
    assert background(side) != background(side_link(page, "Favourites"))


@pytest.mark.parametrize("address, name", [("/", "Overview"), ("/#/", "Overview"), ("/#/liste?favorites=1", "Favourites")])
def test_side_bar_marks_the_current_page(page, address, name):
    page.goto(address)

    expect(side_link(page, name)).to_have_attribute("aria-current", "page")
    expect(page.get_by_role("navigation", name="Libraries").locator("[aria-current]")).to_have_count(1)


def test_tree_branch_opened_later_marks_the_current_folder(page):
    open_folder(page, "Workshop", "Cable clips")

    page.get_by_role("button", name="Workshop", exact=True).click()

    expect(tree_link(page, "Cable clips")).to_have_attribute("aria-current", "page")
    expect(current_links(page)).to_have_count(1)
    tree_link(page, "Workshop").click()
    expect(tree_link(page, "Workshop")).to_have_attribute("aria-current", "page")
    expect(tree_link(page, "Cable clips")).not_to_have_attribute("aria-current", "page")


def test_skip_link_moves_the_focus_to_the_content(page):
    open_folder(page, "Workshop")
    page.reload()
    expect(heading(page, "Workshop")).to_be_visible()
    skip = page.get_by_role("button", name="Skip to content")
    address = page.url
    expect(skip).not_to_be_in_viewport()

    page.keyboard.press("Tab")
    expect(skip).to_be_focused()
    expect(skip).to_be_in_viewport()
    page.keyboard.press("Enter")

    expect(page.get_by_role("main")).to_be_focused()
    assert page.url == address


def test_phone_tree_takes_the_focus_and_escape_gives_it_back(new_page, signed_in_state):
    page = new_page(storage_state=signed_in_state, viewport=PHONE)
    page.goto("/")
    button = tree_button(page)
    expect(button).to_have_attribute("aria-expanded", "false")
    expect(button).to_have_attribute("aria-controls", "side")

    button.press("Enter")
    expect(button).to_have_attribute("aria-expanded", "true")
    expect(side_link(page, "Overview")).to_be_focused()
    page.keyboard.press("Escape")

    expect(page.get_by_role("navigation", name="Libraries")).to_be_hidden()
    expect(button).to_have_attribute("aria-expanded", "false")
    expect(button).to_be_focused()


@pytest.mark.parametrize("close", ["shade", "link"])
def test_phone_tree_reports_that_it_closed(new_page, signed_in_state, close):
    page = new_page(storage_state=signed_in_state, viewport=PHONE)
    page.goto("/")
    tree_button(page).click()

    if close == "shade":
        # The tree covers the left part of the shade
        page.locator(".shade").click(position={"x": PHONE["width"] - 10, "y": PHONE["height"] // 2})
    else:
        side_link(page, "Favourites").click()

    expect(page.get_by_role("navigation", name="Libraries")).to_be_hidden()
    expect(tree_button(page)).to_have_attribute("aria-expanded", "false")


VIEWS = ["Tiles", "List with details", "List"]


@pytest.fixture
def sized_page(new_page, signed_in_state):
    """A signed-in page with its own viewport or touch screen."""
    def open_page(**options):
        page = new_page(storage_state=signed_in_state, **options)
        reset_preferences(page)
        return page

    return open_page
DESKTOP = {"width": 1280, "height": 720}
# A finger needs this much, from the requirement
TOUCH_TARGET_PX = 44
NARROW_TILE_TARGET_PX = 30


def show_view(page, view):
    page.get_by_role("button", name=view, exact=True).click()
    expect(page.get_by_role("button", name=view, exact=True)).to_have_attribute("aria-pressed", "true")


def tools_of(page, name):
    """The buttons of one file or folder; the three views name their container differently."""
    return page.locator(".card-tools, .row-tools, td.tools").filter(has=more_button(page, name))


@pytest.mark.parametrize("view", VIEWS)
def test_a_file_has_four_buttons_and_the_rest_is_in_its_menu(page, view):
    open_folder(page, "Workshop", "Bracket project")
    show_view(page, view)

    tools = tools_of(page, "alpha.stl")
    expect(tools.locator(".icon-btn")).to_have_count(4)
    expect(tools.get_by_role("button", name="Add to favourites")).to_be_visible()
    expect(tools.get_by_role("button", name="Open in Bambu Studio")).to_be_visible()
    expect(tools.get_by_role("link", name="Download")).to_be_visible()
    more_button(page, "alpha.stl").click()
    expect(open_menu(page).get_by_role("button")).to_have_text(["Move", "Delete file"])
    assert open_menu(page).locator(".icon").count() == 2
    assert menu_entry(page, "Delete file").evaluate("e => getComputedStyle(e).color") == theme_colour(page, "--bad")


@pytest.mark.parametrize("view", VIEWS)
def test_the_menu_of_a_folder_only_moves(page, view):
    open_folder(page, "Workshop")
    show_view(page, view)

    more_button(page, "Cable clips").click()

    expect(open_menu(page).get_by_role("button")).to_have_text(["Move"])


@pytest.mark.parametrize("folders, actions", [(["Workshop"], ["Move", "Delete library and files"]),
                                              (["Workshop", "Cable clips"], ["Move"])])
def test_the_menu_in_the_title_of_a_folder(page, folders, actions):
    open_folder(page, *folders)
    title = page.locator("main .head .title")
    expect(title.locator(".icon-btn")).to_have_count(2)

    title.get_by_role("button", name=f"More actions: {folders[-1]}").click()

    expect(open_menu(page).get_by_role("button")).to_have_text(actions)


@pytest.fixture
def visitor_of(page, new_page):
    """Opens the overview for a new account with the given role; the accounts go away afterwards."""
    names = []

    def open_as(role):
        account = {"name": f"Visitor {role}", "password": "throwaway-guest-password"}
        api_post(page, "/users", {**account, "role": role})
        names.append(account["name"])
        visitor = new_page()
        api_post(visitor, "/login", account)
        api_post(visitor, "/me/password", {"old": account["password"], "new": "another-throwaway-password"})
        visitor.request.patch("/api/v1/me/prefs", data=START_PREFS, headers=API_HEADERS)
        visitor.goto("/")
        return visitor

    yield open_as
    for user in page.request.get("/api/v1/users").json():
        if user["name"] in names:
            page.request.delete(f"/api/v1/users/{user['id']}", headers=API_HEADERS)


@pytest.mark.parametrize("role", ["leser", "bearbeiter"])
def test_others_than_administrators_have_no_menu(visitor_of, role):
    visitor = visitor_of(role)
    for view in VIEWS:
        open_folder(visitor, "Workshop", "Bracket project")
        show_view(visitor, view)
        expect(visitor.get_by_role("button", name="Add to favourites").first).to_be_visible()
        expect(visitor.locator(".action-menu")).to_have_count(0)
        expect(visitor.get_by_role("button", name=re.compile("More actions|Move|Delete"))).to_have_count(0)


def expect_inside_window(page, box):
    window = page.viewport_size
    assert box["x"] >= 0 and box["y"] >= 0
    assert box["x"] + box["width"] <= window["width"] and box["y"] + box["height"] <= window["height"]


def wait_two_frames(page):
    page.evaluate("new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")


def resize_window(page, width, height):
    """Waits until the page has had its resize event, which comes a frame later."""
    page.set_viewport_size({"width": width, "height": height})
    wait_two_frames(page)


def placed_menu_box(page):
    """The menu is on the page, still unseen, a moment before it is moved to its button."""
    expect(open_menu(page)).to_be_visible()
    wait_two_frames(page)
    return open_menu(page).bounding_box()


@pytest.mark.parametrize("width", [900, 390])
def test_the_menu_of_the_last_tile_opens_above_at_the_bottom_of_the_window(sized_page, width):
    page = sized_page(viewport={"width": width, "height": 900})
    open_folder(page, "Workshop", "Bracket project")
    button = more_button(page, "charlie.stl")
    bottom = button.bounding_box()["y"] + button.bounding_box()["height"]
    resize_window(page, width, int(bottom) + 2)

    button.click()

    menu = placed_menu_box(page)
    expect_inside_window(page, menu)
    assert menu["y"] + menu["height"] <= button.bounding_box()["y"]


def test_the_menu_of_the_bottom_right_tile_is_completely_visible(sized_page):
    width_of_three_tiles_in_a_row = 1100
    page = sized_page(viewport={"width": width_of_three_tiles_in_a_row, "height": 900})
    open_folder(page, "Workshop", "Bracket project")
    button = more_button(page, "charlie.stl")
    box = button.bounding_box()
    for name in ["alpha.stl", "bravo.stl"]:
        other = more_button(page, name).bounding_box()
        assert other["x"] < box["x"] and other["y"] == box["y"], "charlie.stl has to be the rightmost tile"
    resize_window(page, width_of_three_tiles_in_a_row, int(box["y"] + box["height"]) + 2)

    button.click()

    expect_inside_window(page, placed_menu_box(page))


def test_the_menu_opens_below_its_button_when_there_is_room(page):
    page.set_viewport_size({"width": 1280, "height": 1000})
    open_folder(page, "Workshop", "Bracket project")
    button = more_button(page, "alpha.stl")

    button.click()

    assert placed_menu_box(page)["y"] >= button.bounding_box()["y"] + button.bounding_box()["height"]


def test_opening_the_menu_focuses_its_first_entry_and_escape_returns(page):
    open_folder(page, "Workshop", "Bracket project")
    button = more_button(page, "alpha.stl")
    expect(button).to_have_attribute("aria-expanded", "false")

    button.press("Enter")
    expect(button).to_have_attribute("aria-expanded", "true")
    expect(menu_entry(page, "Move")).to_be_focused()
    page.keyboard.press("Tab")
    expect(menu_entry(page, "Delete file")).to_be_focused()
    page.keyboard.press("Escape")

    expect(open_menu(page)).to_have_count(0)
    expect(button).to_be_focused()
    expect(button).to_have_attribute("aria-expanded", "false")


def test_escape_returns_to_the_button_after_tabbing_out_of_the_menu(page):
    open_folder(page, "Workshop", "Bracket project")
    button = more_button(page, "alpha.stl")
    button.press("Enter")
    page.keyboard.press("Tab")
    page.keyboard.press("Tab")

    page.keyboard.press("Escape")

    expect(open_menu(page)).to_have_count(0)
    expect(button).to_be_focused()


def test_escape_in_the_menu_leaves_the_tree_open(sized_page):
    page = sized_page(viewport=PHONE)
    open_folder(page, "Workshop", "Bracket project")
    tree_button(page).click()
    # The shade covers the page for the pointer, so the menu is opened from the keyboard
    more_button(page, "alpha.stl").press("Enter")
    expect(open_menu(page)).to_be_visible()

    page.keyboard.press("Escape")

    expect(open_menu(page)).to_have_count(0)
    expect(tree_button(page)).to_have_attribute("aria-expanded", "true")


def test_a_click_outside_closes_the_menu(page):
    open_folder(page, "Workshop", "Bracket project")
    more_button(page, "alpha.stl").click()
    expect(open_menu(page)).to_be_visible()

    page.get_by_role("main").get_by_role("heading", level=1).click()

    expect(open_menu(page)).to_have_count(0)
    expect(more_button(page, "alpha.stl")).to_have_attribute("aria-expanded", "false")


def test_a_second_menu_closes_the_first(page):
    open_folder(page, "Workshop", "Bracket project")
    more_button(page, "alpha.stl").click()
    expect(open_menu(page)).to_be_visible()

    more_button(page, "bravo.stl").click()

    expect(more_button(page, "bravo.stl")).to_have_attribute("aria-expanded", "true")
    expect(more_button(page, "alpha.stl")).to_have_attribute("aria-expanded", "false")
    expect(open_menu(page)).to_have_count(1)


@pytest.mark.parametrize("view", VIEWS)
@pytest.mark.parametrize("action, title", [("Move", "Move “bravo.stl”"), ("Delete file", "Delete file?")])
def test_choosing_opens_the_dialog_for_this_entry_and_cancel_returns_to_the_button(page, view, action, title):
    open_folder(page, "Workshop", "Bracket project")
    show_view(page, view)

    for cancel in [lambda: cancel_button(dialog).click(), lambda: page.keyboard.press("Escape")]:
        choose_action(page, "bravo.stl", action)
        dialog = confirmation(page, title)
        expect(dialog).to_contain_text("bravo.stl")
        expect(open_menu(page)).to_have_count(0)
        expect(page.locator(".viewer")).to_have_count(0)

        cancel()

        expect(page.locator("dialog")).to_have_count(0)
        expect(more_button(page, "bravo.stl")).to_be_focused()


@pytest.mark.parametrize("pointer", ["mouse", "touch"])
def test_a_double_click_chooses_nothing_in_a_menu_under_the_pointer(sized_page, pointer):
    page = sized_page(has_touch=True, viewport=DESKTOP)
    open_folder(page, "Workshop", "Bracket project")
    button = more_button(page, "alpha.stl")
    # So low a window that the menu fits neither below nor above, so it covers its own button
    button.evaluate("b => Object.assign(b.style, { position: 'fixed', zIndex: 1, left: '600px', top: '40px' })")
    resize_window(page, DESKTOP["width"], 100)
    x, y = centre(button)
    press = page.mouse.click if pointer == "mouse" else page.touchscreen.tap

    press(x, y)
    expect(open_menu(page)).to_be_visible()
    page.wait_for_timeout(100)
    assert open_menu(page).evaluate("(menu, [x, y]) => !!document.elementFromPoint(x, y).closest('button')"
                                    " && menu.contains(document.elementFromPoint(x, y))", [x, y])
    press(x, y)
    page.wait_for_timeout(200)

    expect(page.locator("dialog")).to_have_count(0)
    expect(open_menu(page)).to_be_visible()


def test_the_menu_closes_when_the_page_scrolls(sized_page):
    page = sized_page(viewport={"width": 900, "height": 400})
    open_folder(page, "Workshop", "Bracket project")
    more_button(page, "alpha.stl").click()
    expect(open_menu(page)).to_be_visible()

    page.mouse.wheel(0, 100)

    expect(open_menu(page)).to_have_count(0)


def test_a_late_scroll_event_leaves_the_menu_open(page):
    open_folder(page, "Workshop", "Bracket project")
    more_button(page, "alpha.stl").click()
    expect(open_menu(page)).to_be_visible()

    # As for a scroll that ended before the click: the event arrives, but the button stays where it is
    page.evaluate("document.dispatchEvent(new Event('scroll'))")

    expect(open_menu(page)).to_be_visible()


def test_the_menu_closes_when_a_container_around_its_button_scrolls(page):
    open_folder(page, "Workshop", "Bracket project")
    show_view(page, "List")
    more_button(page, "alpha.stl").click()
    expect(open_menu(page)).to_be_visible()

    # Makes the table wider than its frame, so that the frame scrolls and the page does not
    page.locator(".table-wrap").evaluate("frame => { frame.firstChild.style.width = '200%'; frame.scrollLeft = 50; }")

    expect(open_menu(page)).to_have_count(0)


def test_the_open_menu_stays_inside_a_window_that_gets_smaller(page):
    open_folder(page, "Workshop", "Bracket project")
    button = more_button(page, "charlie.stl")
    button.click()
    expect(open_menu(page)).to_be_visible()
    bottom = button.bounding_box()["y"] + button.bounding_box()["height"]

    resize_window(page, 900, int(bottom) + 2)

    expect(open_menu(page)).to_be_visible()
    expect_inside_window(page, open_menu(page).bounding_box())


def touch_page(sized_page, width):
    """A touch screen with the user agent of a desktop, so that files also have the slicer button."""
    page = sized_page(viewport={"width": width, "height": 844}, has_touch=True)
    open_folder(page, "Workshop", "Bracket project")
    assert page.evaluate("matchMedia('(pointer: coarse)').matches")
    return page


def heights_below_a_finger(locator):
    return locator.evaluate_all("""(elements, least) => elements.filter(e => e.checkVisibility({ visibilityProperty: true }))
        .map(e => [e.getAttribute('aria-label') || e.textContent, e.getBoundingClientRect().height])
        .filter(([, height]) => height < least)""", TOUCH_TARGET_PX)


BUTTONS = "button, a.btn, a.icon-btn"


@pytest.mark.parametrize("view", VIEWS)
def test_on_a_touch_screen_every_button_is_high_enough(sized_page, view):
    page = touch_page(sized_page, PHONE["width"])
    show_view(page, view)
    expect(more_button(page, "alpha.stl")).to_be_visible()

    assert heights_below_a_finger(page.locator(BUTTONS)) == []
    more_button(page, "alpha.stl").click()
    assert heights_below_a_finger(open_menu(page).get_by_role("button")) == []
    page.keyboard.press("Escape")
    menu_button(page).click()
    assert heights_below_a_finger(page.locator("#account-menu > a, #account-menu > button")) == []
    page.keyboard.press("Escape")
    tree_button(page).click()
    page.get_by_role("button", name="Workshop", exact=True).click()
    expect(tree_link(page, "Cable clips")).to_be_visible()
    assert heights_below_a_finger(page.locator("#side a, #side button")) == []


@pytest.mark.parametrize("width", [PHONE["width"], NARROW_PHONE["width"]])
def test_no_tile_overflows_on_a_touch_screen(sized_page, width):
    page = touch_page(sized_page, width)
    expect(tools_of(page, "alpha.stl").locator(".icon-btn")).to_have_count(4)

    for card in page.locator("article.card").all():
        frame = card.bounding_box()
        for button in card.locator(".card-tools .icon-btn").all():
            box = button.bounding_box()
            assert box["x"] >= frame["x"] and box["x"] + box["width"] <= frame["x"] + frame["width"], box
            assert box["height"] >= TOUCH_TARGET_PX
            assert box["width"] >= NARROW_TILE_TARGET_PX, box
    expect_no_sideways_scroll(page)


def widths_below_a_finger(locator):
    return locator.evaluate_all("""(elements, least) => elements.filter(e => e.checkVisibility({ visibilityProperty: true }))
        .map(e => [e.getAttribute('aria-label') || e.textContent, e.getBoundingClientRect().width])
        .filter(([, width]) => width < least)""", TOUCH_TARGET_PX)


@pytest.mark.parametrize("view", VIEWS)
def test_on_a_touch_screen_icon_buttons_outside_tiles_are_wide_enough(sized_page, view):
    page = touch_page(sized_page, PHONE["width"])
    show_view(page, view)
    expect(more_button(page, "alpha.stl")).to_be_visible()

    assert widths_below_a_finger(page.locator(".icon-btn:not(.card-tools *)")) == []


def test_on_a_touch_screen_a_tile_with_room_has_wide_buttons(sized_page):
    page = touch_page(sized_page, 900)
    buttons = tools_of(page, "alpha.stl").locator(".icon-btn")
    expect(buttons).to_have_count(4)

    assert widths_below_a_finger(buttons) == []


def test_the_loading_bar_of_a_touch_screen_is_below_the_top_bar(sized_page):
    for width in [PHONE["width"], DESKTOP["width"]]:
        page = sized_page(viewport={"width": width, "height": 844}, has_touch=True)
        page.goto("/")
        expect(heading(page, "Libraries")).to_be_visible()
        bar = page.locator("header.bar").bounding_box()["height"]
        assert bar == float(load_bar(page).evaluate("e => parseFloat(getComputedStyle(e).top)"))


def size_of(locator):
    box = locator.bounding_box()
    return box["width"], box["height"]


def test_with_a_mouse_the_sizes_stay(page):
    open_folder(page, "Workshop", "Bracket project")

    for button in tools_of(page, "alpha.stl").locator(".icon-btn").all():
        assert size_of(button) == (36, 36)
    assert size_of(page.get_by_role("button", name="Tiles", exact=True))[1] == 36
    assert size_of(page.get_by_role("button", name="Add a description"))[1] == 32
    assert size_of(side_link(page, "Overview"))[1] < TOUCH_TARGET_PX
    assert size_of(page.locator(".twist").first) == (24, 28)
    assert size_of(page.locator("header.bar"))[1] == pytest.approx(57, abs=1)


# ------------------------------------------------------------ Files first on the folder page
DESCRIPTION_CUT_PX = 200  # from the requirement, so deliberately not read from the app
GRID_GAP_PX = 20
HEAD_GAP_PX = 18
HIGHEST_FIRST_TILE_ON_PHONE_PX = 340  # from the requirement
LONG_TEXT = "\n".join(f"- line {number}" for number in range(1, 61))
ADD_BUTTONS = re.compile("Add a description|Add author and license")


def folder_id(page, name):
    return next(row["id"] for row in page.request.get("/api/v1/folders").json() if row["name"] == name)


def write_description(page, name, text):
    response = page.request.put(f"/api/v1/folders/{folder_id(page, name)}/description",
                                data={"text": text, "version": ""}, headers=API_HEADERS)
    assert response.ok, response.text()


def open_described_folder(page, scrap_library, name, text):
    scrap_library(name, "part.stl")
    write_description(page, name, text)
    open_folder(page, name)


def description(page):
    return page.locator(".desc")


def clip(page):
    return page.locator(".desc-clip")


def show_button(page):
    return page.get_by_role("button", name=re.compile("^Show (more|less)$"))


def add_description_button(page):
    return page.get_by_role("button", name="Add a description", exact=True)


def add_author_button(page):
    return page.get_by_role("button", name="Add author and license", exact=True)


def top_of(locator):
    return locator.bounding_box()["y"]


def right_of(locator):
    box = locator.bounding_box()
    return box["x"] + box["width"]


def bottom_of(locator):
    box = locator.bounding_box()
    return box["y"] + box["height"]


def expect_cut(page):
    expect(show_button(page)).to_have_text("Show more")
    expect(show_button(page)).to_have_attribute("aria-expanded", "false")
    assert clip(page).bounding_box()["height"] == DESCRIPTION_CUT_PX


def expect_open(page):
    expect(show_button(page)).to_have_text("Show less")
    expect(show_button(page)).to_have_attribute("aria-expanded", "true")
    assert clip(page).bounding_box()["height"] > DESCRIPTION_CUT_PX


# From the requirement; on the phone the buttons are 44 px high
@pytest.mark.parametrize("options, lowest_top", [
    ({"viewport": {"width": 1440, "height": 900}}, 280),
    ({"viewport": PHONE, "has_touch": True}, HIGHEST_FIRST_TILE_ON_PHONE_PX),
])
def test_the_first_tile_of_a_bare_folder_is_near_the_top(sized_page, scrap_library, options, lowest_top):
    scrap_library("Scrap bare", "part.stl")
    page = sized_page(**options)
    open_folder(page, "Scrap bare")

    expect(add_author_button(page)).to_be_visible()
    assert top_of(entries(page).first) <= lowest_top
    assert top_of(entries(page).first) - bottom_of(page.locator(".origin-line")) == GRID_GAP_PX


def test_a_saved_description_leaves_only_the_author_button(page, scrap_library):
    scrap_library("Scrap bare", "part.stl")
    open_folder(page, "Scrap bare")
    expect(description(page)).to_be_hidden()

    add_description_button(page).click()
    expect(add_description_button(page)).to_be_hidden()
    page.get_by_role("textbox", name="Description").fill("A small part.")
    page.get_by_role("button", name="Save").click()

    expect(description(page)).to_contain_text("A small part.")
    expect(add_description_button(page)).to_be_hidden()
    expect(add_author_button(page)).to_be_visible()


def test_cancelling_the_new_description_brings_the_button_back(page, scrap_library):
    scrap_library("Scrap bare", "part.stl")
    open_folder(page, "Scrap bare")

    add_description_button(page).click()
    page.get_by_role("button", name="Cancel").click()

    expect(add_description_button(page)).to_be_visible()
    expect(description(page)).to_be_hidden()


def test_an_entered_author_keeps_its_edit_button_in_the_author_line(page, scrap_library):
    scrap_library("Scrap bare", "part.stl")
    open_folder(page, "Scrap bare")

    add_author_button(page).click()
    page.get_by_role("dialog").get_by_label("Designed by").fill("Ada")
    page.get_by_role("dialog").get_by_role("button", name="Save").click()

    line = page.locator(".origin-line")
    expect(line).to_contain_text("Ada")
    expect(line.get_by_role("button", name="Edit", exact=True)).to_be_visible()
    expect(add_author_button(page)).to_have_count(0)
    expect(add_description_button(page)).to_be_visible()


def test_a_reader_sees_neither_buttons_nor_a_gap(visitor_of):
    visitor = visitor_of("leser")
    open_folder(visitor, "Workshop", "Bracket project")

    expect(entries(visitor).first).to_be_visible()
    expect(visitor.get_by_role("button", name=ADD_BUTTONS)).to_have_count(0)
    assert top_of(entries(visitor).first) - bottom_of(visitor.locator("main .head")) == HEAD_GAP_PX


def test_a_long_description_is_cut_and_can_be_shown(page, scrap_library):
    open_described_folder(page, scrap_library, "Scrap long", LONG_TEXT)
    expect_cut(page)

    show_button(page).click()
    expect_open(page)
    assert clip(page).bounding_box()["height"] == description(page).locator(".md").bounding_box()["height"]

    show_button(page).click()
    expect_cut(page)


@pytest.mark.parametrize("lines", [3, 9])
def test_a_description_up_to_the_limit_has_no_button(page, scrap_library, lines):
    open_described_folder(page, scrap_library, "Scrap short", "\n".join(f"- line {n}" for n in range(lines)))
    expect(description(page)).to_contain_text("line 2")
    wait_two_frames(page)

    expect(show_button(page)).to_have_count(0)


def test_a_description_is_measured_again_when_the_width_changes(page, scrap_library):
    open_described_folder(page, scrap_library, "Scrap wide", "word " * 180)
    wait_two_frames(page)
    expect(show_button(page)).to_have_count(0)

    resize_window(page, PHONE["width"], PHONE["height"])
    expect_cut(page)

    resize_window(page, DESKTOP["width"], DESKTOP["height"])
    expect(show_button(page)).to_have_count(0)


def png(width, height):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    pixels = zlib.compress((b"\x00" + b"\x80" * width) * height)
    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixels) + chunk(b"IEND", b"")


def test_a_description_is_cut_once_its_image_has_loaded(page, scrap_library):
    scrap_library("Scrap picture", "part.stl")
    upload = page.request.put(f"/api/v1/folders/{folder_id(page, 'Scrap picture')}/files/tall.png", data=png(100, 400),
                              headers={**API_HEADERS, "content-type": "application/octet-stream"})
    assert upload.ok, upload.text()
    write_description(page, "Scrap picture", "Look:\n\n![tall](tall.png)")
    held = []
    page.route(re.compile(r"/api/v1/files/\d+/raw"), held.append)
    open_folder(page, "Scrap picture")
    wait_for_requests(page, held, 1)
    wait_two_frames(page)
    expect(show_button(page)).to_have_count(0)

    held[0].continue_()

    expect_cut(page)


def test_tab_into_a_hidden_link_opens_the_description(page, scrap_library):
    open_described_folder(page, scrap_library, "Scrap link", LONG_TEXT + "\n\n[the source](https://example.com/)")
    expect_cut(page)

    description(page).get_by_role("button", name="Edit").focus()
    page.keyboard.press("Tab")

    expect(page.get_by_role("link", name="the source")).to_be_focused()
    expect_open(page)


SCREENS = [{"viewport": {"width": 1440, "height": 900}}, {"viewport": PHONE, "has_touch": True}]
# Every position the window scrolls to
RECORD_SCROLLS = "window.scrolls = []; addEventListener('scroll', () => window.scrolls.push(scrollY));"


def expect_below_the_bar(page, locator):
    bar = page.locator("header.bar")
    assert bottom_of(bar) <= top_of(locator)
    assert bottom_of(locator) <= page.viewport_size["height"]


@pytest.mark.parametrize("key, start", [("Tab", "Edit"), ("Shift+Tab", "Show more")])
@pytest.mark.parametrize("options", SCREENS)
def test_a_link_reached_in_the_hidden_part_is_in_view(sized_page, scrap_library, options, key, start):
    scrap_library("Scrap link", *(f"part{number}.stl" for number in range(12)))
    page = sized_page(**options)
    write_description(page, "Scrap link", LONG_TEXT + "\n\n[the source](https://example.com/)")
    open_folder(page, "Scrap link")
    expect_cut(page)
    description(page).get_by_role("button", name=start).focus()
    wait_two_frames(page)
    page.evaluate(RECORD_SCROLLS)

    page.keyboard.press(key)

    link = page.get_by_role("link", name="the source")
    expect(link).to_be_focused()
    expect_open(page)
    wait_two_frames(page)
    expect_below_the_bar(page, link)
    assert len(set(page.evaluate("window.scrolls"))) <= 1


@pytest.mark.parametrize("options", SCREENS)
def test_show_less_brings_its_button_back_into_view(sized_page, scrap_library, options):
    scrap_library("Scrap long", *(f"part{number}.stl" for number in range(12)))
    page = sized_page(**options)
    write_description(page, "Scrap long", LONG_TEXT)
    open_folder(page, "Scrap long")
    show_button(page).click()
    expect_open(page)

    show_button(page).click()

    expect_cut(page)
    wait_two_frames(page)
    expect_below_the_bar(page, show_button(page))


def test_show_less_moves_nothing_while_its_button_stays_in_view(sized_page, scrap_library):
    scrap_library("Scrap long", *(f"part{number}.stl" for number in range(12)))
    page = sized_page(viewport={"width": 1440, "height": 900})
    write_description(page, "Scrap long", "\n".join(f"- line {number}" for number in range(18)))
    open_folder(page, "Scrap long")
    show_button(page).click()
    expect_open(page)
    page.evaluate("scrollTo(0, 40)")

    show_button(page).click()

    expect_cut(page)
    wait_two_frames(page)
    assert page.evaluate("scrollY") == 40


def test_focus_in_the_top_bar_does_not_move_the_page(sized_page, scrap_library):
    scrap_library("Scrap long", *(f"part{number}.stl" for number in range(12)))
    page = sized_page(viewport={"width": 1280, "height": 500})
    write_description(page, "Scrap long", LONG_TEXT)
    open_folder(page, "Scrap long")
    expect_cut(page)
    page.evaluate("scrollTo(0, 400)")

    search_box(page).focus()
    page.keyboard.press("Tab")
    page.keyboard.press("Shift+Tab")

    wait_two_frames(page)
    assert page.evaluate("scrollY") == 400


def test_nothing_is_cut_while_the_description_is_edited(page, scrap_library):
    open_described_folder(page, scrap_library, "Scrap long", LONG_TEXT)
    expect_cut(page)

    description(page).get_by_role("button", name="Edit").click()
    expect(clip(page)).to_have_count(0)
    expect(show_button(page)).to_have_count(0)

    page.get_by_role("button", name="Cancel").click()
    expect_cut(page)


def middle_of(locator):
    box = locator.bounding_box()
    return box["y"] + box["height"] / 2


def test_on_a_phone_zip_sorting_and_views_share_a_row(sized_page):
    page = sized_page(viewport=PHONE, has_touch=True)
    open_folder(page, "Workshop", "Bracket project")

    download = page.get_by_role("link", name="Folder as ZIP", exact=True)
    expect(download).to_have_text("", use_inner_text=True)
    sorting = page.get_by_role("combobox", name="Sort")
    views = page.get_by_role("group", name="View")
    assert middle_of(download) == pytest.approx(middle_of(sorting), abs=1)
    assert middle_of(views) == pytest.approx(middle_of(sorting), abs=1)


def test_on_a_phone_the_add_buttons_have_short_labels(sized_page, scrap_library):
    scrap_library("Scrap bare", "part.stl")
    page = sized_page(viewport=PHONE, has_touch=True)
    open_folder(page, "Scrap bare")

    expect(add_description_button(page)).to_have_text("Description", use_inner_text=True)
    expect(add_author_button(page)).to_have_text("Author and license", use_inner_text=True)


ADD_BUTTON_NAMES = {"de": ("Beschreibung anlegen", "Urheber und Lizenz eintragen"),
                    "en": ("Add a description", "Add author and license")}


@pytest.mark.parametrize("language", ["de", "en"])
@pytest.mark.parametrize("width", [PHONE["width"], 375, 360, NARROW_PHONE["width"]])
def test_on_a_narrow_phone_the_add_buttons_share_a_row(sized_page, scrap_library, width, language):
    scrap_library("Scrap bare", "part.stl")
    page = sized_page(viewport={"width": width, "height": PHONE["height"]}, has_touch=True)
    page.request.patch("/api/v1/me/prefs", data={"lang": language}, headers=API_HEADERS)
    try:
        page.goto(f"/#/o/{folder_id(page, 'Scrap bare')}")
        first, second = [page.get_by_role("button", name=name, exact=True).bounding_box()
                         for name in ADD_BUTTON_NAMES[language]]

        assert first["y"] == second["y"]
        assert min(first["height"], second["height"]) >= TOUCH_TARGET_PX
        assert second["x"] + second["width"] <= width
        assert top_of(entries(page).first) <= HIGHEST_FIRST_TILE_ON_PHONE_PX
        expect_no_sideways_scroll(page)
    finally:
        page.request.patch("/api/v1/me/prefs", data={"lang": "auto"}, headers=API_HEADERS)


@pytest.mark.parametrize("view", ["kacheln", "details", "liste"])
@pytest.mark.parametrize("language", ["de", "en"])
def test_a_folder_page_does_not_scroll_sideways_at_320(sized_page, scrap_library, language, view):
    scrap_library("Scrap narrow", "cable_clip_6mm.stl")
    page = sized_page(viewport=NARROW_PHONE, has_touch=True)
    page.request.patch("/api/v1/me/prefs", data={"lang": language, "view": view}, headers=API_HEADERS)
    try:
        page.goto(f"/#/o/{folder_id(page, 'Scrap narrow')}")
        expect(page.get_by_role("main").get_by_text("cable_clip_6mm.stl")).to_be_visible()
        expect_no_sideways_scroll(page)

        write_description(page, "Scrap narrow", LONG_TEXT)
        page.reload()
        expect(clip(page)).to_be_visible()
        expect_no_sideways_scroll(page)
    finally:
        page.request.patch("/api/v1/me/prefs", data={"lang": "auto"}, headers=API_HEADERS)


def test_the_list_view_scrolls_in_its_own_area_on_a_narrow_phone(sized_page, scrap_library):
    scrap_library("Scrap narrow", "cable_clip_6mm.stl")
    page = sized_page(viewport=NARROW_PHONE, has_touch=True)
    page.request.patch("/api/v1/me/prefs", data={"view": "liste"}, headers=API_HEADERS)
    page.goto(f"/#/o/{folder_id(page, 'Scrap narrow')}")
    table = page.locator(".table-wrap")
    last_button = more_button(page, "cable_clip_6mm.stl")
    expect(last_button).to_be_visible()

    table.evaluate("area => area.scrollLeft = area.scrollWidth")

    assert right_of(last_button) <= right_of(table) <= NARROW_PHONE["width"]
    expect_no_sideways_scroll(page)


def test_an_empty_folder_still_says_so(page, scrap_library):
    scrap_library("Scrap empty")
    open_folder(page, "Scrap empty")

    expect(page.get_by_text("This folder is empty.")).to_be_visible()


@pytest.mark.parametrize("width", [1440, PHONE["width"]])
def test_a_long_library_name_does_not_widen_the_settings(sized_page, scrap_library, width):
    name = "Scrap" + "w" * 75
    scrap_library(name)
    page = sized_page(viewport={"width": width, "height": 900})
    page.goto("/#/einstellungen/bibliotheken")
    row = page.locator("details.item", has_text=name)
    expect(row).to_be_visible()
    expect_no_sideways_scroll(page)

    row.locator("summary").click()

    expect(row.get_by_label("Exclude (one rule")).to_be_visible()
    expect_no_sideways_scroll(page)


# Every frame from the opening on: where the menu is, unless it cannot be seen
RECORD_MENU_FRAMES = """window.menuFrames = [];
document.addEventListener('beforetoggle', change => {
  if (change.newState !== 'open') return;
  const sample = () => {
    const menu = document.querySelector('.action-menu:popover-open');
    if (!menu) return;
    const { x, y } = menu.getBoundingClientRect();
    if (getComputedStyle(menu).opacity !== '0') window.menuFrames.push([x, y]);
    requestAnimationFrame(sample);
  };
  requestAnimationFrame(sample);
}, true);"""


def test_a_menu_is_never_seen_away_from_its_button(page):
    open_folder(page, "Workshop", "Bracket project")
    page.evaluate(RECORD_MENU_FRAMES)

    for _ in range(2):
        more_button(page, "bravo.stl").click()
        box = placed_menu_box(page)
        frames = page.evaluate("window.menuFrames.splice(0)")
        assert frames and all(frame == [box["x"], box["y"]] for frame in frames), frames
        expect(open_menu(page).get_by_role("button").first).to_be_focused()
        page.keyboard.press("Escape")
        expect(open_menu(page)).to_have_count(0)


def test_back_returns_to_the_same_place_below_a_long_description(sized_page, scrap_library):
    scrap_library("Scrap back", *(f"part{number}.stl" for number in range(12)))
    write_description(sized_page(), "Scrap back", LONG_TEXT)
    page = sized_page(viewport={"width": 1280, "height": 500})
    open_folder(page, "Scrap back")
    expect_cut(page)
    page.evaluate("scrollTo(0, 450)")
    place = top_of(entry(page, "part8.stl"))

    page.get_by_role("link", name="Projects", exact=True).click()
    expect(heading(page, "Projects")).to_be_visible()
    page.go_back()

    expect_cut(page)
    wait_two_frames(page)
    assert top_of(entry(page, "part8.stl")) == place


# ---------------------------------------------------------------- Search and filters

# A word of their own, so that nothing else in the collection matches them
WIDGET_FILES = ["Widget box/widget_a.stl", "Widget box/widget_plate.gcode", "Widget box/Deeper/widget_deep.stl",
                "widget_out.stl"]
# Folders first: the two folders and the four files
WIDGET_HITS = ["Deeper", "Widget box", "widget_a.stl", "widget_deep.stl", "widget_out.stl", "widget_plate.gcode"]
WIDGET_STL = ["widget_a.stl", "widget_deep.stl", "widget_out.stl"]
BOX_HITS = ["Deeper", "widget_a.stl", "widget_deep.stl", "widget_plate.gcode"]
# Longer than the pause after which the field starts to search
TYPING_PAUSE_MS = 600
MIN_PHONE_SEARCH_PX = 180
FOLDER_NAME_REQUEST = re.compile(r"/api/v1/folders/\d+$")


def rescan_until(page, query, total):
    api_post(page, "/scan", {})
    deadline = time.monotonic() + STARTUP_SECONDS
    while time.monotonic() < deadline:
        found = page.request.get(f"/api/v1/entries?{query}", headers=API_HEADERS).json()["total"]
        if found == total:
            return
        time.sleep(0.05)
    pytest.fail(f"/entries?{query} found {found} entries, expected {total}")


def entry_id(page, name):
    """The id of a folder or file anywhere below the libraries."""
    found = page.request.get("/api/v1/entries", params={"q": name}, headers=API_HEADERS).json()["entries"]
    return next(row["id"] for row in found if row["name"] == name)


def add_files(root, *files):
    for name in files:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(TRIANGLE_STL)


@pytest.fixture
def gadgets(page, scrap_library):
    root = scrap_library("Gadgets")
    add_files(root, *WIDGET_FILES)
    rescan_until(page, "q=widget", len(WIDGET_HITS))
    return root


def filter_link(page, name):
    """The accessible name of a filter also holds its number."""
    filters = page.get_by_role("group", name="Filters")
    return filters.get_by_role("link", name=re.compile(rf"^\d+ ?{re.escape(name)}$"))


def expect_filter(page, name, count, active=False):
    link = filter_link(page, name)
    expect(link.locator("b")).to_have_text(str(count))
    if active:
        expect(link).to_have_attribute("aria-current", "true")
    else:
        expect(link).not_to_have_attribute("aria-current", "true")


def expect_hits(page, names):
    expect(entry_names(page)).to_have_text(names)


def expect_search(page, **params):
    expect(page).to_have_url(re.compile(r"#/liste\?"))
    assert dict(parse_qsl(urlsplit(page.url).fragment.partition("?")[2])) == params


def type_slowly(page, *parts):
    search_box(page).click()
    for part in parts:
        search_box(page).press_sequentially(part)
        page.wait_for_timeout(TYPING_PAUSE_MS)


def folder_switch(page, name):
    return page.get_by_role("navigation", name="Folder").get_by_role("link", name=name, exact=True)


def reset_button(page):
    return page.get_by_role("button", name="Reset filters")


def search_from_box(page, word="widget"):
    open_folder(page, "Gadgets", "Widget box")
    search_box(page).fill(word)
    expect(heading(page, f"„{word}“")).to_be_visible()
    return str(entry_id(page, "Widget box"))


def test_a_filter_joins_the_search_and_leaves_it_again(page, gadgets):
    page.goto("/#/liste?q=widget")
    expect_hits(page, WIDGET_HITS)
    expect_filter(page, "STL", 3)

    filter_link(page, "STL").click()
    expect_hits(page, WIDGET_STL)
    expect_search(page, q="widget", ext=".stl")
    expect_filter(page, "STL", 3, active=True)
    expect(filter_link(page, "STL")).to_be_focused()

    filter_link(page, "STL").click()
    expect_hits(page, WIDGET_HITS)
    expect_search(page, q="widget")
    expect_filter(page, "STL", 3)


def test_file_types_and_projects_replace_each_other(page, gadgets):
    page.goto("/#/liste?q=widget&ext=.stl")
    expect_hits(page, WIDGET_STL)
    expect_filter(page, "G-code", 1)

    filter_link(page, "G-code").click()
    expect_hits(page, ["widget_plate.gcode"])
    expect_search(page, q="widget", kind="gcode")

    filter_link(page, "Projects").click()
    expect(filter_link(page, "Projects")).to_have_attribute("aria-current", "true")
    expect_search(page, q="widget", projects="1")

    filter_link(page, "STL").click()
    expect_hits(page, WIDGET_STL)
    expect_search(page, q="widget", ext=".stl")


def test_published_goes_with_the_projects(page, gadgets):
    page.goto("/#/liste?projects=1&published=true")

    expect(filter_link(page, "Projects")).to_have_attribute("href", "#/liste?")
    expect(filter_link(page, "STL")).to_have_attribute("href", "#/liste?ext=.stl")


def test_favourites_combine_with_a_file_type(page, gadgets):
    for name in ["widget_a.stl", "widget_plate.gcode"]:
        page.request.put(f"/api/v1/favorites/{entry_id(page, name)}", headers=API_HEADERS)
    page.goto("/#/liste?q=widget&ext=.stl")
    expect_filter(page, "Favourites", 1)

    filter_link(page, "Favourites").click()

    expect_hits(page, ["widget_a.stl"])
    expect_search(page, q="widget", ext=".stl", favorites="1")
    expect_filter(page, "STL", 1, active=True)


def test_changing_the_word_keeps_the_filter(page, gadgets):
    page.goto("/#/liste?q=widget&ext=.stl")
    expect_hits(page, WIDGET_STL)

    search_box(page).fill("widget_d")

    expect_hits(page, ["widget_deep.stl"])
    expect_search(page, q="widget_d", ext=".stl")


def test_filters_without_entries_are_hidden_unless_active(page, gadgets):
    page.goto("/#/liste?q=widget_a&ext=.gcode")

    expect_filter(page, "STL", 1)
    expect(filter_link(page, "3MF")).to_be_hidden()
    expect(filter_link(page, "Favourites")).to_be_hidden()
    page.goto("/#/liste?q=widget_a&ext=.3mf")
    expect_filter(page, "3MF", 0, active=True)


def test_a_search_can_be_narrowed_to_the_folder_it_started_in(page, gadgets):
    asked = []
    box = search_from_box(page)
    page.on("request", lambda request: asked.append(request.url) if FOLDER_NAME_REQUEST.search(request.url) else None)
    expect_hits(page, WIDGET_HITS)
    expect(folder_switch(page, "Everywhere")).to_have_attribute("aria-current", "true")

    folder_switch(page, "In “Widget box”").click()

    expect_hits(page, BOX_HITS)
    expect(folder_switch(page, "In “Widget box”")).to_have_attribute("aria-current", "true")
    expect_search(page, q="widget", **{"from": box}, under=box)
    expect_filter(page, "STL", 2)
    filter_link(page, "STL").click()
    expect_hits(page, ["widget_a.stl", "widget_deep.stl"])
    expect_search(page, q="widget", **{"from": box}, under=box, ext=".stl")
    folder_switch(page, "Everywhere").click()
    expect_hits(page, WIDGET_STL)
    assert len(asked) <= 1, asked


@pytest.mark.parametrize("reload", [True, False], ids=["asked anew", "name already known"])
def test_the_list_works_after_the_folder_is_deleted(page, gadgets, reload):
    search_from_box(page)
    folder_switch(page, "In “Widget box”").click()
    expect_hits(page, BOX_HITS)
    shutil.rmtree(gadgets / "Widget box")
    rescan_until(page, "q=widget", 1)

    if reload:
        page.reload()
    else:
        filter_link(page, "STL").click()

    expect_hits(page, ["widget_out.stl"])
    expect(page.get_by_role("navigation", name="Folder")).to_have_count(0)
    expect_filter(page, "STL", 1, active=not reload)


@pytest.mark.parametrize("word", ["widget_a", "widget"])
def test_reset_filters_shows_the_results_of_the_word_alone(page, gadgets, word):
    page.goto(f"/#/liste?q={word}&ext=.gcode&favorites=1")
    expect(page.get_by_text("Nothing found")).to_be_visible()

    reset_button(page).click()

    expect_search(page, q=word)
    expect(reset_button(page)).to_have_count(0)
    expect(entry_names(page).first).to_be_visible()


def test_reset_filters_is_offered_only_with_a_filter_or_folder(page, gadgets):
    page.goto("/#/liste?q=nosuchword")
    expect(page.get_by_text("Nothing found")).to_be_visible()
    expect(reset_button(page)).to_have_count(0)

    box = entry_id(page, "Widget box")
    page.goto(f"/#/liste?q=widget_out&from={box}&under={box}")

    reset_button(page).click()
    expect_hits(page, ["widget_out.stl"])


def test_back_after_slow_typing_leads_to_the_folder(page, gadgets):
    open_folder(page, "Gadgets", "Widget box")

    type_slowly(page, "wid", "get")
    expect(heading(page, "„widget“")).to_be_visible()
    page.go_back()

    expect(heading(page, "Widget box")).to_be_visible()


def test_escape_leads_to_the_folder_and_leaves_no_extra_step(page, gadgets):
    open_folder(page, "Gadgets", "Widget box")
    type_slowly(page, "wid", "get")

    search_box(page).press("Escape")

    expect(heading(page, "Widget box")).to_be_visible()
    expect(search_box(page)).to_have_value("")
    page.wait_for_timeout(TYPING_PAUSE_MS)
    page.go_back()
    expect(heading(page, "Gadgets")).to_be_visible()


@pytest.mark.parametrize("address", ["/#/liste?q=widget&ext=.stl", "/#/liste?projects=1"])
def test_escape_on_a_list_opened_directly_leads_to_the_overview(page, gadgets, address):
    page.goto(address)
    expect(entries(page).first).to_be_visible()

    search_box(page).press("Escape")

    expect(heading(page, "Libraries")).to_be_visible()


@pytest.mark.parametrize("path, title", [(["Gadgets", "Widget box"], "Widget box"), ([], "Libraries")])
def test_escape_cancels_a_waiting_search_and_stays_on_the_page(page, gadgets, path, title):
    open_folder(page, *path)
    address = page.url

    search_box(page).fill("widget")
    search_box(page).press("Escape")
    page.wait_for_timeout(TYPING_PAUSE_MS)

    expect(heading(page, title)).to_be_visible()
    expect(search_box(page)).to_have_value("")
    assert page.url == address


def test_escape_closes_an_open_menu_and_leaves_the_search_alone(page, gadgets):
    page.goto("/#/liste?q=widget")
    more_button(page, "widget_a.stl").click()
    expect(open_menu(page)).to_be_visible()
    page.keyboard.press("/")
    expect(search_box(page)).to_be_focused()

    page.keyboard.press("Escape")

    expect(open_menu(page)).to_have_count(0)
    page.wait_for_timeout(TYPING_PAUSE_MS)
    expect_search(page, q="widget")


def test_emptying_the_field_keeps_the_filters(page, gadgets):
    box = search_from_box(page)
    filter_link(page, "STL").click()
    expect_hits(page, WIDGET_STL)

    search_box(page).fill("")
    expect(heading(page, "STL")).to_be_visible()
    expect_search(page, ext=".stl", **{"from": box})
    search_box(page).fill("widget")
    expect(heading(page, "„widget“")).to_be_visible()
    page.go_back()

    expect_hits(page, WIDGET_HITS)
    expect_search(page, q="widget", **{"from": box})


def test_emptying_the_field_without_a_filter_leads_back_to_the_folder(page, gadgets):
    search_from_box(page)

    search_box(page).fill("")

    expect(heading(page, "Widget box")).to_be_visible()


@pytest.mark.parametrize("word", ["0%", "_&#", "# grün.stl", "100%_&# grün"])
def test_special_characters_reach_the_search_and_the_address(page, scrap_library, word):
    root = scrap_library("Gadgets")
    add_files(root, "100%_&# grün.stl", "1000 grun.stl")
    rescan_until(page, "q=100", 2)
    page.goto("/")

    search_box(page).fill(word)

    expect_hits(page, ["100%_&# grün.stl"])
    expect_search(page, q=word)
    page.reload()
    expect_hits(page, ["100%_&# grün.stl"])
    expect(search_box(page)).to_have_value(word)
    filter_link(page, "STL").click()
    expect_search(page, q=word, ext=".stl")


def test_a_filter_leads_to_the_first_page(page, gadgets):
    page.request.patch("/api/v1/me/prefs", data={"perPage": 2}, headers=API_HEADERS)
    try:
        page.goto("/#/liste?q=widget&page=2")
        expect_hits(page, WIDGET_HITS[2:4])

        filter_link(page, "STL").click()

        expect_hits(page, WIDGET_STL[:2])
        expect_search(page, q="widget", ext=".stl")
    finally:
        page.request.patch("/api/v1/me/prefs", data={"perPage": 48}, headers=API_HEADERS)


@pytest.mark.parametrize("address, current", [("/#/liste?projects=1&page=2", 1),
                                              ("/#/liste?projects=1&q=widget", 0),
                                              ("/#/liste?projects=1&favorites=1", 0)])
def test_a_side_link_is_current_only_for_its_condition_alone(page, gadgets, address, current):
    page.goto(address)
    expect(filter_link(page, "Projects")).to_have_attribute("aria-current", "true")

    expect(page.get_by_role("navigation", name="Libraries").locator("[aria-current]")).to_have_count(current)


@pytest.mark.parametrize("language", ["de", "en"])
def test_filters_and_folder_switch_fit_a_narrow_phone(sized_page, scrap_library, language):
    long_name = "Widget box " + "with a very long name " * 5
    root = scrap_library("Gadgets")
    add_files(root, f"{long_name.strip()}/widget_a.stl")
    page = sized_page(viewport=NARROW_PHONE, has_touch=True)
    rescan_until(page, "q=widget", 2)
    box = entry_id(page, long_name.strip())
    page.request.patch("/api/v1/me/prefs", data={"lang": language}, headers=API_HEADERS)
    try:
        page.goto(f"/#/liste?q=nosuchword&from={box}&under={box}")
        switch = page.locator(".folder-scope a")
        reset = page.locator(".empty button")
        expect(switch).to_have_count(2)
        expect(reset).to_be_visible()

        for target in [switch.first, switch.last, reset]:
            assert target.bounding_box()["height"] >= TOUCH_TARGET_PX
        assert switch.last.bounding_box()["x"] + switch.last.bounding_box()["width"] <= NARROW_PHONE["width"]
        expect_no_sideways_scroll(page)
        page.goto(f"/#/liste?q=widget&from={box}")
        expect(entry_names(page).first).to_be_visible()
        expect(page.locator(".kpi:visible").first).to_be_visible()
        expect_no_sideways_scroll(page)
    finally:
        page.request.patch("/api/v1/me/prefs", data={"lang": "auto"}, headers=API_HEADERS)


@pytest.mark.parametrize("touch", [True, False])
def test_on_a_phone_the_search_field_is_wide_and_readable(sized_page, touch):
    page = sized_page(viewport=PHONE, has_touch=touch, is_mobile=touch)
    page.goto("/")

    expect(search_box(page)).to_have_attribute("placeholder", "Search")
    assert search_box(page).bounding_box()["width"] >= MIN_PHONE_SEARCH_PX
    expect_no_sideways_scroll(page)

    resize_window(page, DESKTOP["width"], DESKTOP["height"])
    expect(search_box(page)).to_have_attribute("placeholder", "Search names and descriptions")


def test_on_a_phone_rescan_is_the_first_entry_of_the_menu(sized_page):
    page = sized_page(viewport=PHONE, has_touch=True)
    page.goto("/")
    expect(page.locator("header").get_by_role("button", name="Rescan folders")).to_have_count(0)
    menu_button(page).click()
    first = page.locator("#account-menu").locator("a:visible, button:visible").first
    expect(first).to_have_text("Rescan folders")

    with page.expect_request(lambda request: request.url.endswith("/api/v1/scan") and request.method == "POST"):
        first.click()

    expect(menu_button(page)).to_have_attribute("aria-expanded", "false")


def test_on_the_desktop_rescan_stays_in_the_header_and_support_in_the_menu(page):
    page.goto("/")
    header = page.locator("header")
    expect(header.get_by_role("button", name="Rescan folders")).to_be_visible()
    expect(header.get_by_role("link", name="Support")).to_have_count(0)

    menu_button(page).click()

    expect(header.get_by_role("link", name="Support")).to_be_visible()
    expect(page.locator(".m-scan")).to_be_hidden()


def test_a_reader_has_no_rescan_in_the_phone_menu(visitor_of):
    visitor = visitor_of("leser")
    visitor.set_viewport_size(PHONE)

    menu_button(visitor).click()

    expect(visitor.get_by_role("link", name="Help")).to_be_visible()
    expect(visitor.get_by_role("button", name="Rescan folders")).to_have_count(0)


def choose_language(page, name):
    page.goto("/#/einstellungen/darstellung")
    page.get_by_role("radio", name=name, exact=True).click()


@pytest.mark.parametrize("check", [True, False])
def test_update_is_in_the_menu_only_while_the_server_checks(page, check):
    def answer(route):
        real = route.fetch().json()
        route.fulfill(json={**real, "check": True, "newer": True, "latest": "99.0.0"} if check else real)

    page.route("**/api/v1/update", answer)
    with page.expect_response("**/api/v1/update"):
        page.goto("/")
    update_link = page.locator(".m-update")
    try:
        for language in [None, "Deutsch"]:
            if language:
                choose_language(page, language)
                expect(page.locator("html")).to_have_attribute("lang", "de")
            page.locator(".menu > .btn").click()
            expect(page.locator(".m-help")).to_be_visible()
            expect(update_link).to_be_visible() if check else expect(update_link).to_be_hidden()
            expect(update_link.locator(".badge")).to_have_count(1 if check else 0)
            page.keyboard.press("Escape")
    finally:
        page.request.patch("/api/v1/me/prefs", data={"lang": "auto"}, headers=API_HEADERS)


def test_escape_closes_the_open_tree_and_leaves_the_search_alone(sized_page, gadgets):
    page = sized_page(viewport=PHONE)
    page.goto("/#/liste?q=widget")
    expect_hits(page, WIDGET_HITS)
    tree_button(page).click()
    page.keyboard.press("/")
    expect(search_box(page)).to_be_focused()

    page.keyboard.press("Escape")

    expect(tree_button(page)).to_have_attribute("aria-expanded", "false")
    page.wait_for_timeout(TYPING_PAUSE_MS)
    expect_search(page, q="widget")


def stop_the_clock(page):
    """From here on no timer of the page fires, so a typed word stays waiting. Needs page.clock.install()."""
    page.clock.pause_at(page.evaluate("Date.now()") + 1000)


def open_with_stoppable_clock(page, address):
    page.clock.install()
    page.goto(address)
    expect(entries(page).first).to_be_visible()


def test_a_filter_takes_a_waiting_word_along(page, gadgets):
    open_with_stoppable_clock(page, "/")
    page.goto("/#/liste?q=widget")
    expect_hits(page, WIDGET_HITS)
    stop_the_clock(page)

    search_box(page).fill("widget_a")
    filter_link(page, "STL").click()

    expect_hits(page, ["widget_a.stl"])
    expect_search(page, q="widget_a", ext=".stl")
    expect(search_box(page)).to_have_value("widget_a")
    page.go_back()
    expect_search(page, q="widget")


def test_a_filter_takes_a_waiting_word_along_from_a_folder(page, gadgets):
    open_with_stoppable_clock(page, "/")
    open_folder(page, "Gadgets", "Widget box")
    box = str(entry_id(page, "Widget box"))
    stop_the_clock(page)

    search_box(page).fill("widget")
    filter_link(page, "STL").click()

    expect_hits(page, WIDGET_STL)
    expect_search(page, q="widget", ext=".stl", **{"from": box})
    page.go_back()
    expect(heading(page, "Widget box")).to_be_visible()


def test_a_filter_keeps_a_waiting_emptied_field(page, gadgets):
    open_with_stoppable_clock(page, "/#/liste?q=widget")
    stop_the_clock(page)

    search_box(page).fill("")
    filter_link(page, "STL").click()

    expect(heading(page, "STL")).to_be_visible()
    expect_search(page, ext=".stl")
    expect(search_box(page)).to_have_value("")


def test_the_folder_switch_takes_a_waiting_word_along(page, gadgets):
    open_with_stoppable_clock(page, "/")
    box = search_from_box(page)
    expect_hits(page, WIDGET_HITS)
    stop_the_clock(page)

    search_box(page).fill("widget_a")
    folder_switch(page, "In “Widget box”").click()

    expect_hits(page, ["widget_a.stl"])
    expect_search(page, q="widget_a", **{"from": box}, under=box)


def test_reset_filters_takes_a_waiting_word_along(page, gadgets):
    page.clock.install()
    page.goto("/#/liste?q=widget&ext=.3mf")
    expect(reset_button(page)).to_be_visible()
    stop_the_clock(page)

    search_box(page).fill("widget_a")
    reset_button(page).click()

    expect_hits(page, ["widget_a.stl"])
    expect_search(page, q="widget_a")


def delete_box_and_rescan_in_the_page(page, root):
    shutil.rmtree(root / "Widget box")
    with page.expect_response("**/api/v1/tree"):
        page.locator("header").get_by_role("button", name="Rescan folders").click()


def test_a_rescan_removes_the_switch_of_a_deleted_folder_while_everywhere_is_chosen(page, gadgets):
    search_from_box(page)
    expect(folder_switch(page, "Everywhere")).to_have_attribute("aria-current", "true")

    delete_box_and_rescan_in_the_page(page, gadgets)

    expect_hits(page, ["widget_out.stl"])
    expect(page.get_by_role("navigation", name="Folder")).to_have_count(0)
    filter_link(page, "STL").click()
    expect_hits(page, ["widget_out.stl"])
    search_box(page).press("Escape")
    expect(heading(page, "Libraries")).to_be_visible()


def test_escape_leads_to_the_overview_when_the_folder_went_without_a_scan(page, gadgets):
    search_from_box(page)
    expect(folder_switch(page, "Everywhere")).to_be_visible()
    shutil.rmtree(gadgets / "Widget box")

    search_box(page).press("Escape")

    expect(heading(page, "Libraries")).to_be_visible()


def all_filters(page):
    return page.locator(".kpis a")


@pytest.mark.parametrize("recovery", ["next page", "scan"])
def test_a_failed_count_shows_no_numbers_until_a_later_one_succeeds(page, gadgets, recovery):
    page.goto("/#/liste?q=widget")
    expect_filter(page, "STL", 3)
    page.route("**/api/v1/stats?*", lambda route: route.abort(), times=1)

    search_box(page).fill("widget_a")

    expect_hits(page, ["widget_a.stl"])
    expect(page.locator(".kpis b:not(:empty)")).to_have_count(0)
    expect(page.locator(".kpis a:visible")).to_have_count(all_filters(page).count())
    expect(page.locator(".toast")).to_have_count(0)
    if recovery == "scan":
        page.locator("header").get_by_role("button", name="Rescan folders").click()
    else:
        all_filters(page).filter(has_text=re.compile(r"^STL$")).click()
    expect_filter(page, "STL", 1, active=recovery == "next page")
    expect(filter_link(page, "G-code")).to_be_hidden()


@pytest.mark.parametrize("back", [True, False], ids=["back", "forward"])
def test_history_sets_the_focused_field_to_the_word_of_the_page(page, gadgets, back):
    open_folder(page, "Gadgets", "Widget box")
    search_box(page).click()
    search_box(page).fill("widget")
    expect(heading(page, "„widget“")).to_be_visible()
    page.go_back()
    expect(heading(page, "Widget box")).to_be_visible()
    expect(search_box(page)).to_be_focused()
    expect(search_box(page)).to_have_value("")
    if not back:
        page.go_forward()
        expect(search_box(page)).to_have_value("widget")


def test_history_leaves_a_waiting_word_in_the_field(page, gadgets):
    open_with_stoppable_clock(page, "/")
    search_from_box(page)
    stop_the_clock(page)

    search_box(page).fill("widget_a")
    page.go_back()

    expect(heading(page, "Widget box")).to_be_visible()
    expect(search_box(page)).to_have_value("widget_a")


def test_a_click_that_opens_a_new_tab_keeps_the_plain_link(page, gadgets):
    open_with_stoppable_clock(page, "/#/liste?q=widget")
    stop_the_clock(page)

    search_box(page).fill("widget_a")
    with page.context.expect_page() as opened:
        filter_link(page, "STL").click(modifiers=["Control"])

    expect_search(opened.value, q="widget", ext=".stl")
    expect_search(page, q="widget")
    expect(search_box(page)).to_have_value("widget_a")


def type_without_a_pause(page, word="widget_a"):
    stop_the_clock(page)
    search_box(page).fill(word)


def click_side_link(page):
    side_link(page, "Projects").click()
    expect(heading(page, "Projects")).to_be_visible()


def click_folder_tile(page):
    open_entry(page, "Widget box")
    expect(heading(page, "Widget box")).to_be_visible()


def click_settings(page):
    menu_button(page).click()
    page.get_by_role("link", name="Settings").click()
    expect(heading(page, "Settings")).to_be_visible()


def click_the_brand_of_the_page_shown(page):
    page.locator(".brand").click()


@pytest.mark.parametrize("start, leave", [
    ([], click_side_link), (["Gadgets"], click_folder_tile), ([], click_settings),
    ([], click_the_brand_of_the_page_shown),
], ids=["side bar link", "folder tile", "settings", "link to the page shown"])
def test_a_link_drops_a_waiting_word(page, gadgets, start, leave):
    open_with_stoppable_clock(page, "/#/")
    open_folder(page, *start)
    type_without_a_pause(page)

    leave(page)
    address = page.url
    page.clock.run_for(TYPING_PAUSE_MS)

    expect(search_box(page)).to_have_value("")
    assert page.url == address


def test_opening_a_file_drops_a_waiting_word(page, gadgets):
    open_with_stoppable_clock(page, "/#/liste?q=widget")
    expect_hits(page, WIDGET_HITS)
    type_without_a_pause(page)

    open_entry(page, "widget_a.stl")
    page.clock.run_for(TYPING_PAUSE_MS)

    expect(page.get_by_role("dialog", name="widget_a.stl")).to_be_visible()
    expect(search_box(page)).to_have_value("widget")
    expect_search(page, q="widget")


def held_return_to_the_folder(page):
    """Presses Escape in a search from a folder and keeps the question for that folder waiting."""
    box = search_from_box(page)
    expect_hits(page, WIDGET_HITS)
    held = []
    page.route(FOLDER_NAME_REQUEST, held.append)
    search_box(page).press("Escape")
    wait_for_requests(page, held, 1)
    return box, held


def answer(page, request):
    with page.expect_response(FOLDER_NAME_REQUEST):
        request.continue_()
    page.wait_for_timeout(200)


def test_a_late_return_to_the_folder_leaves_a_newer_page_alone(page, gadgets):
    _, held = held_return_to_the_folder(page)
    click_side_link(page)

    answer(page, held[0])

    expect(heading(page, "Projects")).to_be_visible()
    expect_search(page, projects="1")


def test_a_late_return_to_the_folder_leaves_newer_typing_alone(page, gadgets):
    page.clock.install()
    box, held = held_return_to_the_folder(page)
    type_without_a_pause(page)

    answer(page, held[0])

    expect_search(page, q="widget", **{"from": box})
    expect(search_box(page)).to_have_value("widget_a")
    page.clock.run_for(TYPING_PAUSE_MS)
    expect_search(page, q="widget_a", **{"from": box})


def test_a_late_return_to_the_folder_respects_back_and_forward(page, gadgets):
    box, held = held_return_to_the_folder(page)
    page.go_back()
    expect(heading(page, "Widget box")).to_be_visible()
    page.go_forward()
    expect_search(page, q="widget", **{"from": box})

    answer(page, held[0])

    expect(heading(page, "„widget“")).to_be_visible()
    expect_search(page, q="widget", **{"from": box})


def test_a_late_return_to_the_folder_respects_a_switch_that_keeps_the_address(page, gadgets):
    box, held = held_return_to_the_folder(page)
    folder_switch(page, "Everywhere").click()

    answer(page, held[0])

    expect_search(page, q="widget", **{"from": box})
    expect(search_box(page)).to_have_value("widget")


def test_escape_pressed_twice_goes_back_only_once(page, gadgets):
    _, held = held_return_to_the_folder(page)
    search_box(page).press("Escape")
    wait_for_requests(page, held, 2)
    # Counts instead of going back, so that no answer can see that an earlier one has already left the page
    page.evaluate("() => { window.backs = 0; history.back = () => { window.backs += 1; }; }")

    for request in held:
        answer(page, request)

    assert page.evaluate("window.backs") == 1


@pytest.mark.parametrize("click", [{"modifiers": ["Control"]}, {"modifiers": ["Shift"]}, {"button": "middle"}],
                         ids=["ctrl", "shift", "middle"])
def test_a_link_opened_elsewhere_leaves_the_waiting_word(page, gadgets, click):
    open_with_stoppable_clock(page, "/#/")
    type_without_a_pause(page)

    side_link(page, "Projects").click(**click)
    page.clock.run_for(TYPING_PAUSE_MS)

    expect_search(page, q="widget_a")


def test_a_finished_upload_leaves_a_newer_page_alone(page, gadgets):
    open_folder(page, "Gadgets", "Widget box")
    held = []
    page.route("**/api/v1/folders/*/files/*", held.append)
    with page.expect_file_chooser() as chooser:
        page.locator("header").get_by_role("button", name="Upload").click()
    chooser.value.set_files({"name": "late.stl", "mimeType": "model/stl", "buffer": TRIANGLE_STL.encode()})
    page.get_by_role("dialog").get_by_role("button", name="Upload").click()
    wait_for_requests(page, held, 1)
    page.go_back()
    expect(heading(page, "Gadgets")).to_be_visible()

    with page.expect_response("**/api/v1/scan"):
        held[0].continue_()

    expect(page.get_by_role("dialog")).to_have_count(0)
    page.wait_for_timeout(200)
    expect(heading(page, "Gadgets")).to_be_visible()


def test_the_page_after_an_upload_drops_a_word_that_still_waits(page, gadgets):
    open_with_stoppable_clock(page, "/#/")
    open_folder(page, "Gadgets", "Widget box")
    type_without_a_pause(page)

    with page.expect_file_chooser() as chooser:
        page.locator("header").get_by_role("button", name="Upload").click()
    chooser.value.set_files({"name": "late.stl", "mimeType": "model/stl", "buffer": TRIANGLE_STL.encode()})
    with page.expect_response("**/api/v1/scan"):
        page.get_by_role("dialog").get_by_role("button", name="Upload").click()
    expect(page.get_by_role("dialog")).to_have_count(0)
    page.clock.run_for(TYPING_PAUSE_MS)

    expect(heading(page, "Widget box")).to_be_visible()
    expect(search_box(page)).to_have_value("")


@pytest.mark.parametrize("language, upload, explanation", [
    ("de", "Hochladen", "Der Dateiname ist zu lang."), ("en", "Upload", "The file name is too long.")])
def test_a_too_long_file_name_is_explained(page, scrap_library, language, upload, explanation):
    name = "я" * 126 + ".stl"  # 256 bytes in UTF-8, one more than a file name can have
    scrap_library("Scrap long name")
    page.request.patch("/api/v1/me/prefs", data={"lang": language}, headers=API_HEADERS)
    open_folder(page, "Scrap long name")

    with page.expect_file_chooser() as chooser:
        page.locator("header").get_by_role("button", name=upload).click()
    chooser.value.set_files({"name": name, "mimeType": "model/stl", "buffer": TRIANGLE_STL.encode()})
    page.get_by_role("dialog").get_by_role("button", name=upload, exact=True).click()

    expect(page.get_by_role("dialog").get_by_role("alert")).to_have_text(f"{name}: {explanation}")


def test_a_deleted_library_leaves_a_newer_page_alone(page, scrap_library):
    scrap_library("Gadgets")
    held = []
    page.route("**/api/v1/libraries/*?files=true", held.append)
    dialog = ask_to_delete_library(page, "Gadgets")
    library_name_field(dialog).fill("Gadgets")
    click_after_guard(delete_library_button(dialog))
    wait_for_requests(page, held, 1)
    click_side_link(page)

    with page.expect_response("**/api/v1/libraries/*?files=true"):
        held[0].continue_()
    page.wait_for_timeout(200)

    expect(heading(page, "Projects")).to_be_visible()


def test_signing_out_drops_a_waiting_word(visitor_of):
    visitor = visitor_of("leser")
    visitor.clock.install()
    visitor.reload()
    expect(heading(visitor, "Libraries")).to_be_visible()
    type_without_a_pause(visitor)

    menu_button(visitor).click()
    visitor.get_by_role("button", name="Sign out").click()
    expect(visitor.get_by_label("Password")).to_be_visible()
    visitor.clock.run_for(TYPING_PAUSE_MS)

    assert "liste" not in visitor.url


RESULTS_REQUEST = re.compile(r"/api/v1/entries\?")


def hold_results(page, act):
    """Does what asks for new results and keeps every answer waiting, so that the old controls stay on the page."""
    held = []
    page.route(RESULTS_REQUEST, held.append)
    act()
    wait_for_requests(page, held, 1)
    return held


def release(page, held):
    # The list grows while it is answered; unrouting afterwards lets through whatever still arrives
    for request in held:
        request.continue_()
    page.unroute(RESULTS_REQUEST, held.append)


def type_word(page, word):
    return lambda: search_box(page).fill(word)


def pager_link(page, direction):
    link = page.locator(".pager a")
    return link.first if direction == "previous" else link.last


@pytest.fixture
def two_per_page(page):
    page.request.patch("/api/v1/me/prefs", data={"perPage": 2}, headers=API_HEADERS)
    yield
    page.request.patch("/api/v1/me/prefs", data={"perPage": 48}, headers=API_HEADERS)


def test_the_folder_switch_keeps_a_word_whose_results_still_load(page, gadgets):
    box = search_from_box(page)
    expect_hits(page, WIDGET_HITS)
    held = hold_results(page, type_word(page, "widget_a"))

    folder_switch(page, "In “Widget box”").click()
    release(page, held)

    expect_hits(page, ["widget_a.stl"])
    expect_search(page, q="widget_a", **{"from": box}, under=box)
    expect(search_box(page)).to_have_value("widget_a")


def test_reset_filters_keeps_a_word_whose_results_still_load(page, gadgets):
    page.goto("/#/liste?q=widget&ext=.3mf")
    expect(reset_button(page)).to_be_visible()
    held = hold_results(page, type_word(page, "widget_a"))

    reset_button(page).click()
    release(page, held)

    expect_hits(page, ["widget_a.stl"])
    expect_search(page, q="widget_a")


def test_the_folder_switch_keeps_a_filter_whose_results_still_load(page, gadgets):
    box = search_from_box(page)
    expect_hits(page, WIDGET_HITS)
    held = hold_results(page, filter_link(page, "STL").click)

    folder_switch(page, "In “Widget box”").click()
    release(page, held)

    expect_hits(page, ["widget_a.stl", "widget_deep.stl"])
    expect_search(page, q="widget", **{"from": box}, under=box, ext=".stl")
    page.go_back()
    expect_search(page, q="widget", **{"from": box}, ext=".stl")


def test_two_switches_in_a_row_both_apply_to_the_word_whose_results_still_load(page, gadgets):
    box = search_from_box(page)
    expect_hits(page, WIDGET_HITS)
    held = hold_results(page, type_word(page, "widget_"))

    filter_link(page, "STL").click()
    folder_switch(page, "In “Widget box”").click()
    release(page, held)

    expect_hits(page, ["widget_a.stl", "widget_deep.stl"])
    expect_search(page, q="widget_", **{"from": box}, under=box, ext=".stl")


def test_a_filter_and_then_reset_keep_a_word_whose_results_still_load(page, gadgets):
    page.goto("/#/liste?q=widget&ext=.3mf")
    expect(reset_button(page)).to_be_visible()
    held = hold_results(page, type_word(page, "widget_a"))

    filter_link(page, "STL").click()
    reset_button(page).click()
    release(page, held)

    expect_hits(page, ["widget_a.stl"])
    expect_search(page, q="widget_a")


@pytest.mark.parametrize("direction, start_page", [("next", 1), ("previous", 2)])
def test_the_pager_does_not_bring_back_a_search_while_new_results_load(page, gadgets, two_per_page,
                                                                       direction, start_page):
    page.goto(f"/#/liste?q=widget&page={start_page}")
    expect_hits(page, WIDGET_HITS[2 * start_page - 2:2 * start_page])
    held = hold_results(page, type_word(page, "widget_d"))

    pager_link(page, direction).click()
    release(page, held)

    expect_hits(page, ["widget_deep.stl"])
    expect_search(page, q="widget_d")


def test_the_pager_takes_a_waiting_word_along_to_its_first_page(page, gadgets, two_per_page):
    open_with_stoppable_clock(page, "/#/liste?q=widget")
    stop_the_clock(page)
    search_box(page).fill("widget_d")

    pager_link(page, "next").click()

    expect_hits(page, ["widget_deep.stl"])
    expect_search(page, q="widget_d")


def test_the_links_of_a_search_follow_it_while_its_results_load(page, gadgets, two_per_page):
    box = search_from_box(page)
    expect_hits(page, WIDGET_HITS[:2])
    hold_results(page, type_word(page, "widget_"))

    current = f"#/liste?q=widget_&from={box}"
    expect(folder_switch(page, "Everywhere")).to_have_attribute("href", current)
    expect(folder_switch(page, "In “Widget box”")).to_have_attribute("href", f"{current}&under={box}")
    expect(pager_link(page, "next")).to_have_attribute("href", current)


def test_sorting_while_new_results_load_asks_for_the_current_search(page, gadgets):
    page.goto("/#/liste?q=widget")
    expect_hits(page, WIDGET_HITS)
    hold_results(page, type_word(page, "widget_"))
    asked = []
    page.on("request", lambda request: RESULTS_REQUEST.search(request.url) and asked.append(request.url))
    try:
        page.get_by_role("combobox", name="Sort").select_option("neu")

        wait_for_requests(page, asked, 1)
        query = dict(parse_qsl(urlsplit(asked[0]).query))
        assert (query["q"], query["sort"]) == ("widget_", "neu")
    finally:
        page.request.patch("/api/v1/me/prefs", data={"sort": "name"}, headers=API_HEADERS)


def test_a_folder_switch_left_from_another_search_does_not_narrow_the_new_one(page, gadgets):
    search_from_box(page)
    expect_hits(page, WIDGET_HITS)
    hold_results(page, side_link(page, "Favourites").click)

    folder_switch(page, "In “Widget box”").click()

    expect_search(page, favorites="1")


@pytest.mark.parametrize("control", ["In “Widget box”", "Everywhere"])
def test_a_folder_switch_left_on_a_page_that_is_no_list_stays_on_that_page(page, gadgets, control):
    search_from_box(page)
    expect_hits(page, WIDGET_HITS)
    held = []
    page.route(re.compile(r"/api/v1/folders$"), held.append)
    side_link(page, "Overview").click()
    wait_for_requests(page, held, 1)

    folder_switch(page, control).click()
    held[0].continue_()

    expect(heading(page, "Libraries")).to_be_visible()
    expect(search_box(page)).to_have_value("")
    assert urlsplit(page.url).fragment == "/"


def with_makerworld(route):
    response = route.fetch()
    route.fulfill(response=response, json={**response.json(), "makerworld": True})


def test_a_published_choice_left_from_the_projects_does_not_join_another_list(page, gadgets):
    page.route(RESULTS_REQUEST, with_makerworld)
    page.goto("/#/liste?projects=1")
    published = page.get_by_role("link", name="Published", exact=True)
    expect(published).to_be_visible()
    hold_results(page, side_link(page, "Favourites").click)

    published.click()

    expect_search(page, favorites="1")


def test_a_filter_keeps_a_field_emptied_while_the_way_back_still_loads(page, gadgets):
    box = search_from_box(page)
    expect_hits(page, WIDGET_HITS)
    held = []
    page.route(FOLDER_NAME_REQUEST, held.append)
    search_box(page).fill("")
    wait_for_requests(page, held, 1)

    filter_link(page, "STL").click()
    held[0].continue_()

    expect_search(page, ext=".stl", **{"from": box})
    expect(search_box(page)).to_have_value("")


# ------------------------------------------------------------ Large view: model and print details first
DESKTOP_WIDE = {"width": 1440, "height": 900}
# from the requirement, so deliberately not read from the app
MIN_MODEL_HEIGHT_PX = 480
PHONE_MODEL_SHARE = 0.58
# Long enough for an answer that has arrived to be read and drawn
LATE_ANSWER_MS = 500
IPHONE_AGENT = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
                "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")
# Without these a headless browser has no WebGL, and no model has a size
WEBGL_ARGS = ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"]
GEOMETRY_REQUEST = re.compile(r"/api/v1/files/\d+/geometry")
TALL_STL = TRIANGLE_STL.replace("vertex 10 0 0", "vertex 20 0 0").replace("vertex 0 10 0", "vertex 0 30 40")
GCODE = "\n".join([
    "; generated by OrcaSlicer 2.1", "; HEADER_BLOCK_START", "; total estimated time: 1h 24m 10s",
    "; total layer number: 4", "; HEADER_BLOCK_END", "; filament used [g] = 23.4", "; filament_type = PLA",
    "; filament_colour = #1FA3A3",
    *(line for layer in range(1, 5) for line in (
        ";LAYER_CHANGE", f";Z:{layer / 5:.2f}", f"G1 Z{layer / 5:.2f}", "G1 X0 Y0 E1", "G1 X40 Y0 E2",
        "G1 X40 Y30 E3", "G1 X0 Y30 E4", "G1 X0 Y0 E5")),
])
LONG_NAME = "n" * 116 + ".stl"
SEVEN_FILES = [f"part_{number}.stl" for number in range(1, 8)]


@pytest.fixture(scope="module")
def gl_browser(browser):
    chromium = browser.browser_type.launch(args=WEBGL_ARGS)
    yield chromium
    chromium.close()


@pytest.fixture
def gl_page(gl_browser, server, signed_in_state):
    """A signed-in page that can draw models; keyword arguments go to the context."""
    contexts = []

    def open_page(**options):
        context = gl_browser.new_context(base_url=server, locale="en-US", storage_state=signed_in_state,
                                         **{"viewport": DESKTOP_WIDE, **options})
        context.set_default_timeout(ACTION_TIMEOUT_MS)
        contexts.append(context)
        page = context.new_page()
        reset_preferences(page)
        return page

    yield open_page
    for context in contexts:
        context.close()


@pytest.fixture
def folder_of(page, scrap_library):
    """Creates a library with the given files and their contents."""
    def create(name, files):
        root = scrap_library(name)
        for file, content in files.items():
            (root / file).parent.mkdir(parents=True, exist_ok=True)
            (root / file).write_bytes(content if isinstance(content, bytes) else content.encode())
        api_post(page, "/scan", {})
        deadline = time.monotonic() + STARTUP_SECONDS
        while time.monotonic() < deadline:
            found = [page.request.get("/api/v1/entries", params={"q": Path(file).name}, headers=API_HEADERS).json()
                     for file in files]
            if all(hit["total"] for hit in found) and not page.request.get(
                    "/api/v1/scan", headers=API_HEADERS).json()["running"]:
                return root
            time.sleep(0.05)
        pytest.fail(f"the files of {name} did not show up")

    return create


def view_of(page, file):
    return page.get_by_role("dialog", name=file, exact=True)


def model_size(page):
    return page.locator(".viewer .model-size b")


def position(page, number, total):
    return page.locator(".viewer").get_by_role("img", name=f"File {number} of {total}", exact=True)


def nav_button(page, name):
    return page.locator(".viewer").get_by_role("button", name=f"{name} file", exact=True)


def primary_action(page):
    return page.locator(".viewer .actions .btn.primary")


def view_more(page, file):
    return view_of(page, file).get_by_role("button", name=f"More actions: {file}", exact=True)


def box_of(locator):
    expect(locator).to_be_visible()
    return locator.bounding_box()


def overlap(first, second):
    return (first["x"] < second["x"] + second["width"] and second["x"] < first["x"] + first["width"]
            and first["y"] < second["y"] + second["height"] and second["y"] < first["y"] + first["height"])


@pytest.mark.parametrize("viewport", [DESKTOP_WIDE, PHONE], ids=["desktop", "phone"])
def test_name_action_and_size_are_visible_without_scrolling(gl_page, folder_of, viewport):
    folder_of("Scrap sizes", {"tall.stl": TALL_STL})
    page = gl_page(viewport=viewport)

    open_large_view(page, "Scrap sizes", "tall.stl")

    expect(model_size(page)).to_have_text("20 × 30 × 40 mm")
    for part in (page.locator(".viewer h2"), primary_action(page), model_size(page)):
        expect(part).to_be_in_viewport(ratio=1)
    expect(page.locator(".viewer .about-body > .info")).not_to_contain_text("Size (W × D × H)")


def test_print_time_and_weight_of_gcode_are_visible_without_scrolling(gl_page, folder_of):
    folder_of("Scrap gcode", {"plate.gcode": GCODE})
    page = gl_page()

    open_large_view(page, "Scrap gcode", "plate.gcode")

    details = page.locator(".viewer .print-info .big")
    expect(details.get_by_text("1 h 24 min")).to_be_in_viewport(ratio=1)
    expect(details.get_by_text("23.4 g")).to_be_in_viewport(ratio=1)
    expect(page.locator(".viewer .model-size")).to_have_count(0)
    expect(page.locator(".viewer .about-body > .info")).to_contain_text("Print area (W × D × H)")


def test_the_place_of_the_size_is_kept_while_the_model_loads(gl_page, folder_of):
    folder_of("Scrap loading", {"tall.stl": TALL_STL})
    page = gl_page()
    held = []
    page.route(GEOMETRY_REQUEST, held.append)
    open_large_view(page, "Scrap loading", "tall.stl")
    wait_for_requests(page, held, 1)
    place = box_of(page.locator(".viewer .model-size"))

    held[0].continue_()

    expect(model_size(page)).to_have_text("20 × 30 × 40 mm")
    assert box_of(page.locator(".viewer .model-size")) == place


def test_a_model_that_cannot_be_loaded_keeps_no_place_for_its_size(gl_page, folder_of):
    folder_of("Scrap broken", {"tall.stl": TALL_STL})
    page = gl_page()
    page.route(GEOMETRY_REQUEST, lambda route: route.fulfill(status=500, json={"detail": "netz"}))

    open_large_view(page, "Scrap broken", "tall.stl")

    expect(page.locator(".viewer .pane .none")).to_be_visible()
    expect(page.locator(".viewer .model-size")).to_have_count(0)


def test_a_late_model_writes_nothing_into_the_next_file(gl_page, folder_of):
    folder_of("Scrap late", {"a_flat.stl": TRIANGLE_STL, "b_plate.gcode": GCODE, "c_tall.stl": TALL_STL})
    page = gl_page()
    held = []
    page.route(GEOMETRY_REQUEST, lambda route: route.continue_() if held else held.append(route))
    open_large_view(page, "Scrap late", "a_flat.stl")
    wait_for_requests(page, held, 1)
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowRight")
    expect(model_size(page)).to_have_text("20 × 30 × 40 mm")

    with page.expect_response(GEOMETRY_REQUEST):
        held[0].continue_()
    wait_two_frames(page)

    expect(model_size(page)).to_have_text("20 × 30 × 40 mm")
    expect(page.locator(".viewer .pane canvas")).to_have_count(1)
    expect(page.locator(".viewer .print-info")).to_be_empty()


def test_a_late_model_of_a_file_shown_again_is_dropped(gl_page, folder_of):
    folder_of("Scrap again", {"a_flat.stl": TRIANGLE_STL, "b_tall.stl": TALL_STL})
    page = gl_page()
    held = []
    page.route(GEOMETRY_REQUEST, lambda route: route.continue_() if held else held.append(route))
    open_large_view(page, "Scrap again", "a_flat.stl")
    wait_for_requests(page, held, 1)
    page.keyboard.press("ArrowRight")
    expect(model_size(page)).to_have_text("20 × 30 × 40 mm")
    page.keyboard.press("ArrowLeft")
    expect(model_size(page)).to_have_text("10 × 10 × 0 mm")
    # A second drawing of the same file would ask for a WebGL context of its own
    page.evaluate("""() => {
        window.newContexts = 0;
        const getContext = HTMLCanvasElement.prototype.getContext;
        HTMLCanvasElement.prototype.getContext = function (...args) { window.newContexts++; return getContext.apply(this, args); };
    }""")

    with page.expect_response(GEOMETRY_REQUEST):
        held[0].continue_()
    page.wait_for_timeout(LATE_ANSWER_MS)

    assert page.evaluate("window.newContexts") == 0


@pytest.mark.parametrize("viewport", [PHONE, NARROW_PHONE], ids=["390", "320"])
def test_on_a_phone_the_model_is_large_and_close_stays(gl_page, folder_of, viewport):
    folder_of("Scrap phone", {"a.gcode": GCODE, "b.gcode": GCODE, "c.gcode": GCODE})
    page = gl_page(viewport=viewport, has_touch=True, is_mobile=True)
    open_large_view(page, "Scrap phone", "a.gcode")
    nav_button(page, "Next").click()
    expect(view_of(page, "b.gcode")).to_be_visible()
    close = page.locator(".viewer .about-top").get_by_role("button", name="Close")
    star = page.locator(".viewer .about-top .star")
    model = box_of(page.locator(".viewer .pane-wrap"))
    assert abs(model["height"] - PHONE_MODEL_SHARE * viewport["height"]) <= 1
    if viewport == PHONE:
        assert model["height"] >= MIN_MODEL_HEIGHT_PX
    expect(page.locator(".viewer input[type=range]")).to_be_visible()
    before = box_of(close)

    page.locator(".viewer .about").evaluate("about => about.scrollTo(0, about.scrollHeight)")

    assert page.locator(".viewer .about").evaluate("about => about.scrollTop") > 0
    assert box_of(close) == before
    assert before["y"] + before["height"] <= model["height"]
    assert before["x"] + before["width"] > viewport["width"] - 20 and box_of(star)["x"] < 20
    covered = [nav_button(page, "Previous"), nav_button(page, "Next"), page.locator(".viewer .tool-row"),
               page.locator(".viewer .layers")]
    for button in (close, star):
        for other in covered:
            assert not overlap(box_of(button), box_of(other))
    assert not overlap(box_of(close), box_of(star))


def test_the_position_counts_the_files_of_the_folder(page, folder_of):
    folder_of("Scrap seven", {name: TRIANGLE_STL for name in SEVEN_FILES})
    open_large_view(page, "Scrap seven", "part_3.stl")
    expect(position(page, 3, 7)).to_have_text("3 / 7")

    nav_button(page, "Next").click()

    expect(position(page, 4, 7)).to_have_text("4 / 7")


def test_a_single_file_has_no_position(page, folder_of):
    folder_of("Scrap single", {"only.stl": TRIANGLE_STL})

    open_large_view(page, "Scrap single", "only.stl")

    expect(page.locator(".viewer .position")).to_have_count(0)


def test_a_list_with_several_pages_has_no_position(page, gadgets, two_per_page):
    page.goto("/#/liste?q=widget&ext=.stl")
    open_entry(page, "widget_a.stl")

    expect(view_of(page, "widget_a.stl")).to_be_visible()
    expect(nav_button(page, "Next")).to_be_visible()
    expect(page.locator(".viewer .position")).to_have_count(0)


def test_stepping_stays_in_the_results_and_closing_leaves_the_search(sized_page, gadgets):
    page = sized_page(viewport={"width": 390, "height": 420})
    page.goto("/#/liste?q=widget&ext=.stl")
    expect_hits(page, WIDGET_STL)
    page.evaluate("scrollTo(0, 200)")
    wait_two_frames(page)
    address, scrolled = page.url, page.evaluate("scrollY")
    assert scrolled > 0
    entry(page, "widget_deep.stl").get_by_role("link").first.dispatch_event("click")
    expect(position(page, 2, 3)).to_be_visible()
    nav_button(page, "Next").click()
    expect(view_of(page, "widget_out.stl")).to_be_visible()
    expect(nav_button(page, "Next")).to_have_count(0)

    page.keyboard.press("Escape")

    expect(page.locator(".viewer")).to_have_count(0)
    expect(page).to_have_url(address)
    expect(search_box(page)).to_have_value("widget")
    expect_hits(page, WIDGET_STL)
    assert page.evaluate("scrollY") == scrolled


def test_the_menu_of_the_large_view_holds_the_rare_actions(page, folder_of):
    folder_of("Scrap menu", {"part.stl": TRIANGLE_STL})
    view = open_large_view(page, "Scrap menu", "part.stl")
    expect(primary_action(page)).to_have_text("Open in Bambu Studio")
    expect(view.locator(".actions").get_by_role("link", name="Download")).to_be_visible()
    expect(view.get_by_role("button", name="Open in OrcaSlicer")).to_be_hidden()

    view_more(page, "part.stl").click()

    expect(open_menu(page).get_by_role("button")).to_have_text(
        ["Open in OrcaSlicer", "Go to folder", "Move", "Delete file"])
    page.route("**/api/v1/files/*/slicer", lambda route: route.fulfill(status=400, json={"detail": "netz"}))
    with page.expect_request("**/api/v1/files/*/slicer") as asked:
        click_after_guard(menu_entry(page, "Open in OrcaSlicer"))
    assert asked.value.post_data_json == {"slicer": "orca"}


def test_a_reader_has_no_move_or_delete_in_the_large_view(visitor_of):
    page = visitor_of("leser")
    open_folder(page, "Workshop", "Bracket project")
    open_entry(page, "alpha.stl")

    view_more(page, "alpha.stl").click()

    expect(open_menu(page).get_by_role("button")).to_have_text(["Open in OrcaSlicer", "Go to folder"])


def test_go_to_folder_closes_the_view_and_clears_the_search(page, gadgets):
    page.goto("/#/liste?q=widget_deep")
    expect_hits(page, ["widget_deep.stl"])
    # Safari does not focus a clicked link, so the search field can still have the focus behind the view
    search_box(page).focus()
    entry(page, "widget_deep.stl").get_by_role("link").first.dispatch_event("click")
    view_more(page, "widget_deep.stl").click()

    click_after_guard(menu_entry(page, "Go to folder"))

    expect(heading(page, "Deeper")).to_be_visible()
    expect(page.locator(".viewer")).to_have_count(0)
    expect(search_box(page)).to_have_value("")
    page.go_back()
    expect(heading(page, "„widget_deep“")).to_be_visible()
    expect(page.locator(".viewer")).to_have_count(0)


def test_on_an_iphone_download_is_the_primary_button(new_page, signed_in_state):
    page = new_page(storage_state=signed_in_state, viewport=PHONE, user_agent=IPHONE_AGENT, has_touch=True)
    reset_preferences(page)
    view = open_large_view_of_project(page, "alpha.stl")

    expect(primary_action(page)).to_have_text("Download")
    expect(view.get_by_text("only run on a computer")).to_be_visible()
    primary, more = box_of(primary_action(page)), box_of(view_more(page, "alpha.stl"))
    assert abs(primary["y"] - more["y"]) < 2
    view_more(page, "alpha.stl").click()
    expect(open_menu(page).get_by_role("button")).to_have_text(["Go to folder", "Move", "Delete file"])


def open_large_view_of_project(page, file):
    open_folder(page, "Workshop", "Bracket project")
    open_entry(page, file)
    view = view_of(page, file)
    expect(view).to_be_visible()
    return view


def test_the_primary_button_has_its_own_row(page):
    open_large_view_of_project(page, "alpha.stl")

    primary = box_of(primary_action(page))
    download = box_of(page.locator(".viewer .actions").get_by_role("link", name="Download"))
    more = box_of(view_more(page, "alpha.stl"))

    assert download["y"] >= primary["y"] + primary["height"]
    assert abs(download["y"] - more["y"]) < 3
    assert primary["width"] >= more["x"] + more["width"] - download["x"] - 1


def test_the_focus_stays_on_next_and_goes_to_the_view_at_the_end(page):
    view = open_large_view_of_project(page, "alpha.stl")
    nav_button(page, "Next").focus()

    page.keyboard.press("Enter")
    expect(nav_button(page, "Next")).to_be_focused()
    page.keyboard.press("Enter")

    last = view_of(page, "charlie.stl")
    expect(last).to_be_focused()
    expect(last.locator("h2[aria-live=polite]")).to_have_text("charlie.stl")
    nav_button(page, "Previous").focus()
    page.keyboard.press("Enter")
    expect(nav_button(page, "Previous")).to_be_focused()
    page.keyboard.press("ArrowRight")
    expect(last).to_be_focused()
    page.keyboard.press("Escape")
    expect(view).to_have_count(0)
    expect(page.locator(".viewer")).to_have_count(0)


def test_the_name_is_announced_by_the_same_element_after_a_step(page):
    open_large_view_of_project(page, "alpha.stl")
    name = page.locator(".viewer h2[aria-live=polite]").element_handle()

    page.keyboard.press("ArrowRight")

    expect(view_of(page, "bravo.stl")).to_be_visible()
    assert name.evaluate("element => [element.isConnected, element.textContent]") == [True, "bravo.stl"]


def test_an_open_menu_takes_the_keys_from_the_large_view(page):
    view = open_large_view_of_project(page, "bravo.stl")
    view_more(page, "bravo.stl").click()
    expect(open_menu(page)).to_be_visible()

    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowLeft")
    expect(open_menu(page)).to_be_visible()
    expect(view).to_be_visible()
    page.keyboard.press("Escape")

    expect(open_menu(page)).to_have_count(0)
    expect(view).to_be_visible()
    expect(view_more(page, "bravo.stl")).to_be_focused()
    page.keyboard.press("Escape")
    expect(page.locator(".viewer")).to_have_count(0)


@pytest.mark.parametrize("pointer", ["mouse", "touch"])
def test_a_double_click_on_the_menu_of_the_large_view_chooses_nothing(sized_page, pointer):
    page = sized_page(has_touch=True, viewport=DESKTOP)
    open_large_view_of_project(page, "alpha.stl")
    button = view_more(page, "alpha.stl")
    # So low a window that the menu covers its own button
    button.evaluate("b => Object.assign(b.style, { position: 'fixed', zIndex: 1, left: '600px', top: '80px' })")
    resize_window(page, DESKTOP["width"], 190)
    x, y = centre(button)
    press = page.mouse.click if pointer == "mouse" else page.touchscreen.tap

    press(x, y)
    expect(open_menu(page)).to_be_visible()
    page.wait_for_timeout(100)
    assert open_menu(page).evaluate("(menu, [x, y]) => menu.contains(document.elementFromPoint(x, y))", [x, y])
    press(x, y)
    page.wait_for_timeout(200)

    expect(page.locator("dialog")).to_have_count(0)
    expect(open_menu(page)).to_be_visible()


def test_cancelled_delete_leaves_the_large_view_on_the_file(page):
    view = open_large_view_of_project(page, "bravo.stl")
    choose_in_view(page, "bravo.stl", "Delete file")

    cancel_button(confirmation(page, "Delete file?")).click()

    expect(view).to_be_visible()
    expect(view_more(page, "bravo.stl")).to_be_focused()


@pytest.mark.parametrize("viewport", [DESKTOP_WIDE, PHONE], ids=["desktop", "phone"])
def test_the_menu_of_the_large_view_is_completely_visible(sized_page, viewport):
    page = sized_page(viewport=viewport)
    open_large_view_of_project(page, "alpha.stl")
    button = view_more(page, "alpha.stl")
    # As far into the bottom right corner as the button can get
    button.evaluate("b => Object.assign(b.style, { position: 'fixed', zIndex: 1, right: '0', bottom: '0' })")

    button.click()

    expect_inside_window(page, placed_menu_box(page))


def test_on_a_phone_the_layer_text_is_one_line_and_arrows_move_the_slider(gl_page, folder_of):
    folder_of("Scrap layers", {"a.gcode": GCODE, "b.gcode": GCODE})
    page = gl_page(viewport=PHONE)
    view = open_large_view(page, "Scrap layers", "a.gcode")
    text, slider = view.locator(".layers output"), view.locator(".layers input")
    expect(text).to_have_text("Layer 4 / 4 · 0.8 mm")
    line = text.evaluate("output => parseFloat(getComputedStyle(output).lineHeight) || "
                         "1.5 * parseFloat(getComputedStyle(output).fontSize)")
    assert box_of(text)["height"] < 2 * line
    assert box_of(text)["y"] + box_of(text)["height"] <= box_of(slider)["y"]
    assert box_of(slider)["width"] >= PHONE["width"] - 40

    slider.focus()
    page.keyboard.press("ArrowLeft")

    expect(text).to_have_text("Layer 3 / 4 · 0.6 mm")
    expect(view).to_be_visible()


@pytest.mark.parametrize("language", ["de", "en"])
@pytest.mark.parametrize("width", [320, 360, 390])
def test_a_long_name_scrolls_nothing_sideways_but_the_view_buttons(gl_page, folder_of, width, language):
    folder_of("Scrap long", {LONG_NAME: TALL_STL})
    page = gl_page(viewport={"width": width, "height": 700}, has_touch=True, is_mobile=True)
    open_folder(page, "Scrap long")
    open_entry(page, LONG_NAME)
    page.request.patch("/api/v1/me/prefs", data={"lang": language}, headers=API_HEADERS)
    page.reload()
    open_entry(page, LONG_NAME)
    expect(model_size(page)).to_have_text(re.compile("mm$"))
    name = page.locator(".viewer h2")

    wide = page.locator(".viewer, .viewer *").evaluate_all(
        "elements => elements.filter(e => getComputedStyle(e).overflowX !== 'visible'"
        " && e.scrollWidth > e.clientWidth && !e.matches('.tool-row, h2, canvas')).map(e => e.className)")

    assert wide == []
    expect_no_sideways_scroll(page)
    for part in page.locator(".viewer .about > *, .viewer .about-body > *").all():
        bounds = part.bounding_box()
        assert bounds is None or bounds["x"] + bounds["width"] <= width
    expect(name).to_have_attribute("title", LONG_NAME)
    assert name.evaluate("h => h.clientHeight <= 2 * parseFloat(getComputedStyle(h).lineHeight) + 1")
    row = page.locator(".viewer .tool-row")
    assert len({button.bounding_box()["y"] for button in row.get_by_role("button").all()}) == 1
    assert row.evaluate("r => getComputedStyle(r).scrollbarWidth") == "none"
    # What overflows on the left could never be scrolled to
    assert row.get_by_role("button").first.bounding_box()["x"] >= row.bounding_box()["x"]


@pytest.mark.parametrize("file, shown", [
    ("photo.png", "img.full"), ("sheet.pdf", "iframe"), ("notes.txt", "pre.paper"), ("bundle.zip", "ul.zip"),
    ("unknown.bin", ".none"),
])
def test_other_files_open_without_a_place_for_a_size(page, folder_of, file, shown):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("a.txt", "x")
    contents = {"photo.png": png(4, 4), "sheet.pdf": b"%PDF-1.4\n", "notes.txt": b"PETG",
                "bundle.zip": archive.getvalue(), "unknown.bin": b"x"}
    folder_of(f"Scrap kind {file}", {file: contents[file]})

    view = open_large_view(page, f"Scrap kind {file}", file)

    expect(view.locator(f".pane {shown}")).to_be_visible()
    expect(view.locator(".model-size")).to_have_count(0)
    expect(view.get_by_role("link", name="Download")).to_be_visible()


def test_the_folder_switch_keeps_the_focus_on_the_pressed_choice(page, gadgets):
    search_from_box(page)
    narrowed = folder_switch(page, "In “Widget box”")
    narrowed.focus()

    page.keyboard.press("Enter")

    expect_hits(page, BOX_HITS)
    expect(narrowed).to_be_focused()
    folder_switch(page, "Everywhere").focus()
    page.keyboard.press("Enter")
    expect_hits(page, WIDGET_HITS)
    expect(folder_switch(page, "Everywhere")).to_be_focused()


def test_reset_filters_puts_the_focus_on_the_heading_of_the_results(page, gadgets):
    page.goto("/#/liste?q=widget&ext=.obj")
    reset_button(page).focus()

    page.keyboard.press("Enter")

    expect_hits(page, WIDGET_HITS)
    expect(heading(page, "„widget“")).to_be_focused()


@pytest.mark.parametrize("control", ["switch", "reset"])
def test_new_results_do_not_take_a_focus_that_was_moved(page, gadgets, control):
    search_from_box(page)
    if control == "reset":
        page.goto("/#/liste?q=widget&ext=.obj")
    pressed = reset_button(page) if control == "reset" else folder_switch(page, "In “Widget box”")
    pressed.focus()
    held = hold_results(page, lambda: page.keyboard.press("Enter"))
    elsewhere = side_link(page, "Overview")
    elsewhere.focus()

    release(page, held)

    expect_hits(page, WIDGET_HITS if control == "reset" else BOX_HITS)
    expect(elsewhere).to_be_focused()


# More presses than the large view has stops, so that the loop goes all the way round
TAB_PRESSES = 16
IS_IN_LARGE_VIEW = "() => !!document.activeElement.closest('.viewer')"
# A landscape phone and a small one, both so low that the buttons at the sides reach the slider
SHORT_LANDSCAPES = [{"width": 844, "height": 390}, {"width": 640, "height": 320}]
# Decimals make the longest value a printer of this size gets
WIDE_STL = (TRIANGLE_STL.replace("vertex 10 0 0", "vertex 255.5 0 0")
            .replace("vertex 0 10 0", "vertex 0 244.5 233.5"))


@pytest.mark.parametrize("key", ["Tab", "Shift+Tab"])
@pytest.mark.parametrize("menu_open", [True, False], ids=["menu", "no menu"])
@pytest.mark.parametrize("role", ["leser", "bearbeiter"])
def test_tab_stays_in_the_large_view(visitor_of, folder_of, role, menu_open, key):
    folder_of("Scrap tab", {"notes.txt": "PETG\n" * 300})
    page = visitor_of(role)
    open_large_view(page, "Scrap tab", "notes.txt")
    if menu_open:
        view_more(page, "notes.txt").click()
        expect(open_menu(page)).to_be_visible()
    stops = set()

    for _ in range(TAB_PRESSES):
        page.keyboard.press(key)
        assert page.evaluate(IS_IN_LARGE_VIEW)
        stops.add(page.evaluate("() => document.activeElement.textContent"))

    assert "Download" in stops
    if menu_open:
        expect(open_menu(page)).to_be_visible()
        assert "Go to folder" in stops


@pytest.mark.parametrize("viewport", [PHONE, SHORT_LANDSCAPES[0]], ids=["portrait", "landscape"])
def test_on_a_phone_the_pdf_starts_below_close_and_star(sized_page, folder_of, viewport):
    folder_of("Scrap pdf", {"sheet.pdf": b"%PDF-1.4\n"})
    page = sized_page(viewport=viewport, has_touch=True, is_mobile=True)
    view = open_large_view(page, "Scrap pdf", "sheet.pdf")

    pdf, pane = box_of(view.locator(".pane iframe")), box_of(view.locator(".pane-wrap"))

    for button in (view.locator(".about-top .close"), view.locator(".about-top .star")):
        bounds = box_of(button)
        assert pdf["y"] >= bounds["y"] + bounds["height"]
    assert abs(pdf["y"] + pdf["height"] - (pane["y"] + pane["height"])) <= 1


@pytest.mark.parametrize("viewport", SHORT_LANDSCAPES, ids=["844", "640"])
def test_on_a_held_sideways_phone_the_slider_ends_change_the_layer(gl_page, folder_of, viewport):
    folder_of("Scrap sideways", {"a.gcode": GCODE, "b.gcode": GCODE, "c.gcode": GCODE})
    page = gl_page(viewport=viewport, has_touch=True, is_mobile=True)
    open_large_view(page, "Scrap sideways", "a.gcode")
    nav_button(page, "Next").click()
    view = view_of(page, "b.gcode")
    text, slider = view.locator(".layers output"), view.locator(".layers input")
    expect(text).to_have_text("Layer 4 / 4 · 0.8 mm")
    bounds = box_of(slider)
    middle = bounds["y"] + bounds["height"] / 2

    page.touchscreen.tap(bounds["x"] + 2, middle)
    expect(text).to_have_text("Layer 1 / 4 · 0.2 mm")
    page.touchscreen.tap(bounds["x"] + bounds["width"] - 2, middle)
    expect(text).to_have_text("Layer 4 / 4 · 0.8 mm")

    expect(view).to_be_visible()
    for button in (nav_button(page, "Previous"), nav_button(page, "Next")):
        assert not overlap(box_of(button), box_of(slider))
    assert box_of(text)["x"] + box_of(text)["width"] <= box_of(slider)["x"]
    assert box_of(text)["y"] < box_of(slider)["y"] + box_of(slider)["height"]
    assert box_of(slider)["y"] < box_of(text)["y"] + box_of(text)["height"]
    assert box_of(slider)["width"] >= MIN_SLIDER_WIDTH_PX
    controls = [text, slider, view.locator(".about-top .star"), view.locator(".about-top .close"), position(page, 2, 3),
                *view.locator(".tool-row").get_by_role("button").all()]
    for first, second in itertools.combinations(controls, 2):
        assert not overlap(box_of(first), box_of(second))
    for button in view.locator(".tool-row").get_by_role("button").all():
        button.scroll_into_view_if_needed()
        assert button.evaluate("""b => { const r = b.getBoundingClientRect();
            return document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === b; }""")


@pytest.mark.parametrize("language", ["de", "en"])
@pytest.mark.parametrize("width", [320, 360, 390, 1440])
def test_a_wrapping_size_moves_nothing_when_it_arrives(gl_page, folder_of, width, language):
    folder_of("Scrap wrap", {"wide.stl": WIDE_STL})
    on_phone = width < 860
    page = gl_page(viewport={"width": width, "height": 700 if on_phone else 900}, has_touch=on_phone,
                   is_mobile=on_phone, **({"user_agent": IPHONE_AGENT} if on_phone else {}))
    page.request.patch("/api/v1/me/prefs", data={"lang": language}, headers=API_HEADERS)
    held = []
    page.route(GEOMETRY_REQUEST, held.append)
    open_folder(page, "Scrap wrap")
    open_entry(page, "wide.stl")
    wait_for_requests(page, held, 1)
    facts = page.locator(".viewer .about-body > .info")
    before = box_of(facts)

    held[0].continue_()

    expect(model_size(page)).to_have_text(re.compile("mm$"))
    after = box_of(facts)
    assert (after["x"], after["y"]) == (before["x"], before["y"])
    assert model_size(page).evaluate("b => b.scrollWidth <= b.clientWidth")


MIN_SLIDER_WIDTH_PX = 160
# Enough to go round the large view more than once, whatever file it shows
ROUND_PRESSES = 30
LINKED_TEXT = "[link](https://example.org)\n\n" + "PETG\n\n" * 300
FOCUS_IS_NOT_BEHIND = "() => document.activeElement === document.body || !!document.activeElement.closest('.viewer')"
FOCUSED_NAME = "() => document.activeElement.getAttribute('aria-label') || document.activeElement.textContent"
RECORD_WEBM = """async () => {
    const canvas = Object.assign(document.createElement('canvas'), { width: 64, height: 64 });
    const recorder = new MediaRecorder(canvas.captureStream(), { mimeType: 'video/webm' }), chunks = [];
    recorder.ondataavailable = event => chunks.push(event.data);
    const stopped = new Promise(resolve => recorder.onstop = resolve);
    recorder.start();
    for (let frame = 0; frame < 10; frame++) {
        canvas.getContext('2d').fillRect(frame, frame, 8, 8);
        await new Promise(resolve => setTimeout(resolve, 40));
    }
    recorder.stop(); await stopped;
    const bytes = new Uint8Array(await new Blob(chunks).arrayBuffer());
    return btoa(String.fromCharCode(...bytes));
}"""


def zip_of_many_files():
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as bundle:
        for number in range(100):
            bundle.writestr(f"part_{number}.txt", "x")
    return archive.getvalue()


# file, what the large view shows of it, its content
ROUND_FILES = {
    "linked text": ("guide.md", ".md a", lambda page: LINKED_TEXT),
    "long text": ("long.md", ".md", lambda page: "PETG\n\n" * 300),
    "short text": ("short.txt", "pre.paper", lambda page: "PETG"),
    "zip": ("bundle.zip", "ul.zip", lambda page: zip_of_many_files()),
    "video": ("clip.webm", "video", lambda page: base64.b64decode(page.evaluate(RECORD_WEBM))),
    "pdf": ("sheet.pdf", "iframe", lambda page: b"%PDF-1.4\n"),
    "no preview": ("unknown.bin", ".none", lambda page: b"x"),
}


@pytest.mark.parametrize("key", ["Tab", "Shift+Tab"])
@pytest.mark.parametrize("menu_open", [True, False], ids=["menu", "no menu"])
@pytest.mark.parametrize("kind", ROUND_FILES)
def test_the_page_behind_the_large_view_never_gets_the_focus(visitor_of, folder_of, page, kind, menu_open, key):
    file, shown, content = ROUND_FILES[kind]
    folder_of("Scrap round", {file: content(page)})
    reader = visitor_of("leser")
    view = open_large_view(reader, "Scrap round", file)
    expect(view.locator(f".pane {shown}")).to_be_visible()
    if menu_open:
        view_more(reader, file).click()
        expect(open_menu(reader)).to_be_visible()
    visited = []

    for _ in range(ROUND_PRESSES):
        reader.keyboard.press(key)
        assert reader.evaluate(FOCUS_IS_NOT_BEHIND), visited
        visited.append(reader.evaluate(FOCUSED_NAME))

    # Inside a PDF the page gets no keys: going backwards, the browser holds the focus between the frame and itself
    is_held_by_the_frame = (kind, key) == ("pdf", "Shift+Tab")
    assert visited.count("Download") > (0 if is_held_by_the_frame else 1), visited
    if kind == "linked text":
        assert "link" in visited
    if kind in ("linked text", "long text", "zip"):
        assert file in visited, "the scrolling text is a tab stop of its own, named after the file"
    if menu_open:
        expect(open_menu(reader)).to_be_visible()


def slicer_toast_link(page, file):
    page.locator(".viewer .actions .slicer").click()
    link = page.locator("#toasts").get_by_role("link")
    expect(link).to_be_visible()
    return link


def tab_to(page, locator):
    for _ in range(ROUND_PRESSES):
        page.keyboard.press("Tab")
        if locator.evaluate("element => element === document.activeElement"):
            return
    pytest.fail("Tab does not reach the element")


def close_by_keyboard_help(page, file):
    tab_to(page, slicer_toast_link(page, file))
    page.keyboard.press("Enter")


def delete_the_file(page, file):
    choose_in_view(page, file, "Delete file")
    click_after_guard(confirmation(page, "Delete file?").get_by_role("button", name="Delete file", exact=True))


WAYS_TO_CLOSE = {
    "close": lambda page, file: page.locator(".viewer .about-top .close").click(),
    "escape": lambda page, file: page.keyboard.press("Escape"),
    "back": lambda page, file: page.go_back(),
    "go to folder": lambda page, file: choose_in_view(page, file, "Go to folder"),
    "delete": delete_the_file,
    "help link by mouse": lambda page, file: slicer_toast_link(page, file).click(),
    "help link by keyboard": close_by_keyboard_help,
}


@pytest.mark.parametrize("way", WAYS_TO_CLOSE)
def test_the_page_works_again_after_the_large_view_closes(page, folder_of, way):
    folder_of("Scrap closing", {"part.stl": TRIANGLE_STL})
    open_large_view(page, "Scrap closing", "part.stl")
    expect(page.locator("#app")).to_have_attribute("inert", "")

    WAYS_TO_CLOSE[way](page, "part.stl")

    expect(page.locator(".viewer")).to_have_count(0)
    expect(page.locator("[inert]")).to_have_count(0)
    if way in ("close", "escape"):
        expect(entry(page, "part.stl").get_by_role("link").first).to_be_focused()
    side_link(page, "Overview").click()
    expect(heading(page, "Libraries")).to_be_visible()
    page.keyboard.press("Tab")
    assert page.evaluate("() => !!document.activeElement.closest('#app')")


def test_in_a_low_narrow_view_the_layer_text_stays_above_the_slider(gl_page, folder_of):
    folder_of("Scrap low", {"a.gcode": GCODE, "b.gcode": GCODE})
    page = gl_page(viewport={"width": 360, "height": 400}, has_touch=True, is_mobile=True)
    view = open_large_view(page, "Scrap low", "a.gcode")
    text, slider = view.locator(".layers output"), view.locator(".layers input")
    expect(text).to_have_text("Layer 4 / 4 · 0.8 mm")

    assert box_of(text)["y"] + box_of(text)["height"] <= box_of(slider)["y"]
    assert box_of(slider)["width"] >= MIN_SLIDER_WIDTH_PX
    assert not overlap(box_of(nav_button(page, "Next")), box_of(slider))


FADE_PX = 28
# Outline and offset of the focus ring
FOCUS_RING_PX = 4
# The border and padding above the name
PANEL_TOP_SPACE_PX = 12
FADED = re.compile(rf"calc\(100% - {FADE_PX}px\)")


def open_third_of_seven(gl_page, folder_of, **options):
    folder_of("Scrap chip", {name: TALL_STL for name in SEVEN_FILES})
    page = gl_page(**options)
    view = open_large_view(page, "Scrap chip", "part_3.stl")
    expect(model_size(page)).to_have_text("20 × 30 × 40 mm")
    return page, view


def on_a_phone(viewport):
    return {"viewport": viewport, "has_touch": True, "is_mobile": True}


@pytest.mark.parametrize("viewport", [PHONE, NARROW_PHONE], ids=["390", "320"])
def test_on_a_phone_the_position_lies_on_the_model_between_star_and_close(gl_page, folder_of, viewport):
    page, view = open_third_of_seven(gl_page, folder_of, **on_a_phone(viewport))
    counter, model = box_of(position(page, 3, 7)), box_of(view.locator(".pane-wrap"))
    star, close = box_of(view.locator(".about-top .star")), box_of(view.locator(".about-top .close"))

    assert counter["y"] + counter["height"] <= model["height"]
    assert star["x"] + star["width"] < counter["x"] and counter["x"] + counter["width"] < close["x"]
    assert abs(counter["x"] + counter["width"] / 2 - viewport["width"] / 2) <= 1
    expect(position(page, 3, 7)).not_to_have_css("background-color", "rgba(0, 0, 0, 0)")
    # The panel begins with the name
    assert box_of(view.locator("h2"))["y"] - box_of(view.locator(".about"))["y"] <= PANEL_TOP_SPACE_PX

    view.locator(".about").evaluate("about => about.scrollTo(0, about.scrollHeight)")

    assert view.locator(".about").evaluate("about => about.scrollTop") > 0
    assert box_of(position(page, 3, 7)) == counter

    nav_button(page, "Next").click()

    expect(position(page, 4, 7)).to_be_visible()


def test_on_a_phone_a_drag_that_begins_on_the_position_turns_the_model(gl_page, folder_of):
    page, view = open_third_of_seven(gl_page, folder_of, **on_a_phone(PHONE))
    counter, pane = box_of(position(page, 3, 7)), box_of(view.locator(".pane"))
    # Without the chip and the buttons: a drag that the chip takes selects its text, which changes pixels too
    model = {"x": pane["x"], "y": pane["y"] + pane["height"] / 4, "width": pane["width"], "height": pane["height"] / 2}
    wait_two_frames(page)
    before = page.screenshot(clip=model)

    page.mouse.move(counter["x"] + counter["width"] / 2, counter["y"] + counter["height"] / 2)
    page.mouse.down()
    page.mouse.move(counter["x"] + 120, counter["y"] + 80, steps=8)
    page.mouse.up()
    wait_two_frames(page)

    assert page.screenshot(clip=model) != before


def test_on_a_phone_a_single_file_has_no_position(sized_page, folder_of):
    folder_of("Scrap alone", {"only.stl": TRIANGLE_STL})
    page = sized_page(**on_a_phone(PHONE))

    view = open_large_view(page, "Scrap alone", "only.stl")

    expect(view.locator(".about-top .close")).to_be_visible()
    expect(view.locator(".position")).to_have_count(0)


def test_on_the_desktop_the_position_stays_in_the_panel_and_nothing_fades(gl_page, folder_of):
    page, view = open_third_of_seven(gl_page, folder_of)
    counter, about = box_of(position(page, 3, 7)), box_of(view.locator(".about"))
    star, close = box_of(view.locator(".about-top .star")), box_of(view.locator(".about-top .close"))

    assert about["x"] <= star["x"] < counter["x"] < close["x"]
    assert star["y"] <= counter["y"] and counter["y"] + counter["height"] <= star["y"] + star["height"]
    expect(position(page, 3, 7)).to_have_css("background-color", "rgba(0, 0, 0, 0)")
    expect(view.locator(".tool-row")).to_have_css("mask-image", "none")


def open_model_in_german(gl_page, folder_of, viewport):
    folder_of("Scrap fade", {"tall.stl": TALL_STL})
    page = gl_page(**on_a_phone(viewport))
    page.request.patch("/api/v1/me/prefs", data={"lang": "de"}, headers=API_HEADERS)
    open_large_view(page, "Scrap fade", "tall.stl")
    expect(model_size(page)).to_have_text(re.compile("mm$"))
    return page, page.locator(".viewer .tool-row")


def test_the_view_buttons_fade_only_while_more_follow(gl_page, folder_of):
    page, row = open_model_in_german(gl_page, folder_of, NARROW_PHONE)
    expect(row).to_have_css("mask-image", FADED)

    row.evaluate("row => row.scrollTo(row.scrollWidth, 0)")

    expect(row).to_have_css("mask-image", "none")
    last, bounds = box_of(row.get_by_role("button").last), box_of(row)
    assert last["x"] + last["width"] <= bounds["x"] + bounds["width"]

    row.evaluate("row => row.scrollTo(0, 0)")
    expect(row).to_have_css("mask-image", FADED)
    page.set_viewport_size({"width": 800, "height": 700})
    expect(row).to_have_css("mask-image", "none")
    page.set_viewport_size(NARROW_PHONE)
    expect(row).to_have_css("mask-image", FADED)


def expect_focus_ring_clear_of_the_fade(page, row, button):
    expect(button).to_be_focused()
    wait_two_frames(page)
    ring, bounds = button.bounding_box(), row.bounding_box()
    fade = 0 if row.evaluate("r => getComputedStyle(r).maskImage") == "none" else FADE_PX
    assert ring["x"] - FOCUS_RING_PX >= bounds["x"] - 0.5
    assert ring["x"] + ring["width"] + FOCUS_RING_PX <= bounds["x"] + bounds["width"] - fade + 0.5


@pytest.mark.parametrize("width", [320, 340, 360])
def test_a_view_button_focused_by_keyboard_is_clear_of_the_fade(gl_page, folder_of, width):
    page, row = open_model_in_german(gl_page, folder_of, {"width": width, "height": 640})
    buttons = row.get_by_role("button").all()
    tab_to(page, buttons[0])

    for button in buttons[:-1]:
        expect_focus_ring_clear_of_the_fade(page, row, button)
        page.keyboard.press("Tab")
    for button in reversed(buttons):
        expect_focus_ring_clear_of_the_fade(page, row, button)
        page.keyboard.press("Shift+Tab")


def open_model_with_failing_geometry(gl_page, folder_of, language, **answer):
    folder_of("Scrap missing", {"tall.stl": TALL_STL})
    page = gl_page()
    page.request.patch("/api/v1/me/prefs", data={"lang": language}, headers=API_HEADERS)
    page.route(GEOMETRY_REQUEST, lambda route: route.fulfill(**answer))
    open_large_view(page, "Scrap missing", "tall.stl")
    return page


@pytest.mark.parametrize("language, sentence", [
    ("de", "Die Datei ist gerade nicht erreichbar."), ("en", "The file is currently not reachable."),
])
def test_a_missing_file_is_explained_in_a_sentence(gl_page, folder_of, language, sentence):
    page = open_model_with_failing_geometry(gl_page, folder_of, language, status=404, json={"detail": "datei_fehlt"})

    expect(page.locator(".viewer .pane .none")).to_have_text(sentence)
    expect(page.locator(".viewer .model-size")).to_have_count(0)


def test_a_status_without_a_code_reads_as_a_failed_connection(gl_page, folder_of):
    page = open_model_with_failing_geometry(gl_page, folder_of, "en", status=500, body="Internal Server Error")

    expect(page.locator(".viewer .pane .none")).to_have_text("The server is not responding.")


def reported_as_simplified(body, triangles):
    """The same geometry, said to be a simplified one of a model with this many triangles."""
    length = struct.unpack_from("<I", body, 4)[0]
    meta = json.dumps({**json.loads(body[8:8 + length]), "tri": triangles}).encode()
    meta += b" " * (-len(meta) % 4)
    return body[:4] + struct.pack("<I", len(meta)) + meta + body[8 + length:]


@pytest.mark.parametrize("answer, sentence", [
    ({"status": 404, "json": {"detail": "datei_fehlt"}}, "The file is currently not reachable."),
    ({"status": 500, "body": "Internal Server Error"}, "The server is not responding."),
], ids=["code", "no code"])
def test_a_failed_full_resolution_is_explained_on_its_button(gl_page, folder_of, answer, sentence):
    folder_of("Scrap full", {"tall.stl": TALL_STL})
    page = gl_page()

    def serve(route):
        if "full=true" in route.request.url:
            return route.fulfill(**answer)
        route.fulfill(body=reported_as_simplified(route.fetch().body(), 2_000_000))

    page.route(GEOMETRY_REQUEST, serve)
    view = open_large_view(page, "Scrap full", "tall.stl")

    view.get_by_role("button", name="Full resolution").click()

    expect(view.locator(".tool-row").get_by_role("button", name=sentence)).to_be_visible()


CONNECTION_LOST = "internetdisconnected"
NO_CONNECTION = [
    ("de", "Der Server antwortet nicht.", "Volle Auflösung laden"),
    ("en", "The server is not responding.", "Load full resolution"),
]


@pytest.mark.parametrize("language, sentence, full_resolution", NO_CONNECTION)
def test_a_lost_connection_is_explained_in_the_pane(gl_page, folder_of, language, sentence, full_resolution):
    folder_of("Scrap offline", {"tall.stl": TALL_STL})
    page = gl_page()
    page.request.patch("/api/v1/me/prefs", data={"lang": language}, headers=API_HEADERS)
    page.route(GEOMETRY_REQUEST, lambda route: route.abort(CONNECTION_LOST))

    view = open_large_view(page, "Scrap offline", "tall.stl")

    expect(view.locator(".pane .none")).to_have_text(sentence)
    expect(view.locator(".model-size")).to_have_count(0)


@pytest.mark.parametrize("language, sentence, full_resolution", NO_CONNECTION)
def test_a_lost_connection_is_explained_on_the_full_resolution_button(gl_page, folder_of, language, sentence, full_resolution):
    folder_of("Scrap cut off", {"tall.stl": TALL_STL})
    page = gl_page()
    page.request.patch("/api/v1/me/prefs", data={"lang": language}, headers=API_HEADERS)

    def serve(route):
        if "full=true" in route.request.url:
            return route.abort(CONNECTION_LOST)
        route.fulfill(body=reported_as_simplified(route.fetch().body(), 2_000_000))

    page.route(GEOMETRY_REQUEST, serve)
    view = open_large_view(page, "Scrap cut off", "tall.stl")

    view.get_by_role("button", name=full_resolution).click()

    expect(view.locator(".tool-row").get_by_role("button", name=sentence)).to_be_visible()


def open_slicer_message(page, folder_of):
    folder_of("Scrap help", {"part.stl": TRIANGLE_STL})
    open_large_view(page, "Scrap help", "part.stl")
    return slicer_toast_link(page, "part.stl")


def press_by_keyboard(page, link):
    tab_to(page, link)
    page.keyboard.press("Enter")


def expect_help_that_stays(page):
    expect(heading(page, "Help")).to_be_visible()
    # A step back that undoes the link would arrive a moment later
    page.wait_for_timeout(LATE_ANSWER_MS)
    expect(heading(page, "Help")).to_be_visible()
    assert page.url.endswith("#/hilfe")


@pytest.mark.parametrize("press", [lambda page, link: link.click(), press_by_keyboard], ids=["mouse", "keyboard"])
def test_the_help_link_of_the_slicer_message_leads_to_the_help_page(page, folder_of, press):
    link = open_slicer_message(page, folder_of)

    press(page, link)

    expect_help_that_stays(page)
    expect(page.locator(".viewer")).to_have_count(0)
    expect(page.locator("[inert]")).to_have_count(0)
    page.go_back()
    expect(heading(page, "Scrap help")).to_be_visible()
    expect(page.locator(".viewer")).to_have_count(0)


def test_the_help_link_works_after_the_large_view_was_closed(page, folder_of):
    link = open_slicer_message(page, folder_of)
    page.keyboard.press("Escape")
    expect(page.locator(".viewer")).to_have_count(0)

    link.click()

    expect_help_that_stays(page)
    page.go_back()
    expect(heading(page, "Scrap help")).to_be_visible()


@pytest.mark.parametrize("click", [{"modifiers": ["Control"]}, {"modifiers": ["Meta"]}, {"modifiers": ["Shift"]},
                                   {"button": "middle"}], ids=["ctrl", "cmd", "shift", "middle"])
def test_a_help_link_opened_elsewhere_leaves_the_large_view_open(page, folder_of, click):
    link = open_slicer_message(page, folder_of)
    address = page.url
    # What the browser then does with such a click depends on the system, so the test keeps it from doing it
    page.evaluate("""() => addEventListener('click', click => {
        window.isTakenByTheApp = click.defaultPrevented; click.preventDefault(); })""")

    link.click(**click)
    wait_two_frames(page)

    assert not page.evaluate("window.isTakenByTheApp")
    expect(page.locator(".viewer")).to_have_count(1)
    assert page.url == address


def open_image(sized_page, folder_of, viewport, width, height):
    folder_of("Scrap image", {"photo.png": png(width, height)})
    page = sized_page(viewport=viewport)
    view = open_large_view(page, "Scrap image", "photo.png")
    image = view.locator(".pane img")
    expect(image).to_have_js_property("naturalWidth", width)
    return box_of(image), box_of(view.locator(".pane"))


@pytest.mark.parametrize("width, height", [(400, 1600), (1600, 400)], ids=["tall", "wide"])
@pytest.mark.parametrize("viewport", [SHORT_LANDSCAPES[0], PHONE, DESKTOP_WIDE], ids=["844", "390", "1440"])
def test_an_image_fits_completely_into_the_pane(sized_page, folder_of, viewport, width, height):
    image, pane = open_image(sized_page, folder_of, viewport, width, height)

    assert image["x"] >= pane["x"] and image["x"] + image["width"] <= pane["x"] + pane["width"] + 0.5
    assert image["y"] >= pane["y"] and image["y"] + image["height"] <= pane["y"] + pane["height"] + 0.5
    assert image["width"] / image["height"] == pytest.approx(width / height, rel=0.01)


def test_a_small_image_keeps_its_size_in_the_middle_of_the_pane(sized_page, folder_of):
    image, pane = open_image(sized_page, folder_of, DESKTOP_WIDE, 120, 80)

    assert (image["width"], image["height"]) == (120, 80)
    assert image["x"] + image["width"] / 2 == pytest.approx(pane["x"] + pane["width"] / 2, abs=1)
    assert image["y"] + image["height"] / 2 == pytest.approx(pane["y"] + pane["height"] / 2, abs=1)


# 0.15 mm a layer: the heights have none, one or two decimals, and the last one is not the longest
MANY_LAYERS = 1234
LAYERED_GCODE = "\n".join(line for layer in range(1, MANY_LAYERS + 1) for line in (
    ";LAYER_CHANGE", f";Z:{layer * 0.15:.2f}", f"G1 Z{layer * 0.15:.2f}", "G1 X0 Y0 E1", "G1 X40 Y0 E2",
    "G1 X40 Y30 E3", "G1 X0 Y30 E4", "G1 X0 Y0 E5"))
# The narrowest one that QA saw the layer text jump from above the slider to beside it
SMALL_LANDSCAPE = {"width": 568, "height": 320}
LAYER_VIEWPORTS = [SMALL_LANDSCAPE, *SHORT_LANDSCAPES, PHONE, DESKTOP_WIDE]


def open_layered_file(gl_page, folder_of, language="en", **options):
    folder_of("Scrap layered", {"tall.gcode": LAYERED_GCODE})
    page = gl_page(**options)
    page.request.patch("/api/v1/me/prefs", data={"lang": language}, headers=API_HEADERS)
    view = open_large_view(page, "Scrap layered", "tall.gcode")
    slider = view.locator(".layers input")
    expect(slider).to_have_value(str(MANY_LAYERS - 1))
    return page, view.locator(".layers output"), slider


@pytest.mark.parametrize("language", ["de", "en"])
@pytest.mark.parametrize("viewport", LAYER_VIEWPORTS, ids=["568", "844", "640", "390", "1440"])
def test_the_layer_slider_and_its_text_keep_their_place_at_every_layer(gl_page, folder_of, viewport, language):
    _, text, slider = open_layered_file(gl_page, folder_of, language, viewport=viewport)

    places = []
    for index in (0, MANY_LAYERS // 2, MANY_LAYERS - 1):
        slider.fill(str(index))
        expect(text).to_contain_text(f" {index + 1} / {MANY_LAYERS} ")
        places.append((box_of(slider), box_of(text)))

    assert places == [places[0]] * len(places)


def touch(session, kind, x=None, y=None):
    points = [] if x is None else [{"x": x, "y": y}]
    session.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})


@pytest.mark.parametrize("viewport", [SHORT_LANDSCAPES[0], SMALL_LANDSCAPE], ids=["844", "568"])
def test_a_drag_in_one_direction_never_takes_the_layer_back(gl_page, folder_of, viewport):
    page, _, slider = open_layered_file(gl_page, folder_of, "de", viewport=viewport, has_touch=True, is_mobile=True)
    slider.fill("0")
    slider.evaluate("""input => { window.draggedLayers = [];
        input.addEventListener('input', () => window.draggedLayers.push(+input.value)); }""")
    bounds = box_of(slider)
    middle = bounds["y"] + bounds["height"] / 2
    start, end = round(bounds["x"]) + 8, round(bounds["x"] + bounds["width"]) - 8
    session = page.context.new_cdp_session(page)

    touch(session, "touchStart", start, middle)
    for x in range(start + 1, end + 1):
        touch(session, "touchMove", x, middle)
    touch(session, "touchEnd")

    layers = page.evaluate("window.draggedLayers")
    assert layers[-1] > MANY_LAYERS * 0.9
    assert layers == sorted(layers)


# Near the start the text is several characters shorter than at the last layer
@pytest.mark.parametrize("share", [0.05, 0.7], ids=["start", "beyond-middle"])
@pytest.mark.parametrize("viewport", [SHORT_LANDSCAPES[0], SMALL_LANDSCAPE], ids=["844", "568"])
def test_two_taps_on_the_same_place_give_the_same_layer(gl_page, folder_of, viewport, share):
    page, _, slider = open_layered_file(gl_page, folder_of, "de", viewport=viewport, has_touch=True, is_mobile=True)
    bounds = box_of(slider)
    x, y = bounds["x"] + bounds["width"] * share, bounds["y"] + bounds["height"] / 2

    page.touchscreen.tap(x, y)
    expect(slider).not_to_have_value(str(MANY_LAYERS - 1))
    first = slider.input_value()
    page.touchscreen.tap(x, y)
    wait_two_frames(page)

    assert slider.input_value() == first


# 256 bytes in UTF-8, one more than a file name can have, so the server itself refuses the upload
UNBROKEN_NAME = "я" * 126 + ".stl"
SECOND_UNBROKEN_NAME = "ю" * 126 + ".stl"
SMALLEST_PHONE = {"width": 320, "height": 568}
WORDS_BROKEN_IN_TWO = r"""element => [...element.textContent.matchAll(/\S+/g)].filter(word => {
    const range = document.createRange();
    range.setStart(element.firstChild, word.index);
    range.setEnd(element.firstChild, word.index + word[0].length);
    return range.getClientRects().length > 1;
}).map(word => word[0])"""


def upload_from_the_header(page, *names):
    with page.expect_file_chooser() as chooser:
        page.locator("header").get_by_role("button", name="Upload").click()
    chooser.value.set_files([{"name": name, "mimeType": "model/stl", "buffer": TRIANGLE_STL.encode()}
                             for name in names])
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("button", name="Upload", exact=True).click()
    return dialog


def refused(name):
    return f"{name}: The file name is too long."


def expect_inside(box, outer):
    assert outer["x"] <= box["x"] and box["x"] + box["width"] <= outer["x"] + outer["width"], (box, outer)
    assert outer["y"] <= box["y"] and box["y"] + box["height"] <= outer["y"] + outer["height"], (box, outer)


def sideways_overflow(locator):
    return locator.evaluate("element => element.scrollWidth - element.clientWidth")


def upload_parts(dialog):
    return [dialog.locator("select"), dialog.locator("ul"), dialog.get_by_role("alert"),
            *dialog.get_by_role("button").all()]


@pytest.mark.parametrize("viewport", [DESKTOP_WIDE, PHONE], ids=["1440", "390"])
def test_a_refused_long_name_stays_inside_the_upload_dialog(sized_page, scrap_library, viewport):
    scrap_library("Scrap long upload")
    page = sized_page(viewport=viewport)
    open_folder(page, "Scrap long upload")

    dialog = upload_from_the_header(page, UNBROKEN_NAME)

    message = dialog.get_by_role("alert")
    expect(message).to_have_text(refused(UNBROKEN_NAME))
    outer = box_of(dialog)
    for part in upload_parts(dialog):
        expect_inside(box_of(part), outer)
    assert sideways_overflow(dialog) <= 0
    assert sideways_overflow(message) <= 0


# Letters from narrow to the widest, each two bytes in UTF-8 and therefore refused at this length
@pytest.mark.parametrize("touch", [False, True], ids=["mouse", "touch"])
@pytest.mark.parametrize("letter", ["я", "ж", "Щ"])
def test_a_refused_long_name_fits_the_smallest_phone_without_scrolling(sized_page, scrap_library, letter, touch):
    scrap_library("Scrap small upload")
    page = sized_page(viewport=SMALLEST_PHONE, has_touch=touch)
    open_folder(page, "Scrap small upload")
    name = letter * 126 + ".stl"

    dialog = upload_from_the_header(page, name)

    message = dialog.get_by_role("alert")
    expect(message).to_have_text(refused(name))
    outer = box_of(dialog)
    for part in upload_parts(dialog):
        expect_inside(box_of(part), outer)
    assert dialog.evaluate("element => element.scrollHeight - element.clientHeight") <= 0
    assert sideways_overflow(dialog) <= 0
    assert message.evaluate("element => element.scrollHeight - element.clientHeight") <= 0


# What the user sees just above the lower edge of the dialog, and just above the buttons
IS_COVERED_BY_THE_FOOTER = """dialog => {
    const box = dialog.getBoundingClientRect();
    const footer = dialog.querySelector('.welcome-foot').getBoundingClientRect();
    const background = element => getComputedStyle(element).backgroundColor;
    const isOpaque = background(dialog.querySelector('.welcome-foot')) === background(dialog);
    return isOpaque && [box.bottom - 3, footer.top + 3].every(y => [0.1, 0.5, 0.9].every(share =>
        document.elementFromPoint(footer.left + footer.width * share, y).closest('.welcome-foot')));
}"""


def test_the_buttons_stay_in_view_when_the_upload_dialog_has_to_scroll(sized_page, scrap_library):
    scrap_library("Scrap tall upload")
    page = sized_page(viewport=SMALLEST_PHONE, has_touch=True)
    open_folder(page, "Scrap tall upload")

    dialog = upload_from_the_header(page, "Щ" * 126 + ".stl", "Ш" * 126 + ".stl")

    message = dialog.get_by_role("alert")
    expect(message).to_contain_text(refused("Ш" * 126 + ".stl"))
    assert dialog.evaluate("element => element.scrollHeight - element.clientHeight") > 0
    footer = dialog.locator(".welcome-foot")
    buttons = dialog.get_by_role("button").all()
    for button in buttons:
        expect_inside(box_of(button), box_of(dialog))
    assert dialog.evaluate(IS_COVERED_BY_THE_FOOTER)

    dialog.evaluate("element => element.scrollTop = element.scrollHeight")

    for button in buttons:
        expect_inside(box_of(button), box_of(dialog))
    assert box_of(message)["y"] + box_of(message)["height"] <= box_of(footer)["y"]

    buttons[0].focus()
    for control in [dialog.locator("ul"), dialog.locator("select")]:
        page.keyboard.press("Shift+Tab")
        expect(control).to_be_focused()
        expect_inside(box_of(control), box_of(dialog))
        assert box_of(control)["y"] + box_of(control)["height"] <= box_of(footer)["y"]


# A phone on its side, so low that the file list of a new folder begins under the buttons
LANDSCAPE_PHONE = {"width": 568, "height": 320}


def test_tab_brings_the_file_list_above_the_buttons_on_a_low_screen(sized_page, scrap_library):
    scrap_library("Scrap low upload")
    page = sized_page(viewport=LANDSCAPE_PHONE, has_touch=True)
    open_folder(page, "Scrap low upload")
    with page.expect_file_chooser() as chooser:
        page.locator("header").get_by_role("button", name="Upload").click()
    chooser.value.set_files([{"name": letter * 126 + ".stl", "mimeType": "model/stl",
                              "buffer": TRIANGLE_STL.encode()} for letter in "ЩШ"])
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Upload to").select_option(value="")
    dialog.get_by_role("button", name="Upload", exact=True).click()
    expect(dialog.get_by_role("alert")).not_to_be_empty()
    dialog.locator("input").focus()
    dialog.evaluate("element => element.scrollTop = 0")

    page.keyboard.press("Tab")

    file_list = dialog.locator("ul")
    expect(file_list).to_be_focused()
    assert box_of(file_list)["y"] + box_of(file_list)["height"] <= box_of(dialog.locator(".welcome-foot"))["y"]


def test_each_refused_long_name_begins_on_its_own_line(sized_page, scrap_library):
    scrap_library("Scrap long uploads")
    page = sized_page(viewport=PHONE)
    open_folder(page, "Scrap long uploads")

    dialog = upload_from_the_header(page, UNBROKEN_NAME, SECOND_UNBROKEN_NAME)

    message = dialog.get_by_role("alert")
    expect(message).to_contain_text(refused(SECOND_UNBROKEN_NAME))
    # Compared exactly, because expect() treats a line break like a space
    assert message.inner_text() == f"{refused(UNBROKEN_NAME)}\n{refused(SECOND_UNBROKEN_NAME)}"
    assert sideways_overflow(dialog) <= 0


def test_the_message_after_a_partly_successful_upload_is_inside_the_screen(sized_page, scrap_library):
    scrap_library("Scrap part upload")
    page = sized_page(viewport=PHONE)
    open_folder(page, "Scrap part upload")

    upload_from_the_header(page, UNBROKEN_NAME, "short.stl")

    message = page.locator("#toasts").get_by_text(refused(UNBROKEN_NAME))
    expect(message).to_be_visible()
    expect(page.get_by_role("dialog")).to_have_count(0)
    screen = {"x": 0, "y": 0, **PHONE}
    expect_inside(box_of(message), screen)
    expect_inside(box_of(message.locator("xpath=..")), screen)
    assert sideways_overflow(message.locator("xpath=..")) <= 0


def test_the_link_of_a_long_message_is_not_broken_inside_a_word(sized_page, scrap_library):
    scrap_library("Scrap link target")
    scrap_library("Scrap link source", LONG_NAME)
    page = sized_page(viewport=PHONE)
    open_folder(page, "Scrap link source")
    choose_action(page, LONG_NAME, "Move")
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Move to").select_option(label="Scrap link target")

    dialog.get_by_role("button", name="Move", exact=True).click()

    link = page.locator("#toasts").get_by_role("link")
    expect(link).to_be_visible()
    assert link.evaluate(WORDS_BROKEN_IN_TWO) == []
