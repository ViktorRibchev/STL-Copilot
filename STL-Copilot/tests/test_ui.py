"""Browser tests for the main flows of the interface. Skipped when Playwright is not installed."""
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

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
START_PREFS = {"view": "kacheln", "welcomeOff": True, "previews": "aus"}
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
    entry(page, "move-me.stl").get_by_role("button", name="Move: move-me.stl").click()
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


def ask_to_delete_file(page, name):
    entry(page, name).get_by_role("button", name=f"Delete file: {name}").click()
    return confirmation(page, "Delete file?")


def delete_button(dialog):
    return dialog.get_by_role("button", name="Delete file", exact=True)


def click_red_button(button):
    """Clicks like a person who has read the question; an earlier click could be half of a double click."""
    expect(button).to_be_visible()
    button.page.wait_for_timeout(DOUBLE_CLICK_GUARD_MS)
    button.click()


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

    click_red_button(delete_button(ask_to_delete_file(page, "gone.stl")))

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
    expect(entry(page, "keep.stl").get_by_role("button", name="Delete file: keep.stl")).to_be_focused()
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


def move_under_the_red_button(page, opener):
    """Puts the button that asks exactly where the dialog then shows its red button."""
    opener.click()
    red = delete_button(confirmation(page, "Delete file?"))
    x, y = centre(red)
    page.keyboard.press("Escape")
    expect(page.locator("dialog")).to_have_count(0)
    opener.evaluate("""(element, [x, y]) => Object.assign(element.style, {
        position: 'fixed', zIndex: 1, left: `${x - element.offsetWidth / 2}px`, top: `${y - element.offsetHeight / 2}px`,
    })""", [x, y])
    assert centre(opener) == pytest.approx((x, y), abs=1)
    return x, y


@pytest.mark.parametrize("pointer, gap_ms", [("mouse", 60), ("mouse", 300), ("touch", 150)])
def test_the_second_click_of_a_double_click_deletes_nothing(new_page, signed_in_state, scrap_library, pointer, gap_ms):
    folder = scrap_library(f"Scrap double {pointer} {gap_ms}", "keep.stl")
    page = new_page(storage_state=signed_in_state, has_touch=True)
    open_folder(page, f"Scrap double {pointer} {gap_ms}")
    opener = entry(page, "keep.stl").get_by_role("button", name="Delete file: keep.stl")
    x, y = move_under_the_red_button(page, opener)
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
    page.get_by_role("main").get_by_role("button", name="Delete library and files").click()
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
    page.get_by_role("main").get_by_role("button", name="Delete library and files").click()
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

    click_red_button(delete_button(ask_to_delete_file(page, "stays.stl")))

    expect(page.get_by_text(REFUSED)).to_be_visible()
    expect(entry(page, "stays.stl")).to_be_visible()


def test_refused_library_deletion_shows_the_error_and_keeps_the_library(page, scrap_library):
    scrap_library("Scrap refused library")
    dialog = ask_to_delete_library(page, "Scrap refused library")
    refuse_deletions(page)
    library_name_field(dialog).fill("Scrap refused library")

    click_red_button(delete_library_button(dialog))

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
    opener = view.get_by_role("button", name=re.compile(f"^{button}"))
    dialog = confirmation(page, title)

    def open_dialog():
        opener.click()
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
    view.get_by_role("button", name=re.compile("^Delete file")).click()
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
        click_red_button(dialog.get_by_role("button", name=button, exact=True))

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
        page.locator("main .head .title button").last.click()
        expect(page.locator("dialog[open]")).to_be_visible()
        expect_dialog_fits(page)
        page.locator("dialog[open] button").first.click()

        page.locator(".card-tools .icon-btn").last.click()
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

    entry(page, "alpha.stl").get_by_role("button", name="Move: alpha.stl").click()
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
    entry(page, "clip_8mm.stl").get_by_role("button", name="Move: clip_8mm.stl").click()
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
    expect(chip).to_have_attribute("aria-current", "page")
    expect(current_links(page)).to_have_count(2)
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
