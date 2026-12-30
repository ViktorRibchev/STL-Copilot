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

from playwright.sync_api import Dialog, expect, sync_playwright  # noqa: E402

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
    "Workshop/Sorting/delete-me.stl",
    "Workshop/Sorting/keep-me.stl",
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


def delete_file(page, name, answer):
    """Presses Delete and answers the question; returns the question."""
    questions = []

    def reply(dialog):
        questions.append(dialog.message)
        answer(dialog)

    page.once("dialog", reply)
    entry(page, name).get_by_role("button", name=f"Delete file: {name}").click()
    assert len(questions) == 1
    return questions[0]


def test_confirmed_delete_removes_the_file(page, library):
    open_folder(page, "Workshop", "Sorting")

    assert "delete-me.stl" in delete_file(page, "delete-me.stl", Dialog.accept)

    expect(entry(page, "delete-me.stl")).to_have_count(0)
    assert not (library / "Workshop/Sorting/delete-me.stl").exists()


def test_cancelled_delete_keeps_the_file(page, library):
    open_folder(page, "Workshop", "Sorting")
    deletions = []
    page.on("request", lambda request: request.method == "DELETE" and deletions.append(request.url))

    delete_file(page, "keep-me.stl", Dialog.dismiss)

    page.reload()
    expect(entry(page, "keep-me.stl")).to_be_visible()
    assert not deletions
    assert (library / "Workshop/Sorting/keep-me.stl").is_file()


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
