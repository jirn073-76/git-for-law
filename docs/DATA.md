# Data: source, snapshot, quality, exclusions

## Source and licence

The texts come from the application "Bundesrecht konsolidiert" of the RIS
(Rechtsinformationssystem des Bundes), published by the Bundeskanzleramt der Republik
Österreich. They are retrieved through the RIS OGD API v2.6 and the NOR-XML documents it links.

* Licence: Creative Commons Namensnennung 4.0 International (CC BY 4.0), stated on
  https://www.ris.bka.gv.at/UI/Ogd.aspx ("Zugang und Lizenzbedingungen").
* Attribution used on the site: "Datenquelle: RIS – Rechtsinformationssystem des Bundes,
  Bundeskanzleramt, CC BY 4.0".
* Changes made: texts are extracted from the RIS documents by a parser, split into sections and
  stored as one git commit per version date.
* Legal status, from the same page and https://www.ris.bka.gv.at/UI/Impressum.aspx: consolidated
  versions are not authentic; only the wording in the authentic applications (for example
  "Bundesgesetzblatt authentisch") is binding; no warranty for correctness, currency or
  completeness.

## Which corpus the site serves

One repository per law in `data/laws/<abbreviation>/`, one commit per version date, the full
wording of that version in `fassung.json`. `data/laws/` is not part of this repository.

Scope: the 1,367 federal instruments in `data/gsn_to_abbrev.json` (those with an official RIS
abbreviation). A subset of federal law, not all of it. 1,357 were built; the other 10 have no
provision text in RIS (only a `§ 0` header document) and are excluded with that reason.

## Harvest of 2026-12-25

Built with `scripts/nor_batch_pipeline.py` in this repository, sequentially, two seconds between
requests, in about seven hours over two runs on 2026-12-25. For each law the complete RIS document
listing was read (every page), so every version date RIS documents is present; the listing is
cached per day (`meta_<gsn>_<date>.json`).

Documents came from two places, and the cache keeps both:

* `data/nor_cache`, seeded with 170,117 NOR XML documents from the earlier local experiment
  `~/git-for-law-xml-experiment/nor_cache` (May 2026). All 170,117 files were validated as
  well-formed RIS documents before reuse; 19 of 20 spot-checked against live RIS were equivalent.
* Documents not in that cache were downloaded during the harvest and written into the same
  directory, so `data/nor_cache` is a complete, reusable XML cache for the whole corpus.

Documents RIS corrected after they were cached are fetched again: the build compares the RIS
field `Geaendert` with the cache file's modification date (`_drop_stale_document`). The harvest
report is `data/harvest_report.json`.

Earlier corpora, kept for comparison only: `data/laws-may2026` (the corpus the public site served
before this harvest), and the 14 to 23 May 2026 harvest behind the old index.

## Version semantics

* A version exists for every date on which at least one provision of the law enters into force
  (RIS field Inkrafttretensdatum). A day on which a provision only ceases to be in force creates
  no version; the change appears in the next version. In the verification sample 73 such days
  occur in 30 of 50 laws.
* `9000-01-01` is the value RIS carries as Inkrafttretensdatum for provisions whose entry into
  force has no date yet. The site shows "Inkrafttreten offen". This reading follows the project's
  own datasheet; no official RIS document describing the placeholder was found.
* Versions dated after the snapshot are labelled "künftig".
* The data do not say whether a law is still in force. The newest version dated on or before the
  snapshot is labelled "Stand <date>", meaning "newest version in the data set", nothing more.
* The line under a version date is the RIS field Kundmachungsorgan of one provision that entered
  into force that day. It is not necessarily the act that caused all changes of that version.

## Exclusions and completeness flags

`scripts/build_index.py` leaves a law out of the index, and records it in `manifest.json` under
`excluded`, when

* its directory holds no readable repository or no version (`no_repository`, `no_versions`,
  `unreadable_version`), or
* `data/known_issues.json` excludes it: `truncated` (the newest documented version is missing),
  `harvest_failed`, or `no_provision_text` (RIS has only a header document for it).

For the current corpus `data/known_issues.json` is generated from the harvest report
(`scripts/make_known_issues.py --harvest-report data/harvest_report.json`). Result: 1,357 laws
in the index, 10 excluded for lack of provision text, 26 flagged incomplete with the dates for
which RIS supplies no text, 1,331 with every documented version present, none unchecked.

A law with older versions missing stays in the index with `completeness: incomplete` and the
missing dates. The site shows them on the law's page. `known_issues.json` records the head commit
of each law it judges; the index builder ignores an entry once that repository has changed and
refuses a file made for another snapshot date.

## Remaining limitations of the current corpus

* 26 laws have version dates for which RIS returns no provision text (for example GewO 1973
  1994-07-01 and 1996-02-01). They are flagged on the law's page with those dates.
* Roman and Arabic article numbers can differ from the RIS label in older cached documents; the
  harvest derives labels from the RIS `ArtikelParagraphAnlage` field.
* Whether a law is still in force is not in the data.
* A version exists only for days on which a provision enters into force. A day on which a
  provision only ceases to be in force creates no version (74 such days in 31 of the 50 sampled
  laws).
* The line under a version date is the RIS field Kundmachungsorgan of one provision that entered
  into force that day, not necessarily the act behind all changes of that version.

Defects measured on the corpus served before this harvest (missing tables, missing closing words
after lists, collapsed equally-labelled documents, placeholder labels, capped listings) were
defects of the old harvest code, not of RIS, and are fixed in the current pipeline. The audit
figures for the current corpus are in `verification/README.md`.

## Offline quality check

`scripts/check_corpus.py` validates the whole corpus without contacting RIS: repository
integrity, version dates and section counts against the cached listings, and every stored
section against an independent re-read of its cached XML. The 2026-12-26 run covered all
3,097,748 section instances and found no substantial deviations. See
`verification/results/corpus_check_2026-12-26.json`.

## Rebuilding the corpus from RIS

Read https://www.ris.bka.gv.at/UI/Ogd.aspx first. RIS requires:

* at most 0.5 requests per second, no parallel connections;
* requests only between 20:00 and 05:00 Vienna time, on weekends or on public holidays;
* an e-mail to ris.it@bka.gv.at before any use beyond single retrievals, subject
  "Ankündigung eines geplanten Massendownloads (OGD):", with purpose, applications and the
  User-Agent.

The pipeline enforces rate and hours and asks for confirmation of the announcement:

```bash
rm -rf data/nor_cache                 # cached RIS responses never expire
python scripts/nor_batch_pipeline.py --only IFG          # one law
python scripts/nor_batch_pipeline.py --announced         # all laws in data/gsn_to_abbrev.json
python scripts/build_index.py --snapshot <first night of the harvest>
```

A law is written only if every version date was fetched; failures are listed in
`data/harvest_report.json` and the run can be repeated. A run stops when the permitted hours end
and continues with the same command.

Duration: a full harvest needs one listing per law (plus pagination) and one request per document
that is not already cached or that RIS corrected since. The 2026-12-25 harvest with the seeded
cache took about seven hours. Without a cache, expect one to two orders of magnitude more
requests and plan accordingly. A run stops when the permitted hours end unless
`--allow-office-hours` is given, and after ten consecutive failed laws (circuit breaker); both
are resumable with the same command.
