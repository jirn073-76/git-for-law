"""Regression: index entries with sections but zero versions (git-for-law.at, 2026-12-25).

On the public site 14 of 1,357 list entries reported `versions: 0` together with a
non-zero section count. All 14 abbreviations consist of three or more words
("AVO Verkehr 2017", "W. Sch. G.", "BBT AG – Gesetz"); the index builder parsed
commit subjects with a pattern that accepted at most two.
"""

import importlib.util
import json
from pathlib import Path

import pytest

from tests.corpus_factory import make_law, section, write_support_files

ROOT = Path(__file__).resolve().parent.parent

MULTI_WORD = ["AVO Verkehr 2017", "BBT AG – Gesetz", "W. Sch. G.", "EKEG (GIRÄG 2003)", "BFRG 2014 - 2017"]


def build_index(data_dir: Path) -> list[dict]:
    spec = importlib.util.spec_from_file_location("build_index_under_test", ROOT / "scripts" / "build_index.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.ROOT = data_dir.parent
    module.LAWS_DIR = data_dir / "laws"
    if hasattr(module, "build"):
        module.build(data_dir=data_dir, snapshot="2026-05-15")
    else:
        module.main()
    return json.loads((data_dir / "laws_index.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("abbrev", MULTI_WORD + ["ABGB", "ABO 2005"])
def test_versions_counted_for_any_abbreviation(tmp_path, abbrev):
    data = tmp_path / "data"
    (data / "laws").mkdir(parents=True)
    make_law(data / "laws", abbrev, [
        ("2012-01-24", "BGBl. II Nr. 17/2012", {"§_1": section("§_1", "§ 1. Erste Fassung.")}),
        ("2021-11-27", "BGBl. II Nr. 17/2012 zuletzt geändert durch BGBl. II Nr. 490/2021",
         {"§_1": section("§_1", "§ 1. Zweite Fassung."), "§_2": section("§_2", "§ 2. Neu.")}),
    ])
    write_support_files(data, {abbrev: "Testgesetz"})

    entry = next(e for e in build_index(data) if e["abbrev"] == abbrev)

    assert entry["versions"] == 2
    assert entry["newest_fassung_vom"] == "2021-11-27"
    assert entry["sections"] == 2


def test_no_entry_has_sections_without_versions(tmp_path):
    data = tmp_path / "data"
    (data / "laws").mkdir(parents=True)
    names = {}
    for abbrev in MULTI_WORD:
        make_law(data / "laws", abbrev, [("2020-01-01", "BGBl. I Nr. 1/2020", {"§_1": section("§_1", "§ 1. Text.")})])
        names[abbrev] = "Testgesetz"
    write_support_files(data, names)

    broken = [e["abbrev"] for e in build_index(data) if e["sections"] and not e["versions"]]

    assert broken == []
