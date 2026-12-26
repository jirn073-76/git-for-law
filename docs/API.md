# API

All responses are JSON. Errors have the form
`{"error": {"code": "...", "message": "...", ...}}` with a German `message` that can be shown to readers.

| Code | HTTP | Meaning |
|---|---|---|
| `not_found` | 404 | No such law or API path |
| `unavailable` | 404 | The law exists in the source list but is excluded from the data set; `reason` and `detail` say why |
| `version_not_found` | 404 | The law has no version with that date |
| `invalid_date` | 422 | Date is not `YYYY-MM-DD` |
| `corpus_error` | 500 | A stored version could not be read |

Exclusion reasons: `no_repository`, `no_versions`, `unreadable_version`, `truncated`.

## GET /api/meta

The manifest written by `scripts/build_index.py`.

```json
{
  "snapshot_date": "2026-05-15",
  "generated_at": "2026-12-25T02:07:31Z",
  "source": {
    "name": "Rechtsinformationssystem des Bundes (RIS), Bundesrecht konsolidiert",
    "publisher": "Bundeskanzleramt der Republik Österreich",
    "url": "https://www.ris.bka.gv.at/",
    "licence": "CC BY 4.0",
    "licence_url": "https://creativecommons.org/licenses/by/4.0/deed.de",
    "attribution": "Datenquelle: RIS – Rechtsinformationssystem des Bundes, Bundeskanzleramt, CC BY 4.0",
    "modifications": "..."
  },
  "counts": {
    "laws": 1339, "versions": 23483, "sections": 58435,
    "future_versions": 133, "undetermined_versions": 29, "excluded": 18,
    "completeness": {"complete": 221, "incomplete": 46, "unchecked": 1072}
  },
  "excluded": [{"abbrev": "VStG 1950", "name": "...", "reason": "no_repository", "detail": "..."}],
  "corpus_fingerprint": "sha256:..."
}
```

`counts.laws`, `counts.versions` and `counts.sections` are the sums over `GET /api/laws`.

## GET /api/laws?q=

List of laws, optionally filtered by a case-insensitive substring of abbreviation or title.

```json
{
  "abbrev": "ABGB",
  "name": "Allgemeines bürgerliches Gesetzbuch",
  "gsn": "10001622",
  "versions": 144,
  "sections": 1372,
  "newest_fassung_vom": "2028-07-01",
  "latest_fassung_vom": "2026-01-01",
  "shown_fassung_vom": "2026-01-01",
  "synthetic": false,
  "completeness": "incomplete",
  "missing_versions": ["1983-01-01"],
  "completeness_evidence": "ris_listing"
}
```

* `versions`: number of versions, one per date.
* `latest_fassung_vom`: newest version dated on or before the snapshot date; `null` if the law has only later versions.
* `shown_fassung_vom`: the version a detail page opens with (`latest_fassung_vom`, else the earliest later version).
* `sections`: number of sections of the version `shown_fassung_vom`.
* `newest_fassung_vom`: newest version date, ignoring the placeholder date.
* `completeness`: `complete` (version dates confirmed against the RIS listing), `incomplete`
  (`missing_versions` lists dates documented elsewhere but not stored; `completeness_evidence` is
  `ris_listing` or `second_harvest`), or `unchecked`.
* `gsn`: RIS Gesetzesnummer. The official text of a version is at
  `https://www.ris.bka.gv.at/GeltendeFassung.wxe?Abfrage=Bundesnormen&Gesetzesnummer=<gsn>&FassungVom=<date>`.

## GET /api/laws/{abbrev}

The list entry plus `versions_count` (equal to `versions`) and `versions_list`, newest date first:

```json
{
  "fassung_vom": "2026-01-01",
  "aenderung": "JGS Nr. 946/1811 zuletzt geändert durch BGBl. I Nr. 11/2025",
  "commit": "d5e2cbe...",
  "commit_hash": "d5e2cbe1",
  "status": "latest_at_snapshot",
  "sections": 1372,
  "changed_count": 3,
  "changed_sections": ["§ 879", "§ 1159", "§ 1164a"]
}
```

* `status`: `latest_at_snapshot`, `earlier`, `future` (dated after the snapshot) or `undetermined`
  (RIS placeholder date `9000-01-01`: the entry into force is not fixed).
  The data do not say whether a law is still in force; `latest_at_snapshot` only means that no newer
  version dated on or before the snapshot is stored.
* `aenderung`: the RIS field Kundmachungsorgan of one provision that entered into force on that date.
* `changed_count`, `changed_sections`: sections added, removed or reworded compared with the
  previous version by date; at most 30 labels are listed.

## GET /api/laws/{abbrev}/versions

`[{"abbrev", "fassung_vom", "aenderung", "status"}]`, newest first.

## GET /api/laws/{abbrev}/sections?date=YYYY-MM-DD

The wording stored for that version, in reading order.
`[{"section_id", "heading", "body", "blocks", "section_type"}]`. `body` keeps line breaks (`\n`)
between paragraphs and list items. `blocks` is the structured form: `{"type": "text", "text"}`,
`{"type": "list", "style", "items": [{"symbol", "text"}]}` and
`{"type": "table", "rows": [[{"text", "colspan", "rowspan"}, ...]]}`. Tables are flattened into
`body` as one line per row with cells joined by ` | `; use `blocks` to render a real table.

## GET /api/laws/{abbrev}/diff?from=YYYY-MM-DD&to=YYYY-MM-DD

```json
{
  "law_abbrev": "ABGB", "from_date": "...", "to_date": "...",
  "changed_sections": [{"section_id", "heading", "change", "old_body", "new_body"}],
  "unchanged_sections": [{"section_id", "heading"}]
}
```

`change` is `added` (`old_body` is `null`), `removed` (`new_body` is `null`) or `modified`.
Equal dates give two empty lists.

## GET /api/health

`{"status": "ok", "laws": 1339, "snapshot_date": "2026-05-15"}`
