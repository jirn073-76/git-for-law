"""NOR-XML parsing: labels, header documents, tables, duplicate labels, provenance."""

import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

import pytest

from git_for_law_austria import nor_xml
from git_for_law_austria.corpus import section_sort_key

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures" / "nor"
NS = "{http://www.bka.gv.at}"
AMOUNT = re.compile(r"\d[\d.]*,\d+")


def fixture_xml(nor_id: str) -> str:
    return (FIXTURES / f"{nor_id}.xml").read_text(encoding="utf-8")


def document(content: str) -> str:
    return (
        '<risdok xmlns="http://www.bka.gv.at"><metadaten/><nutzdaten><abschnitt>'
        f"{content}</abschnitt></nutzdaten></risdok>"
    )


def absatz(text: str) -> str:
    return f'<absatz typ="abs" ct="text">{text}</absatz>'


def table(*rows: list[str]) -> str:
    cells = ("".join(f"<td>{absatz(c)}</td>" for c in row) for row in rows)
    return "<table>" + "".join(f"<tr>{row}</tr>" for row in cells) + "</table>"


class TestSectionIds:
    @pytest.mark.parametrize("apa, expected", [
        ("Art. 8", "Art_8"),
        ("Art. 8a", "Art_8a"),
        ("Art.\xa08a", "Art_8a"),
        ("Art. 8c", "Art_8c"),
        ("Art. 148a", "Art_148a"),
        ("Art. II", "Art_II"),
        ("Art. 2 § 35b", "Art_2_§_35b"),
        ("Art.\xa02\xa0§\xa035b", "Art_2_§_35b"),
        ("Art. I § 2", "Art_I_§_2"),
        ("§ 5a", "§_5a"),
        ("§\xa05a", "§_5a"),
        ("§ 123", "§_123"),
        ("§ 25ab", "§_25ab"),
        ("§ 365m1", "§_365m1"),
        ("Anl. 1", "Anlage_1"),
        ("Anl.\xa04a", "Anlage_4a"),
        ("Anlage 2", "Anlage_2"),
        ("Anl. II", "Anlage_II"),
        ("Anl. B", "Anlage_B"),
    ])
    def test_ris_label(self, apa, expected):
        assert nor_xml._derive_section_id("", "", "", apa) == expected

    @pytest.mark.parametrize("text, expected", [
        ("Artikel\xa08a.", "Art_8a"),
        ("Artikel 148a.", "Art_148a"),
        ("Artikel II.", "Art_II"),
        ("§\xa05a.", "§_5a"),
        ("Artikel 2 § 5.", "Art_2_§_5"),
        ("Anlage 4a", "Anlage_4a"),
    ])
    @pytest.mark.parametrize("source", ["gldsym", "heading", "body"])
    def test_fallback_sources_keep_the_letter(self, source, text, expected):
        args = {
            "gldsym": ("", "", text, ""),
            "heading": (text, "", "", ""),
            "body": ("", f"{text} (1) Die Farben", "", ""),
        }[source]
        assert nor_xml._derive_section_id(*args) == expected

    @pytest.mark.parametrize("body", [
        "Art der Leistung", "Artikel dieses Gesetzes", "Artenschutz", "Anlagen im Sinne",
    ])
    def test_ordinary_words_are_not_labels(self, body):
        assert nor_xml._derive_section_id("", body).startswith("Section-")

    @pytest.mark.parametrize("nor_id, apa, expected, section_type", [
        ("NOR40045733", "Art. 8a", "Art_8a", "Artikel"),
        ("NOR40045733", "", "Art_8a", "Artikel"),
        ("NOR40260553", "§ 19", "§_19", "Paragraf"),
        ("NOR40108760", "Art. 2 § 2", "Art_2_§_2", "Paragraf"),
        ("NOR12095184", "Anl. 1", "Anlage_1", "Anlage"),
    ])
    def test_ris_documents(self, nor_id, apa, expected, section_type):
        parsed = nor_xml.parse_nor_xml(fixture_xml(nor_id), nor_id, apa)
        assert parsed["section_id"] == expected
        if apa:
            assert parsed["section_type"] == section_type


class TestPlaceholderIds:
    def test_document_number_is_the_placeholder(self):
        xml = document(absatz("Übergangsbestimmung ohne Bezeichnung."))
        parsed = nor_xml.parse_nor_xml(xml, "NOR40000001", "")
        assert parsed["section_id"] == "Section-NOR40000001"

    def test_without_document_number_the_id_is_the_same_in_every_process(self):
        code = (
            "from git_for_law_austria.nor_xml import _derive_section_id;"
            "print(_derive_section_id('', 'Text ohne Bezeichnung', '', ''))"
        )
        ids = {
            subprocess.run(
                [sys.executable, "-c", code], capture_output=True, text=True, check=True,
                env={**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONHASHSEED": seed},
            ).stdout.strip()
            for seed in ("1", "2")
        }
        assert len(ids) == 1
        assert re.fullmatch(r"Section-[0-9a-f]{12}", ids.pop())


class TestHeaderDocuments:
    @pytest.mark.parametrize("apa, expected", [
        ("§ 0", True), ("§\xa00", True), (" §  0 ", True), ("Art. 0", True),
        ("§ 0a", False), ("§ 10", False), ("Art. 1 § 0", False), ("", False),
    ])
    def test_is_header_label(self, apa, expected):
        assert nor_xml.is_header_label(apa) is expected

    @pytest.mark.parametrize("apa", ["§ 0", "§\xa00"])
    def test_header_with_text_block_is_skipped(self, apa):
        xml = document(absatz("Inhaltsverzeichnis"))
        assert nor_xml.parse_nor_xml(xml, "NOR40000002", "§ 1")
        assert nor_xml.parse_nor_xml(xml, "NOR40000002", apa) == {}

    def test_ris_header_document(self):
        assert nor_xml.parse_nor_xml(fixture_xml("NOR40256984"), "NOR40256984", "§\xa00") == {}


class TestTables:
    def test_expenditure_ceilings_are_kept_exactly_once(self):
        xml = fixture_xml("NOR40108760")
        parsed = nor_xml.parse_nor_xml(xml, "NOR40108760", "Art. 2 § 2")
        cells = [
            " ".join("".join(td.itertext()).split()) for td in ET.fromstring(xml).iter(f"{NS}td")
        ]
        amounts = Counter(a for cell in cells for a in AMOUNT.findall(cell))
        assert amounts["2.362,171"] == 1 and len(amounts) > 150
        assert Counter(AMOUNT.findall(parsed["body"])) == amounts

        assert [b["type"] for b in parsed["body_blocks"]] == ["text", "table"]
        rows = [[c["text"] for c in row] for row in parsed["body_blocks"][1]["rows"]]
        assert len(rows) == 51
        assert rows[0] == ["Unter-gliederung", "Bezeichnung", "Jahr (Beträge in Millionen €)"]
        assert ["11", "Inneres", "2.362,171", "2.401,4", "2.449,6", "2.508,7"] in rows
        lines = parsed["body"].split("\n")
        assert "11 | Inneres | 2.362,171 | 2.401,4 | 2.449,6 | 2.508,7" in lines
        assert len(lines) == 52

    def test_empty_rows_and_empty_tables_are_skipped(self):
        xml = document(
            absatz("§ 1. Tabelle:") + table(["", "<nbsp/>"], ["a", ""]) + table(["", ""])
        )
        blocks = nor_xml.parse_nor_xml(xml, "NOR1", "§ 1")["body_blocks"]
        assert blocks[1:] == [{"type": "table", "rows": [[{"text": "a", "colspan": 1, "rowspan": 1}, {"text": "", "colspan": 1, "rowspan": 1}]]}]

    def test_header_cells_and_row_groups(self):
        xml = document(
            "<table><thead><tr><th>Jahr</th><th>Betrag</th></tr></thead>"
            "<tbody><tr><td>2010</td><td>7,9</td></tr></tbody></table>"
        )
        parsed = nor_xml.parse_nor_xml(xml, "NOR1", "§ 1")
        assert parsed["body"] == "Jahr | Betrag\n2010 | 7,9"

    def test_paragraphs_of_one_cell_stay_separate_words(self):
        cell = absatz("Erste<br/>Zeile") + absatz("zweiter   Absatz")
        xml = document(f"<table><tr><td>{cell}</td></tr></table>")
        parsed = nor_xml.parse_nor_xml(xml, "NOR1", "§ 1")
        assert parsed["body"] == "Erste Zeile zweiter Absatz"

    def test_table_inside_a_paragraph(self):
        xml = document(absatz("§ 1. Vorher" + table(["A", "1,5"]) + "nachher"))
        parsed = nor_xml.parse_nor_xml(xml, "NOR1", "§ 1")
        assert parsed["body"] == "§ 1. Vorher\nA | 1,5\nnachher"

    @pytest.mark.parametrize("wrap", ["{}", "<liste>{}</liste>"])
    def test_table_inside_a_list_item(self, wrap):
        items = (
            '<ziffernliste><listelem ct="text"><symbol>1.</symbol>eins' + table(["A", "1,5"])
            + '</listelem><listelem ct="text"><symbol>2.</symbol>zwei</listelem></ziffernliste>'
        )
        parsed = nor_xml.parse_nor_xml(document(wrap.format(items)), "NOR1", "§ 1")
        assert parsed["body"] == "1. eins\nA | 1,5\n2. zwei"

    def test_table_directly_inside_a_list(self):
        xml = document("<liste>" + table(["A", "1,5"]) + "</liste>")
        assert nor_xml.parse_nor_xml(xml, "NOR1", "§ 1")["body"] == "A | 1,5"

    def test_nested_table_is_kept_as_its_own_table_block(self):
        xml = document("<table><tr><td>x" + table(["A", "1,5"]) + "</td></tr></table>")
        parsed = nor_xml.parse_nor_xml(xml, "NOR1", "§ 1")
        assert [b["type"] for b in parsed["body_blocks"]] == ["text", "table"]
        assert "A" in parsed["body"] and "1,5" in parsed["body"]

    def test_table_of_an_editorial_note_is_not_provision_text(self):
        note = table(["Hinweis"]).replace('ct="text"', 'ct="beachte"')
        xml = document(absatz("§ 1. Text") + note)
        assert nor_xml.parse_nor_xml(xml, "NOR1", "§ 1")["body"] == "§ 1. Text"

    def test_list_with_closing_line_is_unchanged(self):
        parsed = nor_xml.parse_nor_xml(fixture_xml("NOR40260553"), "NOR40260553", "§ 19")
        assert [b["type"] for b in parsed["body_blocks"]] == ["text", "list", "list", "text"]
        assert "\nbetraut.\n" in parsed["body"]
        assert [i["symbol"] for i in parsed["body_blocks"][1]["items"]] == ["1.", "2.", "3.", "4."]


def parsed_section(nor_id: str, apa: str, text: str) -> dict:
    return nor_xml.parse_nor_xml(document(absatz(text)), nor_id, apa)


class TestAssembleFassung:
    def test_duplicate_labels_are_kept_in_document_order(self):
        parsed = [
            parsed_section("NOR3", "Art. 2", "der längste Text von allen dreien"),
            parsed_section("NOR1", "Art. 2", "kurz"),
            parsed_section("NOR4", "§ 1", "Text"),
            parsed_section("NOR2", "Art. 2", "etwas länger"),
        ]
        sections = nor_xml.assemble_fassung(parsed)
        assert {sid: s["nor_id"] for sid, s in sections.items()} == {
            "Art_2": "NOR1", "Art_2_2": "NOR2", "Art_2_3": "NOR3", "§_1": "NOR4",
        }
        assert all(sid == s["section_id"] for sid, s in sections.items())
        assert parsed[0]["section_id"] == "Art_2"
        assert sorted(sections, key=section_sort_key) == ["§_1", "Art_2", "Art_2_2", "Art_2_3"]

    def test_input_order_does_not_matter(self):
        parsed = [parsed_section(f"NOR{n}", "Art. 2", f"Text {n}") for n in (1, 2, 3)]
        first = json.dumps(nor_xml.assemble_fassung(parsed))
        assert json.dumps(nor_xml.assemble_fassung(parsed[::-1])) == first

    def test_header_documents_are_left_out(self):
        assert nor_xml.assemble_fassung([{}, parsed_section("NOR1", "§ 0", "Titel")]) == {}

    def test_provenance_and_date(self):
        parsed = nor_xml.parse_nor_xml(fixture_xml("NOR40045733"), "NOR40045733", "Art. 8a")
        assert parsed["nor_id"] == "NOR40045733"
        stored = nor_xml.assemble_fassung([parsed], "2004-01-01")["Art_8a"]
        assert stored["nor_id"] == "NOR40045733"
        assert stored["fassung_vom"] == "2004-01-01"
        assert stored["body"] == parsed["body"]


class TestClosingText:
    """`schluss` holds the words that follow an enumeration; without them the sentence is cut off."""

    def test_closing_words_after_a_list_are_kept(self):
        xml = (FIXTURES / "NOR12006171.xml").read_text(encoding="utf-8")
        body = nor_xml.parse_nor_xml(xml, "NOR12006171", "§ 3")["body"]
        assert "umgesiedelt worden ist, weil sie in ihrer Heimat" in body
        assert body.count("umgesiedelt worden ist, weil sie in ihrer Heimat") == 1


class TestUnrecognisedRisLabel:
    """A RIS label the grammar does not know must not be replaced by a guess from the text."""

    @pytest.mark.parametrize("apa,heading,body,expected", [
        ("Anh. 1", "§ 1. Geltungsbereich", "§ 1. Text", "Anh_1"),
        ("Anhang", "", "§ 5 Abs. 2 des XY-Gesetzes lautet:", "Anhang"),
        ("Anl. 1/1", "", "Anlage 1", "Anl_1_1"),
        ("Anl. 1/2", "", "Anlage 1", "Anl_1_2"),
        ("Art. IIa", "", "Artikel IIa", "Art_IIa"),
    ])
    def test_id_comes_from_the_label_alone(self, apa, heading, body, expected):
        assert nor_xml._derive_section_id(heading, body, "", apa, nor_id="NOR1") == expected

    def test_known_labels_are_unchanged(self):
        for apa, expected in (("Art. 8a", "Art_8a"), ("Art.\xa02 §\xa035b", "Art_2_§_35b"), ("Anl. 4a", "Anlage_4a"),
                              ("§ 365m1", "§_365m1"), ("Art. II", "Art_II")):
            assert nor_xml._derive_section_id("", "", "", apa) == expected

    def test_without_label_the_text_is_still_consulted(self):
        assert nor_xml._derive_section_id("", "Artikel\xa08a. (1) Text", "", "") == "Art_8a"


class TestListingCompleteness:
    def test_a_document_repeated_at_a_page_boundary_is_deduplicated(self):
        from tests.test_pipeline import FakeClient, doc, GSN

        docs = [doc(f"NOR{i}", "§ 1", "2000-01-01") for i in range(1, 6)]
        docs.insert(2, docs[1])  # the same NOR id on both sides of a page boundary
        refs = nor_xml.fetch_listing(FakeClient(docs, page_size=3), {"Gesetzesnummer": GSN})
        assert len(refs) == 5

    def test_a_truncated_listing_is_an_error(self):
        from tests.test_pipeline import FakeClient, FakeResponse, doc, GSN

        class Truncating(FakeClient):
            def post_form(self, url, fields):
                response = super().post_form(url, fields)
                # RIS claims one more document than it actually returns.
                data = json.loads(response.text)
                hits = data["OgdSearchResult"]["OgdDocumentResults"]["Hits"]
                hits["#text"] = str(int(hits["#text"]) + 1)
                return FakeResponse(json.dumps(data))

        docs = [doc(f"NOR{i}", "§ 1", "2000-01-01") for i in range(1, 6)]
        with pytest.raises(nor_xml.RisDataError):
            nor_xml.fetch_listing(Truncating(docs, page_size=3), {"Gesetzesnummer": GSN})


class TestTableStructure:
    def test_cells_keep_their_span(self):
        parsed = nor_xml.parse_nor_xml(fixture_xml("NOR40108760"), "NOR40108760", "Art. 2 § 2")
        table = next(b for b in parsed["body_blocks"] if b["type"] == "table")
        first = table["rows"][0]
        assert first[0]["text"] == "Unter-gliederung"
        assert first[0]["rowspan"] == 2
        assert first[2]["colspan"] == 4
        # The flattened body is unchanged: one line per row, cells joined by " | ".
        assert "Unter-gliederung | Bezeichnung | Jahr (Beträge in Millionen €)" in parsed["body"]

    def test_data_cells_default_to_one(self):
        parsed = nor_xml.parse_nor_xml(fixture_xml("NOR40108760"), "NOR40108760", "Art. 2 § 2")
        table = next(b for b in parsed["body_blocks"] if b["type"] == "table")
        data_row = table["rows"][2]
        assert all(cell["colspan"] == 1 and cell["rowspan"] == 1 for cell in data_row)


class TestUnstableListing:
    def test_unstable_pagination_yields_the_union_of_two_reads(self):
        from tests.test_pipeline import FakeClient, doc, GSN

        docs = [doc(f"NOR{i}", "§ 1", "2000-01-01") for i in range(1, 7)]
        docs.insert(2, docs[1])
        refs = nor_xml.fetch_listing(FakeClient(docs, page_size=3), {"Gesetzesnummer": GSN})
        assert len(refs) == 6


class TestSpacingParagraphs:
    def test_list_items_in_abstand_are_kept(self):
        xml = document(absatz("§ 3. Anfechtbar sind:") + '<abstand ct="text">3. die Sicherstellung des Heiratsgutes.</abstand>')
        parsed = nor_xml.parse_nor_xml(xml, "NOR1", "§ 3")
        assert "3. die Sicherstellung des Heiratsgutes." in parsed["body"]


def test_anfo_third_item_is_not_lost():
    parsed = nor_xml.parse_nor_xml(fixture_xml("NOR12023209"), "NOR12023209", "§ 3")
    assert "3. die Sicherstellung oder Rückstellung des Heiratsgutes" in parsed["body"]


class TestLayoutWrapperTables:
    """RIS sometimes wraps a table in a one-cell layout table; the inner rows must stay rows."""

    def test_wrapper_table_is_unwrapped_into_its_inner_rows(self):
        parsed = nor_xml.parse_nor_xml(fixture_xml("NOR40185091"), "NOR40185091", "§ 3")
        tables = [b for b in parsed["body_blocks"] if b["type"] == "table"]
        all_cells = " ".join(c["text"] for t in tables for row in t["rows"] for c in row)
        assert "4401 10 00" in all_cells or "4401 10" in all_cells
        assert any(len(t["rows"]) >= 15 for t in tables), [len(t["rows"]) for t in tables]
        kn = [t for t in tables if any("4401" in row[0]["text"] for row in t["rows"])]
        assert kn and all(len(row) == 2 for t in kn for row in t["rows"])


def test_text_and_table_inside_layout_cell_are_emitted_in_order():
    parsed = nor_xml.parse_nor_xml(fixture_xml("NOR40246551"), "NOR40246551", "Anlage 5A")
    types = [b["type"] for b in parsed["body_blocks"]]
    assert "table" in types and types[0] == "text"
    tables = [b for b in parsed["body_blocks"] if b["type"] == "table"]
    assert any(len(t["rows"]) >= 8 for t in tables)
