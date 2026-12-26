# Git for Law - Austria

Austrian federal law tracked in git. Every Fassung (version) of a law is a commit. The pipeline fetches structured NOR XML from the RIS, parses it into sections and commits the result, so that any two points in time can be compared.

It's a personal experiment at the intersection of law and version control. Built by [Dionis Ramadani](mailto:d.ramadani@ieee.org).

## Demo: git-for-law.at

A demo is hosted on https://git-for-law.at.

## What this does

The Austrian government publishes federal law through the RIS (Rechtsinformationssystem des Bundes). Each law exists in several Fassungen, versions in force at different dates. RIS shows one Fassung at a time. It does not show differences.

The pipeline:

1. reads the list of all provision documents of a law from the RIS OGD API v2.6 (`data.bka.gv.at`),
2. takes every date on which a provision enters into force as a version date,
3. fetches the NOR XML documents in force on each of those dates and parses them into sections,
4. commits each version to a git repository under `data/laws/<abbreviation>/`.

The web application shows the list of laws, the versions of a law, the text of a version and the difference between two versions.

## Data

Source: RIS, application "Bundesrecht konsolidiert", published by the Bundeskanzleramt, used under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/deed.de).

The data set is a snapshot of the federal instruments that carry an official abbreviation (1,367 catalogue entries), harvested on 2026-12-25 with the pipeline in this repository. Every version date of every law was read from a complete RIS document listing; 10 entries whose only RIS document is a header (no provisions) are excluded, and 26 laws have dates for which RIS supplies no text. The data are not authentic texts and do not say whether a law is still in force. [docs/DATA.md](docs/DATA.md) describes source, snapshot date, exclusions and known defects. [verification/README.md](verification/README.md) records what was checked against RIS.

No warranty. No legal claims can be derived from this data.

## Setup

Python 3.10 or newer and git.

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
playwright install chromium      # only for the browser tests
```

## Tests and lint

```bash
pytest                 # everything, including browser tests
pytest -m "not ui"     # without a browser
ruff check .
```

The tests build their own small corpus; they need neither `data/laws/` nor network access.

## Run the web application

The server needs the law repositories and an index built from them.

```bash
python scripts/build_index.py --snapshot 2026-12-25     # reads data/laws/, writes the index files
python bff/server.py                                    # http://127.0.0.1:8081
```

With the repositories somewhere else:

```bash
python scripts/build_index.py --snapshot 2026-12-25 --laws-dir /path/to/laws
GFL_LAWS_DIR=/path/to/laws python bff/server.py
```

The server does not start if the index was built from other repositories than the ones it is given. Rebuild the index after any change to `data/laws/`.

Check a running instance (exit status 1 on any inconsistency):

```bash
python scripts/check_site.py --base http://127.0.0.1:8081
```

Check the data itself, offline, over the whole corpus (uses the cached RIS listings and XML):

```bash
python scripts/check_corpus.py --out verification/results/corpus_check.json
```

It compares every version's dates and section counts with the cached RIS listings and every
stored section with an independent re-read of its source document.

Deployment as a container: [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md). API: [docs/API.md](docs/API.md).

## Build the data

RIS sets binding rules for automated access: at most one request every two seconds, no parallel connections, only at night, on weekends or on public holidays, and an announcement by e-mail before a mass download (https://www.ris.bka.gv.at/UI/Ogd.aspx). The pipeline keeps to rate and hours. A full harvest takes weeks. Details in [docs/DATA.md](docs/DATA.md).

```bash
rm -rf data/nor_cache                                 # cached RIS responses never expire
python scripts/nor_batch_pipeline.py --only IFG       # a single small law
python scripts/nor_batch_pipeline.py --announced      # all laws, after announcing the download to RIS
python scripts/build_index.py --snapshot YYYY-MM-DD
```

A single law with more than 300 documents also needs `--announced`. The scripts `ris_date_census.py`, `audit_against_ris.py` and `scan_all_gsns.py` contact RIS as well and follow the same rules.

The pipeline is resumable. A law is written only when all of its versions were fetched; `data/harvest_report.json` lists what was built and what failed.

Parse a single law in Python:

```python
from git_for_law_austria.nor_xml import NORCache, build_fassung
from git_for_law_austria.ris_client import RisClient

client = RisClient("my-tool/0.1 (contact@example.org)")   # waits two seconds between requests
cache = NORCache("data/nor_cache")
fassung = build_fassung("20012537", "2025-12-01", cache, client)  # IFG, about 20 requests
print(f"Built {len(fassung)} sections")
```

Diff two versions from the command line (both dates must be version dates of the law):

```bash
python -m git_for_law_austria.diff IFG 2025-09-01 2025-12-01
```

## Repository structure

```
src/git_for_law_austria/
  corpus.py                #   reads law repositories (versions, dates, sections); used by index and server
  nor_xml.py               #   RIS listing and NOR XML -> sections
  ris_client.py            #   HTTP access within the RIS terms of use
  diff.py                  #   command-line diff
scripts/
  nor_batch_pipeline.py    #   harvest: build the law repositories from RIS
  build_index.py           #   build laws_index.json, versions_index.json, manifest.json
  check_site.py            #   acceptance check of a running instance
  audit_against_ris.py     #   compare a sample of stored laws with RIS (dates, sections, wording, diff)
  ris_date_census.py       #   compare the version dates of all laws with RIS
  make_known_issues.py     #   turn census results into data/known_issues.json
  scan_all_gsns.py, match_law_index.py, disambiguate_and_finalize.py   # build the catalogue
  qa_checker.py, verify_all_laws.py                                    # older checks on law repositories
bff/server.py              # FastAPI application: API and static files
frontend/                  # web UI, plain ES modules, no build step
tests/                     # pytest suite (corpus, index, API, pipeline, browser)
verification/              # frozen sample, audit results, record of what was checked
data/
  gsn_to_abbrev.json       #   Gesetzesnummer -> abbreviation: the laws to process
  law_catalog_merged.json  #   titles
  synthetic_abbrevs.json   #   abbreviations that are not official
  known_issues.json        #   exclusions and completeness flags applied by build_index.py
  laws_index.json          #   list of laws (generated)
  manifest.json            #   snapshot date, counts, exclusions, corpus fingerprint (generated)
  laws/                    #   the law repositories (not in git)
```

## How the NOR XML parser works

RIS publishes each provision as one NOR document. The parser (`nor_xml.py`) handles:

- Sections (§), articles (Art.), compound labels (`Art. I § 1`) and annexes (Anlage)
- Lists: `ziffernliste`, `literaliste`, `aufzaehlung`, `strichliste`, with nesting and closing text
- Tables, stored row by row

Section ids come from the RIS label of the document and look like `§_1`, `Art_8a`, `Art_I_§_2`, `Anlage_3`. Documents with the same label in force on the same day get `_2`, `_3`. A document without a readable label gets `Section-<document number>`. Each section stores the plain text (`body`), the structure (`body_blocks`) and the RIS document number (`nor_id`).

## License

This project is licensed under the GNU Affero General Public License v3.0 - see [LICENSE](LICENSE).

The legal texts served by this software come from the Austrian RIS and are licensed separately under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/deed.de).

Datenquelle: RIS – Rechtsinformationssystem des Bundes, Bundeskanzleramt, CC BY 4.0
