#!/usr/bin/env python3
"""Build a Zenodo release package from the current corpus.

Writes into the output directory:

  austrian-federal-law-git-corpus-2026-12-25.tar.gz   the law repositories
  versions_fulltext.jsonl.gz                          one row per section instance
  data/versions.csv, data/instruments.csv             tabular exports
  metadata/                                           catalogue, manifest, known issues
  code/                                               the pipeline and check scripts
  docs/                                               README, DATASHEET, verification record
  audit/                                              RIS sample audit and offline check
  checksums.txt                                       sha256 of every file
  zenodo_metadata.json                                metadata for a new version

Nothing is uploaded. See docs/ZENODO.md for the publishing steps.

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
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from git_for_law_austria import corpus  # noqa: E402

SNAPSHOT = "2026-12-25"
VERSION = "2.0.0"
PREVIOUS_DOI = "10.5281/zenodo.21855630"


def exports(laws_dir: Path, by_abbrev: dict[str, dict], out: Path) -> dict:
    stats = {"laws": 0, "versions": 0, "section_instances": 0}
    with gzip.open(out / "versions_fulltext.jsonl.gz", "wt", encoding="utf-8", compresslevel=6) as full, \
            open(out / "data" / "versions.csv", "w", encoding="utf-8", newline="") as vf, \
            open(out / "data" / "instruments.csv", "w", encoding="utf-8", newline="") as inf:
        version_writer = csv.writer(vf)
        version_writer.writerow(["abbrev", "gsn", "fassung_vom", "commit", "sections", "note"])
        instrument_writer = csv.writer(inf)
        instrument_writer.writerow(["abbrev", "gsn", "name", "versions", "sections_newest",
                                    "latest_fassung_vom", "newest_fassung_vom", "completeness"])
        for repo in sorted(laws_dir.iterdir()):
            if not repo.is_dir():
                continue
            abbrev = repo.name
            meta = by_abbrev.get(abbrev, {})
            versions = corpus.list_versions(repo)
            if not versions:
                continue
            stats["laws"] += 1
            for v in versions:
                fassung = corpus.load_fassung(repo, v.commit)
                stats["versions"] += 1
                version_writer.writerow([abbrev, meta.get("gsn", ""), v.date, v.commit, len(fassung), v.note])
                for key in sorted(fassung, key=corpus.section_sort_key):
                    sec = fassung[key]
                    full.write(json.dumps({
                        "abbrev": abbrev, "gsn": meta.get("gsn", ""), "fassung_vom": v.date,
                        "commit": v.commit, "section_id": key,
                        "heading": sec.get("heading", ""), "body": sec.get("body", ""),
                        "section_type": sec.get("section_type", ""), "nor_id": sec.get("nor_id"),
                        "body_blocks": sec.get("body_blocks", []),
                    }, ensure_ascii=False) + "\n")
                    stats["section_instances"] += 1
            latest = corpus.latest_at_snapshot(versions, SNAPSHOT)
            instrument_writer.writerow([
                abbrev, meta.get("gsn", ""), meta.get("name", ""), len(versions),
                len(corpus.load_fassung(repo, latest.commit)) if latest else 0,
                latest.date if latest else "", max(v.date for v in versions), meta.get("completeness", ""),
            ])
    return stats


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--laws-dir", type=Path, default=REPO_ROOT / "data" / "laws")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    out = args.out
    for sub in ("data", "metadata", "code", "docs", "audit"):
        (out / sub).mkdir(parents=True, exist_ok=True)

    laws = json.loads((REPO_ROOT / "data" / "laws_index.json").read_text(encoding="utf-8"))
    by_abbrev = {law["abbrev"]: law for law in laws}
    manifest = json.loads((REPO_ROOT / "data" / "manifest.json").read_text(encoding="utf-8"))

    stats = exports(args.laws_dir, by_abbrev, out)

    archive = out / f"austrian-federal-law-git-corpus-{SNAPSHOT}.tar.gz"
    subprocess.run([
        "tar", "--sort=name", "--owner=0", "--group=0", "--numeric-owner",
        "-czf", str(archive), "-C", str(args.laws_dir.parent), "laws",
    ], check=True)

    for name in ("gsn_to_abbrev.json", "law_catalog_merged.json", "synthetic_abbrevs.json",
                 "known_issues.json", "manifest.json", "laws_index.json"):
        shutil.copy2(REPO_ROOT / "data" / name, out / "metadata" / name)
    for name in ("nor_xml.py", "ris_client.py", "corpus.py"):
        shutil.copy2(REPO_ROOT / "src" / "git_for_law_austria" / name, out / "code" / name)
    for name in ("nor_batch_pipeline.py", "build_index.py", "check_corpus.py", "check_site.py",
                 "audit_against_ris.py", "ris_date_census.py", "make_known_issues.py"):
        shutil.copy2(REPO_ROOT / "scripts" / name, out / "code" / name)
    for name in ("README.md",):
        shutil.copy2(REPO_ROOT / name, out / "docs" / name)
    for name in ("DATA.md", "API.md", "DEPLOYMENT.md"):
        shutil.copy2(REPO_ROOT / "docs" / name, out / "docs" / name)
    shutil.copy2(REPO_ROOT / "verification" / "README.md", out / "docs" / "VERIFICATION.md")
    shutil.copy2(REPO_ROOT / "verification" / "sample.json", out / "audit" / "sample.json")
    for name in ("audit_final_corpus_2026-12-25.json", "corpus_check_2026-12-26.json"):
        shutil.copy2(REPO_ROOT / "verification" / "results" / name, out / "audit" / name)
    (out / "audit" / "ris_data_quality_audit.md").write_text(
        "# Validation\n\nSee docs/VERIFICATION.md for the full record. "
        "audit_final_corpus_2026-12-25.json compares the frozen 50-law sample with RIS; "
        "corpus_check_2026-12-26.json is the offline check of every section instance.\n",
        encoding="utf-8")

    description = (
        "<p>Austrian federal legislation as versioned git histories: one repository per instrument, "
        "one commit per version date, the full wording of each version in <code>fassung.json</code>. "
        "Source: RIS (Rechtsinformationssystem des Bundes), application Bundesrecht konsolidiert, "
        "retrieved through the RIS OGD API v2.6 and NOR-XML documents. Data: CC BY 4.0, "
        "Bundeskanzleramt der Republik Österreich.</p>"
        f"<p>Version {VERSION} is a re-harvest of {SNAPSHOT} with a repaired parser and a new "
        "validation chain. It covers the 1,357 instruments carrying an official RIS abbreviation "
        f"({stats['versions']:,} dated versions, {stats['section_instances']:,} section instances). "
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
            "title": f"Austrian Federal Law as Versioned Git Histories ({SNAPSHOT} harvest)",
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

    (out / "README.md").write_text(f"""# Austrian Federal Law as Versioned Git Histories, {SNAPSHOT}

Version {VERSION} of the Git for Law corpus. New version of {PREVIOUS_DOI}.

## What this is

One git repository per instrument in `laws/<abbreviation>/`, one commit per version date
(`<abbreviation> [YYYY-MM-DD]: <RIS Kundmachungsorgan>`), the complete wording of that version in
`fassung.json` (section id -> heading, body, body_blocks, section_type, nor_id). Body blocks keep
lists and tables, table cells including colspan/rowspan.

{stats['laws']:,} instruments, {stats['versions']:,} dated versions, {stats['section_instances']:,} section instances.
Scope: the federal instruments with an official RIS abbreviation. Snapshot {SNAPSHOT}.

## Files

- `austrian-federal-law-git-corpus-{SNAPSHOT}.tar.gz` - the repositories
- `versions_fulltext.jsonl.gz` - one JSON row per section instance
- `data/versions.csv`, `data/instruments.csv` - tabular exports
- `metadata/` - catalogue, Gesetzesnummer mapping, manifest, exclusions and completeness flags
- `code/` - harvest, index, API and validation code (AGPL-3.0)
- `docs/` - project documentation and the verification record
- `audit/` - frozen sample, RIS sample audit, offline whole-corpus check
- `checksums.txt` - sha256 of every file

## Source, licence and changes

RIS, application Bundesrecht konsolidiert, published by the Bundeskanzleramt der Republik
Oesterreich, used under CC BY 4.0 (https://www.ris.bka.gv.at/UI/Ogd.aspx).
Attribution: Datenquelle: RIS - Rechtsinformationssystem des Bundes, Bundeskanzleramt, CC BY 4.0.
Texts were extracted from the RIS NOR-XML documents by a parser, split into sections and stored as
one git commit per version date. The texts are not authentic; only the Bundesgesetzblatt is binding.

## Validation and limits

Frozen 50-law RIS sample: 395 of 395 provisions and 133 of 133 checked section sets match.
Offline whole-corpus check: every section instance compared with an independent re-read of its
source document, no substantial deviations. Ten entries without provisions are excluded, 26 laws
have dates for which RIS supplies no text, and 7 further documents are annotations or stubs.
Versions exist for entry-into-force dates only; the data do not say whether a law is still in force.
The instrument universe is the official-abbreviation subset, not all of federal law.

## Reproduce

```
python code/nor_batch_pipeline.py --help       # harvest (RIS terms of use apply)
python code/build_index.py --snapshot {SNAPSHOT}
python code/check_corpus.py --out corpus_check.json
```
""", encoding="utf-8")

    files = sorted(p for p in out.rglob("*") if p.is_file() and p.name != "checksums.txt")
    lines = []
    for path in files:
        digest = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                digest.update(chunk)
        lines.append(f"{digest.hexdigest()}  {path.relative_to(out)}")
    (out / "checksums.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(json.dumps(stats, indent=1))
    for path in files:
        print(f"  {path.stat().st_size/1e6:9.1f} MB  {path.relative_to(out)}")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
