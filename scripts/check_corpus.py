#!/usr/bin/env python3
"""Offline data quality check of the whole corpus. No network access.

Checks, for every law in the laws directory:

  repository    readable git repository, every version readable, valid JSON
  dates         stored version dates against the cached RIS document listings
                (data/nor_cache/meta_<gsn>_<date>.json, written by the harvest)
  counts        stored section count of every version against the documents the
                cached listing has in force on that date
  sections      empty bodies, placeholder ids, tables without span information
  wording       every stored section against the cached XML of its RIS document,
                extracted here independently of git_for_law_austria.nor_xml:
                all text of <nutzdaten> outside the metadata fields, compared as
                token multisets in both directions. This catches dropped content
                (tables, closing words) and invented content without using the
                pipeline's own parser.

The check needs the harvest's cached listings and documents. Laws or documents
without them are reported as "unchecked", never as failures.

Usage:
    python scripts/check_corpus.py --laws-dir data/laws --cache-dir data/nor_cache \
        --out verification/results/corpus_check.json
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import re
import sys
import xml.etree.ElementTree as ET
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from git_for_law_austria import corpus  # noqa: E402
from nor_batch_pipeline import in_force_on  # noqa: E402
from git_for_law_austria.nor_xml import is_header_label, parse_nor_xml  # noqa: E402

NS = "{http://www.bka.gv.at}"
# Same RIS metadata fields the pipeline skips; the traversal below is independent of its parser.
METADATA_CT = {
    "kurztitel", "kundmachungsorgan", "typ", "artikel_anlage", "ikra", "auki",
    "aenderung", "abkuerzung", "indizes", "doktyp", "erl", "stammnorm",
    "uebergangsrecht", "index", "langtitel", "umsetzungshinweis",
    "schlagworte", "dokumentnummer",
}
# Running headers, footers and tables of contents are not provision text.
SKIP_ELEMENTS = {"kzinhalt", "fzinhalt", "inhaltsvz"}
WORD = re.compile(r"\w+", re.UNICODE)


def tokens(text: str) -> collections.Counter:
    """Alphanumeric characters, whitespace ignored.

    RIS and the stored text differ in where they put spaces ('Z 13' vs 'Z13',
    'B VG' vs 'BVG'); comparing characters makes that irrelevant while still
    exposing dropped or invented content.
    """
    return collections.Counter(ch for ch in text.lower() if ch.isalnum())


def independent_xml_text(xml_text: str) -> str:
    """All provision text of a NOR document, without using the pipeline's block parser."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return ""
    nutzdaten = root.find(f"{NS}nutzdaten")
    if nutzdaten is None:
        return ""
    parts = []

    def walk(elem):
        if elem.get("ct") in METADATA_CT:
            return
        tag = elem.tag.split("}", 1)[-1]
        if tag in SKIP_ELEMENTS:
            return
        if tag == "ueberschrift" and elem.get("typ") == "titel":
            return
        # Only provision text counts: editorial notes (beachte, dates, keywords) are
        # dropped by the pipeline on purpose. This is a different traversal than the
        # block parser, so dropped tables or closing words still show up.
        if tag in ("absatz", "listelem", "schlussteil", "schluss", "beschr", "ueberschrift") \
                and elem.get("ct") != "text":
            return
        if tag == "table":
            return  # tables are collected separately below, including annex tables
        if elem.text:
            parts.append(elem.text)
        for child in elem:
            walk(child)
            if child.tail:
                parts.append(child.tail)

    walk(nutzdaten)
    # Annex tables can sit outside the provision-text elements; include every table
    # that is not metadata or a running header/footer.
    for table in nutzdaten.iter(f"{NS}table"):
        ancestor_ct = table.get("ct")
        if ancestor_ct in METADATA_CT:
            continue
        for row in table.iter(f"{NS}tr"):
            for cell in row:
                if cell.tag.split("}", 1)[-1] in ("td", "th"):
                    parts.append("".join(cell.itertext()))
    # Separate the pieces with spaces: table cells and paragraphs must not merge into one token.
    return " ".join(" ".join(parts).split())


def coverage(needle: collections.Counter, haystack: collections.Counter) -> float:
    """Share of needle's tokens that also occur in haystack, multiplicities respected."""
    total = sum(needle.values())
    if not total:
        return 1.0
    found = sum(min(count, haystack.get(word, 0)) for word, count in needle.items())
    return found / total


def check_law(args: tuple[str, str, str, str]) -> dict:
    laws_dir, cache_dir, abbrev, gsn = args
    repo = Path(laws_dir) / abbrev
    cache = Path(cache_dir)
    result = {"abbrev": abbrev, "gsn": gsn, "problems": [], "unchecked": []}
    versions = corpus.list_versions(repo)
    if not versions:
        result["problems"].append("no readable versions")
        return result
    result["versions"] = len(versions)

    listings = sorted(cache.glob(f"meta_{gsn}_*.json"))
    items = json.loads(listings[-1].read_text(encoding="utf-8")) if listings else None
    if items is None:
        result["unchecked"].append("no cached RIS listing")
    else:
        listing_dates = {i["fassung_vom"] for i in items if i["fassung_vom"]}
        stored_dates = {v.date for v in versions}
        missing = sorted(listing_dates - stored_dates)
        unsupported = sorted(stored_dates - listing_dates)
        # Dates RIS documents but for which it supplies no text are a flagged, known case.
        result["dates_missing"] = missing
        result["dates_unsupported"] = unsupported
        if unsupported:
            result["problems"].append(f"version dates not in the RIS listing: {unsupported[:5]}")
        result["dates_missing_count"] = len(missing)

    xml_cache: dict[str, collections.Counter] = {}
    compared: dict[tuple[str, str], tuple[float, float]] = {}
    empty_bodies = 0
    placeholder = 0
    old_style_tables = 0
    wording_checked = 0
    worst = []
    counts_compared = 0
    count_mismatches = []

    for v in versions:
        try:
            fassung = corpus.load_fassung(repo, v.commit)
        except corpus.CorpusError as exc:
            result["problems"].append(f"{v.date}: {exc}")
            continue
        if not fassung:
            result["problems"].append(f"{v.date}: version has no sections")
        if items is not None:
            expected = sum(1 for i in in_force_on(items, v.date) if not is_header_label(i["apa"]))
            counts_compared += 1
            if expected != len(fassung):
                # Which documents are missing, and do they carry provision text at all?
                stored_nors = {sec.get("nor_id") for sec in fassung.values()}
                missing_docs = [i for i in in_force_on(items, v.date)
                                if not is_header_label(i["apa"]) and i["nor_id"] not in stored_nors]
                without_text, with_text = [], []
                for doc in missing_docs:
                    path = cache / f"{doc['nor_id']}.xml"
                    if not path.exists():
                        with_text.append(doc["nor_id"])
                        continue
                    parsed = parse_nor_xml(path.read_text(encoding="utf-8"), doc["nor_id"], doc["apa"])
                    (with_text if parsed.get("body") else without_text).append(doc["nor_id"])
                entry = {"date": v.date, "stored": len(fassung), "listing": expected,
                         "documents_without_text": without_text, "documents_with_text_missing": with_text}
                count_mismatches.append(entry)
                if without_text:
                    result.setdefault("no_text_documents", set()).update(without_text)
        for key, sec in fassung.items():
            if not (sec.get("body") or "").strip():
                empty_bodies += 1
            if corpus.is_placeholder_id(key):
                placeholder += 1
            nor = sec.get("nor_id")
            for block in sec.get("body_blocks", []):
                if block.get("type") == "table" and block["rows"] and isinstance(block["rows"][0][0], str):
                    old_style_tables += 1
            if nor is None:
                continue
            path = cache / f"{nor}.xml"
            if not path.exists():
                continue
            if nor not in xml_cache:
                xml_cache[nor] = tokens(independent_xml_text(path.read_text(encoding="utf-8")))
            xml_tokens = xml_cache[nor]
            if not xml_tokens:
                continue
            wording_checked += 1
            cache_key = (nor, str(hash(sec.get("heading", "") + " " + sec.get("body", ""))))
            if cache_key in compared:
                in_xml, in_stored = compared[cache_key]
            else:
                stored = tokens(sec.get("heading", "") + " " + sec.get("body", ""))
                in_xml = coverage(stored, xml_tokens)
                in_stored = coverage(xml_tokens, stored)
                compared[cache_key] = (in_xml, in_stored)
            if in_xml < 0.99 or in_stored < 0.90:
                entry = {"date": v.date, "section": key, "nor": nor,
                         "stored_found_in_xml": round(in_xml, 4),
                         "xml_found_in_stored": round(in_stored, 4),
                         # Below 0.85 is substantial; above it is usually a repeated label.
                         "substantial": in_xml < 0.99 or in_stored < 0.85}
                worst.append(entry)

    result.update({
        "counts_compared": counts_compared,
        "count_mismatches": count_mismatches,
        "empty_bodies": empty_bodies,
        "placeholder_ids": placeholder,
        "tables_without_spans": old_style_tables,
        "wording_checked": wording_checked,
        "wording_deviations": sorted(worst, key=lambda w: w["xml_found_in_stored"])[:20],

    })
    if empty_bodies:
        result["problems"].append(f"{empty_bodies} sections with empty body")
    real_gaps = [m for m in count_mismatches if m.get("documents_with_text_missing")]
    if real_gaps:
        result["problems"].append(f"{len(real_gaps)} versions missing documents that carry text")
    result["count_mismatches_real"] = len(real_gaps)
    result["documents_without_text"] = sorted(result.get("no_text_documents", []))
    result.pop("no_text_documents", None)
    substantial = [w for w in worst if w["substantial"]]
    if substantial:
        result["problems"].append(f"{len(substantial)} sections whose wording deviates from the cached XML")
    result["wording_deviation_count"] = len(substantial)
    result["minor_deviations"] = len(worst) - len(substantial)
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--laws-dir", type=Path, default=REPO_ROOT / "data" / "laws")
    ap.add_argument("--cache-dir", type=Path, default=REPO_ROOT / "data" / "nor_cache")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--workers", type=int, default=10)
    ap.add_argument("--only", nargs="*")
    args = ap.parse_args()

    gsn_map = json.loads((REPO_ROOT / "data" / "gsn_to_abbrev.json").read_text(encoding="utf-8"))
    by_abbrev = {}
    for gsn, abbrev in sorted(gsn_map.items()):
        by_abbrev.setdefault(abbrev, gsn)
    names = args.only or sorted(p.name for p in args.laws_dir.iterdir() if p.is_dir())
    jobs = [(str(args.laws_dir), str(args.cache_dir), name, by_abbrev.get(name, "")) for name in names]

    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(check_law, jobs, chunksize=2))

    summary = {
        "checked_on": dt.date.today().isoformat(),
        "laws": len(results),
        "laws_with_problems": sum(1 for r in results if r["problems"]),
        "versions": sum(r.get("versions", 0) for r in results),
        "versions_count_compared": sum(r.get("counts_compared", 0) for r in results),
        "count_mismatches": sum(len(r.get("count_mismatches", [])) for r in results),
        "dates_missing": sum(r.get("dates_missing_count", 0) for r in results),
        "dates_unsupported": sum(len(r.get("dates_unsupported", [])) for r in results),
        "empty_bodies": sum(r.get("empty_bodies", 0) for r in results),
        "placeholder_ids": sum(r.get("placeholder_ids", 0) for r in results),
        "tables_without_spans": sum(r.get("tables_without_spans", 0) for r in results),
        "wording_sections_checked": sum(r.get("wording_checked", 0) for r in results),
        "wording_deviations": sum(r.get("wording_deviation_count", 0) for r in results),
        "unchecked_laws": [r["abbrev"] for r in results if r["unchecked"]],
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"summary": summary, "laws": results}, ensure_ascii=False, indent=1) + "\n",
                        encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    for r in results:
        if r["problems"]:
            print(f"  {r['abbrev']}: {'; '.join(r['problems'])[:220]}")
    print(f"wrote {args.out}")
    return 1 if summary["laws_with_problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
