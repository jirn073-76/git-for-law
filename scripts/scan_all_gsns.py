"""Complete OGD API scanner: extract all Gesetzesnummern by type.

This sends up to 2,600 requests. RIS requires an announcement by e-mail before such a
download and permits it only at night, on weekends or on public holidays
(https://www.ris.bka.gv.at/UI/Ogd.aspx). Requests are two seconds apart.

Usage:
    python scripts/scan_all_gsns.py --announced
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from git_for_law_austria.ris_client import (  # noqa: E402
    NotPermittedNow,
    RisClient,
    require_permitted_hours,
)

API_URL = "https://data.bka.gv.at/ris/api/v2.6/Bundesrecht"
USER_AGENT = "git-for-law/0.2 (+https://github.com/jirn073-76/git-for-law; d.ramadani@ieee.org)"
_client = RisClient(USER_AGENT, guard=require_permitted_hours)


def fetch_page(typ, page, per_page="OneHundred"):
    """Fetch one page of OGD API results for a given Typ."""
    resp = _client.post_form(API_URL, {
        "Applikation": "BrKons", "Typ": typ, "Seitennummer": str(page), "DokumenteProSeite": per_page,
    })
    data = resp.json()
    try:
        hits = int(
            data["OgdSearchResult"]["OgdDocumentResults"]["Hits"]["#text"]
        )
    except (KeyError, TypeError, ValueError):
        hits = 0
    refs = data["OgdSearchResult"]["OgdDocumentResults"]["OgdDocumentReference"]
    return hits, refs


def extract_gsns(refs):
    """Extract unique GSN metadata from document references."""
    found = {}
    for ref in refs:
        try:
            meta = ref["Data"]["Metadaten"]["Bundesrecht"]
            brkons = meta.get("BrKons", {})
            gsn = brkons.get("Gesetzesnummer", "")
            if not gsn:
                continue
            if gsn in found:
                continue
            found[gsn] = {
                "name": meta.get("Kurztitel", ""),
                "abbrev": brkons.get("Abkuerzung", ""),
                "typ": brkons.get("Typ", ""),
            }
        except (KeyError, TypeError):
            continue
    return found


def scan_type(typ, total_pages):
    """Scan all pages of a given type, extracting unique GSNs."""
    all_gsns = {}
    last_new = 0
    for page in range(1, total_pages + 1):
        try:
            hits, refs = fetch_page(typ, page)
        except NotPermittedNow:
            raise
        except Exception as e:
            print(f"  page {page}: ERROR {e}", flush=True)
            continue

        new = extract_gsns(refs)
        new_count = len([g for g in new if g not in all_gsns])
        all_gsns.update(new)

        if new_count > 0:
            last_new = page
        if page % 50 == 0 or new_count > 0:
            print(
                f"  {typ} page {page}/{total_pages}: +{new_count} new "
                f"(running total: {len(all_gsns)})",
                flush=True,
            )

        # Safety: if we've gone 200 pages without new GSNs, we're done
        if page - last_new > 200 and page > 500:
            print(f"  {typ}: no new GSNs for 200 pages, done at page {page}")
            break

    return all_gsns


def main():
    if "--announced" not in sys.argv[1:]:
        print(__doc__, file=sys.stderr)
        print("Refusing to start without --announced.", file=sys.stderr)
        return 2
    types_to_scan = [
        ("BG", 2100),    # ~207,732 hits → ~2078 pages
        ("BVG", 500),    # estimate
    ]

    all_catalog = {}
    for typ, pages in types_to_scan:
        print(f"\nScanning Typ={typ} (up to {pages} pages)...", flush=True)
        gsns = scan_type(typ, pages)
        print(f"  {typ} done: {len(gsns)} unique GSNs", flush=True)
        all_catalog.update(gsns)

    # Save
    out = Path(__file__).resolve().parent.parent / "data" / "law_catalog_complete.json"
    out.write_text(json.dumps(all_catalog, ensure_ascii=False, indent=2))
    print(f"\nSaved {len(all_catalog)} GSNs to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
