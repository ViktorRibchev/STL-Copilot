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
