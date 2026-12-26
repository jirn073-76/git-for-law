#!/usr/bin/env python3
"""Compare stored law repositories against the official RIS source.

For every law of a frozen sample (verification/sample.json) this script asks the
RIS OGD API for the list of all provision documents of the law and checks:

  dates     stored version dates against the entry-into-force dates RIS reports
  sections  stored section count against the documents RIS reports in force on a date
  wording   stored section text against the HTML rendering of the RIS document
            (the HTML is parsed here, independently of the NOR-XML parser of the pipeline)
  diff      sections that differ between two stored versions against the documents
            RIS replaced between the same two dates

The script never writes to the audited repositories. RIS responses are cached so
that a second corpus can be audited against the same responses.

Usage:
    python scripts/audit_against_ris.py --laws-dir data/laws --snapshot 2026-05-24 \
        --out verification/results/audit.json
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import random
import re
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from git_for_law_austria.nor_xml import _derive_section_id  # noqa: E402
from git_for_law_austria.ris_client import RisClient, require_permitted_hours  # noqa: E402

API_URL = "https://data.bka.gv.at/ris/api/v2.6/Bundesrecht"
DOC_URL = "https://www.ris.bka.gv.at/Dokumente/Bundesnormen/{nor}/{nor}.html"
USER_AGENT = "git-for-law-audit/0.3 (+https://github.com/jirn073-76/git-for-law; d.ramadani@ieee.org)"
ANNOUNCE_HELP = ("confirm that the download was announced by e-mail to ris.it@bka.gv.at "
                 "(https://www.ris.bka.gv.at/UI/Ogd.aspx); required unless --offline")
SENTINEL_YEAR = "9000"
COMMIT_SUBJECT = re.compile(r"^(.+?)\s+\[(\d{4}-\d{2}-\d{2})\]:\s*(.*)")

# Thresholds fixed before the first run (see verification/README.md).
WORDING_MATCH = 0.99
WORDING_MINOR = 0.90


class CachedRis:
    """RIS responses with a file cache in front of the rate-limited client.

    Requests go through `git_for_law_austria.ris_client.RisClient`: one at a time,
    two seconds apart, and only in the hours RIS permits unless that is overridden.
    """

    def __init__(self, cache_dir: Path, offline: bool = False, allow_office_hours: bool = False):
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.offline = offline
        self.http = RisClient(USER_AGENT, guard=None if allow_office_hours else require_permitted_hours)
        self.oldest_response: float | None = None
        self.newest_response: float | None = None

    @property
    def requests_made(self) -> int:
        return self.http.requests_made

    def _cached(self, key: str, fetch) -> str:
        path = self.cache_dir / key
        if not path.exists():
            if self.offline:
                raise RuntimeError(f"not in cache (offline): {key}")
            try:
                text = fetch()
                if key.startswith("list_"):
                    if "OgdSearchResult" not in json.loads(text):
                        raise RuntimeError(f"RIS answered {key} without a result listing")
                elif "<html" not in text[:200].lower():
                    raise RuntimeError(f"RIS answered {key} with something that is not a document")
                path.write_text(text, encoding="utf-8")
            except OSError as exc:  # requests exceptions derive from OSError
                raise RuntimeError(f"RIS request failed for {key}: {exc}") from exc
        retrieved = path.stat().st_mtime
        self.oldest_response = min(self.oldest_response or retrieved, retrieved)
        self.newest_response = max(self.newest_response or retrieved, retrieved)
        return path.read_text(encoding="utf-8")

    def retrieved_between(self) -> list[str] | None:
        """Days of the oldest and the newest RIS response used, cached ones included."""
        if self.oldest_response is None:
            return None
        return [dt.date.fromtimestamp(t).isoformat() for t in (self.oldest_response, self.newest_response)]

    def documents(self, gsn: str) -> list[dict]:
        """All provision documents RIS lists for a Gesetzesnummer (every page)."""
        docs = []
        page = 1
        while True:
            fields = {"Applikation": "BrKons", "Gesetzesnummer": gsn,
                      "Seitennummer": str(page), "DokumenteProSeite": "OneHundred"}

            def fetch(fields=fields):
                return self.http.post_form(API_URL, fields).text

            data = json.loads(self._cached(f"list_{gsn}_p{page}.json", fetch))
            results = data.get("OgdSearchResult", {}).get("OgdDocumentResults", {})
            refs = results.get("OgdDocumentReference", [])
            if isinstance(refs, dict):
                refs = [refs]
            for ref in refs:
                meta = ref["Data"]["Metadaten"]
                br = meta.get("Bundesrecht", {}).get("BrKons", {})
                docs.append({
                    "nor": meta["Technisch"]["ID"],
                    "apa": br.get("ArtikelParagraphAnlage", "") or "",
                    "ikra": br.get("Inkrafttretensdatum") or None,
                    "akra": br.get("Ausserkrafttretensdatum") or None,
                    "published": meta.get("Allgemein", {}).get("Veroeffentlicht") or None,
                    "changed": meta.get("Allgemein", {}).get("Geaendert") or None,
                    "doktyp": br.get("Dokumenttyp", ""),
                })
            hits = results.get("Hits", {})
            total = int(hits.get("#text", 0) or 0)
            size = int(hits.get("@pageSize", 100) or 100)
            if not refs or page * size >= total:
                break
            page += 1
        return docs

    def document_html(self, nor: str) -> str:
        def fetch():
            resp = self.http.get(DOC_URL.format(nor=nor))
            resp.encoding = "utf-8"
            return resp.text

        return self._cached(f"doc_{nor}.html", fetch)


class _RisTextBlocks(HTMLParser):
    """Collect the text of each titled content block of a RIS document page."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks: dict[str, list[str]] = {}
        self._stack: list[bool] = []   # True for elements that are hidden (sr-only)
        self._in_title = False
        self._title_parts: list[str] = []
        self._current: str | None = None

    def handle_starttag(self, tag, attrs):
        if tag in ("br", "img", "meta", "link", "input", "hr"):
            return
        cls = dict(attrs).get("class", "") or ""
        hidden = "sr-only" in cls.split() or (self._stack and self._stack[-1])
        self._stack.append(bool(hidden))
        if re.fullmatch(r"h[1-6]", tag) and "Titel" in cls:
            self._in_title = True
            self._title_parts = []

    def handle_endtag(self, tag):
        if tag in ("br", "img", "meta", "link", "input", "hr"):
            return
        if self._in_title and re.fullmatch(r"h[1-6]", tag):
            self._in_title = False
            self._current = " ".join("".join(self._title_parts).split())
            self.blocks.setdefault(self._current, [])
        if self._stack:
            self._stack.pop()

    def handle_data(self, data):
        if self._in_title:
            # The visible title; screen-reader duplicates are skipped below.
            if not (self._stack and self._stack[-1]):
                self._title_parts.append(data)
            return
        if self._stack and self._stack[-1]:
            return
        if self._current is not None:
            self.blocks[self._current].append(data)


def ris_document_text(html: str) -> dict[str, str]:
    parser = _RisTextBlocks()
    parser.feed(html)
    return {title: " ".join("".join(parts).split()) for title, parts in parser.blocks.items()}


MAX_COMPARE_CHARS = 20000


def letters(text: str) -> str:
    """Letters and digits only, lower case.

    RIS HTML and NOR XML differ in whitespace and in where list symbols and
    headings are separated; comparing the bare character sequence ignores both.
    """
    return "".join(ch for ch in text.lower() if ch.isalnum())[:MAX_COMPARE_CHARS]


def ordered_recall(needle: str, haystack: str) -> float:
    """Share of the characters of `needle` found in `haystack` in the same order."""
    if not needle:
        return 1.0
    if needle in haystack:
        return 1.0
    import difflib

    matcher = difflib.SequenceMatcher(None, needle, haystack, autojunk=False)
    matched = sum(block.size for block in matcher.get_matching_blocks())
    return matched / len(needle)


def is_header_document(doc: dict) -> bool:
    """'§ 0' documents hold title, promulgation clause and table of contents, no provision."""
    return doc["apa"].replace("\xa0", " ").strip() in ("§ 0", "Art. 0")


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=False
    ).stdout


def stored_versions(repo: Path) -> dict[str, str]:
    """Map version date -> commit hash (the newest commit wins for a repeated date)."""
    if not (repo / ".git").is_dir() or not (repo / ".git" / "HEAD").exists():
        return {}
    versions: dict[str, str] = {}
    for line in git(repo, "log", "--format=%H\t%s").splitlines():
        commit, _, subject = line.partition("\t")
        m = COMMIT_SUBJECT.match(subject)
        if m and m.group(2) not in versions:
            versions[m.group(2)] = commit
    return versions


def stored_fassung(repo: Path, commit: str) -> dict:
    try:
        return json.loads(git(repo, "show", f"{commit}:fassung.json"))
    except json.JSONDecodeError:
        return {}


def in_force(docs: list[dict], date: str) -> list[dict]:
    result = []
    for d in docs:
        if not d["ikra"] or d["ikra"].startswith(SENTINEL_YEAR):
            continue
        if d["ikra"] <= date and (not d["akra"] or d["akra"] >= date):
            result.append(d)
    return result


def apa_to_id(apa: str) -> str | None:
    """Section id the pipeline derives from the RIS label alone, or None."""
    sid = _derive_section_id("", "", "", apa)
    return None if sid.startswith("Section-") else sid


def next_day(date: str) -> str:
    return (dt.date.fromisoformat(date) + dt.timedelta(days=1)).isoformat()


def audit_law(abbrev: str, gsn: str | None, repo: Path, ris: CachedRis,
              snapshot: str, seed: str) -> dict:
    out: dict = {"abbrev": abbrev, "gsn": gsn}
    versions = stored_versions(repo)
    out["stored_versions"] = len(versions)
    if gsn is None:
        out["status"] = "no Gesetzesnummer in data/gsn_to_abbrev.json"
        return out
    docs = ris.documents(gsn)
    out["ris_documents"] = len(docs)
    # RIS leaves "Veroeffentlicht" empty for documents imported before it recorded the
    # field; those are old and count as known at the snapshot.
    known = [d for d in docs if not d["published"] or d["published"] <= snapshot]
    out["ris_documents_published_by_snapshot"] = len(known)

    # --- dates -----------------------------------------------------------
    ris_dates_all = {d["ikra"] for d in docs if d["ikra"]}
    ris_dates_known = {d["ikra"] for d in known if d["ikra"]}
    stored = set(versions)
    repeal_only = set()
    for d in known:
        if d["akra"] and not d["akra"].startswith(SENTINEL_YEAR):
            day = next_day(d["akra"])
            if day not in ris_dates_known and day <= snapshot:
                repeal_only.add(day)
    out["dates"] = {
        "stored": len(stored),
        "ris_published_by_snapshot": len(ris_dates_known),
        "stored_not_in_ris": sorted(stored - ris_dates_all),
        "missing_from_stored": sorted(ris_dates_known - stored),
        "ris_only_published_after_snapshot": sorted(ris_dates_all - ris_dates_known - stored),
        "sentinel_dates_stored": sorted(d for d in stored if d.startswith(SENTINEL_YEAR)),
        "future_dates_stored": sorted(d for d in stored if snapshot < d and not d.startswith(SENTINEL_YEAR)),
        "repeal_only_change_dates_not_versions": len(repeal_only),
    }
    if not versions:
        out["status"] = "no stored versions"
        return out

    # --- which dates to look at -----------------------------------------
    ordered = sorted(versions)
    effective = [d for d in ordered if d <= snapshot]
    picks = [ordered[0]]
    if effective:
        picks.append(effective[-1])
    rest = [d for d in ordered if d not in picks]
    if rest:
        picks.append(random.Random(f"{seed}|{abbrev}").choice(rest))
    picks = sorted(set(picks))

    out["sections"] = []
    out["wording"] = []
    for date in picks:
        fassung = stored_fassung(repo, versions[date])
        all_docs = in_force(known, date) if date <= snapshot else in_force(docs, date)
        ris_docs = [d for d in all_docs if not is_header_document(d)]
        ris_ids = {}
        unmapped = 0
        for d in ris_docs:
            sid = apa_to_id(d["apa"])
            if sid is None:
                unmapped += 1
            else:
                ris_ids.setdefault(sid, []).append(d)
        # New harvests keep equally labelled documents as <id>, <id>_2, ...; count them under <id>.
        stored_ids = set()
        for key in fassung:
            base = re.sub(r"_\d+$", "", key)
            stored_ids.add(base if base != key and len(ris_ids.get(base, [])) > 1 else key)
        by_document = {sec.get("nor_id"): key for key, sec in fassung.items() if sec.get("nor_id")}
        out["sections"].append({
            "date": date,
            "stored_sections": len(fassung),
            "ris_documents_in_force": len(ris_docs),
            "ris_header_documents_excluded": len(all_docs) - len(ris_docs),
            "ris_distinct_labels": len(ris_ids) + unmapped,
            "ris_labels_missing_in_stored": sorted(set(ris_ids) - stored_ids)[:40],
            "ris_labels_missing_count": len(set(ris_ids) - stored_ids),
            "stored_not_in_ris_labels": sorted(stored_ids - set(ris_ids))[:40],
            "stored_not_in_ris_count": len(stored_ids - set(ris_ids)),
            "ris_labels_not_derivable": unmapped,
        })
        # --- wording -----------------------------------------------------
        candidates = sorted(ris_docs, key=lambda d: d["nor"])
        rnd = random.Random(f"{seed}|{abbrev}|{date}")
        sample = candidates if len(candidates) <= 3 else rnd.sample(candidates, 3)
        for d in sample:
            sid = apa_to_id(d["apa"])
            entry = {"date": date, "nor": d["nor"], "apa": d["apa"], "section_id": sid}
            if sid is None or sid not in fassung:
                # Label not derivable from the RIS field alone: find the stored section by text.
                entry["located_by"] = "text"
            blocks = ris_document_text(ris.document_html(d["nor"]))
            ris_text = letters(blocks.get("Text", ""))
            entry["ris_chars"] = len(ris_text)
            if not ris_text:
                entry["result"] = "ris document has no text block"
                out["wording"].append(entry)
                continue

            def stored_text(sec: dict) -> str:
                # RIS prints the heading inside the text block; the corpus stores it separately.
                return letters(sec.get("heading", "") + " " + sec.get("body", ""))

            if d["nor"] in by_document:
                entry["located_by"] = "nor_id"
                entry["section_id"] = by_document[d["nor"]]
                stored = stored_text(fassung[by_document[d["nor"]]])
            elif sid in fassung:
                stored = stored_text(fassung[sid])
            else:
                best, best_score = None, 0.0
                for key, sec in fassung.items():
                    score = ordered_recall(ris_text[:300], stored_text(sec)[:600])
                    if score > best_score:
                        best, best_score = key, score
                stored = stored_text(fassung[best]) if best and best_score >= 0.8 else ""
                entry["section_id"] = best if stored else None
            if not stored:
                entry["result"] = "section missing in stored version"
                out["wording"].append(entry)
                continue
            entry["stored_chars"] = len(stored)
            entry["stored_found_in_ris"] = round(ordered_recall(stored, ris_text), 4)
            entry["ris_found_in_stored"] = round(ordered_recall(ris_text, stored), 4)
            low = min(entry["stored_found_in_ris"], entry["ris_found_in_stored"])
            entry["result"] = (
                "match" if low >= WORDING_MATCH else "minor deviation" if low >= WORDING_MINOR else "mismatch"
            )
            out["wording"].append(entry)

    # --- diff --------------------------------------------------------------
    if len(effective) >= 2:
        d1, d2 = effective[-2], effective[-1]
        f1, f2 = stored_fassung(repo, versions[d1]), stored_fassung(repo, versions[d2])
        stored_changed = {
            s for s in set(f1) | set(f2)
            if f1.get(s, {}).get("body") != f2.get(s, {}).get("body")
        }

        def label_docs(date):
            m: dict[str, set] = {}
            for d in in_force(known, date):
                if is_header_document(d):
                    continue
                sid = apa_to_id(d["apa"]) or f"?{d['apa']}"
                m.setdefault(sid, set()).add(d["nor"])
            return m

        r1, r2 = label_docs(d1), label_docs(d2)
        ris_changed = {s for s in set(r1) | set(r2) if r1.get(s) != r2.get(s)}
        out["diff"] = {
            "from": d1, "to": d2,
            "stored_changed": len(stored_changed),
            "ris_changed": len(ris_changed),
            "both": len(stored_changed & ris_changed),
            "stored_only": sorted(stored_changed - ris_changed)[:40],
            "stored_only_count": len(stored_changed - ris_changed),
            "ris_only": sorted(ris_changed - stored_changed)[:40],
            "ris_only_count": len(ris_changed - stored_changed),
        }
    out["status"] = "checked"
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--laws-dir", type=Path, required=True)
    ap.add_argument("--gsn-map", type=Path, default=REPO_ROOT / "data" / "gsn_to_abbrev.json")
    ap.add_argument("--sample", type=Path, default=REPO_ROOT / "verification" / "sample.json")
    ap.add_argument("--snapshot", required=True, help="harvest date of the audited corpus, YYYY-MM-DD")
    ap.add_argument("--cache", type=Path, default=REPO_ROOT / ".cache" / "ris_audit")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--only", nargs="*", help="audit only these abbreviations (must be in the sample)")
    ap.add_argument("--offline", action="store_true", help="use cached RIS responses only")
    ap.add_argument("--announced", action="store_true", help=ANNOUNCE_HELP)
    ap.add_argument("--allow-office-hours", action="store_true",
                    help="send requests outside the hours RIS permits; only with the agreement of the RIS operators")
    args = ap.parse_args()
    if not args.offline and not args.announced:
        print("Refusing to contact RIS: the audit sends several hundred requests. " + ANNOUNCE_HELP, file=sys.stderr)
        return 2

    sample = json.loads(args.sample.read_text(encoding="utf-8"))
    laws = [law for stratum in sample["strata"].values() for law in stratum["laws"]]
    if args.only:
        unknown = set(args.only) - set(laws)
        if unknown:
            print(f"not in the frozen sample: {sorted(unknown)}", file=sys.stderr)
            return 2
        laws = [law for law in laws if law in args.only]
    seed = sample["strata"]["random"]["seed"]
    abbrev_to_gsn = {v: k for k, v in json.loads(args.gsn_map.read_text(encoding="utf-8")).items()}

    ris = CachedRis(args.cache, offline=args.offline, allow_office_hours=args.allow_office_hours)
    results = []
    for abbrev in laws:
        res = audit_law(abbrev, abbrev_to_gsn.get(abbrev), args.laws_dir / abbrev, ris, args.snapshot, seed)
        results.append(res)
        d = res.get("dates", {})
        print(f"{abbrev:30s} {res.get('status','?'):12s} stored={res.get('stored_versions')} "
              f"missing={len(d.get('missing_from_stored', []))} extra={len(d.get('stored_not_in_ris', []))}",
              flush=True)

    report = {
        "audited_laws_dir": str(args.laws_dir),
        "snapshot": args.snapshot,
        "ris_responses_retrieved_between": ris.retrieved_between(),
        "sample_sha256": hashlib.sha256(args.sample.read_bytes()).hexdigest(),
        "thresholds": {"wording_match": WORDING_MATCH, "wording_minor": WORDING_MINOR},
        "ris_requests_made": ris.requests_made,
        "laws": results,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"wrote {args.out} ({len(results)} laws, {ris.requests_made} RIS requests)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
