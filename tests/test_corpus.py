"""How versions, dates and sections are read from a law repository."""

import json

from git_for_law_austria import corpus
from tests.conftest import SNAPSHOT


def test_subject_with_multi_word_abbreviation():
    assert corpus.parse_subject("BBT AG – Gesetz [2006-07-27]: BGBl. I Nr. 125/2006") == ("2006-07-27", "BGBl. I Nr. 125/2006")
    assert corpus.parse_subject("W. Sch. G. [1994-01-01]: BGBl. Nr. 250/1947") == ("1994-01-01", "BGBl. Nr. 250/1947")
    assert corpus.parse_subject("EKEG (GIRÄG 2003) [2010-08-01]: ") == ("2010-08-01", "")


def test_subject_that_is_not_a_version():
    assert corpus.parse_subject("backfill(ABGB): 12 sections") is None
    assert corpus.parse_subject("ABGB [Stammfassung]: JGS") is None


def test_versions_are_ordered_by_date_not_by_commit(sample_data):
    versions = corpus.list_versions(sample_data / "laws" / "ABGB")
    assert [v.date for v in versions] == ["2028-07-01", "2026-01-01", "1812-01-01"]


def test_repeated_date_counts_once_and_newest_commit_wins(sample_data):
    repo = sample_data / "laws" / "ABGB"
    oldest = corpus.list_versions(repo)[-1]
    assert oldest.date == "1812-01-01"
    assert corpus.load_fassung(repo, oldest.commit)["§_2"]["body"] == "§ 2. Text 2"


def test_damaged_repository_inside_another_repository_has_no_versions(sample_data):
    # The test corpus lives inside this project's own git repository. Without a
    # ceiling, git would answer for the damaged directory with the project's log.
    broken = sample_data / "laws" / "VStG 1950"
    assert corpus.is_repository(broken) is False
    assert corpus.list_versions(broken) == []
    assert corpus.head_commit(broken) is None


def test_latest_at_snapshot_ignores_future_and_placeholder_dates(sample_data):
    abgb = corpus.list_versions(sample_data / "laws" / "ABGB")
    wein = corpus.list_versions(sample_data / "laws" / "Weingesetz 2009")
    assert corpus.latest_at_snapshot(abgb, SNAPSHOT).date == "2026-01-01"
    assert corpus.latest_at_snapshot(wein, SNAPSHOT).date == "2023-07-21"


def test_status_is_relative_to_the_snapshot_not_to_today(sample_data):
    versions = corpus.list_versions(sample_data / "laws" / "Weingesetz 2009")
    latest = corpus.latest_at_snapshot(versions, SNAPSHOT)
    status = {v.date: corpus.version_status(v.date, latest, SNAPSHOT) for v in versions}
    assert status == {"9000-01-01": "undetermined", "2023-07-21": "latest_at_snapshot", "2009-11-18": "earlier"}
    assert corpus.version_status("2028-07-01", latest, SNAPSHOT) == "future"


def test_law_without_version_at_snapshot_shows_its_first_later_version(sample_data):
    versions = corpus.list_versions(sample_data / "laws" / "ElWG")
    assert corpus.latest_at_snapshot(versions, SNAPSHOT) is None
    assert corpus.display_version(versions, SNAPSHOT).date == "2026-10-01"


def test_placeholder_ids_are_keyed_by_the_label_in_the_text():
    fassung = {
        "Art_8": {"body": "Artikel\xa08. Text"},
        "Section-848": {"body": "Artikel\xa08a. (1) Farben"},
        "Section-17": {"body": "Artikel 9a. siehe Artikel 8."},
    }
    assert set(corpus.keyed_sections(fassung)) == {"Art_8", "Art_8a", "Art_9a"}


def test_keying_never_merges_two_sections():
    fassung = {
        "Art_8": {"body": "Artikel 8. Erste"},
        "Section-1": {"body": "Artikel 8. Zweite mit gleichem Etikett"},
        "Section-2": {"body": "Ohne erkennbares Etikett"},
    }
    keyed = corpus.keyed_sections(fassung)
    assert len(keyed) == 3
    assert keyed["Art_8"]["body"] == "Artikel 8. Erste"
    assert {"Section-1", "Section-2"} <= set(keyed)


def test_changed_keys_pairs_placeholder_sections_across_versions(sample_data):
    repo = sample_data / "laws" / "B-VG"
    newer, older = corpus.list_versions(repo)
    changed = corpus.changed_keys(corpus.load_fassung(repo, older.commit), corpus.load_fassung(repo, newer.commit))
    assert changed == ["Art_8a"]


def test_reading_order():
    keys = ["Anlage_1", "Art_II", "§_10", "§_2", "§_2a", "Art_1_§_3", "Art_1", "Section-5", "Art_8a", "Art_8", "§_1"]
    assert sorted(keys, key=corpus.section_sort_key) == [
        "§_1", "§_2", "§_2a", "§_10", "Art_1", "Art_1_§_3", "Art_8", "Art_8a", "Art_II", "Anlage_1", "Section-5"]


def test_labels_and_headings():
    assert corpus.label_text("§_5a") == "§ 5a."
    assert corpus.label_text("Art_I_§_2") == "Art. I § 2."
    assert corpus.label_text("Section-848") == "Ohne Bezeichnung"
    assert corpus.display_heading("§_19", "Vollziehung") == "§ 19. Vollziehung"
    assert corpus.display_heading("§_19", "") == "§ 19."
    assert corpus.display_body("§ 19. (1) Mit der Vollziehung") == "(1) Mit der Vollziehung"


def test_names_are_cleaned(sample_data):
    names, gsns, _ = corpus.load_names(sample_data)
    assert names["AVO Verkehr 2017"] == "ArbeitnehmerInnenschutzverordnung Verkehr 2017"
    assert names["ASVG"] == "Allgemeines Sozialversicherungsgesetz"
    assert gsns["ABGB"].isdigit()


def test_fingerprint_changes_with_any_head():
    a = corpus.corpus_fingerprint({"ABGB": "1" * 40, "DSG": "2" * 40})
    assert a == corpus.corpus_fingerprint({"DSG": "2" * 40, "ABGB": "1" * 40})
    assert a != corpus.corpus_fingerprint({"ABGB": "1" * 40, "DSG": "3" * 40})


def test_index_files_agree_with_each_other(sample_data):
    laws = json.loads((sample_data / "laws_index.json").read_text())
    versions = json.loads((sample_data / "versions_index.json").read_text())
    manifest = json.loads((sample_data / "manifest.json").read_text())
    assert {law["abbrev"] for law in laws} == set(versions)
    for law in laws:
        listed = versions[law["abbrev"]]
        assert law["versions"] == len(listed) > 0
        shown = next(v for v in listed if v["fassung_vom"] == law["shown_fassung_vom"])
        assert law["sections"] == shown["sections"] > 0
    assert manifest["counts"]["laws"] == len(laws)
    assert manifest["counts"]["versions"] == sum(law["versions"] for law in laws)
    assert manifest["counts"]["sections"] == sum(law["sections"] for law in laws)
    assert manifest["snapshot_date"] == SNAPSHOT


def test_unusable_and_listed_laws_are_excluded_with_a_reason(sample_data):
    laws = {law["abbrev"] for law in json.loads((sample_data / "laws_index.json").read_text())}
    excluded = {e["abbrev"]: e["reason"] for e in json.loads((sample_data / "manifest.json").read_text())["excluded"]}
    assert excluded == {"VStG 1950": "no_repository", "Kaputt": "no_versions", "AAV": "truncated"}
    assert not laws & set(excluded)


def test_incomplete_law_is_listed_with_its_missing_versions(sample_data):
    laws = {law["abbrev"]: law for law in json.loads((sample_data / "laws_index.json").read_text())}
    assert laws["ASVG"]["completeness"] == "incomplete"
    assert laws["ASVG"]["missing_versions"] == ["1957-01-01", "1958-02-08"]
    assert laws["ABGB"]["completeness"] == "complete"
    assert laws["UniStG"]["completeness"] == "unchecked"


def test_later_version_with_fewer_sections_is_not_padded_from_earlier_ones(sample_data):
    versions = json.loads((sample_data / "versions_index.json").read_text())["UniStG"]
    assert [(v["fassung_vom"], v["sections"]) for v in versions] == [("2008-01-01", 1), ("1997-08-01", 12)]
    assert versions[0]["changed_count"] == 11


def test_work_directories_of_a_running_harvest_are_not_indexed(data_copy):
    import importlib.util
    from pathlib import Path

    (data_copy / "laws" / ".ABGB.building").mkdir()
    spec = importlib.util.spec_from_file_location("build_index", Path(__file__).resolve().parent.parent / "scripts" / "build_index.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    manifest = module.build(data_dir=data_copy, snapshot=SNAPSHOT, quiet=True)
    assert ".ABGB.building" not in {e["abbrev"] for e in manifest["excluded"]}
