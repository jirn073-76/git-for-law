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

import hashlib
import json
import logging
import os
import sys
import urllib.parse
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from git_for_law_austria import corpus  # noqa: E402

log = logging.getLogger("git_for_law")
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
        raw = {}
        for name in ("laws_index.json", "versions_index.json", "manifest.json"):
            try:
                raw[name] = (data_dir / name).read_bytes()
            except FileNotFoundError as exc:
                raise StaleIndexError(
                    f"{data_dir / name} is missing. Build the index first: "
                    "python scripts/build_index.py --snapshot YYYY-MM-DD"
                ) from exc
        self.laws: list[dict] = json.loads(raw["laws_index.json"])
        self.versions: dict[str, list[dict]] = json.loads(raw["versions_index.json"])
        self.manifest: dict = json.loads(raw["manifest.json"])
        self.by_abbrev = {law["abbrev"]: law for law in self.laws}
        self.excluded = {e["abbrev"]: e for e in self.manifest.get("excluded", [])}
        self._verify(raw)

    def _verify(self, raw: dict[str, bytes]) -> None:
        """Index files must come from one build, and that build from these directories."""
        for name, expected in self.manifest.get("files", {}).items():
            actual = "sha256:" + hashlib.sha256(raw[name]).hexdigest()
            if actual != expected:
                raise StaleIndexError(
                    f"{name} does not belong to manifest.json (another build of the index). "
                    "Rebuild all three files with scripts/build_index.py."
                )
        if set(self.manifest.get("files", {})) != {"laws_index.json", "versions_index.json"}:
            raise StaleIndexError("manifest.json lists no file hashes. Rebuild the index with scripts/build_index.py.")
        if not self.laws_dir.is_dir():
            raise StaleIndexError(f"{self.laws_dir} does not exist.")
        heads = {
            p.name: corpus.head_commit(p) or ""
            for p in self.laws_dir.iterdir() if p.is_dir() and not p.name.startswith(".")
        }
        actual = corpus.corpus_fingerprint(heads)
        expected = self.manifest.get("corpus_fingerprint")
        if actual != expected:
            known = set(self.by_abbrev) | set(self.excluded)
            missing = sorted(known - set(heads))[:5]
            added = sorted(set(heads) - known)[:5]
            raise StaleIndexError(
                "The index was not built from the repositories in "
                f"{self.laws_dir} (fingerprint {actual[:23]} != {str(expected)[:23]}"
                + (f"; no repository for {missing}" if missing else "")
                + (f"; not in the index: {added}" if added else "")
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
        """The stored wording of one version. Callers must not change the returned dict."""
        try:
            return _load_fassung(str(self.laws_dir / abbrev), commit)
        except corpus.CorpusError as exc:
            log.error("cannot read %s@%s: %s", abbrev, commit[:8], exc)
            raise HTTPException(500, {
                "code": "corpus_error", "message": "Die Fassung konnte nicht gelesen werden.",
            }) from exc


@lru_cache(maxsize=16)
def _load_fassung(repo: str, commit: str) -> dict[str, dict]:
    return corpus.load_fassung(Path(repo), commit)


def create_app(data_dir: Path | None = None, laws_dir: Path | None = None) -> FastAPI:
    data_dir = Path(data_dir or os.environ.get("GFL_DATA_DIR") or ROOT / "data")
    laws_dir = Path(laws_dir or os.environ.get("GFL_LAWS_DIR") or data_dir / "laws")
    store = Store(data_dir, laws_dir)
    app = FastAPI(title="Git for Law Austria", docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def headers(request: Request, call_next):
        try:
            response = await call_next(request)
        except Exception:
            # Answer in the documented shape, with the security headers, and keep the cause in the log.
            log.exception("unhandled error for %s", request.url.path)
            response = _error(500, "internal_error", "Interner Fehler.")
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

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        if isinstance(exc.detail, dict):
            return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "error")
        return _error(exc.status_code, code, str(exc.detail))

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        fields = ", ".join(str(e["loc"][-1]) for e in exc.errors())
        return _error(422, "invalid_request", f"Ungültige oder fehlende Angabe: {fields}.")

    @app.api_route("/api/health", methods=["GET", "HEAD"])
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
        fassung = corpus.keyed_sections(store.fassung(abbrev, version["commit"]))
        return [
            {
                "section_id": key,
                "heading": corpus.display_heading(key, sec.get("heading", "")),
                "body": corpus.display_body(key, sec.get("body", "")),
                "blocks": _display_blocks(key, sec),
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
            for c in corpus.compare(old, new):
                heading = corpus.display_heading(c.key, (c.new or c.old).get("heading", ""))
                if c.change == "unchanged":
                    unchanged.append({"section_id": c.key, "heading": heading})
                else:
                    changed.append({
                        "section_id": c.key,
                        "heading": heading,
                        "change": c.change,
                        "old_body": corpus.display_body(c.key, c.old.get("body", "")) if c.old else None,
                        "new_body": corpus.display_body(c.key, c.new.get("body", "")) if c.new else None,
                    })
        return {
            "law_abbrev": abbrev,
            "from_date": from_date,
            "to_date": to_date,
            "changed_sections": changed,
            "unchanged_sections": unchanged,
        }

    @app.api_route("/api/{rest:path}", methods=["GET", "HEAD"])
    def unknown_api(rest: str):
        raise HTTPException(404, {"code": "not_found", "message": "Unbekannter API-Pfad."})

    @app.api_route("/{rest:path}", methods=["GET", "HEAD"])
    def frontend(rest: str):
        index = FRONTEND_DIR / "index.html"
        if rest in ("", "impressum"):
            return FileResponse(index)
        if rest.startswith("law/"):
            # The page explains a missing or excluded law itself; the status says it is missing.
            abbrev = urllib.parse.unquote(rest[len("law/"):].rstrip("/"))
            return FileResponse(index, status_code=200 if abbrev in store.by_abbrev else 404)
        target = (FRONTEND_DIR / rest).resolve()
        if target.suffix in STATIC_SUFFIXES and target.is_file() and target.is_relative_to(FRONTEND_DIR.resolve()):
            return FileResponse(target)
        return FileResponse(index, status_code=404)

    return app


def _display_blocks(key: str, sec: dict) -> list[dict]:
    """Structured blocks of a section, without the leading label the heading already shows."""
    blocks = sec.get("body_blocks", [])
    if blocks and blocks[0].get("type") == "text":
        blocks = [{**blocks[0], "text": corpus.display_body(key, blocks[0].get("text", ""))}, *blocks[1:]]
    return blocks


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(create_app(), host="127.0.0.1", port=8081)
