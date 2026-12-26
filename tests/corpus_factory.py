"""Build tiny law repositories for tests, in the layout the pipeline produces."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path


def section(sid: str, body: str, heading: str = "", section_type: str = "Paragraf") -> dict:
    return {"section_id": sid, "heading": heading, "body": body, "section_type": section_type}


def make_law(laws_dir: Path, abbrev: str, versions: list[tuple[str, str, dict]]) -> Path:
    """Create data/laws/<abbrev> with one commit per (date, note, sections) in the given order."""
    repo = laws_dir / abbrev
    repo.mkdir(parents=True)
    # The developer's git configuration (signing, hooks) must not reach the test repositories.
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.org",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.org",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(repo), *args], check=True, env=env,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    git("init", "-q")
    for date, note, sections in versions:
        payload = {sid: {**sec, "fassung_vom": date} for sid, sec in sections.items()}
        (repo / "fassung.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        git("add", "fassung.json")
        git("commit", "-q", "--allow-empty", "-m", f"{abbrev} [{date}]: {note}")
    return repo


def write_support_files(data_dir: Path, names: dict[str, str]) -> None:
    """gsn_to_abbrev.json, law_catalog_merged.json and synthetic_abbrevs.json for `names` (abbrev -> title)."""
    gsn_map, catalog = {}, {}
    for i, (abbrev, title) in enumerate(sorted(names.items()), start=1):
        gsn = str(10000000 + i)
        gsn_map[gsn] = abbrev
        catalog[gsn] = {"name": title, "abbrev": abbrev}
    (data_dir / "gsn_to_abbrev.json").write_text(json.dumps(gsn_map, ensure_ascii=False), encoding="utf-8")
    (data_dir / "law_catalog_merged.json").write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
    (data_dir / "synthetic_abbrevs.json").write_text("{}", encoding="utf-8")
