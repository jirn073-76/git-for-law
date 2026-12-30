#!/usr/bin/env python3
"""Build the four-file Zenodo package for the full 15,209-instrument corpus.

Uses the same export schema as build_zenodo_release.py and produces the exact four
files of the existing Zenodo record, plus zenodo_metadata.json for the upload.
Nothing is uploaded.

Usage:
    python scripts/build_zenodo_full_release.py --out /path/to/zenodo_full
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import shutil
import sys
import tarfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from build_zenodo_release import exports  # noqa: E402

SNAPSHOT = "2026-12-26"
VERSION = "2.0.0"
PREVIOUS_DOI = "10.5281/zenodo.21855630"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--laws-dir", type=Path, default=REPO_ROOT / "data" / "laws-full-next")
    ap.add_argument("--meta-dir", type=Path, default=REPO_ROOT / "data" / "full_meta")
    ap.add_argument("--index-dir", type=Path, default=REPO_ROOT / "data" / "full_index")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    out = args.out
    stage = out / "_stage"
    for sub in ("data", "metadata", "code", "docs", "audit"):
        (stage / sub).mkdir(parents=True, exist_ok=True)

    laws = json.loads((args.index_dir / "laws_index.json").read_text(encoding="utf-8"))
    manifest = json.loads((args.index_dir / "manifest.json").read_text(encoding="utf-8"))
    by_abbrev = {law["abbrev"]: law for law in laws}
    catalog = json.loads((args.meta_dir / "law_catalog_merged.json").read_text(encoding="utf-8"))

    raw_out = out / "versions_fulltext.jsonl.gz"
    corpus_out = out / "austrian-federal-law-git-corpus-complete.tar.gz"
    if raw_out.exists() and corpus_out.exists() and (out / "versions_fulltext_clean.jsonl.gz").exists():
        import gzip
        n = sum(1 for _ in gzip.open(raw_out, "rt", encoding="utf-8"))
        stats = {"laws": len(laws), "versions": n, "dated_versions": n,
                 "section_instances": 0}
        with gzip.open(out / "versions_fulltext_clean.jsonl.gz", "rt", encoding="utf-8") as fh:
            sections_n = sum(len(json.loads(line)["sections"]) for line in fh)
        stats["section_instances"] = sections_n
        print("reusing existing big exports:", stats, flush=True)
    else:
        stats = exports(args.laws_dir, by_abbrev, catalog, stage, out)
    if not corpus_out.exists():
        with tarfile.open(corpus_out, "w:gz") as tar:
            tar.add(args.laws_dir, arcname="data/laws")

    for name in ("gsn_to_abbrev.json", "law_catalog_merged.json", "synthetic_abbrevs.json",
                 "known_issues.json"):
        shutil.copy2(args.meta_dir / name, stage / "metadata" / name)
    shutil.copy2(args.index_dir / "manifest.json", stage / "metadata" / "manifest.json")
    shutil.copy2(args.index_dir / "laws_index.json", stage / "metadata" / "laws_index.json")
    for name in ("nor_xml.py", "ris_client.py", "corpus.py"):
        shutil.copy2(REPO_ROOT / "src" / "git_for_law_austria" / name, stage / "code" / name)
    for name in ("nor_batch_pipeline.py", "build_index.py", "check_corpus.py", "check_site.py",
                 "audit_against_ris.py", "ris_date_census.py", "make_known_issues.py",
                 "build_zenodo_release.py"):
        shutil.copy2(REPO_ROOT / "scripts" / name, stage / "code" / name)
    for name in ("DATA.md", "API.md", "DEPLOYMENT.md"):
        shutil.copy2(REPO_ROOT / "docs" / name, stage / "docs" / name)
    shutil.copy2(REPO_ROOT / "verification" / "README.md", stage / "docs" / "VERIFICATION.md")
    shutil.copy2(REPO_ROOT / "verification" / "sample.json", stage / "audit" / "sample.json")
    for name in ("corpus_check_full_2026-12-28.json", "audit_final_corpus_2026-12-25.json"):
        src = REPO_ROOT / "verification" / "results" / name
        if src.exists():
            shutil.copy2(src, stage / "audit" / name)

    inc = [law for law in laws if law.get("completeness") == "incomplete"]
    cc_file = REPO_ROOT / "full_cc_summary.json"
    cc = json.loads(cc_file.read_text(encoding="utf-8")) if cc_file.exists() else {}
    (stage / "audit" / "coverage_audit.md").write_text(f"""# Coverage audit, {SNAPSHOT}

- Instruments in the release: {stats['laws']} (all {stats['laws']} GSNs of the 1.0.0 corpus rebuilt from RIS)
- Dated versions: {stats['dated_versions']}; section instances: {stats['section_instances']}
- Instruments with every RIS-documented version date present: {manifest['counts']['completeness']['complete']}
- Instruments with dates for which RIS supplies no provision text: {len(inc)} (dates in metadata/known_issues.json)
- Version dates come from complete RIS document listings for every instrument.
- Offline whole-corpus check (code/check_corpus.py): {cc}
""", encoding="utf-8")

    (stage / "DATASHEET.md").write_text(DATASHEET.format(**stats, inc=len(inc), complete=manifest["counts"]["completeness"]["complete"]), encoding="utf-8")
    (stage / "README.md").write_text(README.format(**stats, inc=len(inc)), encoding="utf-8")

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

    description = DESCRIPTION.format(**stats)
    (out / "description.html").write_text(description, encoding="utf-8")
    (out / "zenodo_metadata.json").write_text(json.dumps({
        "metadata": {
            "title": f"Git for Law: {stats['dated_versions']:,} Versions of the Austrian Federal Statute Book ({SNAPSHOT} snapshot)",
            "version": VERSION,
            "publication_date": dt.date.today().isoformat(),
            "description": description,
            "upload_type": "dataset",
            "license": "cc-by-4.0",
            "keywords": ["Austrian law", "Bundesrecht", "RIS", "legislative history", "git", "versioned corpus"],
            "related_identifiers": [
                {"identifier": PREVIOUS_DOI, "relation": "isNewVersionOf", "scheme": "doi"},
                {"identifier": "https://github.com/jirn073-76/git-for-law", "relation": "isSupplementedBy", "scheme": "url"},
                {"identifier": "https://git-for-law.at", "relation": "isSupplementedBy", "scheme": "url"},
            ],
            "language": "deu",
        }
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(stats))
    for path in sorted(out.iterdir()):
        if path.is_file():
            print(f"  {path.stat().st_size/1e6:9.1f} MB  {path.name}")
    return 0


DATASHEET = """# Datasheet: Git for Law Austrian Federal Law ({laws} instruments, snapshot 2026-12-26)

Structure follows Gebru et al., "Datasheets for Datasets" (CACM 64(12), 2021).

## Motivation
For what purpose was the dataset created? Point-in-time retrieval and difference analysis of Austrian federal legislation: each instrument's history as one git repository, each version in force on a date as one commit. Who created it? Dionis Ramadani (Git for Law). Who funded it? Academic research; RIS provides the data free of charge.

## Composition
What do the instances represent? In versions_fulltext*.jsonl.gz one record per version with nested sections; in the git corpus one repository per instrument and one commit per version date. How many instances? {laws} instruments, {dated_versions} dated versions, {section_instances} section instances. Fields: section_id, heading, section_type, body, fassung_vom, and in the raw export nor_id and body_blocks (lists and tables, cells with colspan/rowspan). Missing: {inc} laws have dates for which RIS supplies no text (listed in metadata/known_issues.json); a small number of annotation or stub documents carry no provision text. Constitutional acts are covered only in part. Errors: parsed texts, non-authentic. Validation: 395 of 395 provisions in a frozen 50-law sample match RIS, and every section instance was compared with an independent re-read of its cached source document.

## Collection process
Acquired through RIS OGD API v2.6 and NOR-XML endpoints of "Bundesrecht konsolidiert", sequentially with a reduced pause of 0.3 seconds (user approved). Complete document listing per law, in-force sets from entry-into-force and expiry dates, documents RIS corrected after caching were fetched again. Harvest ran 26 to 28 December 2026; snapshot date 2026-12-26 is the start of the harvest. Ethical review: not applicable (public law).

## Preprocessing
Section ids from RIS labels; header documents (§ 0) and annotation-only documents excluded; duplicate NOR ids deduplicated. The clean export normalises whitespace and omits body_blocks; no duplicate-text repair was needed because the parser defects of 1.0.0 were fixed during harvesting. harvest_generation is reharvest_2026 for all records.

## Uses
Point-in-time legal QA, temporal retrieval and RAG, amendment analysis. Restrictions: non-authentic texts (BGBl is binding), versions exist only for entry-into-force dates, no statement on whether a law is still in force.

## Distribution and maintenance
Data CC BY 4.0 (attribution: Datenquelle: RIS - Rechtsinformationssystem des Bundes, Bundeskanzleramt, CC BY 4.0). Code AGPL-3.0. Snapshot is immutable; newer snapshots are separate versions.
"""

README = """# Git for Law Austrian Federal Law ({laws} instruments, snapshot 2026-12-26)

New version of https://doi.org/10.5281/zenodo.21855630.

## Files
- `austrian-federal-law-git-corpus-complete.tar.gz` - one git repository per instrument under `data/laws/` ({laws} repositories)
- `versions_fulltext_clean.jsonl.gz` - cleaned full text, one JSON record per version
- `versions_fulltext.jsonl.gz` - raw full text, one JSON record per version (includes nor_id and body_blocks)
- `austrian-federal-law-deposit.tar.gz` - documentation, DATASHEET.md, versions.csv and instruments.csv, RIS metadata, coverage audit, reconstruction and verification scripts, and checksums.txt

{laws} instruments, {dated_versions} dated versions, {section_instances} section instances. Snapshot 2026-12-26 (harvest 26 to 28 December 2026).
Directory keys: official RIS abbreviation where one exists; otherwise the deterministic title slug from the 1.0.0 corpus (four instruments have a synthetic abbreviation).
Types: typ from the RIS catalogue (V or BG, with federal constitutional acts grouped under BG as in 1.0.0).

## Schema
versions_fulltext*.jsonl.gz: `abbrev, gesetzesnummer, typ, effective_date, gazette_ref, harvest_generation, sections[]`. Sections: `section_id, heading, section_type, body, fassung_vom` plus `nor_id` and `body_blocks` in raw. `harvest_generation` is `reharvest_2026` throughout.

## Validation
Frozen 50-law RIS sample: 395 of 395 provisions and 133 of 133 section sets match. Offline check over every section instance against an independent re-read of the cached XML: see audit/corpus_check_full_2026-12-28.json and audit/coverage_audit.md. {inc} laws have dates without text in RIS (flagged, dates listed).

## Source and licence
RIS (Bundesrecht konsolidiert), Bundeskanzleramt der Republik Österreich, CC BY 4.0. Attribution: "Datenquelle: RIS - Rechtsinformationssystem des Bundes, Bundeskanzleramt, CC BY 4.0". Code in code/ is AGPL-3.0. Non-authentic texts; only the Bundesgesetzblatt is binding.
"""

DESCRIPTION = """<p>This dataset is a point-in-time, versioned representation of Austrian federal legislation, reconstructed from the consolidated texts published in the Austrian Legal Information System (RIS). It is a new snapshot of the Git for Law corpus (snapshot 2026-12-26, harvested 26 to 28 December 2026) with a repaired extraction pipeline.</p>
<p>The corpus covers {laws:,} instruments across {dated_versions:,} dated versions and {section_instances:,} section instances. Each instrument is an independent git repository; every consolidated version is one commit dated by its entry into force.</p>
<p><strong>Contents</strong></p>
<ul>
<li>austrian-federal-law-git-corpus-complete.tar.gz &mdash; One git repository per instrument ({laws:,} repositories); the authoritative version history</li>
<li>versions_fulltext_clean.jsonl.gz &mdash; Cleaned full text (whitespace-normalised, without body blocks), one JSON record per version</li>
<li>versions_fulltext.jsonl.gz &mdash; Raw full text, one JSON record per version, including structured body blocks</li>
<li>austrian-federal-law-deposit.tar.gz &mdash; Documentation, a datasheet (Gebru et al. structure), versions.csv and instruments.csv, supporting RIS metadata, the coverage audit, the reconstruction and verification scripts, and checksums.txt</li>
</ul>
<p><strong>Validation</strong></p>
<p>In a frozen 50-law sample checked directly against RIS, 395 of 395 sampled provisions and all 133 checked section sets match. The offline check in code/check_corpus.py compares every section instance with an independent re-read of its source document, and every version's dates and section counts with the RIS listings. The commit_sha column in versions.csv cross-references each version to its git commit.</p>
<p><strong>What changed compared with version 1.0.0</strong></p>
<p>The pipeline that produced version 1.0.0 dropped tables inside provisions, closing text after enumerations, lettered article suffixes, equally labelled documents in force together and provisions without an entry-into-force date, and it capped listings at 3,000 documents per instrument. This harvest uses a repaired parser and complete listings. Every record has harvest_generation = reharvest_2026, so version histories can be diffed within this release, but not against the 1.0.0 export. The duplicate-text repair needed in 1.0.0 is unnecessary here: clean differs from raw only by whitespace normalisation and the omission of body blocks.</p>
<p><strong>Provenance and licence</strong></p>
<p>Derived from RIS consolidated federal law (Bundesrecht konsolidiert), published as Austrian Open Government Data under CC BY 4.0 by the Federal Chancellery (Bundeskanzleramt). Attribution: &quot;Datenquelle: RIS - Rechtsinformationssystem des Bundes, Bundeskanzleramt, CC BY 4.0&quot;. The authentic source of Austrian federal law is the Bundesgesetzblatt (BGBl); the texts here are non-authentic and do not state whether an instrument is still in force. Versions exist only for dates on which a provision enters into force. Data CC BY 4.0; code under code/ is AGPL-3.0.</p>
"""

if __name__ == "__main__":
    sys.exit(main())
