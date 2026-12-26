#!/usr/bin/env python3
"""Build a Zenodo release package in the format of the 1.0.0 record.

Produces exactly the four files of the existing record, with this corpus's numbers:

  austrian-federal-law-git-corpus-complete.tar.gz
      One git repository per instrument under data/laws/<abbreviation>/.
  versions_fulltext.jsonl.gz
      One JSON record per version: {abbrev, gesetzesnummer, typ, effective_date,
      gazette_ref, harvest_generation, sections: [...]}. Sections additionally carry
      nor_id and body_blocks (lists and tables, cells with colspan/rowspan).
  versions_fulltext_clean.jsonl.gz
      The same records prepared for text analysis: no body_blocks, non-breaking
      spaces and whitespace normalised. The duplicate-text repair of 1.0.0 is not
      needed in this harvest; clean differs from raw by normalisation only.
  austrian-federal-law-deposit.tar.gz
      Documentation, DATASHEET.md (Gebru et al. structure), data/versions.csv and
      data/instruments.csv, RIS metadata, the coverage audits, the reconstruction
      and verification scripts, README.md and checksums.txt.

zenodo_metadata.json is written next to them for the upload, it is not part of the record.
Nothing is uploaded. See docs/ZENODO.md.

Usage:
    python scripts/build_zenodo_release.py --out /path/to/zenodo_release
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import gzip
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from git_for_law_austria import corpus  # noqa: E402

SNAPSHOT = "2026-12-25"
VERSION = "2.0.0"
PREVIOUS_DOI = "10.5281/zenodo.21855630"
GENERATION = "reharvest_2026"


def exports(laws_dir: Path, by_abbrev: dict[str, dict], catalog: dict, stage: Path, out: Path) -> dict:
    stats = {"laws": 0, "versions": 0, "dated_versions": 0, "section_instances": 0}
    data = stage / "data"
    data.mkdir(parents=True, exist_ok=True)
    with gzip.open(out / "versions_fulltext.jsonl.gz", "wt", encoding="utf-8") as raw, \
            gzip.open(out / "versions_fulltext_clean.jsonl.gz", "wt", encoding="utf-8") as clean, \
            open(data / "versions.csv", "w", encoding="utf-8", newline="") as vf, \
            open(data / "instruments.csv", "w", encoding="utf-8", newline="") as inf:
        vw = csv.writer(vf)
        vw.writerow(["abbrev", "gesetzesnummer", "typ", "effective_date",
                     "gazette_ref", "n_sections", "commit_sha", "harvest_generation"])
        iw = csv.writer(inf)
        iw.writerow(["abbrev", "display", "gesetzesnummer", "typ", "name",
                     "n_versions", "n_dated_versions", "n_sections_current",
                     "first_effective_date", "last_effective_date", "synthetic_abbrev"])
        for repo in sorted(laws_dir.iterdir()):
            if not repo.is_dir():
                continue
            abbrev = repo.name
            meta = by_abbrev.get(abbrev, {})
            gsn = meta.get("gsn") or ""
            typ = catalog.get(gsn, {}).get("typ", "BG")
            name = meta.get("name", "")
            versions = corpus.list_versions(repo)
            if not versions:
                continue
            stats["laws"] += 1
            dates = []
            latest = corpus.latest_at_snapshot(versions, SNAPSHOT)
            for v in versions:
                fassung = corpus.load_fassung(repo, v.commit)
                stats["versions"] += 1
                if v.date:
                    dates.append(v.date)
                    stats["dated_versions"] += 1
                vw.writerow([abbrev, gsn, typ, v.date, v.note, len(fassung), v.commit, GENERATION])
                sections, clean_sections = [], []
                for key in sorted(fassung, key=corpus.section_sort_key):
                    sec = fassung[key]
                    sections.append({
                        "section_id": key, "heading": sec.get("heading", ""),
                        "section_type": sec.get("section_type", ""), "body": sec.get("body", ""),
                        "fassung_vom": v.date, "nor_id": sec.get("nor_id"),
                        "body_blocks": sec.get("body_blocks", []),
                    })
                    clean_sections.append({
                        "section_id": key,
                        "heading": re.sub(r"\s+", " ", sec.get("heading", "").replace("\xa0", " ")).strip(),
                        "section_type": sec.get("section_type", ""),
                        "body": re.sub(r"[ \t]+", " ", sec.get("body", "").replace("\xa0", " ")).strip(),
                        "fassung_vom": v.date,
                    })
                    stats["section_instances"] += 1
                record = {"abbrev": abbrev, "gesetzesnummer": gsn, "typ": typ,
                          "effective_date": v.date, "gazette_ref": v.note,
                          "harvest_generation": GENERATION}
                raw.write(json.dumps({**record, "sections": sections}, ensure_ascii=False) + "\n")
                clean.write(json.dumps({**record, "sections": clean_sections}, ensure_ascii=False) + "\n")
            dates.sort()
            iw.writerow([abbrev, name or abbrev, gsn, typ, name, len(versions), len(dates),
                         len(corpus.load_fassung(repo, latest.commit)) if latest else 0,
                         dates[0] if dates else "", dates[-1] if dates else "",
                         bool(meta.get("synthetic", False))])
    return stats


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--laws-dir", type=Path, default=REPO_ROOT / "data" / "laws")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    out = args.out
    stage = out / "deposit"
    for sub in ("metadata", "code", "docs", "audit"):
        (stage / sub).mkdir(parents=True, exist_ok=True)

    laws = json.loads((REPO_ROOT / "data" / "laws_index.json").read_text(encoding="utf-8"))
    by_abbrev = {law["abbrev"]: law for law in laws}
    catalog = json.loads((REPO_ROOT / "data" / "law_catalog_merged.json").read_text(encoding="utf-8"))
    manifest = json.loads((REPO_ROOT / "data" / "manifest.json").read_text(encoding="utf-8"))

    stats = exports(args.laws_dir, by_abbrev, catalog, stage, out)

    with tarfile.open(out / "austrian-federal-law-git-corpus-complete.tar.gz", "w:gz") as tar:
        tar.add(args.laws_dir, arcname="data/laws")

    for name in ("gsn_to_abbrev.json", "law_catalog_merged.json", "synthetic_abbrevs.json",
                 "known_issues.json", "manifest.json", "laws_index.json"):
        shutil.copy2(REPO_ROOT / "data" / name, stage / "metadata" / name)
    for name in ("nor_xml.py", "ris_client.py", "corpus.py"):
        shutil.copy2(REPO_ROOT / "src" / "git_for_law_austria" / name, stage / "code" / name)
    for name in ("nor_batch_pipeline.py", "build_index.py", "check_corpus.py", "check_site.py",
                 "audit_against_ris.py", "ris_date_census.py", "make_known_issues.py",
                 "build_zenodo_release.py"):
        shutil.copy2(REPO_ROOT / "scripts" / name, stage / "code" / name)
    shutil.copy2(REPO_ROOT / "README.md", stage / "docs" / "PROJECT_README.md")
    for name in ("DATA.md", "API.md", "DEPLOYMENT.md"):
        shutil.copy2(REPO_ROOT / "docs" / name, stage / "docs" / name)
    shutil.copy2(REPO_ROOT / "verification" / "README.md", stage / "docs" / "VERIFICATION.md")
    shutil.copy2(REPO_ROOT / "verification" / "sample.json", stage / "audit" / "sample.json")
    for name in ("audit_final_corpus_2026-12-25.json", "corpus_check_2026-12-26.json"):
        shutil.copy2(REPO_ROOT / "verification" / "results" / name, stage / "audit" / name)

    excluded = manifest.get("excluded", [])
    incomplete = [law for law in laws if law.get("completeness") == "incomplete"]
    (stage / "audit" / "coverage_audit.md").write_text(f"""# Coverage audit, {SNAPSHOT}

- Instruments in the catalogue (official RIS abbreviations): {len(catalog) and len(json.loads((REPO_ROOT / 'data' / 'gsn_to_abbrev.json').read_text()))}
- Instruments built and in this release: {stats['laws']}
- Excluded because RIS holds only a header document (no provisions): {len(excluded)}
- Laws with every documented version present: {manifest['counts']['completeness']['complete']}
- Laws with dates for which RIS supplies no text: {len(incomplete)} (dates listed in metadata/known_issues.json)
- Dated versions: {stats['dated_versions']}; section instances: {stats['section_instances']}
- Version dates: every date of every law was read from a complete RIS document listing.
- Frozen 50-law RIS sample: 395 of 395 provisions and 133 of 133 checked section sets match.
- Offline check of all {stats['section_instances']} section instances against an independent
  re-read of the source documents: no substantial deviations.
- 7 further RIS documents are annotations or stubs without provision text and are not stored.
""", encoding="utf-8")

    (stage / "DATASHEET.md").write_text(f"""# Datasheet: Austrian Federal Law as Versioned Git Histories ({SNAPSHOT})

Structure follows Gebru et al., "Datasheets for Datasets" (CACM 64(12), 2021).

## Motivation
For what purpose was the dataset created? Point-in-time retrieval and difference analysis of
Austrian federal legislation: each instrument's history as one git repository, each version in
force on a date as one commit. Who created it? Dionis Ramadani, as a personal research project
(Git for Law). Who funded it? No funding.

## Composition
What do the instances represent? In versions_fulltext*.jsonl.gz, one record per version of an
instrument, with its sections. In the git corpus, one repository per instrument and one commit per
version date. How many instances? {stats['laws']} instruments, {stats['dated_versions']} dated versions,
{stats['section_instances']} section instances. What data does each instance contain? Section id,
heading, body, section type, RIS document number (nor_id); raw also body_blocks with lists and
tables (cells keep colspan/rowspan). Is any information missing? {len(excluded)} catalogue entries
have no provisions in RIS and are excluded; {len(incomplete)} laws have dates for which RIS supplies
no text (listed in metadata/known_issues.json); 7 further documents are annotations or stubs.
Tables in RIS that exist only as PDF are not covered. Are there errors? The texts are extracted
by a parser; residual errors are possible. Validation: 395 of 395 sampled provisions match RIS,
and every section instance was checked against an independent re-read of its source document.

## Collection process
How was the data acquired? RIS OGD API v2.6 and NOR-XML documents of the application "Bundesrecht
konsolidiert", read sequentially at two seconds per request within the RIS terms of use. Complete
document listing per law, in-force sets computed from entry-into-force and expiry dates, each
version committed with its RIS Kundmachungsorgan. Documents RIS corrected after caching were
fetched again. Over what timeframe? Harvest of {SNAPSHOT}; some documents were cached in May 2026
and refreshed when RIS marked them changed. Was the data validated? Yes, see audit/ and
docs/VERIFICATION.md.

## Preprocessing, cleaning, labelling
Sections are derived from the RIS label of each document; lists and tables are parsed into
body_blocks; header documents (§ 0) and annotation-only documents are not stored. The clean
export only normalises whitespace and drops body_blocks. No labels were annotated by humans.

## Uses
Tasks: point-in-time legal retrieval, amendment analysis, version-aware legal NLP. Restrictions:
non-authentic texts, no statement about whether a law is still in force, versions exist only for
entry-into-force dates, instrument universe limited to official RIS abbreviations. Not a source of
legal advice.

## Distribution
Dataset: CC BY 4.0, attribution "Datenquelle: RIS - Rechtsinformationssystem des Bundes,
Bundeskanzleramt, CC BY 4.0". Code in code/: AGPL-3.0. Third-party restrictions: RIS OGD terms
(https://www.ris.bka.gv.at/UI/Ogd.aspx) apply to re-harvesting.

## Maintenance
Personal project, best effort. No personal data is contained; the texts are public legislation.
""", encoding="utf-8")

    (stage / "README.md").write_text(f"""# Austrian Federal Law as Versioned Git Histories, {SNAPSHOT}

Version {VERSION} of https://doi.org/{PREVIOUS_DOI}.

## Files of the record

| file | contents |
|---|---|
| `austrian-federal-law-git-corpus-complete.tar.gz` | One git repository per instrument under `data/laws/` ({stats['laws']} repositories); the authoritative version history |
| `versions_fulltext_clean.jsonl.gz` | Cleaned full text, one JSON record per version |
| `versions_fulltext.jsonl.gz` | Raw full text, one JSON record per version (includes body_blocks) |
| `austrian-federal-law-deposit.tar.gz` | This documentation and tabular exports, DATASHEET.md (Gebru et al. structure), versions.csv and instruments.csv, supporting RIS metadata, the coverage audit, the reconstruction and verification scripts, and a SHA-256 manifest (checksums.txt) |

{stats['laws']} instruments, {stats['dated_versions']} dated versions, {stats['section_instances']} section instances.
Scope: the federal instruments with an official RIS abbreviation, snapshot {SNAPSHOT}.
This is the repaired official-abbreviation subset, not a superset of the 15,209-instrument 1.0.0 corpus.

## Schema

versions_fulltext*.jsonl.gz, one record per version:
`abbrev, gesetzesnummer, typ, effective_date, gazette_ref, harvest_generation, sections[]`.
Each section: `section_id, heading, section_type, body, fassung_vom`; raw adds `nor_id` and
`body_blocks` (lists and tables, table cells with colspan/rowspan). Clean normalises whitespace
and omits body_blocks. typ comes from the RIS catalogue (BG, BVG, V).
harvest_generation is `reharvest_2026` for every record of this release.

versions.csv: `abbrev, gesetzesnummer, typ, effective_date, gazette_ref, n_sections, commit_sha,
harvest_generation`.
instruments.csv: `abbrev, display, gesetzesnummer, typ, name, n_versions, n_dated_versions,
n_sections_current, first_effective_date, last_effective_date, synthetic_abbrev`.

## Source, licence and changes

RIS, application Bundesrecht konsolidiert, published by the Bundeskanzleramt der Republik
Oesterreich, used under CC BY 4.0 (https://www.ris.bka.gv.at/UI/Ogd.aspx).
Attribution: Datenquelle: RIS - Rechtsinformationssystem des Bundes, Bundeskanzleramt, CC BY 4.0.
Texts were extracted from RIS NOR-XML documents by a parser, split into sections and stored as
one git commit per version date. The texts are not authentic; only the Bundesgesetzblatt is binding.

## Validation and limits

Frozen 50-law RIS sample: 395 of 395 provisions and 133 of 133 checked section sets match.
Offline whole-corpus check: every section instance compared with an independent re-read of its
source document, no substantial deviations. Ten entries without provisions are excluded, 26 laws
have dates for which RIS supplies no text, and 7 further documents are annotations or stubs.
Versions exist for entry-into-force dates only; the data do not say whether a law is still in force.

## Reproduce

```
python code/nor_batch_pipeline.py --help       # harvest (RIS terms of use apply)
python code/build_index.py --snapshot {SNAPSHOT}
python code/check_corpus.py --out corpus_check.json
```
""", encoding="utf-8")

    files = sorted(p for p in stage.rglob("*") if p.is_file())
    lines = []
    for path in files:
        digest = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                digest.update(chunk)
        lines.append(f"{digest.hexdigest()}  {path.relative_to(stage)}")
    (stage / "checksums.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")

    with tarfile.open(out / "austrian-federal-law-deposit.tar.gz", "w:gz") as tar:
        for path in sorted(stage.rglob("*")):
            if path.is_file():
                tar.add(path, arcname=str(path.relative_to(stage)))
    shutil.rmtree(stage)

    description = (
        "<p>Austrian federal legislation as versioned git histories: one repository per instrument, "
        "one commit per version date, the full wording of each version in <code>fassung.json</code>. "
        "Source: RIS (Rechtsinformationssystem des Bundes), application Bundesrecht konsolidiert, "
        "retrieved through the RIS OGD API v2.6 and NOR-XML documents. Data: CC BY 4.0, "
        "Bundeskanzleramt der Republik Österreich.</p>"
        f"<p>Version {VERSION} is a re-harvest of {SNAPSHOT} with a repaired parser and a new "
        f"validation chain: {stats['laws']:,} instruments with an official RIS abbreviation, "
        f"{stats['dated_versions']:,} dated versions, {stats['section_instances']:,} section instances. "
        "The earlier 1.0.0 record covered a larger instrument universe with an older parser; this "
        "release is the repaired official-abbreviation subset, not a superset. Tables, closing "
        "words after lists, equally labelled documents and provisions without an entry-into-force "
        "date are now stored; documents RIS corrected are refreshed.</p>"
        "<p>Validation: frozen 50-law sample against RIS (395 of 395 provisions and all 133 "
        "checked section sets match), an offline check of every section instance against an "
        "independent re-read of the source documents, and an acceptance check of every version "
        "through the web API. Ten catalogue entries with only a header document are excluded and "
        "26 laws have dates for which RIS supplies no text; both are listed in the metadata. "
        "The texts are non-authentic RIS consolidations; no warranty.</p>"
    )
    (out / "zenodo_metadata.json").write_text(json.dumps({
        "metadata": {
            "title": f"Evidence from {stats['dated_versions']:,} Versions of the Austrian Federal Statute Book",
            "version": VERSION,
            "publication_date": dt.date.today().isoformat(),
            "description": description,
            "upload_type": "dataset",
            "license": "cc-by-4.0",
            "creators": [{"name": "Ramadani, Dionis"}],
            "keywords": ["Austrian law", "Bundesrecht", "RIS", "legislative history", "git", "versioned corpus"],
            "related_identifiers": [
                {"identifier": PREVIOUS_DOI, "relation": "isNewVersionOf", "scheme": "doi"},
                {"identifier": "https://github.com/jirn073-76/git-for-law", "relation": "isSupplementedBy", "scheme": "url"},
                {"identifier": "https://git-for-law.at", "relation": "isSupplementedBy", "scheme": "url"},
            ],
            "language": "deu",
        }
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(json.dumps(stats, indent=1))
    for path in sorted(out.iterdir()):
        if path.is_file():
            print(f"  {path.stat().st_size/1e6:9.1f} MB  {path.name}")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
