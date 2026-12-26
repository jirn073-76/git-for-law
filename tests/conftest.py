"""Shared pytest fixtures for git-for-law-austria tests."""

import json
import shutil

import pytest

from tests.corpus_factory import make_law, section, write_support_files

SNAPSHOT = "2026-05-15"


@pytest.fixture
def sample_diff_ansi_output():
    """Expected ANSI-colored diff output patterns."""
    return {
        "addition_prefix": "\033[32m+",
        "deletion_prefix": "\033[31m-",
        "header_prefix": "\033[1m",
        "reset": "\033[0m",
    }


def _p(n: int, text: str = "") -> dict:
    return section(f"§_{n}", f"§ {n}. {text or 'Text ' + str(n)}")


def _with_table(sec: dict) -> dict:
    return {**sec, "body_blocks": [
        {"type": "text", "text": sec["body"]},
        {"type": "table", "rows": [
            [{"text": "Rubrik", "colspan": 1, "rowspan": 2}, {"text": "Jahr", "colspan": 3, "rowspan": 1}],
            [{"text": "2026", "colspan": 1, "rowspan": 1}, {"text": "2027", "colspan": 1, "rowspan": 1},
             {"text": "2028", "colspan": 1, "rowspan": 1}],
            [{"text": "01", "colspan": 1, "rowspan": 1}, {"text": "79", "colspan": 1, "rowspan": 1},
             {"text": "80", "colspan": 1, "rowspan": 1}, {"text": "81", "colspan": 1, "rowspan": 1}],
        ]},
    ]}


def build_sample_corpus(data):
    """A small corpus with every shape that broke the public site or could break it."""
    laws = data / "laws"
    laws.mkdir(parents=True)

    # Commits are NOT in date order, one date is committed twice, one version lies after the snapshot.
    make_law(laws, "ABGB", [
        ("2026-01-01", "JGS Nr. 946/1811 zuletzt geändert durch BGBl. I Nr. 11/2025",
         {"§_1": _p(1), "§_2": _p(2, "neu gefasst"), "§_3": _with_table(_p(3))}),
        ("2028-07-01", "JGS Nr. 946/1811 zuletzt geändert durch BGBl. I Nr. 59/2025",
         {"§_1": _p(1), "§_2": _p(2, "neu gefasst"), "§_3": _with_table(_p(3)), "§_4": _p(4)}),
        ("1812-01-01", "JGS Nr. 946/1811", {"§_1": _p(1), "§_2": _p(2, "veraltet")}),
        ("1812-01-01", "JGS Nr. 946/1811", {"§_1": _p(1), "§_2": _p(2)}),
    ])
    # Abbreviation of three words: the case behind the zero-version entries.
    make_law(laws, "AVO Verkehr 2017", [
        ("2012-01-24", "BGBl. II Nr. 17/2012", {"§_1": _p(1)}),
        ("2021-11-27", "BGBl. II Nr. 17/2012 zuletzt geändert durch BGBl. II Nr. 490/2021", {"§_1": _p(1), "§_2": _p(2)}),
    ])
    # A version with the RIS placeholder date.
    make_law(laws, "Weingesetz 2009", [
        ("2009-11-18", "BGBl. I Nr. 111/2009", {"§_1": _p(1)}),
        ("2023-07-21", "BGBl. I Nr. 111/2009 zuletzt geändert durch BGBl. I Nr. 88/2023", {"§_1": _p(1), "§_2": _p(2)}),
        ("9000-01-01", "BGBl. I Nr. 111/2009 zuletzt geändert durch BGBl. I Nr. 88/2023",
         {"§_1": _p(1), "§_2": _p(2), "§_3": _p(3)}),
    ])
    # A later version has FEWER sections; nothing from earlier versions may leak into it.
    make_law(laws, "UniStG", [
        ("1997-08-01", "BGBl. I Nr. 48/1997", {f"§_{n}": _p(n) for n in range(1, 13)}),
        ("2008-01-01", "BGBl. I Nr. 48/1997 aufgehoben durch BGBl. I Nr. 81/2009", {"§_12": _p(12)}),
    ])
    # Placeholder ids as the parser produced them for lettered articles; the id changes with the text.
    art = lambda n, text: section(f"Art_{n}", f"Artikel\xa0{n}. {text}", section_type="Artikel")  # noqa: E731
    make_law(laws, "B-VG", [
        ("1930-01-03", "BGBl. Nr. 1/1930", {
            "Art_8": art(8, "Die deutsche Sprache ist die Staatssprache."),
            "Section-848": {**art("8a", "(1) Die Farben sind rot-weiß-rot."), "section_id": "Section-848"},
            "Section-17": {**art("9a", "(1) Österreich bekennt sich zur Landesverteidigung, siehe Artikel 8."),
                           "section_id": "Section-17"},
        }),
        ("2025-09-01", "BGBl. Nr. 1/1930 zuletzt geändert durch BGBl. I Nr. 5/2024", {
            "Art_8": art(8, "Die deutsche Sprache ist die Staatssprache."),
            "Section-9911": {**art("8a", "(1) Die Farben der Republik sind rot-weiß-rot."), "section_id": "Section-9911"},
            "Section-17": {**art("9a", "(1) Österreich bekennt sich zur Landesverteidigung, siehe Artikel 8."),
                           "section_id": "Section-17"},
        }),
    ])
    make_law(laws, "AAV", [("1995-01-01", "BGBl. Nr. 218/1983", {"§_1": _p(1)})])
    make_law(laws, "ASVG", [
        ("1956-01-01", "BGBl. Nr. 189/1955", {"§_1": _p(1)}),
        ("2026-04-01", "BGBl. Nr. 189/1955 zuletzt geändert durch BGBl. I Nr. 12/2026", {"§_1": _p(1, "geändert")}),
    ])
    # Only a later version exists: nothing is in force at the snapshot.
    make_law(laws, "ElWG", [("2026-10-01", "BGBl. I Nr. 40/2026", {"§_1": _p(1), "§_2": _p(2)})])
    # A commit that is not a version.
    make_law(laws, "Kaputt", [("2020-01-01", "x", {"§_1": _p(1)})])
    import subprocess
    subprocess.run(["git", "-C", str(laws / "Kaputt"), "commit", "-q", "--amend", "-m", "backfill(Kaputt): no date"],
                   check=True, env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.org",
                                    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.org",
                                    "PATH": __import__("os").environ["PATH"]})
    # A directory whose .git is damaged, as in the hosted image (VStG 1950).
    broken = laws / "VStG 1950"
    (broken / ".git").mkdir(parents=True)
    (broken / ".git" / "COMMIT_EDITMSG").write_text("VStG 1950 [1991-01-01]: BGBl. Nr. 52/1991\n")
    (broken / "fassung.json").write_text("{}")

    write_support_files(data, {
        "ABGB": "Allgemeines bürgerliches Gesetzbuch", "AVO Verkehr 2017": "ArbeitnehmerInnenschutzverordnung Verkehr\xa02017",
        "Weingesetz 2009": "Weingesetz 2009", "UniStG": "Universitäts-Studiengesetz", "B-VG": "Bundes-Verfassungsgesetz",
        "AAV": "Allgemeine Arbeitnehmerschutzverordnung", "ASVG": "2. Allgemeines Sozialversicherungsgesetz",
        "ElWG": "Elektrizitätswirtschaftsgesetz", "Kaputt": "Kaputt", "VStG 1950": "Verwaltungsstrafgesetz",
    })
    (data / "known_issues.json").write_text(json.dumps({
        "checked_against": "RIS document listing",
        "snapshot": SNAPSHOT,
        "laws": {
            "AAV": {"action": "exclude", "reason": "truncated", "evidence": "ris_listing",
                    "detail": "Die jüngste enthaltene Fassung ist von 1995; RIS dokumentiert Fassungen bis 2024."},
            "ASVG": {"action": "flag", "reason": "missing_versions", "evidence": "ris_listing",
                     "missing_dates": ["1957-01-01", "1958-02-08"]},
            "ABGB": {"completeness": "complete"},
        },
    }, ensure_ascii=False))


@pytest.fixture(scope="session")
def sample_data(tmp_path_factory):
    """Data directory with the sample corpus and a freshly built index."""
    import importlib.util
    from pathlib import Path

    data = tmp_path_factory.mktemp("corpus") / "data"
    build_sample_corpus(data)
    spec = importlib.util.spec_from_file_location("build_index", Path(__file__).resolve().parent.parent / "scripts" / "build_index.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.build(data_dir=data, snapshot=SNAPSHOT, quiet=True)
    return data


@pytest.fixture
def data_copy(sample_data, tmp_path):
    """A private copy of the sample data for tests that change it."""
    target = tmp_path / "data"
    shutil.copytree(sample_data, target, symlinks=True)
    return target
