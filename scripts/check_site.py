#!/usr/bin/env python3
"""Acceptance check of a running instance: every listed law opens and all counts agree.

Fails (exit status 1) if any of these does not hold:

  * /api/meta counts equal the sums over /api/laws
  * no listed law has zero versions or zero sections
  * for every law, list entry and detail report the same numbers
  * for every law, the version shown first returns exactly the listed number of sections
  * the diff between the two newest versions reports the number of changes the index lists
  * with --all-versions: every version of every law returns its listed number of sections
  * excluded laws answer 404 with code "unavailable"; an unknown law answers 404 "not_found"
  * the pages /, /impressum and one /law/... page are served

Usage:
    python scripts/check_site.py --base http://127.0.0.1:8081
    python scripts/check_site.py --base https://git-for-law.at --all-versions
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor


class Site:
    def __init__(self, base: str):
        self.base = base.rstrip("/")

    def get(self, path: str, **params) -> tuple[int, object]:
        url = self.base + path + ("?" + urllib.parse.urlencode(params) if params else "")
        req = urllib.request.Request(url, headers={"User-Agent": "git-for-law-check/1"})
        try:
            with urllib.request.urlopen(req, timeout=120) as res:
                body, status = res.read(), res.status
        except urllib.error.HTTPError as exc:
            body, status = exc.read(), exc.code
        try:
            return status, json.loads(body)
        except json.JSONDecodeError:
            return status, body.decode("utf-8", "replace")

    def law_path(self, abbrev: str, suffix: str = "") -> str:
        return "/api/laws/" + urllib.parse.quote(abbrev, safe="") + suffix


def check_law(site: Site, law: dict, all_versions: bool) -> list[str]:
    abbrev, problems = law["abbrev"], []
    status, detail = site.get(site.law_path(abbrev))
    if status != 200:
        return [f"{abbrev}: detail answers {status}"]
    versions = detail.get("versions_list", [])
    if not (law["versions"] == detail.get("versions_count") == len(versions) > 0):
        problems.append(f"{abbrev}: versions list={law['versions']} detail={detail.get('versions_count')} "
                        f"listed={len(versions)}")
    if law["sections"] != detail.get("sections") or law["sections"] <= 0:
        problems.append(f"{abbrev}: sections list={law['sections']} detail={detail.get('sections')}")
    dates = [v["fassung_vom"] for v in versions]
    if dates != sorted(dates, reverse=True) or len(set(dates)) != len(dates):
        problems.append(f"{abbrev}: version dates not unique and descending")
    if law["shown_fassung_vom"] not in dates:
        problems.append(f"{abbrev}: shown version {law['shown_fassung_vom']} is not a version")
        return problems
    to_open = versions if all_versions else [v for v in versions if v["fassung_vom"] == law["shown_fassung_vom"]]
    for v in to_open:
        status, sections = site.get(site.law_path(abbrev, "/sections"), date=v["fassung_vom"])
        if status != 200 or not isinstance(sections, list):
            problems.append(f"{abbrev} {v['fassung_vom']}: sections answer {status}")
        elif len(sections) != v["sections"] or not sections:
            problems.append(f"{abbrev} {v['fassung_vom']}: {len(sections)} sections served, {v['sections']} listed")
        elif v["fassung_vom"] == law["shown_fassung_vom"] and len(sections) != law["sections"]:
            problems.append(f"{abbrev}: shown version has {len(sections)} sections, list says {law['sections']}")
    if len(versions) >= 2:
        newer, older = versions[0], versions[1]
        status, diff = site.get(site.law_path(abbrev, "/diff"), **{"from": older["fassung_vom"], "to": newer["fassung_vom"]})
        if status != 200:
            problems.append(f"{abbrev}: diff answers {status}")
        elif len(diff["changed_sections"]) != newer["changed_count"]:
            problems.append(f"{abbrev}: diff has {len(diff['changed_sections'])} changes, index lists {newer['changed_count']}")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", required=True)
    ap.add_argument("--all-versions", action="store_true", help="open every version of every law (slow)")
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()
    site = Site(args.base)
    problems: list[str] = []

    status, meta = site.get("/api/meta")
    status_l, laws = site.get("/api/laws")
    if status != 200 or status_l != 200 or not isinstance(laws, list) or not isinstance(meta, dict):
        print(f"FAIL: /api/meta answers {status}, /api/laws answers {status_l}")
        return 1
    counts = meta["counts"]
    for key, actual in (("laws", len(laws)), ("versions", sum(e["versions"] for e in laws)),
                        ("sections", sum(e["sections"] for e in laws))):
        if counts[key] != actual:
            problems.append(f"meta.counts.{key}={counts[key]} but the list sums to {actual}")
    for e in laws:
        if not e["versions"] or not e["sections"]:
            problems.append(f"{e['abbrev']}: versions={e['versions']} sections={e['sections']}")

    with ThreadPoolExecutor(args.workers) as pool:
        for found in pool.map(lambda e: check_law(site, e, args.all_versions), laws):
            problems.extend(found)

    for e in meta.get("excluded", []):
        status, body = site.get(site.law_path(e["abbrev"]))
        code = body.get("error", {}).get("code") if isinstance(body, dict) else None
        if status != 404 or code != "unavailable":
            problems.append(f"excluded {e['abbrev']}: answers {status} {code}")
    status, body = site.get(site.law_path("Gibt es nicht"))
    if status != 404 or not isinstance(body, dict) or body.get("error", {}).get("code") != "not_found":
        problems.append(f"unknown law answers {status}")
    for path in ("/", "/impressum", "/law/" + urllib.parse.quote(laws[0]["abbrev"], safe="")):
        status, body = site.get(path)
        if status != 200 or "<main" not in str(body):
            problems.append(f"page {path} answers {status}")

    opened = sum(e["versions"] for e in laws) if args.all_versions else len(laws)
    print(f"{args.base}: snapshot {meta['snapshot_date']}, {len(laws)} laws, {counts['versions']} versions, "
          f"{counts['sections']} sections, {len(meta.get('excluded', []))} excluded; {opened} versions opened")
    if problems:
        print(f"FAIL: {len(problems)} problems")
        for p in problems[:50]:
            print("  " + p)
        return 1
    print("OK: all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
