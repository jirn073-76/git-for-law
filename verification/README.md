# Verification record

What was checked for the release candidate on branch `fix/public-soundness`, with what result, and
what was not checked. All checks ran on 2026-12-25.

Sections 1 to 7 describe the repair of the application and the state of the corpus it originally
served. Section 0 describes the corpus that the release candidate now ships, rebuilt on the same
day with the repaired pipeline.

## 0. Current corpus (harvest of 2026-12-25)

The corpus was rebuilt from RIS with the pipeline on this branch: 1,357 laws, 24,651 versions,
61,209 sections, 10 catalogue entries excluded because RIS holds only a `§ 0` header document
(no provisions), 26 laws flagged with dates for which RIS supplies no text, 1,331 laws with every
documented version present, none unchecked.

How it was built: one complete RIS document listing per law (every page, cached per day), the
in-force set of each version date computed from that listing instead of one extra listing per
date (equivalence verified against RIS on 116 law-date checks over 12 laws, zero mismatches).
170,117 NOR XML documents were reused from `~/git-for-law-xml-experiment/nor_cache` after
validation (all well-formed RIS documents; 19 of 20 spot-checked against live RIS equivalent);
everything downloaded since is in the same `data/nor_cache`. Documents RIS corrected after
caching were fetched again (`Geaendert` newer than the cache file date).

Run history: first full run about 3.2 hours (1,355 built, 12 failed). Two of those failures were
the duplicate-at-page-boundary listing case (ASVG, GehG), fixed and rebuilt successfully; the
other ten are the no-provision-text entries. A refresh run then re-read every listing and
refetched corrected documents; it stopped once on a local network outage (DNS, then no route to
host) after the circuit breaker fired, resumed from its checkpoint and finished with 1,357 laws
built and only the ten no-text failures. RIS never returned a 403 or 429.

| Check on the current corpus | Result |
|---|---|
| `scripts/check_site.py --all-versions`, application server | passed: 1,357 laws, list equals detail everywhere, all 24,651 versions open with the listed number of sections, diffs match the index, 10 excluded laws answer 404 `unavailable` |
| Frozen 50-law sample against RIS (`results/audit_final_corpus_2026-12-25.json`) | 49 of 50 laws with every RIS-documented version date (the 2 missing dates of GewO 1973 are dates RIS supplies no text for, flagged); 133 of 133 (law, date) pairs with exactly the same sections and labels; 395 of 395 sampled provisions with matching wording |
| Diffs of the two newest versions per sampled law | 38 of 43 identical to the RIS document-replacement sets; the five differences are the instrument's label mapping (equally labelled documents stored as `§_6_2` etc.) and one case checked by hand (StGB 2026-01-01 to 2026-11-01: RIS replaced § 321 and § 52b with new documents of identical wording, so no text change) |
| `podman build` + container as unprivileged user | passed; `/api/health` reports 1,357 laws, snapshot 2026-12-25 |
| `scripts/check_site.py --all-versions` against the container | passed, 24,651 versions opened |
| Browser on the container, 12 pages at 1366 and 390 px | no page error, no horizontal overflow, no `9000-01-01`, no "aktuell" badge. VStG 1950, which crashed the old frontend, shows its 11 versions; ABGB shows 148, B-VG 195, ASVG 434. Screenshots of ABGB and the mobile list inspected |
| `pytest` (clean venv, `pip install -e ".[dev]"`, excluding `tests/test_data_quality.py`, which needs a corpus on disk) | 344 passed, no failures |
| `ruff check .` | clean |

Second independent review (harvest-session diff): verdict FIX FIRST. Its blocker was real:
documents without an Inkrafttretensdatum were dropped from every version by the new local
in-force computation, so 186 (version, section) pairs were missing in 7 laws while those laws
were marked complete. Verified against RIS with one per-date listing request per affected law
(B-BSG, UG, HSG 1998, SUG, B-KUVG, AWEG 2010, ÖSG): RIS includes the undated documents. Fixed in
`in_force_on` and the 7 laws rebuilt; UG § 32, the reviewer's example, is present in every version
of the affected span again. Also fixed from that review: listings whose distinct ids do not match
the hit count are re-read once and rejected if unstable, the circuit breaker now counts only
request-level failures (header-only laws no longer stop a run), the head commit is recorded at
build time, catalogue entries missing from the harvest report become explicit `not_harvested`
exclusions, same-day corrections are refetched, error bodies are no longer cached, and an empty
RIS listing no longer counts as "complete". After the fixes: `check_site.py --all-versions`
passes on host and container (61,215 sections), the sample audit is unchanged at 395 of 395 and
133 of 133, and 163 pipeline/parser tests pass.

The numbers above differ from the old corpus, as intended: B-VG 195 instead of 183 versions,
ABGB 148 instead of 144, ASVG 434 instead of 220 (the old listing cap had dropped 206 of its
version dates), VStG 1950 with 11 versions instead of a broken repository, StGB 82 versions and
455 sections instead of 81 and 428.

Notable difference to section 3: on the same frozen sample the old corpus matched RIS wording in
350 of 390 provisions and had 99 of 130 exact section sets; the current corpus matches 395 of 395
and 133 of 133.

## 1. State of the public site before the changes

| Check | Result |
|---|---|
| `GET https://git-for-law.at/api/laws` | 1,357 entries, 23,728 versions in total, 14 entries with `versions: 0` and a non-zero section count, newest date in the list `9000-01-01` |
| The 14 entries | exactly the abbreviations of three or more words (AVO Verkehr 2017, BBT AG – Gesetz, seven BFRG, BVwG PauschGebV Vergabe 2018, DVPV BMLV 2023, EKEG (GIRÄG 2003), GeV der VA 2025, W. Sch. G.) |
| Their detail routes | answer with 1 to 7 versions each: the list was wrong, not the repositories |
| Image `~/git-for-law-deploy/git-for-law-latest.tar.gz` (built 2026-05-24 16:06 UTC) | frontend files and index byte-identical to the public site; `server.py` identical to `main` |
| Repositories in that image | 1,356, all with the same head commit as the corpus rebuilt on 2026-05-24; `VStG 1950` has no refs |
| Index in that image | built on 2026-05-23 from an earlier corpus (section counts equal that corpus in 1,356 of 1,357 entries) |
| List against detail, old server code on the hosted repositories | 595 of 1,357 entries differ (versions 97, sections 563, newest date 36) |
| Versions padded by the old reconstruction code | 1,482 of 23,753 versions in 235 laws are served with sections that the stored version does not contain (6,522 section instances) |
| Example against RIS | UniStG on 2008-01-01: RIS has 1 provision in force, the old server shows 98 |
| Sections merged by the old id normalisation | 15 laws; B-VG 2025-09-01: 221 stored, 197 shown |
| Browser (Chromium, 1366 and 390 px) | `VStG 1950` page fails with "Cannot read properties of undefined (reading 'fassung_vom')"; cards cannot be reached with the keyboard; horizontal overflow at 390 px; badge "aktuell" set from the browser's date; `9000-01-01` shown as a date |

SSH access to the server was not available during these checks; the statements about the hosted
image rest on the public responses and on the image archive.

## 2. Sample for the comparison with RIS

`sample.json` was committed before any comparison ran (commit `60cdd08`): the 5 named laws, the
14 affected entries plus VStG 1950, and 30 laws drawn with a fixed seed from the other 1,337.
Sample sizes, selection rules for dates and provisions, and the wording thresholds
(match from 0.99, minor deviation from 0.90) were fixed beforehand. The remaining 1,307 laws are
untouched.

Changes to the instrument after a pilot on three laws (IFG, DSG, AVO Verkehr 2017) and before the
full run, none of them to sample or thresholds:

* RIS leaves the publication date of old documents empty; such documents count as known at the
  snapshot.
* Wording is compared on letters and digits only, and the stored heading is included, because
  RIS prints the heading inside the text block.
* `§ 0` header documents (title, promulgation clause) are excluded: they are not provisions.

After the full run the instrument learned to find a provision by its RIS document number where
the data carry one. The hosted corpus carries none, so its results are unaffected.

Method (`scripts/audit_against_ris.py`): version dates and the documents in force on a date come
from the RIS document listing (Inkrafttretensdatum, Außerkrafttretensdatum); wording comes from
the HTML rendering of the RIS document, parsed independently of the pipeline's XML parser.

## 3. Hosted corpus against RIS

`results/audit_hosted_corpus_2026-05-24.json`. This audits the stored data, not the web output.

| | Named (5) | Affected (15) | Random (30) | All (50) |
|---|---|---|---|---|
| Laws with every RIS version date stored | 3 | 14 | 26 | 43 |
| (law, date) pairs with the same number of sections as RIS | 10 of 14 | 29 of 31 | 72 of 85 | 111 of 130 |
| ... and the same labels | 7 of 14 | 29 of 31 | 63 of 85 | 99 of 130 |
| Provisions with matching wording | 40 of 42 | 66 of 93 | 244 of 255 | 350 of 390 |
| minor deviation / mismatch | 1 / 1 | 5 / 22 | 4 / 7 | 10 / 30 |
| Version pairs with the same set of changed sections | 4 of 5 | 6 of 9 | 24 of 28 | 34 of 42 |

Named laws:

| Law | Versions stored | Missing dates | Sections stored / RIS on checked dates | Wording | Diff of the two newest versions |
|---|---|---|---|---|---|
| ABGB | 144 | 1983-01-01 | 1021/1021, 1377/1379, 1372/1378 | 9 of 9 | 3 changed, same as RIS |
| B-VG | 183 | 11 between 1996-08-01 and 1997-09-01 | 157/157, 157/157, 221/221 | 8 of 9 | see below |
| DSG | 25 | none | 64/64, 64/64, 76/76 | 8 of 9, 1 minor | 3 changed, same as RIS |
| IFG | 2 | none | 20/20, 20/20 | 6 of 6 | 2 changed, same as RIS |
| StGB | 81 | none | 262/262, 419/428, 428/447 | 9 of 9 | 1 changed, same as RIS |

Causes of the deviations, as far as examined:

* 22 of the 30 wording mismatches are in the Bundesfinanzrahmengesetze: the tables with the
  expenditure ceilings are not stored.
* AnmG § 3: closing words after an enumeration are not stored. HDG 1994 § 13, SaatG 1997 § 59,
  PMG § 6 and DSG § 12 lose text as well; the cause was not examined for each.
* StGB, ABGB, FSVG, UStG 1972, StVO 1960, FLAG: several documents with the same label are in
  force together and only one is stored. The three UStG 1972 mismatches come from this.
* B-VG: 73 of 221 articles have placeholder ids; the one wording mismatch (Art. 8a) and the
  differing diff are a consequence. Through the new web API the B-VG of 2025-09-01 has 221
  sections and no placeholder id; the diff 2024-07-19 to 2025-09-01 lists the 8 articles RIS
  replaced plus Art. 127c.
* ABGB 2028-07-01 is no longer a RIS date; RIS now has 2029-01-01, in documents changed after the
  snapshot.
* C-HG § 6: two documents with the same label; the stored one is not the sampled one.

The same audit on the harvest of 14 to 23 May 2026 (the corpus the public index was built from,
and the base of the later larger builds) gives 262 of 395 matching provisions and 76 of 133
pairs with the same labels. That corpus is the weaker of the two.

## 4. Version dates of 252 laws against RIS

`results/ris_date_census_partial_2026-12-25.json`: 221 complete, 20 with older versions missing,
10 without their newest versions, 1 without repository. The 252 laws are the 50 sampled ones and
the first 202 in alphabetical order, so the shares do not describe the whole corpus. The census
was stopped when the RIS terms of use were read (section 8).

## 5. Corrected harvest code on four laws

`results/audit_fixed_pipeline_4_laws_2026-12-25.json`: BFRG 2010 bis 2013, ESchV, C-HG and AnmG
rebuilt with the code on this branch (70 requests at two seconds apart).

| | Hosted corpus | Rebuilt |
|---|---|---|
| (law, date) pairs with the same sections and labels as RIS | 5 of 9 | 9 of 9 |
| Provisions with matching wording | 22 of 27 | 27 of 27 |
| Version pairs with the same changed sections | 1 of 3 | 2 of 3 |

The third pair (C-HG) differs only because the instrument does not yet map the suffix of an
equally labelled document (`§_6_2`) back to its label.

## 6. Release candidate

| Check | Result |
|---|---|
| Regression test for sections without versions (`tests/test_index_regression.py`) | fails on the old builder for every abbreviation of three or more words, passes now |
| `pytest` (system Python 3.13, no `data/laws`) | 318 passed, 7 skipped, 1 failed. The failure (`test_cli_module_main_exists`) also fails on `main`: it starts `python -m git_for_law_austria.diff` and needs the package installed. |
| `ruff check .` | clean (21 findings on `main`) |
| Index built from the hosted corpus | 1,339 laws, 23,483 versions, 58,435 sections; 18 laws excluded with a reason; no entry with zero versions or sections |
| `scripts/check_site.py --all-versions` against the candidate serving that corpus | passed: list equals detail for all 1,339 laws, all 23,483 versions open with the listed number of sections, the diff of the two newest versions has the listed number of changes, the 18 excluded laws answer 404 `unavailable` |
| Browser, real corpus, 1366x850 and 390x844: list, ABGB, B-VG, UniStG, Weingesetz 2009, AVO Verkehr 2017, VStG 1950, ASVG, BFRG 2010 bis 2013, a DSG diff, Impressum, an unknown address | no page error, no horizontal overflow, no "aktuell" badge, no `9000-01-01`; VStG 1950 shows "nicht verfügbar"; screenshots of list, ASVG, DSG diff, Impressum and mobile list and ABGB were looked at |
| Browser tests on the sample corpus (`tests/test_ui.py`, 81 tests) | failed and empty requests, keyboard access, reduced motion, 360 px width, Content-Security-Policy violations |

## 7. Setup, image and review

| Check | Result |
|---|---|
| Clean environment: `python3 -m venv .venv`, `pip install -e ".[dev]"`, `playwright install chromium`, `pytest` (excluding `tests/test_data_quality.py`, which needs the real corpus) | 344 passed, 1 warning, no failures. The `test_cli_module_main_exists` failure above comes from the package not being installed |
| `ruff check .` with the system ruff 0.15.12 and the ruff 0.17.8 of the virtual environment | both clean; the rule set is pinned in `pyproject.toml` |
| `podman build --build-arg SNAPSHOT_DATE=2026-05-15 -t git-for-law:rc .` | succeeded, image 5119b03047fc. The index is built inside the image from the copied repositories |
| Container as the unprivileged user `app`, `podman run -d -p 127.0.0.1:8098:8081 git-for-law:rc` | starts, `/api/health` answers `{"status": "ok", "laws": 1339, "snapshot_date": "2026-05-15"}`; no "dubious ownership" errors from git |
| `scripts/check_site.py --all-versions` against the container | passed, 23,483 versions opened, 7 min 15 s |
| Browser on the container, the same 12 pages at 1366 and 390 px | no page error, no horizontal overflow, no `9000-01-01`; screenshots of ABGB, DSG diff, Impressum and mobile list looked at. Only expected console messages (404 for the two intentionally missing laws) |
| Independent review (an agent that had not written the code) | verdict FIX FIRST: one blocker (bodies lost their first words), 9 should-fix findings. All addressed; regression tests added. The four reviews after that were not re-run as a separate agent pass |

Checks on the container for the review findings: MinStG 1981 Art. II and AHG Art. 2 now start
with their full sentences; the B-VG diff 1975-10-01 to 1976-07-01 no longer reports a removed
placeholder section; the AußHV diff 2004-10-21 to 2005-10-01 compares the right annexes;
IFG § 19 shows "(1) Mit der Vollziehung ..." after its heading.

## 7a. Remaining items from the review that were not changed

* `tests/test_data_quality.py` against the real corpus reports 2 of 1,357 laws as deficient
  (VStG 1950 without repository, EisbBBV with three five-character bodies) and 256 tests as
  skipped. With `data/laws` present, `pytest -m "not ui"` gives 3 failures, of which one is the
  CLI-import failure above. These tests check the corpus, not the code, and they run only when a
  corpus is present.
* `src/git_for_law_austria/diff.py` (the command-line diff) reads the repositories on its own and
  can therefore pair placeholder sections differently from the web API.
* The pipeline can number two equally labelled documents differently after one of them is
  repealed. `corpus.compare` pairs them by text, so the site diff stays correct; the stored ids
  change nevertheless.
* `RisClient` throttles within one process only. Two scripts run side by side would open two
  connections to RIS.
* The old `qa_checker.py` and `verify_all_laws.py` read law repositories directly and were not
  rewritten; `match_law_index.py` and `disambiguate_and_finalize.py` were only lint-cleaned.

## 8. Requests to RIS

About 1,050 requests were sent to RIS on 2026-12-25 between 02:30 and 03:40 (a public holiday,
night): 956 for the audit and the census, about 90 for fixtures and the four rebuilt laws. The
first 956 were sent at up to 4 requests per second, before the terms of use on
https://www.ris.bka.gv.at/UI/Ogd.aspx had been read (at most 0.5 requests per second, announcement
by e-mail for more than single retrievals). The census was stopped at that point. All scripts now
wait two seconds between requests. No announcement was sent.

## 9. Not verified

* Wording, section counts and diffs outside the sample of 50 laws. The 395-of-395 figure is a
  sample result, not a proof for the other 1,307 laws, whose version dates are nevertheless all
  present because each law's complete RIS listing was read.
* Whether days on which provisions only cease to be in force matter for a reader of a given law.
* The meaning of `9000-01-01` against official RIS documentation.
* Offline whole-corpus check on 2026-12-26 (`scripts/check_corpus.py`,
  `results/corpus_check_2026-12-26.json`): all 1,357 laws and all 24,651 versions, no RIS
  traffic. Every version's section count matches the cached RIS listing; the 47 differences are
  documents without provision text (annotations and stubs, for example "ARTIKEL II (Anm.: ...)"
  in NSchG and "Anlage 1 bleibt frei" in EisbBBV), classified rather than counted as gaps. Zero
  empty bodies, zero placeholder ids, zero unsupported version dates. All 3,097,748 section
  instances were compared with an independent re-read of their cached XML (no use of the
  pipeline's parser): zero substantial wording deviations. This check found and fixed a real
  defect first: RIS puts some provision text in `<abstand>`, which the parser ignored (AnfO § 3
  lost its third list item). 870 laws containing such documents were rebuilt. Remaining minor
  deviations are repeated labels only. The 32 missing dates are the disclosed no-text dates.
* Table rendering follow-up on 2026-12-26: RIS marks grouped table headers with colspan/rowspan,
  which the parser had discarded, so tables read as pipe-joined lines. The parser now stores cells
  with their spans, the sections endpoint returns the structured `blocks`, and the frontend renders
  real HTML tables. The 247 laws containing tables were rebuilt from the cache, all tests pass
  (including table rendering in the browser), `check_site.py --all-versions` passed again locally
  and publicly after the redeploy, and the BFRG 2026-2029 table was inspected on the live site.
* Deployment was carried out on 2026-12-26 with the user's approval: image `b40cb0b03694`
  (`git-for-law:latest`, rollback tag `git-for-law:previous-2026-05-24` kept on the server),
  uploaded to `root@157.173.123.228` and started with the previous settings (`--network host`,
  `--restart unless-stopped`). `check_site.py --base https://git-for-law.at --all-versions`
  passed against the public site (24,651 versions opened), and the browser probe on the live
  site at 1366 and 390 px showed no page errors, no overflow, no `9000-01-01`; the served
  JavaScript is the unobfuscated ES modules. The old container was replaced, the old image and
  its tarball remain on the server for rollback. What remains unverified is anything beyond
  these checks, including how the site behaves under real user load.
* Documents RIS corrected after the harvest finished on 2026-12-25 are not covered. The build
  rule handles corrections up to the listing date of each law.
* Other browsers than Chromium; screen readers.
* The larger corpora (`deploy_merged`, `git-for-law-complete`). Their repositories for these
  1,357 laws have the head commits of the harvest of 14 to 23 May.
* `tests/test_data_quality.py` against the new corpus was not rerun; those tests encode the old
  corpus's expectations (for example VStG 1950 having no repository, which is now repaired).
* The second review was not itself re-run after its fixes; its other notes (a possible but
  unobserved loss when RIS pagination is unstable, per-process-only throttling) remain open.
