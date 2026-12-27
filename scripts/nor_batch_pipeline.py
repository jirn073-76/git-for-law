#!/usr/bin/env python3
"""NOR XML pipeline: builds one git repository per law from RIS, one commit per version date.

A law is written completely or not at all. If any request for a law fails, its previous
repository stays as it is, the law is not entered in the checkpoint and the next run tries
it again. Every run updates data/harvest_report.json.

RIS terms of use (https://www.ris.bka.gv.at/UI/Ogd.aspx): one request every two seconds, no
parallel connections, only from 20:00 to 05:00 Vienna time or on weekends and public
holidays, and a mass download must be announced by e-mail beforehand. A run stops when the
permitted hours end; the same command continues it later.

Usage:
    python scripts/nor_batch_pipeline.py --announced           # all pending laws
    python scripts/nor_batch_pipeline.py --only ABGB           # single law
    python scripts/nor_batch_pipeline.py --announced --reset   # clear checkpoint, start fresh

Exit status: 0 all laws built, 1 at least one law failed, 2 refused to start,
3 stopped at the end of the permitted hours.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

import requests
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from git_for_law_austria import corpus  # noqa: E402
from git_for_law_austria.nor_xml import (  # noqa: E402
    NORCache,
    RisDataError,
    assemble_fassung,
    fetch_listing,
    fetch_nor_xml,
    parse_nor_xml,
    strip_ns,
)
from git_for_law_austria.ris_client import RisClient, allowed_now  # noqa: E402

CACHE_DIR = REPO_ROOT / "data" / "nor_cache"
LAWS_DIR = REPO_ROOT / "data" / "laws"
GSN_MAP_PATH = REPO_ROOT / "data" / "gsn_to_abbrev.json"
CHECKPOINT_PATH = REPO_ROOT / "data" / "nor_checkpoint.json"
REPORT_PATH = REPO_ROOT / "data" / "harvest_report.json"

USER_AGENT = "git-for-law/0.2 (+https://github.com/jirn073-76/git-for-law; d.ramadani@ieee.org)"

HOURS_RULE = (
    "RIS permits automated requests only from 20:00 to 05:00 (Europe/Vienna), on weekends and "
    "on Austrian public holidays (https://www.ris.bka.gv.at/UI/Ogd.aspx, 'Technische "
    "Rahmenbedingungen')."
)
ANNOUNCE_RULE = (
    "RIS requires every use beyond single retrievals to be announced by e-mail to "
    "ris.it@bka.gv.at, subject 'Ankündigung eines geplanten Massendownloads (OGD):', stating "
    "purpose, applications and the User-Agent."
)

_KNOWN_TAGS = {
    "absatz", "abschnitt", "abstand", "amp", "aufzaehlung", "aw", "b", "bdash", "beschr",
    "betragliste", "betraglistetgue", "binary", "br", "en", "erl", "erlliste", "feld",
    "fzinhalt", "gdash", "gldsym", "gs", "gt", "i", "inhaltsvz", "kzinhalt", "layoutdaten",
    "link", "liste", "listelem", "literaliste", "lt", "metadaten", "n", "nbsp", "nutzdaten",
    "pdeinst", "pdvorlage", "risdok", "s", "schluss", "schlussteil", "span", "src",
    "strichliste", "sub", "subliteraliste", "super", "symbol", "tab", "table", "tbody", "td",
    "tfoot", "th", "thead", "tr", "u", "ueberschrift", "ziffernliste",
}
_unknown_tags: set[str] = set()


# A single law up to this size counts as a single retrieval; anything larger must be announced.
UNANNOUNCED_DOCUMENT_LIMIT = 300


@dataclass(frozen=True)
class Paths:
    laws_dir: Path = LAWS_DIR
    cache_dir: Path = CACHE_DIR
    gsn_map: Path = GSN_MAP_PATH
    checkpoint: Path = CHECKPOINT_PATH
    report: Path = REPORT_PATH


class OutsidePermittedHours(Exception):
    """The time window for automated requests ended during the run."""


def _timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_json(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def fetch_ogd_metadata(gsn: str, client: RisClient, cache: NORCache | None = None) -> list[dict]:
    """Every document RIS lists for a Gesetzesnummer, with the fields the build needs.

    `fassung_vom` is empty for documents without a date of entry into force; `akra`
    is empty for documents that have not ceased to be in force.

    With a cache, the listing is stored per day (meta_<gsn>_<date>.json), so a
    resumed run does not fetch it again, and `geaendert` lets the build detect
    documents RIS corrected after they were cached.
    """
    cache_key = f"meta_{gsn}_{datetime.now(timezone.utc).date().isoformat()}.json"
    if cache is not None:
        cached = cache.get_json(cache_key)
        if cached is not None:
            return cached
    items = []
    for ref in fetch_listing(client, {"Applikation": "BrKons", "Gesetzesnummer": gsn}):
        meta = ref["Data"]["Metadaten"]
        br = meta.get("Bundesrecht", {}).get("BrKons", {})
        items.append({
            "nor_id": meta["Technisch"]["ID"],
            "apa": br.get("ArtikelParagraphAnlage") or "",
            "fassung_vom": br.get("Inkrafttretensdatum") or "",
            "akra": br.get("Ausserkrafttretensdatum") or "",
            "aenderung": br.get("Kundmachungsorgan") or "",
            "geaendert": (meta.get("Allgemein", {}) or {}).get("Geaendert") or "",
        })
    if cache is not None:
        cache.put_json(cache_key, items)
    return items


def in_force_on(items: list[dict], date: str) -> list[dict]:
    """Documents in force on a date, computed from the full listing of the law.

    Equivalent to RIS's Fassung.FassungVom listing, verified on 116 (law, date)
    checks over 12 laws on 2026-12-25, including 9000-01-01 placeholder dates.
    """
    # Documents without Inkrafttretensdatum are part of every Fassung whose date
    # they have not ceased by; RIS includes them in its per-date listings too
    # (verified for UG, B-BSG, HSG 1998, SUG, B-KUVG, AWEG 2010, ÖSG on 2026-12-25).
    return [item for item in items
            if (not item["fassung_vom"] or item["fassung_vom"] <= date)
            and (not item["akra"] or item["akra"] >= date)]


def _notes_by_date(items: list[dict]) -> dict[str, str]:
    """Version date -> Kundmachungsorgan of the first document listed for the date."""
    notes: dict[str, str] = {}
    for item in items:
        if item["fassung_vom"]:
            notes.setdefault(item["fassung_vom"], item["aenderung"])
    return dict(sorted(notes.items()))


def _git(repo: Path, *args: str, date: str = "") -> None:
    """Run git in `repo` only, independent of enclosing repositories and user configuration."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_CEILING_DIRECTORIES"] = str(repo.parent.resolve())
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    if date:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = date
    subprocess.run(
        # A background gc could still be writing while the directory is renamed.
        ["git", "-C", str(repo.resolve()), "-c", "user.name=git-for-law",
         "-c", "user.email=git-for-law@local", "-c", "gc.auto=0", "-c", "maintenance.auto=false",
         *args],
        env=env, check=True, capture_output=True, text=True, encoding="utf-8",
    )


def _commit_version(repo: Path, abbrev: str, date: str, note: str, sections: dict) -> None:
    (repo / "fassung.json").write_text(
        json.dumps(sections, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    day = date if "1970-01-01" <= date < "2100-01-01" else "1970-01-01"
    _git(repo, "add", "fassung.json")
    _git(repo, "commit", "-m", f"{abbrev} [{date}]: {note[:120]}", date=f"{day} 12:00:00 +0000")


def _drop_stale_document(cache: NORCache, nor_id: str, geaendert: str) -> None:
    """Delete a cached document that RIS may have corrected after it was downloaded.

    RIS gives only the day of the correction, so a correction on the cache file's own
    day cannot be ordered against the download. Such a document is fetched again to be
    safe, at most once per day, and never once the file is newer than the correction day.
    """
    path = cache.cache_dir / f"{nor_id}.xml"
    if not geaendert or not path.exists():
        return
    try:
        corrected = datetime.fromisoformat(geaendert).date()
    except ValueError:
        return
    if datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).date() <= corrected:
        path.unlink()


def _previous(target: Path) -> Path:
    return target.with_name(f".{target.name}.previous")


def _recover(target: Path) -> None:
    """Undo or finish a replacement that was killed between its two renames."""
    previous = _previous(target)
    if previous.exists():
        if target.exists():
            shutil.rmtree(previous)
        else:
            previous.rename(target)


def _replace(building: Path, target: Path) -> None:
    # rename() cannot replace a directory that is not empty, so the old one steps aside first.
    previous = _previous(target)
    try:
        if target.exists():
            target.rename(previous)
        building.rename(target)
    finally:
        _recover(target)


def _build_law(gsn: str, abbrev: str, client: RisClient, paths: Paths, entry: dict,
               unannounced_limit: int | None = None) -> None:
    """Fetch and build one law, filling `entry` on the way. Raises on the first problem."""
    target = paths.laws_dir / abbrev
    if target.exists() and not target.is_dir():
        raise ValueError(f"{target} exists and is not a directory")
    _recover(target)

    cache = NORCache(paths.cache_dir)
    items = fetch_ogd_metadata(gsn, client, cache)
    notes = _notes_by_date(items)
    entry["ris_documents"] = len(items)
    if unannounced_limit is not None and len(items) > unannounced_limit:
        raise ValueError(
            f"{len(items)} documents is more than a single retrieval. {ANNOUNCE_RULE} "
            "Confirm with --announced."
        )
    entry["dates_expected"] = list(notes)
    if not notes:
        raise ValueError("RIS lists no document with a date of entry into force")

    parsed: dict[str, dict] = {}

    def section(ref: dict) -> dict:
        nor_id = ref["nor_id"]
        if nor_id not in parsed:
            _drop_stale_document(cache, nor_id, ref.get("geaendert", ""))
            xml_text = fetch_nor_xml(nor_id, cache, client)
            tags = {strip_ns(elem.tag) for elem in ET.fromstring(xml_text).iter()}
            _unknown_tags.update(tags - _KNOWN_TAGS)
            parsed[nor_id] = parse_nor_xml(xml_text, nor_id, ref["apa"])
        return parsed[nor_id]

    building = paths.laws_dir / f".{abbrev}.building"
    paths.laws_dir.mkdir(parents=True, exist_ok=True)
    if building.exists():
        shutil.rmtree(building)

    built, without_text, newest = [], [], {}
    try:
        building.mkdir()
        _git(building, "init", "-q")
        for date, note in notes.items():
            try:
                # No per-date listing: the full listing above already says what is in force.
                sections = assemble_fassung([section(ref) for ref in in_force_on(items, date)], date)
            except OutsidePermittedHours:
                raise
            except Exception as exc:
                raise RuntimeError(f"version {date}: {exc}") from exc
            if not sections:
                without_text.append(date)
                continue
            _commit_version(building, abbrev, date, note, sections)
            built.append(date)
            newest = sections
        entry["dates_without_text"] = without_text
        if not built:
            raise ValueError("no version contains provision text")
        _replace(building, target)
    finally:
        if building.exists():
            shutil.rmtree(building)

    entry["dates_built"] = built
    entry["sections_newest"] = len(newest)
    entry["head"] = corpus.head_commit(target)


def process_law(gsn: str, abbrev: str, client: RisClient, paths: Paths = Paths(),
                unannounced_limit: int | None = None) -> dict:
    """Build the repository of one law and return its entry for the harvest report.

    On any error the status is 'failed' and an existing repository is left untouched.
    """
    t_start = time.monotonic()
    entry = {
        "gsn": gsn, "status": "failed", "ris_documents": None, "dates_expected": [],
        "dates_built": [], "dates_without_text": [], "sections_newest": 0, "errors": [],
        "harvested_at": "",
    }
    try:
        _build_law(gsn, abbrev, client, paths, entry, unannounced_limit)
        entry["status"] = "ok"
    except OutsidePermittedHours:
        raise
    except (requests.RequestException, RisDataError) as exc:
        entry["request_error"] = True
        entry["errors"].append(f"{type(exc).__name__}: {exc}")
    except subprocess.CalledProcessError as exc:
        entry["errors"].append(f"{exc}: {exc.stderr.strip()[:300]}")
    except Exception as exc:
        # One law must not end a run of several days; the report names the failure.
        entry["errors"].append(f"{type(exc).__name__}: {exc}")
    entry["harvested_at"] = _timestamp()

    elapsed = time.monotonic() - t_start
    status = "OK" if entry["status"] == "ok" else f"FAILED: {entry['errors'][0]}"
    print(f"  {abbrev:30s}  {len(entry['dates_built']):4d} versions  "
          f"{entry['sections_newest']:5d} sections  {elapsed:6.1f}s  {status}", flush=True)
    return entry


def load_checkpoint(path: Path = CHECKPOINT_PATH) -> set[str]:
    if path.exists():
        return set(json.loads(path.read_text(encoding="utf-8")).get("done", []))
    return set()


def save_checkpoint(done: set[str], path: Path = CHECKPOINT_PATH) -> None:
    _write_json(path, {"done": sorted(done), "updated": _timestamp()})


def load_report_laws(path: Path = REPORT_PATH) -> dict[str, dict]:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8")).get("laws", {})
    return {}


def first_gsn_by_abbrev(gsn_map: dict[str, str]) -> dict[str, str]:
    """Abbreviation -> Gesetzesnummer, the first in sorted order if there are several."""
    result: dict[str, str] = {}
    for gsn in sorted(gsn_map):
        abbrev = gsn_map[gsn]
        if abbrev in result:
            print(f"Note: {abbrev} has several Gesetzesnummern; using {result[abbrev]}, "
                  f"ignoring {gsn}")
        else:
            result[abbrev] = gsn
    return result


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build the law repositories from RIS NOR XML")
    parser.add_argument("--only", metavar="ABBREV", help="process a single law by abbreviation")
    parser.add_argument("--reset", action="store_true",
                        help="clear checkpoint and report, start fresh")
    parser.add_argument("--announced", action="store_true",
                        help="confirm that this mass download was announced beforehand by e-mail "
                             "to ris.it@bka.gv.at (subject 'Ankündigung eines geplanten "
                             "Massendownloads (OGD):') with purpose, applications and the "
                             "User-Agent; required unless --only names a law of at most "
                             f"{UNANNOUNCED_DOCUMENT_LIMIT} documents")
    parser.add_argument("--allow-office-hours", action="store_true",
                        help="send requests outside the hours RIS permits; only with the "
                             "agreement of the RIS operators")
    parser.add_argument("--agreed-interval", type=float, metavar="SECONDS",
                        help="pause between requests if the RIS operators agreed to less than the "
                             "published two seconds (minimum 0.5); requests stay sequential")
    parser.add_argument("--user-agent", default=USER_AGENT, help="default: %(default)s")
    parser.add_argument("--laws-dir", type=Path, help="where to write the law repositories")
    parser.add_argument("--cache-dir", type=Path,
                        help="NOR XML and listing cache; new downloads are added here for later runs")
    parser.add_argument("--gsn-map", type=Path)
    parser.add_argument("--checkpoint", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--max-consecutive-failures", type=int, default=10, metavar="N",
                        help="stop after N consecutive failed laws (default 10, 0 = never stop). "
                             "Prevents hammering RIS for days if it starts refusing requests.")
    return parser.parse_args(argv)


def main(
    argv: list[str] | None = None,
    *,
    paths: Paths = Paths(),
    client_factory: Callable[..., RisClient] = RisClient,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> int:
    args = _parse_args(argv)
    overrides = {key: value for key, value in {
        "laws_dir": args.laws_dir, "cache_dir": args.cache_dir, "gsn_map": args.gsn_map,
        "checkpoint": args.checkpoint, "report": args.report,
    }.items() if value is not None}
    if overrides:
        paths = replace(paths, **overrides)

    if not args.only and not args.announced:
        print(f"Refusing to start: {ANNOUNCE_RULE} Confirm with --announced.", file=sys.stderr)
        return 2
    if not args.allow_office_hours and not allowed_now(now()):
        print(f"Refusing to start: {HOURS_RULE}", file=sys.stderr)
        return 2

    if not paths.gsn_map.exists():
        print(f"ERROR: GSN map not found at {paths.gsn_map}", file=sys.stderr)
        print("Run scripts/scan_all_gsns.py and scripts/match_law_index.py first.",
              file=sys.stderr)
        return 1
    gsn_by_abbrev = first_gsn_by_abbrev(json.loads(paths.gsn_map.read_text(encoding="utf-8")))
    if args.only and args.only not in gsn_by_abbrev:
        print(f"ERROR: '{args.only}' not found in GSN map", file=sys.stderr)
        return 1

    if args.reset:
        paths.checkpoint.unlink(missing_ok=True)
        paths.report.unlink(missing_ok=True)
        print("Checkpoint reset.")

    def guard() -> None:
        if not args.allow_office_hours and not allowed_now(now()):
            raise OutsidePermittedHours(HOURS_RULE)

    rate = {} if args.agreed_interval is None else {
        "min_interval": args.agreed_interval, "rate_agreed": True}
    client = client_factory(args.user_agent, guard=guard, **rate)
    done = load_checkpoint(paths.checkpoint)
    if args.only:
        pending = [(gsn_by_abbrev[args.only], args.only)]
    else:
        pending = sorted((g, a) for a, g in gsn_by_abbrev.items() if g not in done)
        print(f"Laws: {len(gsn_by_abbrev)} total, {len(gsn_by_abbrev) - len(pending)} done, "
              f"{len(pending)} pending")
    print(f"Laws dir: {paths.laws_dir}")

    # Entries of earlier runs stay, so that a harvest over several nights has one report.
    report = {
        "started_at": _timestamp(), "finished_at": None, "user_agent": args.user_agent,
        "laws": load_report_laws(paths.report),
    }
    failed = []
    consecutive_failures = 0
    for position, (gsn, abbrev) in enumerate(pending):
        try:
            entry = process_law(gsn, abbrev, client, paths,
                                None if args.announced else UNANNOUNCED_DOCUMENT_LIMIT)
        except OutsidePermittedHours:
            print(f"Stopped at {abbrev}, {len(pending) - position} laws pending. {HOURS_RULE} "
                  "Run the same command again to continue.", file=sys.stderr)
            if failed:
                print(f"Failed ({len(failed)}): {', '.join(failed)}", file=sys.stderr)
            return 3
        report["laws"][abbrev] = entry
        _write_json(paths.report, report)
        if entry["status"] != "ok":
            failed.append(abbrev)
            # Only request-level failures point at RIS refusing service; a law without
            # provision text fails the same way every night and must not stop the run.
            consecutive_failures = consecutive_failures + 1 if entry.get("request_error") else 0
        else:
            consecutive_failures = 0
            if not args.only:
                done.add(gsn)
                save_checkpoint(done, paths.checkpoint)
        if args.max_consecutive_failures and consecutive_failures >= args.max_consecutive_failures:
            report["finished_at"] = _timestamp()
            _write_json(paths.report, report)
            print(f"STOPPED: {consecutive_failures} consecutive laws failed. "
                  f"Last error: {entry['errors'][:1]}. RIS may be refusing requests. "
                  "Progress is checkpointed; investigate before rerunning the same command.",
                  file=sys.stderr)
            return 4

    report["finished_at"] = _timestamp()
    _write_json(paths.report, report)
    print(f"Done: {len(pending) - len(failed)} laws built, {client.requests_made} requests")
    if _unknown_tags:
        print(f"XML elements the parser does not know: {', '.join(sorted(_unknown_tags))}")
    if failed:
        print(f"Failed ({len(failed)}): {', '.join(failed)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
