#!/usr/bin/env python3
"""Build the files the web application serves from a corpus of law repositories.

Reads every repository under the laws directory and writes three files:

  laws_index.json      one entry per law (the list on the start page)
  versions_index.json  the versions of every law with what changed in each
  manifest.json        snapshot date, source, counts, exclusions and a
                       fingerprint of the corpus the index was built from

The web server refuses to start when the fingerprint does not match the
repositories it is given, so an index can no longer be served with a corpus it
was not built from.

A law is left out of the index, and listed in the manifest with the reason, when

  * its directory holds no readable repository or no version, or
  * data/known_issues.json marks it as excluded (for example because the
    newest versions documented in RIS are missing).

Usage:
    python scripts/build_index.py --snapshot 2026-05-15
    python scripts/build_index.py --snapshot 2026-05-15 --laws-dir /srv/corpus/laws
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from git_for_law_austria import corpus  # noqa: E402

LAWS_DIR = ROOT / "data" / "laws"
MAX_CHANGED_LISTED = 30

SOURCE = {
    "name": "Rechtsinformationssystem des Bundes (RIS), Bundesrecht konsolidiert",
    "publisher": "Bundeskanzleramt der Republik Österreich",
    "url": "https://www.ris.bka.gv.at/",
    "access": "RIS OGD API v2.6 (https://data.bka.gv.at/ris/api/v2.6/Bundesrecht) and NOR-XML documents",
    "licence": "CC BY 4.0",
    "licence_url": "https://creativecommons.org/licenses/by/4.0/deed.de",
    "terms_url": "https://www.ris.bka.gv.at/UI/Ogd.aspx",
    "attribution": "Datenquelle: RIS – Rechtsinformationssystem des Bundes, Bundeskanzleramt, CC BY 4.0",
    "modifications": "Texte maschinell aus den RIS-Dokumenten extrahiert, in Abschnitte zerlegt "
                     "und je Fassung als Git-Commit gespeichert.",
}


def summarize_law(args: tuple[str, str, str]) -> dict:
    """Read one repository. Runs in a worker process."""
    repo_path, snapshot, abbrev = args
    repo = Path(repo_path)
    head = corpus.head_commit(repo) if corpus.is_repository(repo) else None
    if not head:
        return {"abbrev": abbrev, "head": None, "excluded": "no_repository",
                "detail": "Verzeichnis enthält kein lesbares Git-Repository."}
    versions = corpus.list_versions(repo)
    if not versions:
        return {"abbrev": abbrev, "head": head, "excluded": "no_versions",
                "detail": "Repository enthält keine Fassung."}
    latest = corpus.latest_at_snapshot(versions, snapshot)
    shown = corpus.display_version(versions, snapshot)

    entries = []
    older: dict | None = None
    try:
        for v in reversed(versions):  # oldest first, so each version is compared with its predecessor
            fassung = corpus.load_fassung(repo, v.commit)
            changed = corpus.changed_keys(older, fassung) if older is not None else []
            entries.append({
                "fassung_vom": v.date,
                "aenderung": v.note,
                "commit": v.commit,
                "commit_hash": v.commit[:8],
                "status": corpus.version_status(v.date, latest, snapshot),
                "sections": len(fassung),
                "changed_count": len(changed),
                "changed_sections": [corpus.label_text(k).rstrip(".") for k in changed[:MAX_CHANGED_LISTED]],
            })
            older = fassung
    except corpus.CorpusError as exc:
        return {"abbrev": abbrev, "head": head, "excluded": "unreadable_version", "detail": str(exc)}
    entries.reverse()
    by_date = {e["fassung_vom"]: e for e in entries}
    return {
        "abbrev": abbrev,
        "head": head,
        "versions": entries,
        "sections": by_date[shown.date]["sections"],
        "shown_fassung_vom": shown.date,
        "latest_fassung_vom": latest.date if latest else None,
    }


def build(data_dir: Path, snapshot: str, laws_dir: Path | None = None, out_dir: Path | None = None,
          known_issues_path: Path | None = None, workers: int = 8, quiet: bool = False) -> dict:
    try:
        dt.date.fromisoformat(snapshot)
    except ValueError as exc:
        raise ValueError(f"snapshot must be a date YYYY-MM-DD, got {snapshot!r}") from exc
    laws_dir = laws_dir or data_dir / "laws"
    out_dir = out_dir or data_dir
    known_issues_path = known_issues_path or data_dir / "known_issues.json"
    names, gsns, synthetic = corpus.load_names(data_dir)
    issues = {}
    issues_meta = {}
    if known_issues_path.exists():
        loaded = json.loads(known_issues_path.read_text(encoding="utf-8"))
        if loaded.get("snapshot") not in (None, snapshot):
            raise ValueError(
                f"{known_issues_path.name} was made for snapshot {loaded['snapshot']}, not {snapshot}. "
                "Regenerate it with scripts/make_known_issues.py or pass --known-issues."
            )
        issues = loaded.get("laws", {})
        issues_meta = {k: v for k, v in loaded.items() if k != "laws"}

    # The harvest builds a law in '.<name>.building' and keeps the old one in '.<name>.previous'
    # while it swaps them. Indexing in that state would silently drop the law.
    leftovers = sorted(p.name for p in laws_dir.iterdir() if p.is_dir() and p.name.startswith("."))
    if leftovers:
        raise RuntimeError(
            f"{laws_dir} contains work directories of a running or interrupted harvest: {leftovers[:5]}. "
            "Let the harvest finish (rerun it) before building the index."
        )
    candidates = sorted(p.name for p in laws_dir.iterdir() if p.is_dir())
    jobs = [(str(laws_dir / name), snapshot, name) for name in candidates]
    if workers > 1 and len(jobs) > 20:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            summaries = list(pool.map(summarize_law, jobs, chunksize=4))
    else:
        summaries = [summarize_law(job) for job in jobs]

    laws, versions_index, excluded, stale_issues = [], {}, [], []
    # Every directory counts for the fingerprint, also those left out of the index.
    heads = {s["abbrev"]: s.get("head") or "" for s in summaries}
    for s in summaries:
        abbrev = s["abbrev"]
        issue = issues.get(abbrev, {})
        if issue.get("head") not in (None, s.get("head")):
            # The repository changed after the evidence was collected.
            stale_issues.append(abbrev)
            issue = {}
        if "excluded" in s:
            excluded.append({"abbrev": abbrev, "name": names.get(abbrev, ""), "reason": s["excluded"], "detail": s["detail"]})
            continue
        if issue.get("action") == "exclude":
            excluded.append({"abbrev": abbrev, "name": names.get(abbrev, ""), "reason": issue["reason"],
                             "detail": issue.get("detail", ""), "evidence": issue.get("evidence", "")})
            continue
        dated = [v["fassung_vom"] for v in s["versions"] if v["fassung_vom"] != corpus.UNDETERMINED_DATE]
        entry = {
            "abbrev": abbrev,
            "name": names.get(abbrev, ""),
            "gsn": gsns.get(abbrev),
            "versions": len(s["versions"]),
            "sections": s["sections"],
            "newest_fassung_vom": max(dated) if dated else None,
            "latest_fassung_vom": s["latest_fassung_vom"],
            "shown_fassung_vom": s["shown_fassung_vom"],
            "synthetic": abbrev in synthetic,
            "completeness": issue.get("completeness", "unchecked"),
        }
        if issue.get("action") == "flag":
            entry["completeness"] = "incomplete"
            entry["missing_versions"] = issue.get("missing_dates", [])
            entry["completeness_evidence"] = issue.get("evidence", "")
        laws.append(entry)
        versions_index[abbrev] = s["versions"]

    seen = {s["abbrev"] for s in summaries}
    for abbrev, issue in sorted(issues.items()):
        # A law whose harvest failed has no directory at all; it still belongs in the exclusion list.
        if issue.get("action") == "exclude" and abbrev not in seen:
            excluded.append({"abbrev": abbrev, "name": names.get(abbrev, ""), "reason": issue["reason"],
                             "detail": issue.get("detail", ""), "evidence": issue.get("evidence", "")})

    all_versions = [v for vs in versions_index.values() for v in vs]
    manifest = {
        "schema": 1,
        "generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "snapshot_date": snapshot,
        "source": SOURCE,
        "counts": {
            "laws": len(laws),
            "versions": len(all_versions),
            "sections": sum(e["sections"] for e in laws),
            "future_versions": sum(1 for v in all_versions if v["status"] == corpus.STATUS_FUTURE),
            "undetermined_versions": sum(1 for v in all_versions if v["status"] == corpus.STATUS_UNDETERMINED),
            "excluded": len(excluded),
            "completeness": {
                state: sum(1 for e in laws if e["completeness"] == state)
                for state in ("complete", "incomplete", "unchecked")
            },
        },
        "completeness_check": {**issues_meta, "stale_entries_ignored": stale_issues},
        "excluded": excluded,
        "corpus_fingerprint": corpus.corpus_fingerprint(heads),
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    manifest["files"] = {
        "laws_index.json": _write(out_dir / "laws_index.json", laws),
        "versions_index.json": _write(out_dir / "versions_index.json", versions_index),
    }
    _write(out_dir / "manifest.json", manifest, indent=1)
    if not quiet:
        c = manifest["counts"]
        print(f"{c['laws']} laws, {c['versions']} versions, {c['sections']} sections; "
              f"{c['excluded']} excluded; fingerprint {manifest['corpus_fingerprint'][:23]}")
    return manifest


def _write(path: Path, data, indent: int | None = None) -> str:
    """Write JSON atomically and return the hash of the bytes written."""
    payload = (json.dumps(data, ensure_ascii=False, indent=indent) + "\n").encode("utf-8")
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(payload)
    tmp.replace(path)
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--snapshot", required=True, help="date the corpus was harvested from RIS, YYYY-MM-DD")
    ap.add_argument("--data-dir", type=Path, default=ROOT / "data", help="directory with gsn_to_abbrev.json etc.")
    ap.add_argument("--laws-dir", type=Path, help="directory with one repository per law (default: <data-dir>/laws)")
    ap.add_argument("--out-dir", type=Path, help="where to write the index files (default: <data-dir>)")
    ap.add_argument("--known-issues", type=Path, help="default: <data-dir>/known_issues.json")
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args(argv)
    build(args.data_dir, args.snapshot, args.laws_dir, args.out_dir, args.known_issues, args.workers)
    return 0


if __name__ == "__main__":
    sys.exit(main())
