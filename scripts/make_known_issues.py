#!/usr/bin/env python3
"""Turn completeness evidence into data/known_issues.json, the filter the index builder applies.

Evidence, strongest first:

  ris_listing      scripts/ris_date_census.py compared the stored version dates
                   with the document listing of RIS.
  second_harvest   another harvest of the same law contains version dates this
                   corpus lacks. Used only for laws without a RIS listing.

Policy (docs/DATA.md):

  exclude  the newest version documented at the snapshot is missing, so the
           text shown as latest would not be the latest
  flag     older versions are missing; the law stays, with the missing dates
  complete the RIS listing confirms every version date
  (none)   not checked; shown as "unchecked"

Usage:
    python scripts/make_known_issues.py --laws-dir data/laws --snapshot 2026-05-15 \
        --census verification/results/ris_date_census_partial_2026-12-25.json \
        --second-harvest verification/evidence/second_harvest_dates_2026-05-23.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from git_for_law_austria import corpus  # noqa: E402


def decide(stored: list[str], snapshot: str, census: dict | None, other: list[str] | None) -> dict | None:
    stored_set = set(stored)
    newest_stored = max((d for d in stored if d <= snapshot), default=None)
    if census and census.get("status") in ("complete", "incomplete", "truncated"):
        missing = census.get("missing_dates", [])
        if census["status"] == "complete":
            return {"completeness": "complete", "evidence": "ris_listing"}
        if census["status"] == "truncated":
            return {
                "action": "exclude", "reason": "truncated", "evidence": "ris_listing",
                "detail": f"Jüngste enthaltene Fassung: {census.get('newest_stored') or 'keine'}; "
                          f"RIS dokumentiert zum Datenstand Fassungen bis {census.get('newest_in_ris_at_snapshot')}.",
                "missing_dates": missing,
            }
        return {"action": "flag", "reason": "missing_versions", "evidence": "ris_listing", "missing_dates": missing}
    if other:
        missing = sorted(set(other) - stored_set)
        if not missing:
            return None
        newest_other = max((d for d in other if d <= snapshot), default=None)
        if newest_other and (newest_stored is None or newest_other > newest_stored):
            return {
                "action": "exclude", "reason": "truncated", "evidence": "second_harvest",
                "detail": f"Jüngste enthaltene Fassung: {newest_stored or 'keine'}; "
                          f"ein zweiter Abzug derselben Vorschrift enthält Fassungen bis {newest_other}.",
                "missing_dates": missing,
            }
        return {"action": "flag", "reason": "missing_versions", "evidence": "second_harvest", "missing_dates": missing}
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--laws-dir", type=Path, required=True)
    ap.add_argument("--snapshot", required=True)
    ap.add_argument("--census", type=Path, help="output of scripts/ris_date_census.py")
    ap.add_argument("--second-harvest", type=Path, help="JSON object: abbreviation -> list of version dates")
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "known_issues.json")
    args = ap.parse_args()

    census = json.loads(args.census.read_text(encoding="utf-8")) if args.census else {"laws": {}}
    second = json.loads(args.second_harvest.read_text(encoding="utf-8")) if args.second_harvest else {}
    second_dates = second.get("laws", second)

    laws = {}
    for repo in sorted(p for p in args.laws_dir.iterdir() if p.is_dir()):
        stored = [v.date for v in corpus.list_versions(repo)]
        if not stored:
            continue  # the index builder excludes these on its own
        decision = decide(stored, args.snapshot, census["laws"].get(repo.name), second_dates.get(repo.name))
        if decision:
            # The index builder ignores an entry once the repository has changed.
            laws[repo.name] = {**decision, "head": corpus.head_commit(repo)}

    def count(pred):
        return sum(1 for d in laws.values() if pred(d))

    report = {
        "generated_by": "scripts/make_known_issues.py",
        "snapshot": args.snapshot,
        "ris_listing": {
            "responses_retrieved_between": census.get("ris_responses_retrieved_between"),
            "published_by": census.get("snapshot"),
            "laws_checked": sum(1 for v in census["laws"].values() if v.get("status") != "unchecked"),
        },
        "second_harvest": {"description": second.get("description"), "laws_compared": len(second_dates)},
        "summary": {
            "complete": count(lambda d: d.get("completeness") == "complete"),
            "flagged_ris_listing": count(lambda d: d.get("action") == "flag" and d["evidence"] == "ris_listing"),
            "flagged_second_harvest": count(lambda d: d.get("action") == "flag" and d["evidence"] == "second_harvest"),
            "excluded_ris_listing": count(lambda d: d.get("action") == "exclude" and d["evidence"] == "ris_listing"),
            "excluded_second_harvest": count(lambda d: d.get("action") == "exclude" and d["evidence"] == "second_harvest"),
        },
        "laws": laws,
    }
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {args.out}: {report['summary']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
