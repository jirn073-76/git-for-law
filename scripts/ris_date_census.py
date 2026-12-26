#!/usr/bin/env python3
"""Census: compare the version dates of every stored law with RIS.

For each law the RIS OGD API is asked for the list of all provision documents
(metadata only, no texts). The entry-into-force dates of documents that RIS had
published by the snapshot date are the version dates the corpus should contain.

Classification per law (see docs/DATA.md):

  unusable   the repository holds no readable version
  truncated  the newest version RIS documented at the snapshot is missing,
             so the stored "latest" text is not the latest text
  incomplete older RIS-documented versions are missing
  complete   every RIS-documented version date is stored

A missing date counts only if RIS has not modified the supporting documents
since the snapshot ("confirmed"); otherwise it is listed as unconfirmed and
does not change the classification.

Usage:
    python scripts/ris_date_census.py --laws-dir data/laws --snapshot 2026-05-15 --announced \
        --out verification/results/ris_date_census.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))
sys.path.insert(0, str(REPO_ROOT / "src"))

from audit_against_ris import ANNOUNCE_HELP, SENTINEL_YEAR, CachedRis, stored_versions  # noqa: E402


def classify(stored: set[str], docs: list[dict], snapshot: str) -> dict:
    if not docs:
        return {"status": "unchecked", "note": "RIS returned no document listing",
                "stored_versions": len(stored)}
    known = [d for d in docs if d["ikra"] and (not d["published"] or d["published"] <= snapshot)]
    all_dates = {d["ikra"] for d in docs if d["ikra"]}
    known_dates = {d["ikra"] for d in known}
    confirmed = {d["ikra"] for d in known if not d["changed"] or d["changed"] <= snapshot}
    missing_confirmed = sorted(confirmed - stored)
    missing_unconfirmed = sorted(known_dates - confirmed - stored)
    unsupported = sorted(stored - all_dates)

    def effective(dates):
        return [d for d in dates if d <= snapshot and not d.startswith(SENTINEL_YEAR)]

    newest_expected = max(effective(confirmed), default=None)
    newest_stored = max(effective(stored), default=None)
    if not stored:
        status = "unusable"
    elif newest_expected and (newest_stored is None or newest_stored < newest_expected):
        status = "truncated"
    elif missing_confirmed:
        status = "incomplete"
    else:
        status = "complete"
    return {
        "status": status,
        "stored_versions": len(stored),
        "ris_documents": len(docs),
        "ris_version_dates_at_snapshot": len(known_dates),
        "newest_stored": newest_stored,
        "newest_in_ris_at_snapshot": newest_expected,
        "missing_dates": missing_confirmed,
        "missing_dates_unconfirmed": missing_unconfirmed,
        "stored_dates_not_in_ris": unsupported,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--laws-dir", type=Path, required=True)
    ap.add_argument("--gsn-map", type=Path, default=REPO_ROOT / "data" / "gsn_to_abbrev.json")
    ap.add_argument("--snapshot", required=True)
    ap.add_argument("--cache", type=Path, default=REPO_ROOT / ".cache" / "ris_audit")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--offline", action="store_true", help="use cached RIS responses only; uncached laws stay 'unchecked'")
    ap.add_argument("--announced", action="store_true", help=ANNOUNCE_HELP)
    ap.add_argument("--allow-office-hours", action="store_true",
                    help="send requests outside the hours RIS permits; only with the agreement of the RIS operators")
    args = ap.parse_args()
    if not args.offline and not args.announced:
        print("Refusing to contact RIS: the census sends one request or more per law. " + ANNOUNCE_HELP, file=sys.stderr)
        return 2

    gsn_map = json.loads(args.gsn_map.read_text(encoding="utf-8"))
    abbrev_to_gsn = {abbrev: gsn for gsn, abbrev in gsn_map.items()}
    ris = CachedRis(args.cache, offline=args.offline, allow_office_hours=args.allow_office_hours)
    laws = {}
    names = sorted(p.name for p in args.laws_dir.iterdir() if p.is_dir())
    for i, abbrev in enumerate(names, 1):
        gsn = abbrev_to_gsn.get(abbrev)
        stored = set(stored_versions(args.laws_dir / abbrev))
        if gsn is None:
            laws[abbrev] = {"status": "unusable" if not stored else "unchecked",
                            "note": "no Gesetzesnummer in gsn_to_abbrev.json", "stored_versions": len(stored)}
            continue
        try:
            docs = ris.documents(gsn)
        except RuntimeError as exc:
            laws[abbrev] = {"status": "unchecked", "note": str(exc), "stored_versions": len(stored)}
            continue
        laws[abbrev] = {"gsn": gsn, **classify(stored, docs, args.snapshot)}
        if i % 50 == 0:
            print(f"{i}/{len(names)} laws, {ris.requests_made} RIS requests", flush=True)

    counts: dict[str, int] = {}
    for entry in laws.values():
        counts[entry["status"]] = counts.get(entry["status"], 0) + 1
    report = {
        "snapshot": args.snapshot,
        "ris_responses_retrieved_between": ris.retrieved_between(),
        "source": "RIS OGD API v2.6, Applikation=BrKons, document listing per Gesetzesnummer",
        "laws_checked": len(laws),
        "status_counts": counts,
        "laws": laws,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {args.out}: {counts}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
