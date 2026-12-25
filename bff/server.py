"""Web API and static file server for Git for Law Austria.

The server answers from three files written by scripts/build_index.py
(laws_index.json, versions_index.json, manifest.json) and reads the wording of
a version from the law's git repository. It starts only if the index was built
from exactly the repositories it is given.

Run:
    python bff/server.py                      # http://127.0.0.1:8081
    uvicorn bff.server:create_app --factory   # same, for deployment

Environment:
    GFL_DATA_DIR   directory with the index files (default: <repo>/data)
    GFL_LAWS_DIR   directory with one repository per law (default: <GFL_DATA_DIR>/laws)
"""

from __future__ import annotations

import json
import os
import sys
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from git_for_law_austria import corpus  # noqa: E402

FRONTEND_DIR = ROOT / "frontend"
STATIC_SUFFIXES = {".css", ".js", ".svg", ".png", ".ico", ".txt", ".webmanifest"}
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; base-uri 'self'; "
                               "form-action 'none'; frame-ancestors 'none'",
}


class StaleIndexError(RuntimeError):
    """The index files do not describe the repositories in the laws directory."""


class Store:
    """Index files plus access to the repositories they were built from."""

    def __init__(self, data_dir: Path, laws_dir: Path):
        self.laws_dir = laws_dir
        try:
            self.laws: list[dict] = json.loads((data_dir / "laws_index.json").read_text(encoding="utf-8"))
            self.versions: dict[str, list[dict]] = json.loads(
                (data_dir / "versions_index.json").read_text(encoding="utf-8"))
            self.manifest: dict = json.loads((data_dir / "manifest.json").read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise StaleIndexError(
                f"{exc.filename} is missing. Build the index first: "
                "python scripts/build_index.py --snapshot YYYY-MM-DD"
            ) from exc
        self.by_abbrev = {law["abbrev"]: law for law in self.laws}
        self.excluded = {e["abbrev"]: e for e in self.manifest.get("excluded", [])}
        self._verify()

    def _verify(self) -> None:
        heads = {abbrev: corpus.head_commit(self.laws_dir / abbrev) or "" for abbrev in self.by_abbrev}
        actual = corpus.corpus_fingerprint(heads)
        expected = self.manifest.get("corpus_fingerprint")
        if actual != expected:
            missing = sorted(a for a, h in heads.items() if not h)[:5]
            raise StaleIndexError(
                "The index was not built from the repositories in "
                f"{self.laws_dir} (fingerprint {actual[:23]} != {str(expected)[:23]}"
                + (f"; no repository for {missing}" if missing else "")
                + "). Rebuild it with scripts/build_index.py."
            )

    def law(self, abbrev: str) -> dict:
        law = self.by_abbrev.get(abbrev)
        if law:
            return law
        if abbrev in self.excluded:
            e = self.excluded[abbrev]
            raise HTTPException(404, {
                "code": "unavailable",
                "message": f"'{abbrev}' ist im Datenbestand nicht verfügbar.",
                "reason": e["reason"],
                "detail": e.get("detail", ""),
            })
        raise HTTPException(404, {"code": "not_found", "message": f"'{abbrev}' ist nicht im Datenbestand enthalten."})

    def version(self, abbrev: str, date: str) -> dict:
        if not corpus.ISO_DATE.match(date):
            raise HTTPException(422, {"code": "invalid_date", "message": "Datum im Format JJJJ-MM-TT erwartet."})
        for v in self.versions[abbrev]:
            if v["fassung_vom"] == date:
                return v
        raise HTTPException(404, {
            "code": "version_not_found",
            "message": f"Für '{abbrev}' gibt es keine Fassung vom {date}.",
        })

    def fassung(self, abbrev: str, commit: str) -> dict[str, dict]:
        return _load_fassung(str(self.laws_dir / abbrev), commit)


@lru_cache(maxsize=16)
def _load_fassung(repo: str, commit: str) -> dict[str, dict]:
    try:
        return corpus.keyed_sections(corpus.load_fassung(Path(repo), commit))
    except corpus.CorpusError as exc:
        raise HTTPException(500, {"code": "corpus_error", "message": "Die Fassung konnte nicht gelesen werden."}) from exc


def create_app(data_dir: Path | None = None, laws_dir: Path | None = None) -> FastAPI:
    data_dir = Path(data_dir or os.environ.get("GFL_DATA_DIR") or ROOT / "data")
    laws_dir = Path(laws_dir or os.environ.get("GFL_LAWS_DIR") or data_dir / "laws")
    store = Store(data_dir, laws_dir)
    app = FastAPI(title="Git for Law Austria", docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        if response.status_code >= 400:
            # A failure must not be replayed from a cache after the cause is fixed.
            response.headers["Cache-Control"] = "no-store"
        elif request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "public, max-age=300")
        else:
            # Unversioned file names: let the browser revalidate instead of serving stale code.
            response.headers.setdefault("Cache-Control", "no-cache")
        return response

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        detail = exc.detail if isinstance(exc.detail, dict) else {"code": "error", "message": str(exc.detail)}
        return JSONResponse({"error": detail}, status_code=exc.status_code)

    @app.get("/api/health")
    def health():
        return {"status": "ok", "laws": len(store.laws), "snapshot_date": store.manifest["snapshot_date"]}

    @app.get("/api/meta")
    def meta():
        return store.manifest

    @app.get("/api/laws")
    def list_laws(q: str | None = Query(None, max_length=200)):
        if not q:
            return store.laws
        needle = q.lower()
        return [law for law in store.laws if needle in law["abbrev"].lower() or needle in law["name"].lower()]

    @app.get("/api/laws/{abbrev}")
    def get_law(abbrev: str):
        law = store.law(abbrev)
        return {**law, "versions_count": law["versions"], "versions_list": store.versions[abbrev]}

    @app.get("/api/laws/{abbrev}/versions")
    def list_versions(abbrev: str):
        store.law(abbrev)
        return [
            {"abbrev": abbrev, "fassung_vom": v["fassung_vom"], "aenderung": v["aenderung"], "status": v["status"]}
            for v in store.versions[abbrev]
        ]

    @app.get("/api/laws/{abbrev}/sections")
    def get_sections(abbrev: str, date: str = Query(...)):
        store.law(abbrev)
        version = store.version(abbrev, date)
        fassung = store.fassung(abbrev, version["commit"])
        return [
            {
                "section_id": key,
                "heading": corpus.display_heading(key, sec.get("heading", "")),
                "body": corpus.display_body(sec.get("body", "")),
                "section_type": sec.get("section_type", ""),
            }
            for key, sec in sorted(fassung.items(), key=lambda kv: corpus.section_sort_key(kv[0]))
        ]

    @app.get("/api/laws/{abbrev}/diff")
    def diff_versions(abbrev: str, from_date: str = Query(..., alias="from"), to_date: str = Query(..., alias="to")):
        store.law(abbrev)
        v_from, v_to = store.version(abbrev, from_date), store.version(abbrev, to_date)
        changed, unchanged = [], []
        if from_date != to_date:
            old = store.fassung(abbrev, v_from["commit"])
            new = store.fassung(abbrev, v_to["commit"])
            for key in sorted(set(old) | set(new), key=corpus.section_sort_key):
                old_sec, new_sec = old.get(key), new.get(key)
                old_body = old_sec.get("body", "") if old_sec else None
                new_body = new_sec.get("body", "") if new_sec else None
                heading = corpus.display_heading(key, (new_sec or old_sec).get("heading", ""))
                if old_body == new_body:
                    unchanged.append({"section_id": key, "heading": heading})
                else:
                    changed.append({
                        "section_id": key,
                        "heading": heading,
                        "change": "added" if old_sec is None else "removed" if new_sec is None else "modified",
                        "old_body": corpus.display_body(old_body) if old_body is not None else None,
                        "new_body": corpus.display_body(new_body) if new_body is not None else None,
                    })
        return {
            "law_abbrev": abbrev,
            "from_date": from_date,
            "to_date": to_date,
            "changed_sections": changed,
            "unchanged_sections": unchanged,
        }

    @app.get("/api/{rest:path}")
    def unknown_api(rest: str):
        raise HTTPException(404, {"code": "not_found", "message": "Unbekannter API-Pfad."})

    @app.get("/{rest:path}")
    def frontend(rest: str):
        index = FRONTEND_DIR / "index.html"
        if rest in ("", "impressum") or rest.startswith("law/"):
            return FileResponse(index)
        target = (FRONTEND_DIR / rest).resolve()
        if target.suffix in STATIC_SUFFIXES and target.is_file() and target.is_relative_to(FRONTEND_DIR.resolve()):
            return FileResponse(target)
        # Unknown address: the application renders its "not found" page, with the right status.
        return FileResponse(index, status_code=404)

    return app


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(create_app(), host="127.0.0.1", port=8081)
