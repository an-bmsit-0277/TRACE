from __future__ import annotations

import json
import os
import random
import sqlite3
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

BASE_DIR = Path(__file__).resolve().parent
SCENARIOS_PATH = BASE_DIR / "scenarios.json"
_DEFAULT_DB_PATH = (
    Path("/tmp/telemetry.db")
    if os.getenv("VERCEL")
    else (BASE_DIR / "../shared/telemetry.db").resolve()
)
DB_PATH = Path(os.getenv("TRACE_DB_PATH", str(_DEFAULT_DB_PATH))).resolve()

DEFAULT_SCENARIO_ID = "queue_bottleneck"
BASELINE_ROW_COUNT = 20
INCIDENT_ROW_COUNT = 20
RECOVERED_ROW_COUNT = 15

SCENARIO_VERIFICATION_METRICS: dict[str, list[tuple[str, str, str]]] = {
    "queue_bottleneck": [
        ("order-service", "worker_queue_wait_ms", "ms"),
        ("api-gateway", "p99_latency_ms", "ms"),
    ],
    "payment_latency": [
        ("payment-service", "payment_external_latency_ms", "ms"),
        ("api-gateway", "http_504_rate", "%"),
    ],
    "bad_config": [
        ("auth-service", "auth_401_rate", "%"),
        ("api-gateway", "p99_latency_ms", "ms"),
    ],
}

_db_lock = threading.Lock()
_state: dict[str, Any] = {
    "active_scenario": None,
    "active_state": "uninitialized",
    "active_incident_id": None,
    "time_window": None,
}
_inject_counter = 0


def load_scenarios() -> list[dict[str, Any]]:
    with SCENARIOS_PATH.open("r", encoding="utf-8") as f:
        data = json.load(f)
    return data["scenarios"]


def get_scenario_or_404(scenario_id: str) -> dict[str, Any]:
    for scenario in load_scenarios():
        if scenario["id"] == scenario_id:
            return scenario
    raise HTTPException(status_code=404, detail=f"Unknown scenario '{scenario_id}'")


def get_connection() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with get_connection() as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS metrics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                service TEXT NOT NULL,
                metric_name TEXT NOT NULL,
                value REAL NOT NULL,
                window_type TEXT NOT NULL CHECK(window_type IN ('baseline', 'incident', 'recovered'))
            );

            CREATE TABLE IF NOT EXISTS logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                service TEXT NOT NULL,
                level TEXT NOT NULL,
                trace_id TEXT,
                message TEXT NOT NULL,
                window_type TEXT NOT NULL CHECK(window_type IN ('baseline', 'incident', 'recovered'))
            );

            CREATE TABLE IF NOT EXISTS traces (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trace_id TEXT NOT NULL,
                parent_service TEXT NOT NULL,
                child_service TEXT NOT NULL,
                duration_ms REAL NOT NULL,
                status TEXT NOT NULL,
                error_msg TEXT,
                window_type TEXT NOT NULL CHECK(window_type IN ('baseline', 'incident', 'recovered'))
            );

            CREATE TABLE IF NOT EXISTS changes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                service TEXT NOT NULL,
                change_type TEXT NOT NULL,
                description TEXT NOT NULL,
                diff TEXT
            );
            """
        )
        conn.commit()


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _jittered_value(
    rng: random.Random, base: float, jitter: float, index: int, total: int
) -> float:
    # Keep the first occurrence exact so headline scenario numbers appear verbatim.
    if index < total and index == 0:
        return round(base, 2)
    delta = rng.uniform(-jitter, jitter) if jitter > 0 else 0.0
    return round(max(0.0, base + delta), 2)


def _generate_window_rows(
    scenario: dict[str, Any],
    window_type: str,
    count: int,
    start_time: datetime,
    step_seconds: int,
    trace_prefix_start: int,
    rng: random.Random,
) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    metric_specs = scenario["metrics"]
    log_templates = scenario["logs"][window_type]
    trace_templates = scenario["traces"][window_type]

    metric_rows: list[tuple[Any, ...]] = []
    log_rows: list[tuple[Any, ...]] = []
    trace_rows: list[tuple[Any, ...]] = []

    for i in range(count):
        ts = _iso(start_time + timedelta(seconds=i * step_seconds))
        trace_id = f"tr-{trace_prefix_start + i}"

        m_spec = metric_specs[i % len(metric_specs)]
        m_cycle = i // len(metric_specs)
        base_val = float(m_spec[window_type])
        if window_type == "incident":
            jitter = float(m_spec.get("incident_jitter", m_spec.get("jitter", 0.0)))
        else:
            jitter = float(m_spec.get("jitter", 0.0))
        m_val = _jittered_value(rng, base_val, jitter, m_cycle, count)
        metric_rows.append((ts, m_spec["service"], m_spec["metric_name"], m_val, window_type))

        l_tpl = log_templates[i % len(log_templates)]
        log_rows.append((ts, l_tpl["service"], l_tpl["level"], trace_id, l_tpl["message"], window_type))

        t_tpl = trace_templates[i % len(trace_templates)]
        t_cycle = i // len(trace_templates)
        t_dur = _jittered_value(
            rng,
            float(t_tpl["duration_ms"]),
            max(1.0, float(t_tpl["duration_ms"]) * 0.03),
            t_cycle,
            count,
        )
        trace_rows.append(
            (
                trace_id,
                t_tpl["parent_service"],
                t_tpl["child_service"],
                t_dur,
                t_tpl["status"],
                t_tpl.get("error_msg"),
                window_type,
            )
        )

    return metric_rows, log_rows, trace_rows


def seed_scenario(scenario_id: str) -> dict[str, Any]:
    global _inject_counter
    scenario = get_scenario_or_404(scenario_id)

    with _db_lock:
        init_db()
        _inject_counter += 1
        incident_id = f"inc-{scenario_id}-{_inject_counter:03d}"

        now = datetime.now(timezone.utc).replace(microsecond=0)
        baseline_start = now - timedelta(minutes=25)
        baseline_step = 20
        baseline_end = baseline_start + timedelta(seconds=(BASELINE_ROW_COUNT - 1) * baseline_step)

        change_base_time = baseline_end + timedelta(minutes=2)

        incident_start = now - timedelta(minutes=10)
        incident_step = 20
        incident_end = incident_start + timedelta(seconds=(INCIDENT_ROW_COUNT - 1) * incident_step)

        rng = random.Random(f"inject:{scenario_id}")

        b_metrics, b_logs, b_traces = _generate_window_rows(
            scenario=scenario,
            window_type="baseline",
            count=BASELINE_ROW_COUNT,
            start_time=baseline_start,
            step_seconds=baseline_step,
            trace_prefix_start=101,
            rng=rng,
        )
        i_metrics, i_logs, i_traces = _generate_window_rows(
            scenario=scenario,
            window_type="incident",
            count=INCIDENT_ROW_COUNT,
            start_time=incident_start,
            step_seconds=incident_step,
            trace_prefix_start=901,
            rng=rng,
        )

        change_rows: list[tuple[Any, ...]] = []
        for idx, ch in enumerate(scenario.get("changes", [])):
            ch_ts = _iso(change_base_time + timedelta(seconds=idx * 45))
            change_rows.append(
                (ch_ts, ch["service"], ch["change_type"], ch["description"], ch.get("diff"))
            )

        with get_connection() as conn:
            conn.execute("DELETE FROM metrics")
            conn.execute("DELETE FROM logs")
            conn.execute("DELETE FROM traces")
            conn.execute("DELETE FROM changes")

            conn.executemany(
                "INSERT INTO metrics (timestamp, service, metric_name, value, window_type) VALUES (?, ?, ?, ?, ?)",
                b_metrics + i_metrics,
            )
            conn.executemany(
                "INSERT INTO logs (timestamp, service, level, trace_id, message, window_type) VALUES (?, ?, ?, ?, ?, ?)",
                b_logs + i_logs,
            )
            conn.executemany(
                "INSERT INTO traces (trace_id, parent_service, child_service, duration_ms, status, error_msg, window_type) VALUES (?, ?, ?, ?, ?, ?, ?)",
                b_traces + i_traces,
            )
            conn.executemany(
                "INSERT INTO changes (timestamp, service, change_type, description, diff) VALUES (?, ?, ?, ?, ?)",
                change_rows,
            )
            conn.commit()

        time_window = {
            "baseline_start": _iso(baseline_start),
            "baseline_end": _iso(baseline_end),
            "incident_start": _iso(incident_start),
            "incident_end": _iso(incident_end),
        }

        _state["active_scenario"] = scenario_id
        _state["active_state"] = "incident"
        _state["active_incident_id"] = incident_id
        _state["time_window"] = time_window

        return {
            "incident_id": incident_id,
            "scenario_id": scenario_id,
            "alert_title": scenario["alert_title"],
            "affected_entry_service": scenario["affected_entry_service"],
            "time_window": time_window,
        }


def remediate_scenario(scenario_id: str) -> dict[str, Any]:
    scenario = get_scenario_or_404(scenario_id)

    with _db_lock:
        init_db()
        rng = random.Random(f"remediate:{scenario_id}")
        recovered_start = datetime.now(timezone.utc).replace(microsecond=0)

        r_metrics, r_logs, r_traces = _generate_window_rows(
            scenario=scenario,
            window_type="recovered",
            count=RECOVERED_ROW_COUNT,
            start_time=recovered_start,
            step_seconds=10,
            trace_prefix_start=1001,
            rng=rng,
        )

        with get_connection() as conn:
            row = conn.execute(
                """
                SELECT AVG(value) AS avg_p99
                FROM metrics
                WHERE window_type = 'incident' AND metric_name = 'p99_latency_ms'
                """
            ).fetchone()
            before_p99 = (
                round(float(row["avg_p99"]), 2)
                if row is not None and row["avg_p99"] is not None
                else float(scenario["incident_p99_ms"])
            )

            conn.execute("DELETE FROM metrics WHERE window_type = 'recovered'")
            conn.execute("DELETE FROM logs WHERE window_type = 'recovered'")
            conn.execute("DELETE FROM traces WHERE window_type = 'recovered'")

            conn.executemany(
                "INSERT INTO metrics (timestamp, service, metric_name, value, window_type) VALUES (?, ?, ?, ?, ?)",
                r_metrics,
            )
            conn.executemany(
                "INSERT INTO logs (timestamp, service, level, trace_id, message, window_type) VALUES (?, ?, ?, ?, ?, ?)",
                r_logs,
            )
            conn.executemany(
                "INSERT INTO traces (trace_id, parent_service, child_service, duration_ms, status, error_msg, window_type) VALUES (?, ?, ?, ?, ?, ?, ?)",
                r_traces,
            )
            conn.commit()

            after_row = conn.execute(
                """
                SELECT AVG(value) AS avg_p99
                FROM metrics
                WHERE window_type = 'recovered' AND metric_name = 'p99_latency_ms'
                """
            ).fetchone()
            after_p99 = (
                round(float(after_row["avg_p99"]), 2)
                if after_row is not None and after_row["avg_p99"] is not None
                else float(scenario["recovered_p99_ms"])
            )

            metric_spec_index = {
                (m["service"], m["metric_name"]): m
                for m in scenario.get("metrics", [])
            }
            scenario_metrics: list[dict[str, Any]] = []
            for svc, metric_name, unit in SCENARIO_VERIFICATION_METRICS.get(
                scenario_id, []
            ):
                b_row = conn.execute(
                    """
                    SELECT AVG(value) AS avg_val
                    FROM metrics
                    WHERE window_type = 'incident' AND service = ? AND metric_name = ?
                    """,
                    (svc, metric_name),
                ).fetchone()
                a_row = conn.execute(
                    """
                    SELECT AVG(value) AS avg_val
                    FROM metrics
                    WHERE window_type = 'recovered' AND service = ? AND metric_name = ?
                    """,
                    (svc, metric_name),
                ).fetchone()
                spec = metric_spec_index.get((svc, metric_name), {})
                before_avg = (
                    round(float(b_row["avg_val"]), 2)
                    if b_row is not None and b_row["avg_val"] is not None
                    else round(float(spec.get("incident", 0.0)), 2)
                )
                after_avg = (
                    round(float(a_row["avg_val"]), 2)
                    if a_row is not None and a_row["avg_val"] is not None
                    else round(float(spec.get("recovered", 0.0)), 2)
                )
                scenario_metrics.append(
                    {
                        "service": svc,
                        "metric_name": metric_name,
                        "before_avg": before_avg,
                        "after_avg": after_avg,
                        "unit": unit,
                    }
                )

        _state["active_scenario"] = scenario_id
        _state["active_state"] = "recovered"

        return {
            "status": "recovered",
            "before_p99_ms": before_p99,
            "after_p99_ms": after_p99,
            "applied_action": scenario["remediation_action"],
            "scenario_metrics": scenario_metrics,
        }


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    seed_scenario(DEFAULT_SCENARIO_ID)
    yield


app = FastAPI(
    title="TRACE Fault & Telemetry Simulator",
    description="Reproducible microservice incident telemetry simulator for TRACE.",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/")
def root() -> dict[str, Any]:
    return {
        "service": "TRACE Fault & Telemetry Simulator",
        "status": "ok",
        "active_scenario": _state["active_scenario"],
        "docs_url": "/docs",
        "health_url": "/health",
    }


@app.get("/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "db_path": str(DB_PATH),
        "active_scenario": _state["active_scenario"],
        "active_state": _state["active_state"],
    }


@app.get("/scenarios")
def list_scenarios() -> dict[str, Any]:
    scenarios = [
        {
            "id": s["id"],
            "name": s["name"],
            "is_hero": s["is_hero"],
            "alert_title": s["alert_title"],
            "affected_entry_service": s["affected_entry_service"],
            "root_cause_service": s["root_cause_service"],
            "description": s["description"],
            "ground_truth_root_cause": s["ground_truth_root_cause"],
            "recommended_remediation": s["recommended_remediation"],
        }
        for s in load_scenarios()
    ]
    return {
        "active_scenario": _state["active_scenario"],
        "active_state": _state["active_state"],
        "active_incident_id": _state["active_incident_id"],
        "time_window": _state["time_window"],
        "scenarios": scenarios,
    }


@app.post("/inject/{scenario_id}")
def inject_scenario(scenario_id: str) -> dict[str, Any]:
    return seed_scenario(scenario_id)


@app.post("/remediate/{scenario_id}")
def remediate(scenario_id: str) -> dict[str, Any]:
    return remediate_scenario(scenario_id)


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8001)
