"""The frontend in a real browser, served by the real application over the sample corpus."""

import json
import re
import socket
import threading
import time
import urllib.request
from urllib.parse import quote

import pytest
import uvicorn
from playwright.sync_api import expect, sync_playwright

from bff.server import create_app

pytestmark = pytest.mark.ui

PLACEHOLDER_DATE = "9000-01-01"
LOAD_ERROR = "Die Daten konnten nicht geladen werden."
ATTRIBUTION = "Datenquelle: RIS – Rechtsinformationssystem des Bundes, Bundeskanzleramt, CC BY 4.0"


@pytest.fixture(scope="module")
def site(sample_data):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(create_app(sample_data), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        assert thread.is_alive() and time.monotonic() < deadline, "server did not start"
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch()
        yield chromium
        chromium.close()


@pytest.fixture
def new_page(browser, site):
    """Factory for pages. Every test fails if one of its pages throws an uncaught error."""
    contexts, page_errors = [], []

    def make(**options):
        context = browser.new_context(base_url=site, **options)
        contexts.append(context)
        # Nothing but the application under test may be requested.
        context.route(lambda url: not url.startswith(site), lambda route: route.abort())
        page = context.new_page()
        page.set_default_timeout(5000)
        page.console_errors = []
        page.on("console", lambda msg: page.console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        return page

    yield make
    for context in contexts:
        context.close()
    assert page_errors == []


@pytest.fixture
def page(new_page):
    return new_page()


def get_json(site, path):
    with urllib.request.urlopen(site + path) as response:
        return json.load(response)


def law_url(abbrev, query=""):
    return f"/law/{quote(abbrev, safe='')}{query}"


def card(page, abbrev):
    return page.locator(".law-card").filter(has=page.locator(".abbrev", has_text=re.compile(f"^{re.escape(abbrev)}$")))


def version(page, date):
    return page.locator(f'.change-node[data-date="{date}"]')


def number(locator):
    return int(re.sub(r"\D", "", locator.inner_text()))


def fulfill_json(data, status=200):
    return lambda route: route.fulfill(status=status, content_type="application/json", body=json.dumps(data))


def edit_law(page, site, abbrev, **changes):
    """Answer the detail request of a law with changed fields."""
    law = get_json(site, f"/api/laws/{quote(abbrev, safe='')}")
    page.route(f"**/api/laws/{quote(abbrev, safe='')}", fulfill_json({**law, **changes}))


def tab_to(page, target, limit=30):
    for _ in range(limit):
        page.keyboard.press("Tab")
        if target.evaluate("el => el === document.activeElement"):
            return
    raise AssertionError("element not reached with the Tab key")


# --- list --------------------------------------------------------------------


def test_list_shows_one_card_per_law_and_totals_agree_with_the_api(page, site):
    meta, laws = get_json(site, "/api/meta"), get_json(site, "/api/laws")
    page.goto("/")
    expect(page.locator(".law-card")).to_have_count(len(laws))
    shown = {name: number(page.locator(f'[data-stat="{name}"] .hs-value')) for name in ("laws", "versions", "sections")}
    assert shown == {name: meta["counts"][name] for name in shown}
    assert shown == {
        "laws": len(laws),
        "versions": sum(law["versions"] for law in laws),
        "sections": sum(law["sections"] for law in laws),
    }


def test_header_totals_come_from_meta_not_from_the_list(page, site):
    meta = get_json(site, "/api/meta")
    meta["counts"].update(laws=1339, versions=23483, sections=58435)
    page.route("**/api/meta", fulfill_json(meta))
    page.goto("/")
    expect(page.locator('[data-stat="laws"] .hs-value')).to_have_text("1339")
    assert number(page.locator('[data-stat="versions"] .hs-value')) == 23483
    assert number(page.locator('[data-stat="sections"] .hs-value')) == 58435


def test_snapshot_date_is_visible_in_header_and_footer(page):
    page.goto("/")
    expect(page.locator("header")).to_contain_text(re.compile(r"Datenstand\s+15\.05\.2026"))
    expect(page.locator("footer")).to_contain_text("Datenstand 15.05.2026")


def test_card_opens_the_detail_page_under_an_encoded_url(page):
    page.goto("/")
    card(page, "AVO Verkehr 2017").click()
    expect(page.locator("h1")).to_have_text("AVO Verkehr 2017")
    expect(page.locator(".change-node")).to_have_count(2)
    assert page.url.endswith("/law/AVO%20Verkehr%202017")
    page.go_back()
    expect(page.locator(".law-card").first).to_be_visible()


def test_ctrl_click_on_a_card_opens_a_new_tab(page):
    page.goto("/")
    with page.context.expect_page() as opened:
        card(page, "AVO Verkehr 2017").click(modifiers=["Control"])
    expect(opened.value.locator(".change-node")).to_have_count(2)
    assert page.url.endswith("/")


def test_direct_load_of_an_encoded_url(page):
    page.goto("/law/AVO%20Verkehr%202017")
    expect(page.locator("h1")).to_have_text("AVO Verkehr 2017")
    expect(page.locator(".law-section")).to_have_count(2)


@pytest.mark.parametrize("abbrev", ["W. Sch. G.", "EKEG (GIRÄG 2003)", "BBT AG – Gesetz", "A&B 100% \"<i>'?#"])
def test_special_characters_survive_the_round_trip(page, site, abbrev):
    law = get_json(site, "/api/laws/ABGB")
    law["abbrev"] = abbrev
    requested = []

    def answer(route):
        requested.append(route.request.url)
        sections = [{"section_id": "§_1", "heading": "§ 1.", "body": "Text", "section_type": "Paragraf"}]
        fulfill_json(sections if "/sections" in route.request.url else law)(route)

    page.route("**/api/laws", fulfill_json([law]))
    page.route("**/api/laws/**", answer)
    page.goto("/")
    page.locator(".law-card").click()
    expect(page.locator("h1")).to_have_text(abbrev)
    version(page, "1812-01-01").click()
    expect(page.locator("#result h2")).to_have_text(f"{abbrev}: Fassung vom 1812-01-01")
    encoded = quote(abbrev, safe="()!*'")
    assert page.url.endswith(f"/law/{encoded}?to=1812-01-01")
    assert all(f"/api/laws/{encoded}" in url for url in requested)
    page.reload()
    expect(page.locator("h1")).to_have_text(abbrev)


def test_counts_on_card_and_detail_agree_for_every_law(page, site):
    for law in get_json(site, "/api/laws"):
        page.goto("/")
        entry = card(page, law["abbrev"])
        versions, sections = number(entry.locator(".card-versions")), number(entry.locator(".card-sections"))
        entry.click()
        expect(page.locator("#result h2")).to_be_visible()
        assert number(page.locator("#timeline-title")) == versions == page.locator(".change-node").count()
        assert number(page.locator(".section-count")) == sections == page.locator(".law-section").count()
        assert number(version(page, law["shown_fassung_vom"]).locator(".sections-count")) == sections
        expect(version(page, law["shown_fassung_vom"])).to_have_attribute("aria-pressed", "true")


def test_incomplete_laws_are_marked_with_text_on_the_card(page):
    page.goto("/")
    expect(card(page, "ASVG")).to_contain_text("unvollständig")
    expect(page.locator(".law-card", has_text="unvollständig")).to_have_count(1)


def test_sorting_by_sections(page):
    page.goto("/")
    button = page.get_by_role("button", name="Paragrafen")
    button.click()
    expect(button).to_have_attribute("aria-pressed", "true")
    expect(button).to_be_focused()
    counts = [int(re.sub(r"\D", "", text)) for text in page.locator(".card-sections").all_inner_texts()]
    assert counts == sorted(counts, reverse=True)


def test_large_list_renders_and_filters_quickly(page, site):
    template = get_json(site, "/api/laws")[0]
    laws = [{**template, "abbrev": f"Gesetz {n}", "name": f"Bundesgesetz Nummer {n}"} for n in range(1400)]
    page.route("**/api/laws", fulfill_json(laws))
    page.goto("/")
    expect(page.locator(".law-card")).to_have_count(300)
    expect(page.locator("#page-info")).to_have_text("Seite 1 von 5")
    page.get_by_role("searchbox").fill("nummer 139")
    expect(page.locator("#hit-count")).to_have_text("11 von 1400 Vorschriften", timeout=1500)


# --- search ------------------------------------------------------------------


def test_search_filters_and_announces_the_hits(page):
    page.goto("/")
    expect(page.locator(".law-card")).to_have_count(7)
    page.get_by_label("Vorschriften nach Abkürzung oder Titel durchsuchen").fill("VERKEHR")
    expect(page.locator(".law-card")).to_have_count(1)
    status = page.locator("#hit-count")
    expect(status).to_have_text("1 von 7 Vorschriften")
    expect(status).to_have_attribute("aria-live", "polite")


def test_search_without_hits_says_so(page):
    page.goto("/")
    page.get_by_role("searchbox").fill("qqq <b>")
    expect(page.locator("#law-list")).to_have_text("Keine Vorschrift gefunden für „qqq <b>“.")
    expect(page.locator("#hit-count")).to_have_text("0 von 7 Vorschriften")
    page.get_by_role("searchbox").fill("")
    expect(page.locator(".law-card")).to_have_count(7)


def test_search_from_a_detail_page_leads_to_the_filtered_list(page):
    page.goto("/law/ABGB")
    expect(page.locator("#result h2")).to_be_visible()
    field = page.get_by_role("searchbox")
    field.press_sequentially("verkehr", delay=60)
    expect(page.locator(".law-card")).to_have_count(1)
    expect(field).to_have_value("verkehr")
    expect(field).to_be_focused()
    assert page.url.endswith("/")


def test_pending_search_does_not_undo_a_click_on_a_card(page):
    page.goto("/")
    expect(page.locator(".law-card")).to_have_count(7)
    page.get_by_role("searchbox").press_sequentially("a")
    page.evaluate("document.querySelector('.law-card[href=\"/law/ABGB\"]').click()")
    page.wait_for_timeout(400)
    expect(page.locator("h1")).to_have_text("ABGB")


# --- versions ----------------------------------------------------------------


def test_badges_follow_the_status_from_the_api(page):
    page.goto("/law/ABGB")
    expect(version(page, "2026-01-01").locator(".badge")).to_have_text("Stand 15.05.2026")
    expect(version(page, "2026-01-01")).to_contain_text("Jüngste Fassung im Datenbestand")
    expect(version(page, "2028-07-01").locator(".badge")).to_have_text("künftig")
    expect(version(page, "1812-01-01").locator(".badge")).to_have_count(0)
    expect(page.locator("#result h2")).to_have_text("ABGB: Fassung vom 2026-01-01")


@pytest.mark.parametrize("path", ["/", "/law/ABGB", "/law/ABGB?from=1812-01-01&to=2028-07-01", "/impressum"])
def test_no_page_claims_that_a_version_is_current(page, path):
    page.goto(path)
    expect(page.locator(".loading")).to_have_count(0)
    html = page.content().lower()
    assert "aktuell" not in html
    if path != "/impressum":  # the Impressum says that the data do not show this
        assert "in kraft" not in html


def test_badges_do_not_depend_on_the_clock_of_the_reader(page):
    page.clock.set_fixed_time("2031-01-01T00:00:00Z")
    page.goto("/law/ABGB")
    expect(version(page, "2028-07-01").locator(".badge")).to_have_text("künftig")
    expect(version(page, "2026-01-01")).to_have_attribute("aria-pressed", "true")


def test_law_with_only_future_versions_opens_with_the_earliest(page):
    page.goto("/law/ElWG")
    expect(page.locator("#result h2")).to_have_text("ElWG: Fassung vom 2026-10-01")
    expect(version(page, "2026-10-01").locator(".badge")).to_have_text("künftig")


def test_placeholder_date_is_never_shown(page):
    page.goto(law_url("Weingesetz 2009"))
    expect(page.locator("#result h2")).to_have_text("Weingesetz 2009: Fassung vom 2023-07-21")

    def visible_text():
        titles = page.eval_on_selector_all(
            "[title], [aria-label]", "els => els.map(el => el.title + ' ' + el.ariaLabel).join(' ')")
        return " ".join([page.locator("body").inner_text(), page.locator("body").text_content(), titles, page.title()])

    assert PLACEHOLDER_DATE not in visible_text()
    node = version(page, PLACEHOLDER_DATE)
    expect(node.locator(".fassung-date")).to_contain_text("Inkrafttreten offen")
    expect(node.locator(".badge")).to_have_count(0)
    node.click()
    expect(page.locator("#result h2")).to_have_text("Weingesetz 2009: Fassung, Inkrafttreten offen")
    expect(page.locator("#result a")).to_have_count(0)
    assert PLACEHOLDER_DATE not in visible_text()
    page.locator("#diff-from").select_option(label="2009-11-18")
    expect(page.locator("#result h2")).to_have_text("Weingesetz 2009: Vergleich 2009-11-18 → Inkrafttreten offen")
    assert PLACEHOLDER_DATE not in visible_text()


def test_each_version_shows_its_own_sections_and_changes(page):
    page.goto("/law/UniStG")
    expect(version(page, "2008-01-01").locator(".sections-count")).to_have_text("1 Paragraf")
    expect(version(page, "1997-08-01").locator(".sections-count")).to_have_text("12 Paragrafen")
    tags = version(page, "2008-01-01").locator(".cs-tag")
    assert tags.all_inner_texts() == [f"§ {n}" for n in range(1, 9)]
    expect(version(page, "2008-01-01").locator(".cs-more")).to_have_text("+3 mehr")


def test_shown_version_links_to_ris(page, site):
    gsn = get_json(site, "/api/laws/ABGB")["gsn"]
    page.goto("/law/ABGB")
    link = page.get_by_role("link", name="Diese Fassung im RIS")
    expect(link).to_have_attribute(
        "href", "https://www.ris.bka.gv.at/GeltendeFassung.wxe"
                f"?Abfrage=Bundesnormen&Gesetzesnummer={gsn}&FassungVom=2026-01-01")
    expect(link).to_have_attribute("rel", "noopener")


def test_no_ris_link_without_a_gesetzesnummer(page, site):
    edit_law(page, site, "ABGB", gsn=None)
    page.goto("/law/ABGB")
    expect(page.locator("#result h2")).to_be_visible()
    expect(page.get_by_role("link", name="Diese Fassung im RIS")).to_have_count(0)


def test_line_breaks_in_the_text_are_kept(page):
    body = "(1) Es gilt gemäß Abs. (2):\n1. erstens\n2. zweitens\n(2) Zweiter Absatz"
    page.route("**/sections?*", fulfill_json(
        [{"section_id": "§_1", "heading": "§ 1.", "body": body, "section_type": "Paragraf"}]))
    page.goto("/law/ABGB")
    expect(page.locator(".absatz")).to_have_count(2)
    lines = page.locator(".absatz").first.inner_text().split("\n")
    assert lines == ["(1) Es gilt gemäß Abs. (2):", "1. erstens", "2. zweitens"]
    line_height = page.locator(".absatz").last.bounding_box()["height"]
    assert page.locator(".absatz").first.bounding_box()["height"] > 2 * line_height


def test_jump_list_scrolls_to_the_section(new_page):
    page = new_page(viewport={"width": 1366, "height": 400})
    page.goto("/law/UniStG?to=1997-08-01")
    target = page.locator(".law-section").filter(has_text="§ 12.")
    expect(target).not_to_be_in_viewport()
    page.get_by_label("Springe zu").select_option(label="§ 12.")
    expect(target).to_be_in_viewport()


def test_data_is_escaped_everywhere(page, site):
    evil = "\"><img src=x onerror=\"document.title='xss'\">'&"
    law = get_json(site, "/api/laws/ABGB")
    versions = [{**v, "aenderung": evil, "changed_sections": [evil], "changed_count": 1} for v in law["versions_list"]]
    edit_law(page, site, "ABGB", name=evil, versions_list=versions)
    page.route("**/sections?*", fulfill_json(
        [{"section_id": evil, "heading": evil, "body": evil, "section_type": evil}]))
    page.goto("/law/ABGB")
    expect(page.locator(".absatz")).to_have_text(evil)
    expect(page.locator(".full-name")).to_have_text(evil)
    expect(page.locator(".bgbl").first).to_have_text(evil)
    expect(page.locator("img")).to_have_count(0)
    page.route("**/api/laws", fulfill_json([{**law, "abbrev": evil, "name": evil}]))
    page.goto("/")
    expect(page.locator(".law-card .abbrev")).to_have_text(evil)
    expect(page.locator(".law-name")).to_have_attribute("title", evil)
    expect(page.locator("img")).to_have_count(0)


def test_esc_handles_zero_and_missing_values(page):
    page.goto("/")
    result = page.evaluate("import('/js/render.js').then(m => [0, null, undefined, `&<>\"'`].map(m.esc))")
    assert result == ["0", "", "", "&amp;&lt;&gt;&quot;&#39;"]


# --- diff --------------------------------------------------------------------


def expect_abgb_diff(page):
    expect(page.locator("#result h2")).to_have_text("ABGB: Vergleich 1812-01-01 → 2026-01-01")
    changed = page.locator(".diff-section").filter(has_text="§ 2.")
    expect(changed).to_contain_text("geändert")
    expect(changed.locator(".diff-line-removed")).to_have_text("- Text 2")
    expect(changed.locator(".diff-line-added")).to_have_text("+ neu gefasst")


def test_two_versions_chosen_in_the_selects_are_compared(page):
    page.goto("/law/ABGB")
    page.get_by_label("Von").select_option("1812-01-01")
    expect_abgb_diff(page)
    expect(page.locator(".diff-stats")).to_have_text(re.compile(
        r"2 Paragrafen geändert,\s+2 Absätze hinzugefügt,\s+1 entfernt"))
    assert page.url.endswith("/law/ABGB?from=1812-01-01&to=2026-01-01")
    page.reload()
    expect_abgb_diff(page)
    expect(page.locator('.change-node[aria-pressed="true"]')).to_have_count(2)


def test_click_shows_a_version_and_shift_click_compares(page):
    page.goto("/law/ABGB")
    version(page, "1812-01-01").click()
    expect(page.locator("#result h2")).to_have_text("ABGB: Fassung vom 1812-01-01")
    expect(page.locator('.change-node[aria-pressed="true"]')).to_have_count(1)
    version(page, "2026-01-01").click(modifiers=["Shift"])
    expect_abgb_diff(page)
    expect(page.locator('.change-node[aria-pressed="true"]')).to_have_count(2)
    version(page, "2028-07-01").click()
    expect(page.locator("#result h2")).to_have_text("ABGB: Fassung vom 2028-07-01")


def test_added_and_removed_sections_are_labelled(page):
    page.goto("/law/ABGB?from=1812-01-01&to=2028-07-01")
    expect(page.locator(".diff-section").filter(has_text="§ 4.")).to_contain_text("hinzugefügt")
    page.goto("/law/ABGB?from=2028-07-01&to=1812-01-01")
    expect(page.locator(".diff-section").filter(has_text="§ 4.")).to_contain_text("entfernt")


def test_diff_without_differences_says_so(page):
    page.route("**/diff?*", fulfill_json({"law_abbrev": "ABGB", "changed_sections": [], "unchanged_sections": []}))
    page.goto("/law/ABGB?from=1812-01-01&to=2026-01-01")
    expect(page.locator("#result")).to_contain_text("Keine Unterschiede zwischen diesen Fassungen.")


def mock_diff(page, old_body, new_body):
    page.route("**/diff?*", fulfill_json({"law_abbrev": "ABGB", "unchanged_sections": [], "changed_sections": [
        {"section_id": "§_1", "heading": "§ 1.", "change": "modified", "old_body": old_body, "new_body": new_body}]}))
    page.goto("/law/ABGB?from=1812-01-01&to=2026-01-01")


def test_diff_marks_words_within_the_changed_paragraph_only(page):
    mock_diff(page, "(1) Gleich.\n(2) Die Frist beträgt drei Wochen.\n(3) Ende.",
              "(1) Gleich.\n(2) Die Frist beträgt vier Wochen.\n(3) Ende.\n(4) Neu.")
    expect(page.locator(".diff-line")).to_have_count(5)
    assert page.locator(".diff-line").all_inner_texts() == [
        "  (1) Gleich.",
        "- (2) Die Frist beträgt drei Wochen.",
        "+ (2) Die Frist beträgt vier Wochen.",
        "  (3) Ende.",
        "+ (4) Neu.",
    ]
    assert page.locator(".diff-line del").all_inner_texts() == ["drei"]
    assert page.locator(".diff-line ins").all_inner_texts() == ["vier"]


def test_very_long_paragraphs_are_compared_without_word_marks(page):
    mock_diff(page, " ".join(f"alt{n}" for n in range(40000)), " ".join(f"neu{n}" for n in range(40000)))
    expect(page.locator(".diff-line-removed")).to_contain_text("- alt0 alt1")
    expect(page.locator(".diff-line-added")).to_contain_text("+ neu0 neu1")
    expect(page.locator(".diff-line del, .diff-line ins")).to_have_count(0)


# --- completeness ------------------------------------------------------------


def test_incomplete_history_lists_the_missing_versions(page):
    page.goto("/law/ASVG")
    note = page.locator(".incomplete-note")
    expect(note).to_contain_text(re.compile(
        r"Versionsgeschichte unvollständig: 2 Fassungen\s+fehlen laut Abgleich mit dem RIS"))
    expect(note).to_contain_text("1957-01-01, 1958-02-08")


def test_long_lists_of_missing_versions_are_cut(page, site):
    edit_law(page, site, "ASVG", completeness_evidence="second_harvest",
             missing_versions=[f"19{n}-01-01" for n in range(60, 73)])
    page.goto("/law/ASVG")
    note = page.locator(".incomplete-note")
    expect(note).to_contain_text("laut einem zweiten Datenabzug")
    expect(note).to_contain_text("1969-01-01 und 3 weitere")
    expect(note).not_to_contain_text("1970-01-01")


def test_checked_and_unchecked_laws_say_so(page):
    page.goto("/law/ABGB")
    expect(page.locator(".completeness-note")).to_have_text("Fassungsdaten mit dem RIS abgeglichen")
    page.goto("/law/UniStG")
    expect(page.locator(".completeness-note")).to_have_text("Fassungsdaten nicht mit dem RIS abgeglichen")


# --- failures ----------------------------------------------------------------


def test_excluded_law_is_reported_as_unavailable(page):
    page.goto("/law/VStG%201950")
    alert = page.get_by_role("alert")
    expect(alert).to_contain_text("Diese Vorschrift ist im Datenbestand nicht verfügbar.")
    expect(alert).to_contain_text("Verzeichnis enthält kein lesbares Git-Repository.")
    expect(page.locator("h1")).to_have_text("VStG 1950")


def test_unknown_law_is_reported_with_a_way_back(page):
    page.goto("/law/Nichtvorhanden")
    expect(page.get_by_role("alert")).to_have_text("Diese Vorschrift ist im Datenbestand nicht enthalten.")
    page.locator("main").get_by_role("link", name="Alle Vorschriften").click()
    expect(page.locator(".law-card")).to_have_count(7)


def test_law_without_versions_shows_an_empty_state(page, site):
    edit_law(page, site, "ABGB", versions=0, versions_count=0, versions_list=[],
             newest_fassung_vom=None, latest_fassung_vom=None, shown_fassung_vom=None)
    page.goto("/law/ABGB")
    expect(page.locator("main")).to_contain_text("Für diese Vorschrift sind keine Fassungen gespeichert.")
    expect(page.locator(".loading")).to_have_count(0)


FAILURES = {
    "network": lambda route: route.abort(),
    "500": fulfill_json({"error": {"code": "corpus_error", "message": "kaputt"}}, status=500),
    "not json": lambda route: route.fulfill(status=200, content_type="text/html", body="<html>Wartung</html>"),
    "gateway": lambda route: route.fulfill(status=502, content_type="text/html", body="Bad Gateway"),
}


@pytest.mark.parametrize("failure", FAILURES)
def test_list_that_cannot_be_loaded_can_be_retried(page, failure):
    page.route("**/api/laws", FAILURES[failure])
    page.goto("/")
    expect(page.get_by_role("alert")).to_contain_text(LOAD_ERROR)
    page.unroute("**/api/laws")
    page.get_by_role("button", name="Erneut versuchen").click()
    expect(page.locator(".law-card")).to_have_count(7)
    expect(page.get_by_role("alert")).to_have_count(0)


def test_retry_bypasses_the_browser_cache(page):
    """The server lets browsers keep API responses for five minutes, errors included."""
    page.add_init_script("""
        window.cacheModes = [];
        const original = window.fetch;
        window.fetch = (url, options) => {
          if (url === '/api/laws') window.cacheModes.push(options.cache);
          return original(url, options);
        };""")
    page.route("**/api/laws", FAILURES["500"])
    page.goto("/")
    page.get_by_role("button", name="Erneut versuchen").click()
    expect(page.get_by_role("alert")).to_be_visible()
    assert page.evaluate("window.cacheModes") == ["default", "reload"]


def test_detail_that_cannot_be_loaded_can_be_retried(page):
    page.route("**/api/laws/ABGB", FAILURES["network"])
    page.goto("/law/ABGB")
    expect(page.get_by_role("alert")).to_contain_text(LOAD_ERROR)
    page.unroute("**/api/laws/ABGB")
    page.get_by_role("button", name="Erneut versuchen").click()
    expect(page.locator(".change-node")).to_have_count(3)


def test_failed_text_request_leaves_the_timeline_usable(page):
    page.route("**/sections?date=2026-01-01", FAILURES["500"])
    page.goto("/law/ABGB")
    alert = page.locator("#result").get_by_role("alert")
    expect(alert).to_contain_text(LOAD_ERROR)
    expect(alert).not_to_contain_text("corpus_error")
    version(page, "1812-01-01").click()
    expect(page.locator(".law-section")).to_have_count(2)
    version(page, "2026-01-01").click()
    expect(alert).to_be_visible()
    page.unroute("**/sections?date=2026-01-01")
    page.get_by_role("button", name="Erneut versuchen").click()
    expect(page.locator(".law-section")).to_have_count(3)


def test_unknown_version_in_the_address_is_reported(page):
    page.goto("/law/ABGB?from=1999-09-09")
    expect(page.locator("#result").get_by_role("alert")).to_contain_text("keine Fassung vom 1999-09-09")
    version(page, "1812-01-01").click()
    expect(page.locator(".law-section")).to_have_count(2)


def test_slow_answer_does_not_replace_a_later_choice(page):
    held = []
    page.route("**/sections?date=1812-01-01", lambda route: held.append(route))
    page.goto("/law/ABGB")
    version(page, "1812-01-01").click()
    expect(page.locator("#result").get_by_role("status")).to_contain_text("Wird geladen …")
    version(page, "2028-07-01").click()
    expect(page.locator(".law-section")).to_have_count(4)
    with page.expect_response("**/sections?date=1812-01-01"):
        held[0].continue_()
    page.wait_for_timeout(100)
    expect(page.locator("#result h2")).to_have_text("ABGB: Fassung vom 2028-07-01")


@pytest.mark.parametrize("path", ["/gibt-es-nicht", "/law/a/b", "/law/%E0%A4%A"])
def test_unknown_address_shows_a_not_found_page(page, path):
    page.goto(path)
    expect(page.locator("h1")).to_have_text("Seite nicht gefunden.")
    expect(page.get_by_role("alert")).to_be_visible()
    page.get_by_role("link", name="Zur Startseite").click()
    expect(page.locator(".law-card")).to_have_count(7)


@pytest.mark.parametrize("path,request_url", [
    ("/", "**/api/laws"), ("/law/ABGB", "**/api/laws/ABGB"),
    ("/law/ABGB", "**/sections?*"), ("/law/ABGB?from=1812-01-01&to=2026-01-01", "**/diff?*"),
])
def test_loading_is_announced(page, path, request_url):
    held = []
    page.route(request_url, lambda route: held.append(route))
    page.goto(path)
    status = page.locator(".loading")
    expect(status).to_contain_text("Wird geladen …")
    expect(status).to_have_attribute("role", "status")
    expect(page.locator("h1")).to_have_count(1)
    held[0].continue_()
    expect(status).to_have_count(0)


# --- accessibility and layout ------------------------------------------------


def test_keyboard_opens_a_law_and_selects_versions(page):
    page.goto("/")
    entry = card(page, "ABGB")
    expect(entry).to_be_visible()
    page.get_by_role("searchbox").focus()
    tab_to(page, entry)
    page.keyboard.press("Enter")
    expect(page.locator("h1")).to_be_focused()
    expect(page.locator("h1")).to_have_text("ABGB")

    oldest, future = version(page, "1812-01-01"), version(page, "2028-07-01")
    tab_to(page, oldest)
    assert oldest.evaluate("el => getComputedStyle(el).outlineStyle") == "solid"
    page.keyboard.press("Enter")
    expect(oldest).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#result h2")).to_have_text("ABGB: Fassung vom 1812-01-01")
    expect(oldest).to_be_focused()
    future.focus()
    page.keyboard.press("Space")
    expect(future).to_have_attribute("aria-pressed", "true")
    expect(oldest).to_have_attribute("aria-pressed", "false")
    expect(page.locator("#result h2")).to_have_text("ABGB: Fassung vom 2028-07-01")


def test_skip_link_leads_to_the_content_of_the_same_page(page):
    page.goto("/law/ABGB")
    expect(page.locator("#result h2")).to_be_visible()
    page.keyboard.press("Tab")
    expect(page.get_by_role("link", name="Zum Inhalt springen")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator("#content")).to_be_focused()
    assert page.url.endswith("/law/ABGB#content")
    expect(page.locator("#result h2")).to_be_visible()


def test_every_view_has_one_heading_a_title_and_labelled_controls(page):
    titles = set()
    for path in ("/", "/law/ABGB", "/impressum", "/law/Nichtvorhanden", "/gibt-es-nicht"):
        page.goto(path)
        expect(page.locator(".loading")).to_have_count(0)
        expect(page.locator("h1")).to_have_count(1)
        titles.add(page.title())
        for landmark in ("banner", "navigation", "main", "contentinfo"):
            expect(page.get_by_role(landmark)).to_have_count(1)
        unlabelled = page.eval_on_selector_all(
            "input, select", "els => els.filter(el => !el.labels.length).map(el => el.id)")
        assert unlabelled == []
    assert len(titles) == 5
    assert page.locator("html").get_attribute("lang") == "de"


def test_theme_button_names_its_effect_and_is_remembered(page):
    page.emulate_media(color_scheme="dark")
    page.goto("/")
    page.get_by_role("button", name="Zum hellen Farbschema wechseln").click()
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    page.reload()
    expect(page.get_by_role("button", name="Zum dunklen Farbschema wechseln")).to_be_visible()


CONTRAST = """() => {
  const canvas = document.createElement('canvas').getContext('2d', { willReadFrequently: true });
  const rgba = (color) => {
    canvas.clearRect(0, 0, 1, 1); canvas.fillStyle = color; canvas.fillRect(0, 0, 1, 1);
    const [r, g, b, a] = canvas.getImageData(0, 0, 1, 1).data; return [r, g, b, a / 255];
  };
  const luminance = (rgb) => {
    const [r, g, b] = rgb.map(v => v / 255).map(v => v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const background = (el) => {
    const layers = [];
    for (let node = el; node; node = node.parentElement) layers.unshift(rgba(getComputedStyle(node).backgroundColor));
    return layers.reduce((under, [r, g, b, a]) => under.map((v, i) => v * (1 - a) + [r, g, b][i] * a), [255, 255, 255]);
  };
  const low = [];
  for (const el of document.querySelectorAll('body *')) {
    const ownText = [...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim());
    if (!ownText || !el.checkVisibility()) continue;
    const pair = [luminance(rgba(getComputedStyle(el).color).slice(0, 3)), luminance(background(el))].sort((a, b) => b - a);
    const ratio = (pair[0] + 0.05) / (pair[1] + 0.05);
    if (ratio < 4.5) low.push(`${el.tagName}.${el.className}: ${ratio.toFixed(2)}`);
  }
  return [...new Set(low)];
}"""


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_text_contrast_is_sufficient(new_page, theme):
    page = new_page(color_scheme=theme, reduced_motion="reduce")
    for path in ("/", "/law/ASVG", "/law/ABGB?from=1812-01-01&to=2028-07-01", "/impressum", "/law/Nichtvorhanden"):
        page.goto(path)
        expect(page.locator(".loading")).to_have_count(0)
        assert page.evaluate(CONTRAST) == [], path


@pytest.mark.parametrize("path", [
    "/", "/law/AVO%20Verkehr%202017", "/law/ASVG", "/law/ABGB?from=1812-01-01&to=2028-07-01", "/impressum"])
def test_no_horizontal_scrolling_on_a_phone(new_page, path):
    page = new_page(viewport={"width": 360, "height": 740})
    page.goto(path)
    expect(page.locator(".loading")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    for control in (page.get_by_role("searchbox"), page.locator("#theme-toggle")):
        box = control.bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= 360


def test_long_words_and_notes_wrap_on_a_phone(new_page, site):
    page = new_page(viewport={"width": 360, "height": 740})
    law = get_json(site, "/api/laws/ABGB")
    versions = [{**v, "aenderung": "BGBl. " * 60} for v in law["versions_list"]]
    edit_law(page, site, "ABGB", name="Donaudampfschifffahrt" * 12, versions_list=versions)
    page.route("**/sections?*", fulfill_json(
        [{"section_id": "§_1", "heading": "Überschrift" * 20, "body": "x" * 900, "section_type": "Paragraf"}]))
    page.goto("/law/ABGB")
    expect(page.locator(".absatz")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")


def test_reduced_motion_stops_the_spinner(new_page):
    for preference, animation in (("reduce", "none"), ("no-preference", "spin")):
        page = new_page(reduced_motion=preference)
        page.route("**/api/laws", lambda route: None)
        page.goto("/")
        spinner = page.locator(".spinner")
        expect(spinner).to_be_visible()
        assert spinner.evaluate("el => getComputedStyle(el).animationName") == animation


def test_no_console_errors_or_csp_violations(page):
    for path in ("/", "/law/ABGB", "/law/ABGB?from=1812-01-01&to=2028-07-01", "/impressum"):
        page.goto(path)
        expect(page.locator(".loading")).to_have_count(0)
        assert page.locator("main [style], main [onclick], main [onchange]").count() == 0
    assert page.console_errors == []


# --- provenance --------------------------------------------------------------


@pytest.mark.parametrize("path", ["/", "/law/ABGB", "/impressum", "/gibt-es-nicht"])
def test_footer_names_source_and_licence_on_every_page(page, path):
    page.goto(path)
    footer = page.locator("footer")
    expect(footer).to_contain_text("Datenstand 15.05.2026")
    expect(footer).to_contain_text("Datenquelle: RIS – Rechtsinformationssystem des Bundes, Bundeskanzleramt")
    expect(footer).to_contain_text("Keine amtliche Fassung, keine Gewähr")
    expect(footer.locator('a[href="https://www.ris.bka.gv.at/"][rel="noopener"]')).to_have_count(1)
    expect(footer.locator('a[href="https://creativecommons.org/licenses/by/4.0/deed.de"]')).to_have_text("CC BY 4.0")
    expect(footer.locator('a[href="/impressum"]')).to_have_count(1)


def test_impressum_states_source_licence_and_data_status(page):
    page.goto("/")
    page.locator("header").get_by_role("link", name="Impressum").click()
    main = page.locator("main")
    expect(page.locator("h1")).to_have_text("Impressum")
    expect(page.locator("h1")).to_be_focused()
    expect(main.get_by_text(ATTRIBUTION, exact=True)).to_be_visible()
    expect(main.locator('a[href="https://creativecommons.org/licenses/by/4.0/deed.de"]')).to_contain_text("CC BY 4.0")
    expect(main).to_contain_text("Datenstand: 15.05.2026")
    expect(main).to_contain_text("7 Vorschriften mit 15 Fassungen")
    expect(main).to_contain_text("Nicht in den Datenbestand aufgenommen: 3 Vorschriften")
    page.locator("summary").click()
    excluded = page.locator("details li")
    expect(excluded).to_have_count(3)
    expect(excluded.filter(has_text="VStG 1950")).to_contain_text("keine lesbaren Daten")
    expect(excluded.filter(has_text="AAV")).to_contain_text("jüngste Fassungen fehlen")


def test_impressum_keeps_the_legal_notice_when_the_data_cannot_be_loaded(page):
    page.route("**/api/meta", FAILURES["network"])
    page.goto("/impressum")
    expect(page.get_by_role("alert")).to_contain_text(LOAD_ERROR)
    expect(page.locator("main")).to_contain_text("Offenlegung gemäß § 25 Mediengesetz")
    expect(page.locator("main")).to_contain_text(ATTRIBUTION)
    page.unroute("**/api/meta")
    page.get_by_role("button", name="Erneut versuchen").click()
    expect(page.locator("main")).to_contain_text("Datenstand: 15.05.2026")


def test_tables_render_as_real_tables(page, base_url):
    page.goto(f"{base_url}/law/ABGB")
    table = page.locator(".law-table").first
    expect(table).to_be_visible()
    header = table.locator("thead tr").first.locator("th")
    expect(header.nth(0)).to_have_text("Rubrik")
    expect(header.nth(0)).to_have_attribute("rowspan", "2")
    expect(header.nth(1)).to_have_text("Jahr")
    expect(header.nth(1)).to_have_attribute("colspan", "3")
    # Second header row carries the years, the data rows are below it.
    expect(table.locator("thead tr").nth(1).locator("th").nth(0)).to_have_text("2026")
    expect(table.locator("tbody tr").first.locator("td").nth(0)).to_have_text("01")
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")


def test_pagination_keeps_dom_small_and_search_covers_all_laws(page, base_url):
    import json as _json

    fake = [{"abbrev": f"LAW{i:04d}", "name": f"Testgesetz {i:04d}", "versions": 2, "sections": 5,
             "shown_fassung_vom": "2025-01-01", "latest_fassung_vom": "2025-01-01",
             "newest_fassung_vom": "2025-01-01", "synthetic": False, "completeness": "complete"}
            for i in range(1, 701)]

    def route_list(route):
        route.fulfill(status=200, content_type="application/json", body=_json.dumps(fake))

    page.route("**/api/laws", route_list)
    page.goto(base_url)
    expect(page.locator("a.law-card")).to_have_count(300)
    expect(page.locator("#page-info")).to_have_text("Seite 1 von 3")
    page.locator('button[data-page="next"]').click()
    expect(page.locator("#page-info")).to_have_text("Seite 2 von 3")
    expect(page.locator("a.law-card").first).to_contain_text("LAW0301")
    # Search across all 700, not just the current page.
    page.fill("#search", "LAW0699")
    expect(page.locator("a.law-card")).to_have_count(1)
    expect(page.locator("a.law-card").first).to_contain_text("LAW0699")
