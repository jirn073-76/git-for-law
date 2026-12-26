"""Read law repositories.

A law is stored as one git repository, one commit per Fassung (version), the
complete wording of that version in `fassung.json`. The index builder and the
web API both read the corpus through this module, so the list of laws and the
detail pages cannot disagree.

Storage facts the functions below rely on:

* Commit subject: ``<abbreviation> [<YYYY-MM-DD>]: <RIS Kundmachungsorgan>``.
  The abbreviation may contain spaces, dots, dashes and brackets.
* Every commit holds the full wording in force on its date. Nothing is
  reconstructed from earlier commits.
* The order of commits is not the order of the dates. Versions are always
  ordered by their date.
* RIS marks provisions whose entry into force is not yet fixed with the
  placeholder date 9000-01-01.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

SUBJECT = re.compile(r"^(?P<abbrev>.+?)\s+\[(?P<date>\d{4}-\d{2}-\d{2})\]:\s*(?P<note>.*)$")
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
UNDETERMINED_DATE = "9000-01-01"

STATUS_LATEST = "latest_at_snapshot"
STATUS_EARLIER = "earlier"
STATUS_FUTURE = "future"
STATUS_UNDETERMINED = "undetermined"


class CorpusError(RuntimeError):
    """A repository could not be read."""


@dataclass(frozen=True)
class Version:
    date: str
    commit: str
    note: str


def _git(repo: Path, *args: str) -> str:
    # Without the ceiling git would walk up and answer from an enclosing
    # repository when a law directory has a damaged .git.
    env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(repo.parent.resolve())}
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, encoding="utf-8", env=env, timeout=120, check=False,
    )
    if proc.returncode != 0:
        raise CorpusError(f"git {' '.join(args[:2])} failed in {repo.name}: {proc.stderr.strip()[:200]}")
    return proc.stdout


def is_repository(repo: Path) -> bool:
    return (repo / ".git" / "HEAD").is_file()


def head_commit(repo: Path) -> str | None:
    """Commit the checked-out branch points to, read without starting git."""
    git_dir = repo / ".git"
    try:
        head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not head.startswith("ref:"):
        return head or None
    ref = head.split(":", 1)[1].strip()
    ref_file = git_dir / ref
    if ref_file.is_file():
        return ref_file.read_text(encoding="utf-8").strip() or None
    packed = git_dir / "packed-refs"
    if packed.is_file():
        for line in packed.read_text(encoding="utf-8").splitlines():
            if line.endswith(" " + ref):
                return line.split(" ", 1)[0]
    return None


def parse_subject(subject: str) -> tuple[str, str] | None:
    """Return (date, note) of a version commit, or None for any other commit."""
    m = SUBJECT.match(subject)
    if not m:
        return None
    return m.group("date"), m.group("note").strip()


def list_versions(repo: Path) -> list[Version]:
    """All versions of a law, newest date first, one per date.

    If several commits carry the same date the most recent commit wins.
    Commits whose subject is not a version subject are ignored.
    """
    if not is_repository(repo):
        return []
    try:
        log = _git(repo, "log", "--format=%H%x09%s")
    except CorpusError:
        return []
    by_date: dict[str, Version] = {}
    for line in log.splitlines():
        commit, _, subject = line.partition("\t")
        parsed = parse_subject(subject)
        if parsed and parsed[0] not in by_date:
            by_date[parsed[0]] = Version(parsed[0], commit, parsed[1])
    return sorted(by_date.values(), key=lambda v: v.date, reverse=True)


def load_fassung(repo: Path, commit: str) -> dict[str, dict]:
    """The wording stored in one commit: section id -> section."""
    try:
        data = json.loads(_git(repo, "show", f"{commit}:fassung.json"))
    except json.JSONDecodeError as exc:
        raise CorpusError(f"fassung.json of {repo.name}@{commit[:8]} is not valid JSON") from exc
    if not isinstance(data, dict):
        raise CorpusError(f"fassung.json of {repo.name}@{commit[:8]} is not an object")
    return {k: v for k, v in data.items() if isinstance(v, dict)}


# --- dates relative to the snapshot ---------------------------------------


def latest_at_snapshot(versions: list[Version], snapshot: str) -> Version | None:
    """Newest version whose date is not after the snapshot date."""
    for v in versions:  # newest first
        if v.date <= snapshot:
            return v
    return None


def display_version(versions: list[Version], snapshot: str) -> Version | None:
    """Version a reader sees first: the latest at the snapshot, else the earliest later one."""
    if not versions:
        return None
    latest = latest_at_snapshot(versions, snapshot)
    if latest:
        return latest
    dated = [v for v in versions if v.date != UNDETERMINED_DATE]
    return dated[-1] if dated else versions[-1]


def version_status(date: str, latest: Version | None, snapshot: str) -> str:
    if date == UNDETERMINED_DATE:
        return STATUS_UNDETERMINED
    if date > snapshot:
        return STATUS_FUTURE
    if latest and date == latest.date:
        return STATUS_LATEST
    return STATUS_EARLIER


# --- section identity, order and display -----------------------------------

_LEADING_LABEL = (
    (re.compile(r"^Art(?:ikel)?\.?\s*([IVXLCDM]+|\d+[a-z]{0,2})\s*\.?\s*§\s*(\d+[a-z]{0,2})\b"), "Art_{0}_§_{1}"),
    (re.compile(r"^§\s*(\d+[a-z]{0,2})\s*\."), "§_{0}"),
    (re.compile(r"^Art(?:ikel)?\.?\s*([IVXLCDM]+|\d+[a-z]{0,2})\s*\."), "Art_{0}"),
    (re.compile(r"^Anlage\s+(\d+[a-z]?)\b"), "Anlage_{0}"),
)


def leading_label(body: str) -> str | None:
    """Label a provision announces in its first words, e.g. 'Artikel 8a.' -> 'Art_8a'."""
    start = body.replace("\xa0", " ").lstrip()[:60]
    for pattern, template in _LEADING_LABEL:
        m = pattern.match(start)
        if m:
            return template.format(*m.groups())
    return None


def is_placeholder_id(section_id: str) -> bool:
    """Ids the parser assigned when it could not read a label ('Section-1234')."""
    return section_id.startswith("Section-")


def keyed_sections(fassung: dict[str, dict]) -> dict[str, dict]:
    """Sections under keys that stay the same from version to version.

    Stored ids are kept. A placeholder id depends on the text of the provision,
    so it changes with every amendment; such a section is keyed by the label it
    announces in its first words instead. No two sections are ever merged: if
    the label is taken, the placeholder id stays.
    """
    result: dict[str, dict] = {}
    pending: list[tuple[str, dict]] = []
    for sid, sec in fassung.items():
        if is_placeholder_id(sid):
            pending.append((sid, sec))
        else:
            result[sid] = sec
    for sid, sec in pending:
        label = leading_label(sec.get("body", ""))
        key = label if label and label not in result else sid
        result[key] = sec
    return result


_ROMAN = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}


def _roman(text: str) -> int | None:
    total, prev = 0, 0
    for ch in reversed(text.upper()):
        value = _ROMAN.get(ch)
        if value is None:
            return None
        total += value if value >= prev else -value
        prev = max(prev, value)
    return total or None


# Paragraph and article numbers as RIS writes them: 12, 12a, 27A, 365m1.
_NUM = r"\d+[0-9A-Za-z]*"


def _number(text: str) -> tuple[int, int, str]:
    """Sort value of '12', '12a', '365m1' or 'IV': (arabic before roman, number, suffix)."""
    m = re.fullmatch(r"(\d+)([0-9A-Za-z]*)", text)
    if m:
        return (0, int(m.group(1)), m.group(2))
    value = _roman(text)
    if value is not None:
        return (1, value, "")
    return (2, 0, text)


def section_sort_key(key: str) -> tuple:
    """Reading order: paragraphs, then articles (with their paragraphs), annexes, the rest."""
    m = re.fullmatch(rf"Art_([^_]+)_§_({_NUM})(?:_(\d+))?", key)
    if m:
        return (1, _number(m.group(1)), 1, _number(m.group(2)), int(m.group(3) or 0), key)
    m = re.fullmatch(rf"§_({_NUM})(?:_(\d+))?", key)
    if m:
        return (0, _number(m.group(1)), 0, (0, 0, ""), int(m.group(2) or 0), key)
    m = re.fullmatch(r"Art_([^_]+)(?:_(\d+))?", key)
    if m:
        return (1, _number(m.group(1)), 0, (0, 0, ""), int(m.group(2) or 0), key)
    m = re.fullmatch(r"Anlage_(\w+?)(?:_(\d+))?", key)
    if m:
        return (2, _number(m.group(1)), 0, (0, 0, ""), int(m.group(2) or 0), key)
    return (3, (2, 0, key), 0, (0, 0, ""), 0, key)


def label_text(key: str) -> str:
    """Human-readable label of a section key: '§_5a' -> '§ 5a.', 'Art_I_§_2' -> 'Art. I § 2.'."""
    m = re.fullmatch(rf"Art_([^_]+)_§_({_NUM})(?:_\d+)?", key)
    if m:
        return f"Art. {m.group(1)} § {m.group(2)}."
    m = re.fullmatch(rf"§_({_NUM})(?:_\d+)?", key)
    if m:
        return f"§ {m.group(1)}."
    m = re.fullmatch(r"Art_([^_]+)(?:_\d+)?", key)
    if m:
        return f"Art. {m.group(1)}"
    if key.startswith("Anlage_"):
        return "Anlage " + key[len("Anlage_"):].replace("_", " ")
    if is_placeholder_id(key):
        return "Ohne Bezeichnung"
    return key.replace("_", " ")


def _heading_is_usable(heading: str) -> bool:
    return bool(heading) and heading != "Text" and not heading.startswith("(Anm") \
        and heading != "Beachte für folgende Bestimmung"


def display_heading(key: str, heading: str) -> str:
    """Label plus the stored heading, without repeating the label."""
    label = label_text(key)
    heading = (heading or "").replace("\xa0", " ").strip()
    if not _heading_is_usable(heading):
        return label
    if heading.startswith(label.rstrip(".")):
        return heading
    return f"{label} {heading}"


def display_body(key: str, body: str) -> str:
    """Body without its own leading label ('§ 5.'), which the heading already shows.

    Only the label of this very section is removed. A sentence that starts with a
    reference to another provision ('§ 7. des Amtshaftungsgesetzes ...', 'Art. I ist ...')
    stays as it is, and article labels are never removed.
    """
    m = re.fullmatch(rf"(?:Art_[^_]+_)?§_({_NUM})(?:_\d+)?", key)
    if not m:
        return body
    own = re.match(rf"§[\s\xa0]*{re.escape(m.group(1))}\.[\s\xa0]+", body)
    return body[own.end():] if own else body


@dataclass(frozen=True)
class Change:
    key: str
    change: str  # "unchanged", "modified", "added" or "removed"
    old: dict | None
    new: dict | None


def compare(older: dict[str, dict], newer: dict[str, dict]) -> list[Change]:
    """Section-by-section comparison of two versions, in reading order.

    Sections are paired by key. A section whose key differs between the versions
    but whose text is identical (a placeholder id that took over a label, or the
    second of two equally labelled documents after the first was repealed) is
    paired by its text, so it is not reported as removed and added.
    """
    a, b = keyed_sections(older), keyed_sections(newer)
    result: list[Change] = []
    only_old: dict[str, dict] = {}
    only_new: dict[str, dict] = {}
    for key in set(a) | set(b):
        old, new = a.get(key), b.get(key)
        if old is not None and new is not None and old.get("body") == new.get("body"):
            result.append(Change(key, "unchanged", old, new))
        else:
            if old is not None:
                only_old[key] = old
            if new is not None:
                only_new[key] = new
    by_text: dict[str, list[str]] = {}
    for key in sorted(only_old, key=section_sort_key):
        by_text.setdefault(only_old[key].get("body", ""), []).append(key)
    for key in sorted(only_new, key=section_sort_key):
        text = only_new[key].get("body", "")
        candidates = by_text.get(text) if text else None
        if candidates:
            old_key = candidates.pop(0)
            result.append(Change(key, "unchanged", only_old.pop(old_key), only_new.pop(key)))
    for key in set(only_old) | set(only_new):
        old, new = only_old.get(key), only_new.get(key)
        change = "modified" if old is not None and new is not None else "removed" if new is None else "added"
        result.append(Change(key, change, old, new))
    return sorted(result, key=lambda c: (section_sort_key(c.key), c.change))


def changed_keys(older: dict[str, dict], newer: dict[str, dict]) -> list[str]:
    """Keys of sections added, removed or reworded between two versions, in reading order."""
    return [c.key for c in compare(older, newer) if c.change != "unchanged"]


# --- names -------------------------------------------------------------------


def clean_name(name: str) -> str:
    """RIS titles: no non-breaking spaces, no numbering prefix ('2. Geschäftsverteilung')."""
    return re.sub(r"^\d+\.\s+", "", name.replace("\xa0", " ")).strip()


def load_names(data_dir: Path) -> tuple[dict[str, str], dict[str, str], set[str]]:
    """Return (abbrev -> title, abbrev -> Gesetzesnummer, synthetic abbreviations)."""
    gsn_map = json.loads((data_dir / "gsn_to_abbrev.json").read_text(encoding="utf-8"))
    catalog = json.loads((data_dir / "law_catalog_merged.json").read_text(encoding="utf-8"))
    synthetic_path = data_dir / "synthetic_abbrevs.json"
    synthetic = set(json.loads(synthetic_path.read_text(encoding="utf-8"))) if synthetic_path.exists() else set()
    names: dict[str, str] = {}
    gsns: dict[str, str] = {}
    for gsn, abbrev in gsn_map.items():
        if abbrev in gsns:
            continue
        gsns[abbrev] = gsn
        name = catalog.get(gsn, {}).get("name", "")
        if name:
            names[abbrev] = clean_name(name)
    for entry in catalog.values():
        abbrev = entry.get("abbrev", "")
        if abbrev and abbrev not in names and entry.get("name"):
            names[abbrev] = clean_name(entry["name"])
    return names, gsns, synthetic


def corpus_fingerprint(heads: dict[str, str]) -> str:
    """Hash over (law, head commit) pairs; identifies the exact corpus an index was built from."""
    text = "\n".join(f"{abbrev}\t{commit}" for abbrev, commit in sorted(heads.items()))
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
