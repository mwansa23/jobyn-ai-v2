# Zambia Vacancy Collector

A standalone Python package that collects Zambia-relevant vacancies from
approved sources, normalizes them, and submits them to the Jobyn backend's
authenticated collector endpoint. It never imports backend code and never
touches the database directly: it speaks HTTP only.

Collected vacancies arrive with `pending` moderation status and **await
administrator approval** before they are visible on the public site.

## Structure

```text
collector/
    config.py        # env-driven config + validation
    models.py        # CollectedVacancy — mirrors the Stage-3 CollectorJobIn contract
    client.py        # polite shared HTTP client + ingest submission (batches <= 200)
    normalize.py     # source payload -> CollectedVacancy (Zambia gate + truncation)
    main.py          # entrypoint: run sources, normalize, submit, summaries
    sources/
        base.py      # source protocol
        reliefweb.py # ReliefWeb Jobs API (official API, country.name=Zambia filter)
        un_careers.py# UN Careers official RSS feed (Zambia duty-station gate)
    tests/           # pytest, fully mocked HTTP (no network)
```

## Sources

- **ReliefWeb** (`reliefweb`): official UN OCHA Jobs API
  (`https://api.reliefweb.int/v1/jobs`, no key, 1000 req/day). The query
  filters `country.name = Zambia`, `status = published`, created within the
  last 7 days, sorted `date.created:desc`, capped at 200 records/run (2
  pages of 100). Normalization re-verifies Zambia on every record.
- **UN Careers** (`un_careers`): the official UN Careers RSS feed
  (`https://careers.un.org/lbw/home.aspx?viewtype=rss&lang=en-US`) — the
  same permitted structured interface the backend connector uses. The feed
  is global, so items are kept only when their title/description/duty
  station indicates Zambia (Lusaka or another Zambian duty station);
  everything else is dropped.

## Run locally

Requires Python 3.12. Environment variables:

| Variable | Required | Purpose |
|---|---|---|
| `INGEST_ENDPOINT` | yes | Backend deployment origin, e.g. `https://<your-deployment>.vercel.app` (the full `/api/v1/collector/jobs` path is also accepted) |
| `COLLECTOR_API_KEY` | yes | Value of the backend `X-Collector-Key` header |
| `RELIEFWEB_ENABLED` | no | `true` (default) / `false` |
| `UN_CAREERS_ENABLED` | no | `true` (default) / `false` |
| `SOURCES` | no | Comma-separated subset, e.g. `reliefweb` |
| `HTTP_TIMEOUT` / `HTTP_MAX_RETRIES` / `MAX_BATCH` | no | Defaults: 30s / 3 / 200 |

```powershell
python -m pip install -r collector/requirements.txt
$env:INGEST_ENDPOINT = "https://<deployment>"
$env:COLLECTOR_API_KEY = "<key>"
python collector/main.py
```

Exit codes: `0` full or partial success, `1` only when nothing was
submitted *and* a hard error occurred (auth failure or all sources
failed), `2` configuration error.

## Tests

```powershell
python -m pytest collector/tests -q
```

All HTTP is mocked (`httpx.MockTransport`); no network calls, no real
key (tests use synthetic values like `test-collector-key-0000`).

## GitHub Actions workflow

`.github/workflows/collect-vacancies.yml` runs daily at 04:00 UTC
(06:00 CAT) and on manual dispatch, installs `collector/requirements.txt`
on Python 3.12, and runs `python collector/main.py`.

Required repository **secrets** (names only — configure values in the
GitHub UI, never commit them):

- `INGEST_ENDPOINT`
- `COLLECTOR_API_KEY`

The workflow appends a run summary (per-source fetched/kept/dropped
counts and ingest totals) to the GitHub step summary. The
`X-Collector-Key` value is never printed.
