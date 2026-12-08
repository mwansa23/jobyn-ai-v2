"""Entrypoint for the Zambia vacancy collector run.

Orchestration:
1. Load and validate configuration (env-driven).
2. Run every enabled source with per-source isolation (one failing
   source is logged and the run continues).
3. Normalize raw records (Zambia verification + field truncation).
4. Chunk into batches of <= 200 and submit sequentially.
5. Print structured per-source + submit summaries (counts only).
6. Append a markdown summary to $GITHUB_STEP_SUMMARY when set.

Exit codes:
- 0 on full or partial success (failures are reported in the output).
- 1 only when nothing was submitted AND a hard error occurred
  (auth failure or every enabled source failed).
- 2 on configuration errors.

Secrets (COLLECTOR_API_KEY, the X-Collector-Key header) are never
printed.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

# Allow "python collector/main.py" from the repo root (as the GitHub
# Actions workflow runs it) without requiring an install.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from collector.client import (
    CollectorAuthError,
    CollectorHTTPError,
    IngestClient,
    build_http_client,
)
from collector.config import ConfigError, load_config
from collector.models import CollectedVacancy
from collector.normalize import NORMALIZERS
from collector.sources import build_sources

EXIT_OK = 0
EXIT_HARD_FAILURE = 1
EXIT_CONFIG_ERROR = 2


def _run() -> int:
    try:
        config = load_config()
    except ConfigError as exc:
        print(f"[collector] CONFIG ERROR: {exc}", file=sys.stderr)
        return EXIT_CONFIG_ERROR

    enabled = config.enabled_source_names()
    print(f"[collector] run start — enabled sources: {', '.join(enabled)}")

    source_results: dict[str, dict[str, int]] = {}
    normalized: list[CollectedVacancy] = []
    source_failures: list[str] = []

    with build_http_client(config) as client:
        for source in build_sources():
            if not source.is_enabled(config):
                continue
            try:
                raw = source.fetch(client, config)
            except Exception as exc:
                source_failures.append(source.name)
                print(
                    f"[collector] source {source.name} FAILED: "
                    f"{type(exc).__name__}: {exc}",
                    file=sys.stderr,
                )
                source_results[source.name] = {
                    "fetched": 0,
                    "kept": 0,
                    "dropped": 0,
                }
                continue

            normalizer = NORMALIZERS[source.name]
            kept = 0
            for record in raw:
                vacancy = normalizer(record)
                if vacancy is None:
                    continue
                normalized.append(vacancy)
                kept += 1
            source_results[source.name] = {
                "fetched": len(raw),
                "kept": kept,
                "dropped": len(raw) - kept,
            }
            print(
                f"[collector] source {source.name}: fetched={len(raw)} "
                f"kept={kept} dropped_after_zambia_check={len(raw) - kept}"
            )

    if not normalized:
        print("[collector] no normalized vacancies to submit")
        if source_failures and len(source_failures) == len(enabled):
            _write_step_summary(config, source_results, None, all_failed=True)
            print(
                "[collector] HARD FAILURE: every enabled source failed",
                file=sys.stderr,
            )
            return EXIT_HARD_FAILURE
        _write_step_summary(config, source_results, None, all_failed=False)
        return EXIT_OK

    try:
        with build_http_client(config) as client:
            ingest = IngestClient(config, client)
            summaries = ingest.submit(normalized)
    except CollectorAuthError as exc:
        _write_step_summary(config, source_results, None, all_failed=True)
        print(f"[collector] HARD FAILURE (auth): {exc}", file=sys.stderr)
        return EXIT_HARD_FAILURE
    except CollectorHTTPError as exc:
        _write_step_summary(config, source_results, None, all_failed=True)
        print(f"[collector] HARD FAILURE (submit): {exc}", file=sys.stderr)
        return EXIT_HARD_FAILURE

    totals = _aggregate(summaries)
    for i, summary in enumerate(summaries, start=1):
        print(
            f"[collector] submit batch {i}/{len(summaries)}: "
            + _format_summary(summary)
        )
    print(
        f"[collector] submit TOTAL: batches={len(summaries)} "
        f"records={len(normalized)} " + _format_summary(totals)
    )
    if source_failures:
        print(
            f"[collector] partial: failed sources: {', '.join(source_failures)}",
            file=sys.stderr,
        )
    _write_step_summary(config, source_results, totals, all_failed=False)
    return EXIT_OK


def _format_summary(summary: dict[str, Any]) -> str:
    keys = ("received", "created", "updated", "rejected")
    return " ".join(f"{k}={summary.get(k, 0)}" for k in keys)


def _aggregate(summaries: list[dict[str, Any]]) -> dict[str, int]:
    totals = {"received": 0, "created": 0, "updated": 0, "rejected": 0}
    for summary in summaries:
        for key in totals:
            totals[key] += int(summary.get(key, 0) or 0)
    return totals


def _write_step_summary(
    config: Any,
    source_results: dict[str, dict[str, int]],
    totals: dict[str, Any] | None,
    *,
    all_failed: bool,
) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    lines = ["## Zambia Vacancy Collector", ""]
    if source_results:
        lines += ["| Source | Fetched | Kept | Dropped |", "|---|---|---|---|"]
        for name, r in source_results.items():
            lines.append(
                f"| {name} | {r['fetched']} | {r['kept']} | {r['dropped']} |"
            )
        lines.append("")
    if totals is not None:
        lines += [
            "### Ingest summary",
            "",
            f"- Batches submitted, each <= {config.max_batch} records",
            f"- received={totals['received']} created={totals['created']} "
            f"updated={totals['updated']} rejected={totals['rejected']}",
            "",
            "Collected vacancies are created with `pending` moderation "
            "status and await administrator approval before publication.",
            "",
        ]
    elif all_failed:
        lines += ["**Run failed**: no records were submitted.", ""]
    else:
        lines += [
            "No new Zambia vacancies found in this window; nothing submitted.",
            "",
        ]
    with open(path, "a", encoding="utf-8") as handle:
        handle.write("\n".join(lines))


def main() -> int:
    exit_code = _run()
    print(f"[collector] run end — exit {exit_code}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
