"""NOR XML-based law parser for git-for-law Austria.

Instead of scraping RIS GeltendeFassung HTML, this module:
1. Queries OGD API v2.6 for NOR references at a given Fassung date
2. Fetches structured NOR XML (https://www.ris.bka.gv.at/Dokumente/Bundesnormen/NOR{id}/NOR{id}.xml)
3. Parses XML into the same section format the pipeline expects

Caching: NOR XML cached to nor_cache/<nor_id>.xml, index cached to
nor_cache/<gsn>_<fassung_vom>.json.
"""

import hashlib
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional

from .ris_client import RisClient

API_URL = "https://data.bka.gv.at/ris/api/v2.6/Bundesrecht"
XML_URL = "https://www.ris.bka.gv.at/Dokumente/Bundesnormen"
NAMESPACE = "http://www.bka.gv.at"

LIST_TAGS = {
    "aufzaehlung", "ziffernliste", "literaliste", "subliteraliste",
    "betragliste", "strichliste", "erlliste", "betraglistetgue",
}

# Elements that separate words inside a table cell although RIS puts no space there.
CELL_BREAKS = {
    "absatz", "abstand", "br", "listelem", "nbsp", "schluss", "schlussteil", "symbol", "tab",
    "table", "td", "th", "tr", "ueberschrift",
}

METADATA_CT = {
    "kurztitel", "kundmachungsorgan", "typ", "artikel_anlage",
    "ikra", "auki", "aenderung", "abkuerzung", "indizes",
    "doktyp", "erl", "stammnorm", "uebergangsrecht",
    "index", "langtitel", "umsetzungshinweis",
}


class RisDataError(RuntimeError):
    """RIS answered, but not with a complete listing or a readable document."""


class NORCache:
    """File-system cache for NOR index and XML content."""

    def __init__(self, cache_dir: Path):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _path(self, filename: str) -> Path:
        return self.cache_dir / filename

    def get(self, filename: str) -> Optional[str]:
        p = self._path(filename)
        if p.exists():
            return p.read_text(encoding="utf-8")
        return None

    def put(self, filename: str, content: str) -> None:
        # An interrupted write must not leave a truncated file that later counts as cached.
        tmp = self._path(filename + ".part")
        tmp.write_text(content, encoding="utf-8")
        tmp.replace(self._path(filename))

    def get_json(self, filename: str) -> Optional[dict]:
        raw = self.get(filename)
        return json.loads(raw) if raw else None

    def put_json(self, filename: str, data: dict) -> None:
        self.put(filename, json.dumps(data, ensure_ascii=False, indent=2))


def fetch_listing(client: RisClient, fields: dict) -> list[dict]:
    """All document references RIS lists for a query, from every result page.

    Raises RisDataError if the answer is not a listing or if fewer rows than the hit
    count come back. A listing whose distinct documents do not match the hit count is
    read a second time and the two reads are merged, so unstable pagination cannot
    silently drop a document.
    """
    refs, total = _fetch_listing_once(client, fields)
    if len(refs) < total:
        raise RisDataError(f"RIS reports {total} documents, only {len(refs)} were returned")
    # RIS repeats documents at page boundaries; the hit count counts rows, not distinct documents.
    by_id = {}
    for ref in refs:
        by_id[ref["Data"]["Metadaten"]["Technisch"]["ID"]] = ref
    if len(by_id) != total:
        # A repeat can also hide a missing document. Read the listing a second time and
        # take the union: RIS cannot invent documents, so the union is the complete set.
        second, _ = _fetch_listing_once(client, fields)
        for ref in second:
            by_id[ref["Data"]["Metadaten"]["Technisch"]["ID"]] = ref
    return list(by_id.values())


def _fetch_listing_once(client: RisClient, fields: dict) -> tuple[list[dict], int]:
    refs: list[dict] = []
    total = 0
    page = 1
    while True:
        query = {**fields, "Seitennummer": page, "DokumenteProSeite": "OneHundred"}
        data = client.post_form(API_URL, query).json()
        try:
            results = data["OgdSearchResult"]["OgdDocumentResults"]
            total = int(results["Hits"]["#text"])
        except (KeyError, TypeError, ValueError) as exc:
            raise RisDataError(f"page {page} is not a result listing: {str(data)[:200]}") from exc
        page_refs = results.get("OgdDocumentReference") or []
        if isinstance(page_refs, dict):  # a single hit is not wrapped in a list
            page_refs = [page_refs]
        refs.extend(page_refs)
        if len(refs) >= total or not page_refs:
            break
        page += 1
    return refs, total


def fetch_nor_index(gsn: str, fassung_vom: str, cache: NORCache, client: RisClient) -> list[dict]:
    """Fetch all NOR references for a law at a given Fassung date.

    Returns list of {nor_id, apa, typ, inkrafttretensdatum, titel}.
    """
    # "index2": listings cached by earlier versions of this code could be incomplete.
    cache_key = f"index2_{gsn}_{fassung_vom}.json"
    cached = cache.get_json(cache_key)
    if cached is not None:
        return cached

    refs = fetch_listing(client, {
        "Applikation": "BrKons",
        "Gesetzesnummer": gsn,
        "Fassung.FassungVom": fassung_vom,
    })
    results = []
    for ref in refs:
        meta = ref["Data"]["Metadaten"]
        br = meta.get("Bundesrecht", {}).get("BrKons", {})
        results.append({
            "nor_id": meta["Technisch"]["ID"],
            "apa": br.get("ArtikelParagraphAnlage") or "",
            "typ": br.get("Typ", ""),
            "inkrafttretensdatum": br.get("Inkrafttretensdatum", ""),
            "titel": br.get("Titel", ""),
        })

    cache.put_json(cache_key, results)
    return results


def _is_well_formed(xml_text: str) -> bool:
    try:
        ET.fromstring(xml_text)
    except ET.ParseError:
        return False
    return True


def fetch_nor_xml(nor_id: str, cache: NORCache, client: RisClient) -> str:
    """Fetch NOR XML content, with caching. Raises RisDataError if RIS sends no XML."""
    cache_key = f"{nor_id}.xml"
    cached = cache.get(cache_key)
    if cached is not None and _is_well_formed(cached):
        return cached

    resp = client.get(f"{XML_URL}/{nor_id}/{nor_id}.xml")
    resp.encoding = "utf-8"
    text = resp.text
    if not _is_well_formed(text):
        raise RisDataError(f"{nor_id}: the response is not well-formed XML")
    cache.put(cache_key, text)
    return text


def strip_ns(tag: str) -> str:
    """Strip XML namespace from tag."""
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def is_header_label(apa: str) -> bool:
    """True for '§ 0' and 'Art. 0', the RIS document with title and promulgation clause."""
    return re.fullmatch(r"\s*(?:§|Art\.?)\s*0\s*", apa) is not None


def parse_nor_xml(xml_text: str, nor_id: str, apa: str = "") -> dict:
    """Parse a single NOR XML document into a section dict.

    Returns {"section_id", "heading", "body", "body_blocks", "section_type", "nor_id"},
    or {} for a header document, a document without provision text or unreadable XML.
    """
    if is_header_label(apa):
        return {}
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return {}

    nutzdaten = root.find(f"{{{NAMESPACE}}}nutzdaten")
    if nutzdaten is None:
        return {}

    heading_parts = []
    blocks = []
    gldsym_text = ""

    def _process_children(parent):
        nonlocal gldsym_text
        for child in parent:
            tag = strip_ns(child.tag)
            ct = child.get("ct", "")

            if tag == "ueberschrift":
                if child.get("typ", "") != "titel" and ct == "text":
                    t = "".join(child.itertext()).strip()
                    if t:
                        heading_parts.append(t)

            elif tag in ("absatz", "listelem", "schlussteil", "schluss", "beschr", "abstand"):
                if ct != "text":
                    continue
                pieces = _split_at_tables(child)
                blocks.extend(
                    {"type": "text", "text": p} if isinstance(p, str) else p for p in pieces
                )
                if tag == "absatz" and pieces and not gldsym_text:
                    gld = child.find(f"{{{NAMESPACE}}}gldsym")
                    if gld is not None:
                        gldsym_text = "".join(gld.itertext()).strip()

            elif tag in LIST_TAGS:
                _process_items(tag, child, blocks)

            elif tag == "liste":
                _process_list(child, blocks)

            elif tag == "table":
                blocks.extend(_table_blocks(child))

            elif tag == "abschnitt":
                _process_children(child)

    _process_children(nutzdaten)

    if not blocks:
        return {}

    heading = " ".join(heading_parts)
    body = "\n".join(_render_block(b) for b in blocks)

    return {
        "section_id": _derive_section_id(heading, body, gldsym_text, apa, nor_id=nor_id),
        "heading": heading,
        "body": body,
        "body_blocks": blocks,
        "section_type": _derive_section_type(heading, apa),
        "nor_id": nor_id,
    }


def _table_rows(table):
    for child in table:
        tag = strip_ns(child.tag)
        if tag == "tr":
            yield child
        elif tag in ("thead", "tbody", "tfoot"):
            yield from _table_rows(child)


def _cell_text(cell) -> str:
    parts = []

    def walk(elem):
        parts.append(elem.text or "")
        for child in elem:
            gap = " " if strip_ns(child.tag) in CELL_BREAKS else ""
            parts.append(gap)
            walk(child)
            parts.append(gap + (child.tail or ""))

    walk(cell)
    return " ".join("".join(parts).split())


def _table_blocks(table) -> list[dict]:
    """Blocks for a <table>: normally one table block.

    RIS sometimes puts whole paragraphs and further tables inside a single layout
    cell. Such cells are emitted in document order as text and inner table blocks
    instead of being flattened into one run-on cell.
    """
    content_types = {elem.get("ct") for elem in table.iter() if elem.get("ct")}
    if content_types and "text" not in content_types:
        return []
    out: list[dict] = []
    pending: list[list[dict]] = []

    def flush():
        if pending:
            out.append({"type": "table", "rows": list(pending)})
            pending.clear()

    for tr in _table_rows(table):
        tds = [c for c in tr if strip_ns(c.tag) in ("td", "th")]
        complex_row = any(any(strip_ns(x.tag) == "table" for x in cell) for cell in tds)
        if complex_row:
            flush()
            for cell in tds:
                for piece in _split_at_tables(cell):
                    if isinstance(piece, str):
                        if piece.strip():
                            out.append({"type": "text", "text": piece.strip()})
                    else:
                        out.append(piece)
        else:
            cells = []
            for cell in tds:
                cells.append({
                    "text": _cell_text(cell),
                    # RIS uses these for grouped headers (e.g. one "Jahr" over four year columns).
                    "colspan": int(cell.get("colspan", "1") or 1),
                    "rowspan": int(cell.get("rowspan", "1") or 1),
                })
            if any(c["text"] for c in cells):
                pending.append(cells)
    flush()
    return out


def _split_at_tables(elem) -> list:
    """Content of an element in document order: strings, and table blocks between them."""
    pieces = []
    buffer = []

    def flush():
        text = "".join(buffer).strip()
        buffer.clear()
        if text:
            pieces.append(text)

    def walk(node):
        buffer.append(node.text or "")
        for child in node:
            if strip_ns(child.tag) == "table":
                flush()
                pieces.extend(_table_blocks(child))
            else:
                walk(child)
            buffer.append(child.tail or "")

    walk(elem)
    flush()
    return pieces


def _list_style(tag: str, list_elem) -> str:
    """Detect list style from symbols: 'ordered', 'letters', or 'roman'."""
    if tag in ("literaliste", "subliteraliste", "erlliste"):
        return "letters"
    if tag == "strichliste":
        return "dash"
    if tag == "ziffernliste":
        return "ordered"
    if tag == "betragliste":
        return "amounts"
    if tag == "betraglistetgue":
        return "letters"
    if tag == "aufzaehlung":
        first_li = list_elem.find(f"{{{NAMESPACE}}}listelem")
        if first_li is not None:
            sym = first_li.find(f"{{{NAMESPACE}}}symbol")
            if sym is not None:
                s = "".join(sym.itertext()).strip().lower().rstrip(".)")
                if re.match(r'^[a-z]+$', s):
                    return "letters"
                if re.match(r'^[ivxlcdm]+$', s):
                    return "roman"
    return "ordered"


def _process_items(tag: str, list_elem, blocks: list) -> None:
    """Append the items of a list; a table inside an item splits the list at that point."""
    style = _list_style(tag, list_elem)
    items = []

    def flush():
        nonlocal items
        if items:
            blocks.append({"type": "list", "style": style, "items": items})
            items = []

    for li in list_elem:
        li_tag = strip_ns(li.tag)
        if li_tag == "table":
            pieces, symbol = _table_blocks(li), ""
        elif li_tag == "listelem" and li.get("ct") == "text":
            pieces = _split_at_tables(li)
            sym = li.find(f"{{{NAMESPACE}}}symbol")
            symbol = "".join(sym.itertext()) if sym is not None else ""
            if pieces and isinstance(pieces[0], str):
                pieces[0] = pieces[0].removeprefix(symbol.strip()).strip()
            else:
                pieces.insert(0, "")
        else:
            continue
        for piece in pieces:
            if isinstance(piece, str):
                items.append({"symbol": symbol, "text": piece})
                symbol = ""
            elif piece:
                flush()
                blocks.append(piece)
    flush()


def _process_list(list_elem, blocks):
    """Process a <liste> element into structured list blocks."""
    schluss_items = []

    def flush():
        nonlocal schluss_items
        if schluss_items:
            blocks.append({"type": "list", "style": "schluss", "items": schluss_items})
            schluss_items = []

    for child in list_elem:
        tag = strip_ns(child.tag)
        if tag in ("schlussteil", "schluss") and child.get("ct") == "text":
            for piece in _split_at_tables(child):
                if isinstance(piece, str):
                    schluss_items.append({"text": piece})
                else:
                    flush()
                    blocks.append(piece)
        elif tag in LIST_TAGS:
            flush()
            _process_items(tag, child, blocks)
        elif tag == "liste":
            flush()
            _process_list(child, blocks)
        elif tag == "table":
            flush()
            blocks.extend(_table_blocks(child))
    flush()


def _render_block(block: dict) -> str:
    """Render a single body block to plain text."""
    if block["type"] == "text":
        return block["text"]
    if block["type"] == "list":
        lines = []
        for item in block["items"]:
            sym = item.get("symbol", "")
            text = item.get("text", "")
            if sym:
                lines.append(f"{sym} {text}")
            else:
                lines.append(text)
        return "\n".join(lines)
    if block["type"] == "table":
        return "\n".join(" | ".join(cell["text"] for cell in row) for row in block["rows"])
    return ""


# Numbers as in '5', '5a', '25ab' and '365m1'. Roman numerals only in capitals, and no label
# may run on into a word, so that 'Art der Leistung' is not read as article 'd'.
_NUMBER = r"\d+[a-zA-Z]{0,2}\d*"
_END = r"(?![^\W_])"
_ARTICLE = rf"(?i:Art(?:ikel)?)\.?\s*({_NUMBER}|[IVXLCDM]+){_END}"
_PARAGRAPH = rf"§\.?\s*({_NUMBER}){_END}"
_LABELS = (
    (re.compile(rf"\s*{_ARTICLE}\.?\s*{_PARAGRAPH}"), "Art_{}_§_{}"),
    (re.compile(rf"\s*{_ARTICLE}"), "Art_{}"),
    (re.compile(rf"\s*(?:(?i:Art(?:ikel)?)\.?\s*)?{_PARAGRAPH}"), "§_{}"),
    (re.compile(rf"\s*(?i:Anl(?:age)?)\.?\s*({_NUMBER}|[IVXLCDM]+|[A-Z]){_END}"), "Anlage_{}"),
)


def _derive_section_id(
    heading: str, body: str, gldsym_text: str = "", apa: str = "", *, nor_id: str = ""
) -> str:
    """Derive §_N, Art_N, Art_N_§_N or Anlage_N from APA, gldsym, heading or body text.

    Without a readable label the id is 'Section-' plus the document number, or plus a
    hash of the body if the document number is not known.
    """
    label = " ".join((apa or "").replace("\xa0", " ").split())
    if label:
        # RIS labels the document. If the label is of an unknown kind, keep it as it is
        # instead of guessing from the text, where the first words may cite another provision.
        for pattern, template in _LABELS:
            m = pattern.fullmatch(label)
            if m:
                return template.format(*m.groups())
        return re.sub(r"[^0-9A-Za-zÄÖÜäöüß§]+", "_", label).strip("_")
    for source in (gldsym_text, heading, body):
        for pattern, template in _LABELS:
            m = pattern.match(source or "")
            if m:
                return template.format(*m.groups())
    return f"Section-{nor_id or hashlib.sha256(body.encode('utf-8')).hexdigest()[:12]}"


def _derive_section_type(heading: str, apa: str = "") -> str:
    if apa:
        if "§" in apa:
            return "Paragraf"
        if re.match(r'Art(?:ikel)?', apa, re.IGNORECASE):
            return "Artikel"
        if re.match(r'\s*Anl(?:age)?\b', apa, re.IGNORECASE):
            return "Anlage"
    if re.match(r'Art(?:ikel)?\.?\s*[IVXLCDM\d]', heading, re.IGNORECASE):
        return "Artikel"
    if heading.startswith("§"):
        return "Paragraf"
    if "Anlage" in heading:
        return "Anlage"
    return "Paragraf"


def assemble_fassung(parsed_sections: list[dict], fassung_vom: str = "") -> dict[str, dict]:
    """Sections of one version, section id -> section, in ascending order of document number.

    Several documents in force on one date can carry the same label, for example the
    transitional 'Art. 2' of different amending acts. All are kept: the first has the plain
    id, later ones get '<id>_2', '<id>_3' and so on. Empty parse results are left out.
    """
    sections: dict[str, dict] = {}
    seen: dict[str, int] = {}
    for parsed in sorted(filter(None, parsed_sections), key=lambda p: p["nor_id"]):
        label = parsed["section_id"]
        seen[label] = seen.get(label, 0) + 1
        sid = label if seen[label] == 1 else f"{label}_{seen[label]}"
        sections[sid] = {
            "section_id": sid,
            "heading": parsed["heading"],
            "body": parsed["body"],
            "body_blocks": parsed["body_blocks"],
            "section_type": parsed["section_type"],
            "fassung_vom": fassung_vom,
            "nor_id": parsed["nor_id"],
        }
    return sections


def build_fassung(gsn: str, fassung_vom: str, cache: NORCache, client: RisClient) -> dict:
    """Build a complete fassung.json dict for a law at a given date from NOR XML.

    A failed request raises; an incomplete version is never returned.
    """
    parsed = [
        parse_nor_xml(fetch_nor_xml(ref["nor_id"], cache, client), ref["nor_id"], ref["apa"])
        for ref in fetch_nor_index(gsn, fassung_vom, cache, client)
    ]
    return assemble_fassung(parsed, fassung_vom)
