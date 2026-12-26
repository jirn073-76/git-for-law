# Publishing a new Zenodo version

`scripts/build_zenodo_release.py --out <dir>` stages a new version of
https://doi.org/10.5281/zenodo.21855630 in the format of the 1.0.0 record:

- `austrian-federal-law-git-corpus-complete.tar.gz` - the repositories under `data/laws/`
- `versions_fulltext.jsonl.gz` - raw full text, one JSON record per version (with body_blocks)
- `versions_fulltext_clean.jsonl.gz` - the same records normalised for analysis, without body_blocks
- `austrian-federal-law-deposit.tar.gz` - documentation, DATASHEET.md, versions.csv and
  instruments.csv, RIS metadata, the coverage audit, the reconstruction and verification scripts,
  and checksums.txt

`zenodo_metadata.json` is written next to them for the upload; it is not part of the record.

Nothing is uploaded by the script. Publishing needs your own Zenodo account and token.

## Web interface (simplest)

1. Open the record and choose "New version".
2. Replace the description and version with the values from `zenodo_metadata.json`
   (title 2.0.0, CC BY 4.0, related identifier isNewVersionOf the 1.0.0 DOI).
3. Upload exactly these four files: the corpus tarball, `versions_fulltext.jsonl.gz`,
   `versions_fulltext_clean.jsonl.gz` and `austrian-federal-law-deposit.tar.gz`.
   `zenodo_metadata.json` is not part of the record.
   Zenodo's file limit is 50 GB per file; the corpus tarball is about 2.2 GB.
4. Check the deposit's `checksums.txt` after the upload.
5. Publish when you are satisfied. Do not publish before the record reads the way you want it.

## API (optional)

```bash
export ZENODO_TOKEN=...            # your personal access token, never commit it
RECORD=21855630                    # the concept record of version 1.0.0
# 1. create a new version draft
curl -s -H "Authorization: Bearer $ZENODO_TOKEN" -X POST \
  "https://zenodo.org/api/records/$RECORD/versions" | jq '.id'
# 2. PUT the metadata from zenodo_metadata.json to /api/records/<new id>
# 3. upload each file into the draft's bucket (links.bucket) with PUT <bucket>/<filename>
# 4. verify sizes and checksums, then POST /api/records/<new id>/actions/publish
```

Notes:

- The new version is the repaired official-abbreviation subset (1,357 instruments), not a
  superset of the 1.0.0 corpus (15,209 instruments). The description says so explicitly; do not
  present it as a larger or complete corpus.
- Data are CC BY 4.0 with the RIS attribution; the code in `code/` is AGPL-3.0.
- If you also want to replace the larger 15,209-instrument corpus, that needs a separate harvest
  of those instruments first; only the 1,357 official-abbreviation laws were rebuilt.
