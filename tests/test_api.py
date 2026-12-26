"""The web API: counts agree everywhere, every listed law opens, failures say why."""

import subprocess

import pytest
from fastapi.testclient import TestClient

from bff.server import StaleIndexError, create_app
from tests.conftest import SNAPSHOT


@pytest.fixture(scope="module")
def client(sample_data):
    return TestClient(create_app(sample_data))


def test_list_and_detail_report_the_same_counts_for_every_law(client):
    laws = client.get("/api/laws").json()
    assert laws
    for law in laws:
        detail = client.get(f"/api/laws/{law['abbrev']}").json()
        assert detail["versions_count"] == law["versions"] == len(detail["versions_list"])
        assert detail["sections"] == law["sections"]
        sections = client.get(f"/api/laws/{law['abbrev']}/sections", params={"date": law["shown_fassung_vom"]}).json()
        assert len(sections) == law["sections"]


def test_no_listed_law_has_zero_versions_or_zero_sections(client):
    for law in client.get("/api/laws").json():
        assert law["versions"] > 0 and law["sections"] > 0, law["abbrev"]


def test_every_version_of_every_law_can_be_opened(client):
    for law in client.get("/api/laws").json():
        for v in client.get(f"/api/laws/{law['abbrev']}").json()["versions_list"]:
            res = client.get(f"/api/laws/{law['abbrev']}/sections", params={"date": v["fassung_vom"]})
            assert res.status_code == 200
            assert len(res.json()) == v["sections"] > 0


def test_meta_matches_the_list(client):
    meta = client.get("/api/meta").json()
    laws = client.get("/api/laws").json()
    assert meta["snapshot_date"] == SNAPSHOT
    assert meta["counts"]["laws"] == len(laws)
    assert meta["counts"]["versions"] == sum(law["versions"] for law in laws)
    assert meta["counts"]["sections"] == sum(law["sections"] for law in laws)
    assert meta["source"]["licence"] == "CC BY 4.0"
    assert "Bundeskanzleramt" in meta["source"]["publisher"]


def test_multi_word_abbreviation_end_to_end(client):
    law = next(e for e in client.get("/api/laws").json() if e["abbrev"] == "AVO Verkehr 2017")
    assert (law["versions"], law["sections"], law["newest_fassung_vom"]) == (2, 2, "2021-11-27")
    assert law["name"] == "ArbeitnehmerInnenschutzverordnung Verkehr 2017"
    assert client.get("/api/laws/AVO%20Verkehr%202017").json()["versions_count"] == 2


def test_version_status_follows_the_snapshot(client):
    abgb = {v["fassung_vom"]: v["status"] for v in client.get("/api/laws/ABGB").json()["versions_list"]}
    assert abgb == {"2028-07-01": "future", "2026-01-01": "latest_at_snapshot", "1812-01-01": "earlier"}
    wein = client.get("/api/laws/Weingesetz%202009").json()
    assert wein["versions_list"][0]["status"] == "undetermined"
    assert wein["newest_fassung_vom"] == "2023-07-21"
    assert wein["shown_fassung_vom"] == "2023-07-21"
    elwg = client.get("/api/laws/ElWG").json()
    assert elwg["latest_fassung_vom"] is None and elwg["shown_fassung_vom"] == "2026-10-01"


def test_sections_come_from_the_requested_version_only(client):
    sections = client.get("/api/laws/UniStG/sections", params={"date": "2008-01-01"}).json()
    assert [s["section_id"] for s in sections] == ["§_12"]


def test_sections_with_placeholder_ids_keep_their_number_and_get_a_label(client):
    sections = client.get("/api/laws/B-VG/sections", params={"date": "2025-09-01"}).json()
    assert [s["section_id"] for s in sections] == ["Art_8", "Art_8a", "Art_9a"]
    assert sections[1]["heading"] == "Art. 8a"


def test_diff_reports_modified_added_and_removed(client):
    diff = client.get("/api/laws/ABGB/diff", params={"from": "1812-01-01", "to": "2028-07-01"}).json()
    assert {(c["section_id"], c["change"]) for c in diff["changed_sections"]} == {
        ("§_2", "modified"), ("§_3", "added"), ("§_4", "added")}
    assert [u["section_id"] for u in diff["unchanged_sections"]] == ["§_1"]
    back = client.get("/api/laws/ABGB/diff", params={"from": "2028-07-01", "to": "1812-01-01"}).json()
    assert {(c["section_id"], c["change"]) for c in back["changed_sections"]} == {
        ("§_2", "modified"), ("§_3", "removed"), ("§_4", "removed")}
    removed = next(c for c in back["changed_sections"] if c["section_id"] == "§_4")
    assert removed["new_body"] is None and removed["old_body"]


def test_diff_of_a_version_with_itself_is_empty(client):
    diff = client.get("/api/laws/ABGB/diff", params={"from": "2026-01-01", "to": "2026-01-01"}).json()
    assert diff["changed_sections"] == [] and diff["unchanged_sections"] == []


def test_diff_pairs_sections_whose_placeholder_id_changed(client):
    diff = client.get("/api/laws/B-VG/diff", params={"from": "1930-01-03", "to": "2025-09-01"}).json()
    assert [(c["section_id"], c["change"]) for c in diff["changed_sections"]] == [("Art_8a", "modified")]


def test_unknown_law_is_a_404_with_a_code(client):
    res = client.get("/api/laws/Nichtvorhanden")
    assert res.status_code == 404
    assert res.json()["error"]["code"] == "not_found"


@pytest.mark.parametrize("abbrev,reason", [("VStG 1950", "no_repository"), ("AAV", "truncated"), ("Kaputt", "no_versions")])
def test_excluded_law_is_unavailable_with_its_reason(client, abbrev, reason):
    assert abbrev not in {law["abbrev"] for law in client.get("/api/laws").json()}
    for path in ("", "/versions", "/sections?date=1995-01-01", "/diff?from=1995-01-01&to=1995-01-01"):
        res = client.get(f"/api/laws/{abbrev}{path}")
        assert res.status_code == 404
        assert res.json()["error"]["code"] == "unavailable"
        assert res.json()["error"]["reason"] == reason


def test_unknown_version_and_malformed_date(client):
    res = client.get("/api/laws/ABGB/sections", params={"date": "1999-09-09"})
    assert (res.status_code, res.json()["error"]["code"]) == (404, "version_not_found")
    res = client.get("/api/laws/ABGB/sections", params={"date": "gestern"})
    assert (res.status_code, res.json()["error"]["code"]) == (422, "invalid_date")
    res = client.get("/api/laws/ABGB/diff", params={"from": "1812-01-01", "to": "2000-01-01"})
    assert (res.status_code, res.json()["error"]["code"]) == (404, "version_not_found")
    assert client.get("/api/laws/ABGB/sections").status_code == 422


def test_path_tricks_do_not_leave_the_corpus(client):
    for abbrev in ("..", "%2e%2e", "ABGB%2f..%2fASVG", ".git"):
        assert client.get(f"/api/laws/{abbrev}").status_code == 404
    assert client.get("/../bff/server.py").status_code == 404
    assert client.get("/js/../../bff/server.py").status_code == 404


def test_search_filters_by_abbreviation_and_name(client):
    assert [e["abbrev"] for e in client.get("/api/laws", params={"q": "verkehr"}).json()] == ["AVO Verkehr 2017"]
    assert [e["abbrev"] for e in client.get("/api/laws", params={"q": "sozialversicherung"}).json()] == ["ASVG"]
    assert client.get("/api/laws", params={"q": "gibtesnicht"}).json() == []


def test_frontend_routes_and_unknown_paths(client):
    for path in ("/", "/impressum", "/law/ABGB", "/law/AVO%20Verkehr%202017"):
        res = client.get(path)
        assert res.status_code == 200 and "<main" in res.text
    assert client.get("/js/app.js").status_code == 200
    assert client.get("/css/style.css").headers["content-type"].startswith("text/css")
    assert client.get("/gibt-es-nicht").status_code == 404
    assert client.get("/api/gibt-es-nicht").json()["error"]["code"] == "not_found"


def test_security_and_cache_headers(client):
    res = client.get("/")
    assert res.headers["x-content-type-options"] == "nosniff"
    assert "default-src 'self'" in res.headers["content-security-policy"]
    assert res.headers["cache-control"] == "no-cache"
    assert "max-age" in client.get("/api/laws").headers["cache-control"]
    assert client.get("/api/laws/Nichtvorhanden").headers["cache-control"] == "no-store"
    assert client.get("/gibt-es-nicht").headers["cache-control"] == "no-store"


def test_health(client):
    assert client.get("/api/health").json() == {"status": "ok", "laws": 7, "snapshot_date": SNAPSHOT}


def test_server_refuses_an_index_built_from_other_repositories(data_copy):
    repo = data_copy / "laws" / "ABGB"
    (repo / "fassung.json").write_text("{}")
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.org",
                    "commit", "-qam", "ABGB [2026-03-01]: BGBl. I Nr. 1/2026"], check=True)
    with pytest.raises(StaleIndexError, match="not built from the repositories"):
        create_app(data_copy)


def test_server_refuses_to_start_without_an_index(data_copy):
    (data_copy / "laws_index.json").unlink()
    with pytest.raises(StaleIndexError, match="Build the index first"):
        create_app(data_copy)


def test_server_refuses_an_index_whose_repository_is_gone(data_copy):
    import shutil
    shutil.rmtree(data_copy / "laws" / "UniStG")
    with pytest.raises(StaleIndexError, match="UniStG"):
        create_app(data_copy)


# --- findings of the independent review (2026-12-25) -------------------------


def test_served_body_keeps_its_first_words(client):
    sections = client.get("/api/laws/B-VG/sections", params={"date": "2025-09-01"}).json()
    assert sections[0]["body"].startswith("Artikel\xa08. Die deutsche Sprache")
    first = client.get("/api/laws/ABGB/sections", params={"date": "2026-01-01"}).json()[0]
    assert (first["heading"], first["body"]) == ("§ 1.", "Text 1")


def test_index_changes_listed_per_version_equal_the_diff_endpoint(client):
    for law in client.get("/api/laws").json():
        versions = client.get(f"/api/laws/{law['abbrev']}").json()["versions_list"]
        for newer, older in zip(versions, versions[1:]):
            diff = client.get(f"/api/laws/{law['abbrev']}/diff",
                              params={"from": older["fassung_vom"], "to": newer["fassung_vom"]}).json()
            assert len(diff["changed_sections"]) == newer["changed_count"], (law["abbrev"], newer["fassung_vom"])


def test_every_error_has_the_documented_shape(client):
    for res, status, code in (
        (client.get("/api/laws/ABGB/sections"), 422, "invalid_request"),
        (client.get("/api/laws", params={"q": "x" * 300}), 422, "invalid_request"),
        (client.post("/api/laws"), 405, "method_not_allowed"),
        (client.get("/api/gibt-es-nicht"), 404, "not_found"),
    ):
        assert res.status_code == status
        assert res.json()["error"]["code"] == code and res.json()["error"]["message"]
        assert res.headers["x-content-type-options"] == "nosniff"
        assert res.headers["cache-control"] == "no-store"


def test_unexpected_failure_is_a_json_500_with_headers(sample_data, monkeypatch):
    from bff import server

    def boom(*args, **kwargs):
        raise RuntimeError("secret path /srv/data")

    monkeypatch.setattr(server.corpus, "keyed_sections", boom)
    res = TestClient(create_app(sample_data), raise_server_exceptions=False).get(
        "/api/laws/ABGB/sections", params={"date": "2026-01-01"})
    assert res.status_code == 500
    assert res.json() == {"error": {"code": "internal_error", "message": "Interner Fehler."}}
    assert res.headers["x-content-type-options"] == "nosniff"


def test_head_requests_are_answered(client):
    assert client.head("/").status_code == 200
    assert client.head("/api/health").status_code == 200


def test_page_of_a_missing_or_excluded_law_has_status_404(client):
    assert client.get("/law/ABGB").status_code == 200
    for path in ("/law/Nichtvorhanden", "/law/VStG%201950", "/law/AAV"):
        res = client.get(path)
        assert res.status_code == 404 and "<main" in res.text


def test_server_refuses_when_a_law_directory_was_added_after_the_build(data_copy):
    from tests.corpus_factory import make_law, section
    make_law(data_copy / "laws", "Neu", [("2026-01-01", "BGBl. I Nr. 1/2026", {"§_1": section("§_1", "§ 1. Neu.")})])
    with pytest.raises(StaleIndexError, match="Neu"):
        create_app(data_copy)


def test_server_refuses_when_an_excluded_law_changed(data_copy):
    repo = data_copy / "laws" / "AAV"
    (repo / "fassung.json").write_text("{}")
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.org",
                    "commit", "-qam", "AAV [2024-12-03]: BGBl. II Nr. 309/2004"], check=True)
    with pytest.raises(StaleIndexError, match="not built from the repositories"):
        create_app(data_copy)


def test_server_refuses_index_files_of_different_builds(data_copy):
    import json
    path = data_copy / "versions_index.json"
    versions = json.loads(path.read_text())
    del versions["ASVG"]
    path.write_text(json.dumps(versions))
    with pytest.raises(StaleIndexError, match="versions_index.json does not belong"):
        create_app(data_copy)


def test_sections_expose_table_blocks_with_spans(client):
    sections = client.get("/api/laws/ABGB/sections", params={"date": "2026-01-01"}).json()
    table = next(b for s in sections for b in s["blocks"] if b["type"] == "table")
    assert table["rows"][0][1] == {"text": "Jahr", "colspan": 3, "rowspan": 1}
    assert sections[2]["body"].startswith("Text 3")
    # The blocks must not repeat the label either.
    assert sections[2]["blocks"][0]["text"] == "Text 3"
