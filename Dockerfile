# Git for Law Austria: web application with the corpus baked in.
#
# The build context must contain the law repositories in data/laws/ (see docs/DEPLOYMENT.md).
# The index is built inside the image from exactly those repositories, and the server
# checks at start that index and repositories belong together.
#
#   docker build --build-arg SNAPSHOT_DATE=2026-05-15 -t git-for-law:latest .

FROM python:3.13-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 app

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY src/ src/
RUN pip install --no-cache-dir ".[web]"

# The corpus first: it is large and changes least often.
COPY --chown=app:app data/laws/ data/laws/
COPY --chown=app:app data/gsn_to_abbrev.json data/law_catalog_merged.json data/synthetic_abbrevs.json data/known_issues.json data/
COPY --chown=app:app bff/ bff/
COPY --chown=app:app frontend/ frontend/
COPY --chown=app:app scripts/build_index.py scripts/build_index.py

USER app

ARG SNAPSHOT_DATE
RUN test -n "$SNAPSHOT_DATE" || { echo "pass --build-arg SNAPSHOT_DATE=YYYY-MM-DD (harvest date of data/laws)"; exit 1; } \
    && python scripts/build_index.py --snapshot "$SNAPSHOT_DATE"

EXPOSE 8081
HEALTHCHECK --interval=60s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8081/api/health', timeout=4)"

CMD ["python", "-m", "uvicorn", "bff.server:create_app", "--factory", "--host", "0.0.0.0", "--port", "8081"]
