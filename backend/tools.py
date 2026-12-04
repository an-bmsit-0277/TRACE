"""Read-only telemetry investigation tools for TRACE with pre-aggregation secret redaction."""

from __future__ import annotations

import math
import os
import re
import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
_DEFAULT_DB_PATH = (
    Path("/tmp/telemetry.db")
    if os.getenv("VERCEL")
    else (BASE_DIR / "../shared/telemetry.db").resolve()
)
DB_PATH = Path(os.getenv("TRACE_DB_PATH", str(_DEFAULT_DB_PATH))).resolve()

REDACTED_TOKEN = "[REDACTED_SECRET]"
MAX_LOG_RESULTS = 8
MAX_CHANGE_RESULTS = 10
SLOW_SPAN_THRESHOLD_MS = 200.0
MISSING_METRIC_NAME = "worker_queue_wait_ms"

# Ordered so key=value and Bearer forms consume the entire credential token cleanly.
_SECRET_PATTERNS = re.compile(
    r"(?:"
    r"api_key=[a-zA-Z0-9_-]+"
    r"|password=[^\s]+"
    r"|Bearer [a-zA-Z0-9._-]+"
    r"|sk_live_[a-zA-Z0-9]+"
    r"|sk_test_[a-zA-Z0-9]+"
    r")"
)


def redact_secrets(text: str) -> str:
    """Mask secret patterns in text with [REDACTED_SECRET]."""
    if not text:
        return text
    return _SECRET_PATTERNS.sub(REDACTED_TOKEN, text)


def _get_readonly_connection(db_path: Path | None = None) -> sqlite3.Connection:
    """Open a strictly read-only SQLite connection in URI mode."""
    target = (db_path or DB_PATH).resolve()
    uri = f"{target.as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _redact_row(row: sqlite3.Row) -> dict[str, Any]:
    """Redact every string column in a SQLite row immediately upon fetch."""
    redacted: dict[str, Any] = {}
    for key in row.keys():
        val = row[key]
        redacted[key] = redact_secrets(val) if isinstance(val, str) else val
    return redacted


def _fetch_redacted_rows(
    query: str,
    params: tuple[Any, ...] = (),
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """
    Low-level SQLite row fetcher.

    CRITICAL SECURITY INVARIANT: Every string column in every fetched row is
    passed through redact_secrets() immediately when read from SQLite, strictly
    before any aggregation, grouping, summary generation, or prompt construction.
    """
    conn = _get_readonly_connection(db_path)
    try:
        cursor = conn.execute(query, params)
        raw_rows = cursor.fetchall()
        return [_redact_row(row) for row in raw_rows]
    finally:
        conn.close()


def _percentile(values: list[float], pct: float) -> float:
    """Compute a linear-interpolated percentile from a non-empty list of floats."""
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = (pct / 100.0) * (len(ordered) - 1)
    lower_idx = math.floor(pos)
    upper_idx = math.ceil(pos)
    if lower_idx == upper_idx:
        return ordered[lower_idx]
    weight = pos - lower_idx
    return ordered[lower_idx] + weight * (ordered[upper_idx] - ordered[lower_idx])


def list_available_metrics(missing_metric_mode: bool = False) -> dict[str, Any]:
    """List all distinct (service, metric_name) pairs available in the telemetry database.

    Use this tool first to discover domain-specific metrics beyond basic CPU and memory.

    Args:
        missing_metric_mode: When True, omits worker_queue_wait_ms to simulate an
            uninstrumented observability gap.

    Returns:
        A dictionary containing sorted metric pairs, distinct service names, and count.
    """
    rows = _fetch_redacted_rows(
        "SELECT DISTINCT service, metric_name FROM metrics ORDER BY service ASC, metric_name ASC"
    )

    metrics: list[dict[str, str]] = []
    services: set[str] = set()
    for row in rows:
        service = row["service"]
        metric_name = row["metric_name"]
        if missing_metric_mode and metric_name == MISSING_METRIC_NAME:
            continue
        metrics.append({"service": service, "metric_name": metric_name})
        services.add(service)

    return {
        "metrics": metrics,
        "services": sorted(services),
        "count": len(metrics),
        "missing_metric_mode": missing_metric_mode,
    }


def query_metric(service: str, metric_name: str) -> dict[str, Any]:
    """Query aggregated baseline vs. incident statistics for a single service metric.

    Never returns raw time-series rows; computes bounded summary statistics only.

    Args:
        service: Exact microservice name (e.g., 'order-service', 'api-gateway').
        metric_name: Exact metric name discovered via list_available_metrics.

    Returns:
        Aggregated baseline_avg, incident_avg, incident_p99, and delta_pct for the metric.
    """
    rows = _fetch_redacted_rows(
        """
        SELECT value, window_type
        FROM metrics
        WHERE service = ? AND metric_name = ? AND window_type IN ('baseline', 'incident')
        """,
        (service, metric_name),
    )

    baseline_vals = [float(r["value"]) for r in rows if r["window_type"] == "baseline"]
    incident_vals = [float(r["value"]) for r in rows if r["window_type"] == "incident"]

    if not baseline_vals and not incident_vals:
        return {
            "service": service,
            "metric_name": metric_name,
            "found": False,
            "error": f"No telemetry data found for ({service}, {metric_name}).",
        }

    baseline_avg = round(sum(baseline_vals) / len(baseline_vals), 2) if baseline_vals else 0.0
    incident_avg = round(sum(incident_vals) / len(incident_vals), 2) if incident_vals else 0.0
    incident_p99 = round(_percentile(incident_vals, 99.0), 2) if incident_vals else 0.0

    note: str | None = None
    if baseline_avg > 0:
        delta_pct = round(((incident_avg - baseline_avg) / baseline_avg) * 100.0, 2)
    elif incident_avg > 0:
        # Avoid non-JSON Infinity when baseline is 0.0 (e.g., http_504_rate 0 -> 42.5).
        delta_pct = round(incident_avg * 100.0, 2)
        note = "Baseline average was 0.0; delta_pct reflects absolute spike scaled from zero."
    else:
        delta_pct = 0.0

    result: dict[str, Any] = {
        "service": service,
        "metric_name": metric_name,
        "found": True,
        "baseline_avg": baseline_avg,
        "incident_avg": incident_avg,
        "incident_p99": incident_p99,
        "delta_pct": delta_pct,
        "sample_counts": {
            "baseline": len(baseline_vals),
            "incident": len(incident_vals),
        },
    }
    if note:
        result["note"] = note
    return result


def search_logs(service: str, level: str = "ERROR") -> list[dict[str, Any]]:
    """Search bounded, pre-redacted log entries for a service and severity level.

    Args:
        service: Exact microservice name (e.g., 'order-service', 'payment-service').
        level: Log severity filter such as 'ERROR', 'WARN', 'DEBUG', 'INFO', or 'ALL'.
            Defaults to 'ERROR'.

    Returns:
        Up to 8 already-redacted log dicts containing id, timestamp, trace_id, message,
        level, and window_type, prioritizing the active incident window.
    """
    normalized_level = (level or "ERROR").strip().upper()

    if normalized_level == "ALL":
        rows = _fetch_redacted_rows(
            """
            SELECT id, timestamp, service, level, trace_id, message, window_type
            FROM logs
            WHERE service = ? AND window_type != 'recovered'
            ORDER BY
                CASE window_type WHEN 'incident' THEN 0 WHEN 'baseline' THEN 1 ELSE 2 END,
                timestamp DESC,
                id DESC
            LIMIT ?
            """,
            (service, MAX_LOG_RESULTS),
        )
    else:
        rows = _fetch_redacted_rows(
            """
            SELECT id, timestamp, service, level, trace_id, message, window_type
            FROM logs
            WHERE service = ? AND UPPER(level) = ? AND window_type != 'recovered'
            ORDER BY
                CASE window_type WHEN 'incident' THEN 0 WHEN 'baseline' THEN 1 ELSE 2 END,
                timestamp DESC,
                id DESC
            LIMIT ?
            """,
            (service, normalized_level, MAX_LOG_RESULTS),
        )

    return [
        {
            "id": row["id"],
            "timestamp": row["timestamp"],
            "service": row["service"],
            "level": row["level"],
            "trace_id": row["trace_id"],
            "message": row["message"],
            "window_type": row["window_type"],
        }
        for row in rows[:MAX_LOG_RESULTS]
    ]


def get_traces_and_changes(service: str) -> dict[str, Any]:
    """Return aggregated incident trace spans for a service plus recent change events.

    Aggregates slow or failed spans (parent_service -> child_service) after pre-aggregation
    secret redaction, and returns already-redacted rows from the changes table.

    Args:
        service: Exact microservice name to inspect as parent or child in traces and changes.

    Returns:
        A dictionary containing aggregated slow_or_failed_spans, healthy_spans,
        and recent changes from the changes table.
    """
    # Fetch raw rows via _fetch_redacted_rows() so every string column (including
    # error_msg, description, and diff) is redacted strictly BEFORE any grouping.
    trace_rows = _fetch_redacted_rows(
        """
        SELECT trace_id, parent_service, child_service, duration_ms, status, error_msg, window_type
        FROM traces
        WHERE (parent_service = ? OR child_service = ?) AND window_type = 'incident'
        """,
        (service, service),
    )

    change_rows = _fetch_redacted_rows(
        """
        SELECT id, timestamp, service, change_type, description, diff
        FROM changes
        ORDER BY timestamp DESC, id DESC
        LIMIT ?
        """,
        (MAX_CHANGE_RESULTS,),
    )

    grouped: dict[tuple[str, str, str, str | None], list[dict[str, Any]]] = defaultdict(list)
    for row in trace_rows:
        key = (
            row["parent_service"],
            row["child_service"],
            row["status"],
            row["error_msg"],
        )
        grouped[key].append(row)

    slow_or_failed_spans: list[dict[str, Any]] = []
    healthy_spans: list[dict[str, Any]] = []

    for (parent_svc, child_svc, status, error_msg), group in grouped.items():
        durations = [float(r["duration_ms"]) for r in group]
        avg_duration = round(sum(durations) / len(durations), 2)
        max_duration = round(max(durations), 2)
        sample_trace_id = group[0]["trace_id"]

        entry = {
            "edge": f"{parent_svc} -> {child_svc}",
            "parent_service": parent_svc,
            "child_service": child_svc,
            "avg_duration_ms": avg_duration,
            "max_duration_ms": max_duration,
            "span_count": len(group),
            "status": status,
            "sample_trace_id": sample_trace_id,
            "error_msg": error_msg,
        }

        is_failed = str(status).upper() != "OK"
        is_slow = avg_duration >= SLOW_SPAN_THRESHOLD_MS
        if is_failed or is_slow:
            slow_or_failed_spans.append(entry)
        else:
            healthy_spans.append(entry)

    slow_or_failed_spans.sort(
        key=lambda s: (s["status"] == "OK", -s["avg_duration_ms"], s["edge"])
    )
    healthy_spans.sort(key=lambda s: (-s["avg_duration_ms"], s["edge"]))

    # Prioritize changes on the queried service while keeping all recent changes visible.
    ordered_changes = sorted(
        change_rows,
        key=lambda c: (c["service"] != service, c["timestamp"]),
    )

    return {
        "service": service,
        "slow_or_failed_spans": slow_or_failed_spans,
        "healthy_spans": healthy_spans,
        "changes": ordered_changes,
    }
