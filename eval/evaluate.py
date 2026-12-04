"""9-Trial Automated Benchmark Harness for TRACE vs. Single Raw-Log Prompt Baseline.

Runs 3 trials per scenario across all 3 reproducible incidents (9 trials total):
  - queue_bottleneck -> ground truth: order-service
  - payment_latency  -> ground truth: payment-service
  - bad_config       -> ground truth: auth-service

For each trial:
  1. Resets telemetry via POST http://localhost:8001/inject/{scenario_id}
  2. Method A (TRACE Agent): Calls POST http://localhost:8000/api/investigate
  3. Method B (Single Raw-Log Prompt Baseline): Reads raw log rows read-only from
     shared/telemetry.db (redacting secrets first) and queries gemini-3.8-flash in
     a single prompt asking for {"root_cause_service": "..."}.

Saves genuine measured results (including misses/failures) to eval/results.json
and prints a comparison summary table to stdout.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from google import genai
from google.genai import errors as genai_errors
from google.genai import types

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.tools import DB_PATH, redact_secrets  # noqa: E402

# Load GEMINI_API_KEY from repo root .env, with fallback to backend/.env.
load_dotenv(ROOT_DIR / ".env")
load_dotenv(ROOT_DIR / "backend" / ".env", override=False)

MODEL_NAME = "gemini-3.5-flash-lite"
MODEL_FALLBACK_CHAIN = [
    "gemini-3.5-flash-lite",
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
]
GEMINI_TIMEOUT_MS = 12000
PRIMARY_RETRY_DELAY_SECONDS = 0.5
INPUT_COST_PER_MILLION_USD = 0.15
OUTPUT_COST_PER_MILLION_USD = 0.60

DEFAULT_SIMULATOR_URL = "http://localhost:8001"
DEFAULT_BACKEND_URL = "http://localhost:8000"
DEFAULT_OUTPUT_PATH = Path(__file__).resolve().parent / "results.json"

BENCHMARK_SCENARIOS: list[dict[str, str]] = [
    {
        "scenario_id": "queue_bottleneck",
        "label": "Hidden Worker-Queue Saturation",
        "ground_truth": "order-service",
    },
    {
        "scenario_id": "payment_latency",
        "label": "Upstream Payment Latency",
        "ground_truth": "payment-service",
    },
    {
        "scenario_id": "bad_config",
        "label": "Bad Auth TTL Config Rollout",
        "ground_truth": "auth-service",
    },
]


def _estimate_cost_usd(input_tokens: int, output_tokens: int) -> float:
    return round(
        (input_tokens / 1_000_000.0) * INPUT_COST_PER_MILLION_USD
        + (output_tokens / 1_000_000.0) * OUTPUT_COST_PER_MILLION_USD,
        6,
    )


def _read_redacted_raw_logs(db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    """Read raw rows from the logs table in read-only URI mode, redacting secrets immediately."""
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT id, timestamp, service, level, trace_id, message, window_type
            FROM logs
            ORDER BY id ASC
            """
        ).fetchall()
        redacted_rows: list[dict[str, Any]] = []
        for row in rows:
            redacted_rows.append(
                {
                    key: redact_secrets(row[key]) if isinstance(row[key], str) else row[key]
                    for key in row.keys()
                }
            )
        return redacted_rows
    finally:
        conn.close()


def _extract_root_cause_service(raw_text: str) -> str:
    """Parse {"root_cause_service": "..."} from Gemini raw baseline output."""
    text = (raw_text or "").strip()
    if not text:
        return "unknown"

    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, flags=re.DOTALL)
    if fence_match:
        text = fence_match.group(1).strip()

    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict) and parsed.get("root_cause_service"):
            return str(parsed["root_cause_service"]).strip()
    except json.JSONDecodeError:
        pass

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        try:
            parsed = json.loads(text[start : end + 1])
            if isinstance(parsed, dict) and parsed.get("root_cause_service"):
                return str(parsed["root_cause_service"]).strip()
        except json.JSONDecodeError:
            pass

    return "unknown"


def _is_model_unavailable(exc: Exception) -> bool:
    if isinstance(exc, genai_errors.APIError) and getattr(exc, "code", None) in {400, 404}:
        return True
    msg = str(exc).lower()
    return any(
        t in msg
        for t in ("404", "not_found", "not found", "400", "invalid_argument", "invalid argument")
    )


def _is_retryable(exc: Exception) -> bool:
    if isinstance(
        exc,
        (
            TimeoutError,
            ConnectionError,
            OSError,
            httpx.TimeoutException,
            httpx.ConnectError,
            httpx.RemoteProtocolError,
        ),
    ):
        return True
    if isinstance(exc, genai_errors.APIError):
        code = getattr(exc, "code", None)
        if code in {408, 429, 500, 502, 503, 504}:
            return True
    msg = str(exc).lower()
    return any(
        token in msg
        for token in (
            "503",
            "504",
            "unavailable",
            "deadline_exceeded",
            "deadline exceeded",
            "429",
            "rate",
            "quota",
            "resource_exhausted",
            "server disconnected",
            "timed out",
            "timeout",
        )
    )


def _run_trace_trial(
    http_client: httpx.Client,
    backend_url: str,
    scenario_id: str,
    alert_title: str,
    incident_id: str | None,
    ground_truth: str,
) -> dict[str, Any]:
    """Method A: Run TRACE tool-calling agent via POST /api/investigate."""
    start = time.perf_counter()
    try:
        resp = http_client.post(
            f"{backend_url.rstrip('/')}/api/investigate",
            json={
                "scenario_id": scenario_id,
                "alert_title": alert_title,
                "incident_id": incident_id,
                "simulate_429": False,
                "missing_metric": False,
            },
        )
        resp.raise_for_status()
        data = resp.json()
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)

        status = str(data.get("status", "unknown"))
        predicted = str(data.get("root_cause_service", "unknown")).strip()
        is_ai = bool(data.get("is_ai_generated", status == "completed"))
        correct = (
            status == "completed"
            and is_ai
            and predicted.lower() == ground_truth.lower()
        )

        input_tokens = int(data.get("input_tokens", 0) or 0)
        output_tokens = int(data.get("output_tokens", 0) or 0)
        total_tokens = input_tokens + output_tokens
        duration_ms = round(float(data.get("duration_ms", elapsed_ms)), 2)
        cost_usd = round(
            float(
                data.get(
                    "estimated_cost_usd",
                    _estimate_cost_usd(input_tokens, output_tokens),
                )
            ),
            6,
        )

        return {
            "status": status,
            "model": str(data.get("model", MODEL_NAME)),
            "predicted_service": predicted,
            "correct": correct,
            "duration_ms": duration_ms,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": total_tokens,
            "estimated_cost_usd": cost_usd,
            "error": None if status == "completed" else data.get("fallback_reason"),
        }
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        return {
            "status": "error",
            "predicted_service": "error",
            "correct": False,
            "duration_ms": elapsed_ms,
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "estimated_cost_usd": 0.0,
            "error": str(exc),
        }


def _run_raw_log_baseline_trial(
    genai_client: genai.Client | None,
    alert_title: str,
    ground_truth: str,
) -> dict[str, Any]:
    """Method B: Single raw-log prompt baseline sent directly to gemini-3.8-flash."""
    start = time.perf_counter()

    if genai_client is None:
        return {
            "status": "error",
            "predicted_service": "error",
            "correct": False,
            "duration_ms": round((time.perf_counter() - start) * 1000.0, 2),
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "estimated_cost_usd": 0.0,
            "error": "GEMINI_API_KEY is not configured for raw-log baseline.",
        }

    try:
        raw_logs = _read_redacted_raw_logs()
    except Exception as exc:
        return {
            "status": "error",
            "predicted_service": "error",
            "correct": False,
            "duration_ms": round((time.perf_counter() - start) * 1000.0, 2),
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "estimated_cost_usd": 0.0,
            "error": f"Failed reading raw logs from telemetry.db: {exc}",
        }

    log_lines = "\n".join(
        f"[{row['window_type']}] {row['timestamp']} {row['level']} "
        f"service={row['service']} trace_id={row['trace_id']} msg={row['message']}"
        for row in raw_logs
    )
    prompt = (
        "You are triaging a microservice incident from raw application logs only.\n"
        f"Alert: {alert_title}\n\n"
        "Raw Logs:\n"
        f"{log_lines}\n\n"
        "Identify the single microservice most likely to be the root cause.\n"
        'Return ONLY a strict JSON object with one key: {"root_cause_service": "<service-name>"}'
    )

    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        temperature=0.1,
    )

    last_exc: Exception | None = None
    response = None
    used_model = MODEL_NAME

    for idx, candidate in enumerate(MODEL_FALLBACK_CHAIN):
        max_attempts_for_model = 2 if (idx == 0 and candidate == MODEL_NAME) else 1
        for attempt in range(max_attempts_for_model):
            try:
                response = genai_client.models.generate_content(
                    model=candidate,
                    contents=prompt,
                    config=config,
                )
                used_model = candidate
                break
            except Exception as exc:
                last_exc = exc
                print(
                    f"  [Baseline Gemini Error] model={candidate} attempt={attempt + 1}/{max_attempts_for_model}: {exc}",
                    flush=True,
                )
                if _is_model_unavailable(exc):
                    break
                if attempt + 1 < max_attempts_for_model and _is_retryable(exc):
                    time.sleep(PRIMARY_RETRY_DELAY_SECONDS)
                    continue
                if not _is_retryable(exc):
                    break
        if response is not None:
            break
        if idx + 1 < len(MODEL_FALLBACK_CHAIN):
            print(
                f"  [Baseline Model Failover] {candidate} -> {MODEL_FALLBACK_CHAIN[idx + 1]}",
                flush=True,
            )

    elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
    if response is None:
        return {
            "status": "error",
            "model": used_model,
            "predicted_service": "error",
            "correct": False,
            "duration_ms": elapsed_ms,
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "estimated_cost_usd": 0.0,
            "error": str(last_exc),
        }

    usage = getattr(response, "usage_metadata", None)
    input_tokens = int(getattr(usage, "prompt_token_count", 0) or 0) if usage else 0
    cand_tokens = int(getattr(usage, "candidates_token_count", 0) or 0) if usage else 0
    thought_tokens = int(getattr(usage, "thoughts_token_count", 0) or 0) if usage else 0
    output_tokens = cand_tokens + thought_tokens
    total_tokens = input_tokens + output_tokens
    cost_usd = _estimate_cost_usd(input_tokens, output_tokens)

    predicted = _extract_root_cause_service(getattr(response, "text", "") or "")
    correct = predicted.lower() == ground_truth.lower()

    return {
        "status": "completed",
        "model": used_model,
        "predicted_service": predicted,
        "correct": correct,
        "duration_ms": elapsed_ms,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
        "estimated_cost_usd": cost_usd,
        "error": None,
    }


def _aggregate_method(
    method_label: str, records: list[dict[str, Any]]
) -> dict[str, Any]:
    total = len(records)
    correct = sum(1 for r in records if r["correct"])
    misses = total - correct
    accuracy_pct = round((correct / total) * 100.0, 1) if total > 0 else 0.0
    avg_mttd_ms = (
        round(sum(float(r["duration_ms"]) for r in records) / total, 1)
        if total > 0
        else 0.0
    )
    avg_tokens = (
        round(sum(int(r["total_tokens"]) for r in records) / total)
        if total > 0
        else 0
    )
    avg_cost_usd = (
        round(sum(float(r["estimated_cost_usd"]) for r in records) / total, 6)
        if total > 0
        else 0.0
    )
    return {
        "method": method_label,
        "top1_accuracy_pct": accuracy_pct,
        "correct_trials": correct,
        "total_trials": total,
        "avg_mttd_ms": avg_mttd_ms,
        "avg_tokens": avg_tokens,
        "cost_per_incident_usd": avg_cost_usd,
        "misses": misses,
    }


def _print_comparison_table(results: dict[str, Any]) -> None:
    t = results["trace"]
    b = results["baseline"]
    print("\n" + "=" * 92)
    print(f"TRACE 9-Trial Evaluation Summary ({results['model']}) — {results['generated_at']}")
    print("=" * 92)
    header = (
        f"{'Method':<34} | {'Top-1 Acc':>14} | {'Avg MTTD':>10} | "
        f"{'Avg Tokens':>10} | {'Cost/Inc':>10} | {'Misses':>6}"
    )
    print(header)
    print("-" * 92)
    for row in (t, b):
        acc_str = f"{row['top1_accuracy_pct']:.1f}% ({row['correct_trials']}/{row['total_trials']})"
        print(
            f"{row['method']:<34} | {acc_str:>14} | {row['avg_mttd_ms']:>7.1f} ms | "
            f"{row['avg_tokens']:>10,d} | ${row['cost_per_incident_usd']:>9.6f} | {row['misses']:>6d}"
        )
    print("-" * 92)
    print("Per-Scenario Breakdown:")
    for sc in results["per_scenario"]:
        print(
            f"  - {sc['scenario_id']:<18} (GT: {sc['ground_truth']:<15}) | "
            f"TRACE: {sc['trace_accuracy']:<12} | Baseline: {sc['baseline_accuracy']:<12}"
        )
    print("=" * 92 + "\n")


def run_benchmark(
    trials_per_scenario: int = 3,
    simulator_url: str = DEFAULT_SIMULATOR_URL,
    backend_url: str = DEFAULT_BACKEND_URL,
    output_path: Path = DEFAULT_OUTPUT_PATH,
    inter_trial_delay_s: float = 1.0,
) -> dict[str, Any]:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    genai_client = (
        genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=GEMINI_TIMEOUT_MS),
        )
        if api_key
        else None
    )

    all_trace_records: list[dict[str, Any]] = []
    all_baseline_records: list[dict[str, Any]] = []
    trial_details: list[dict[str, Any]] = []
    per_scenario: list[dict[str, Any]] = []

    with httpx.Client(timeout=120.0) as http_client:
        for spec in BENCHMARK_SCENARIOS:
            scenario_id = spec["scenario_id"]
            ground_truth = spec["ground_truth"]
            sc_trace_records: list[dict[str, Any]] = []
            sc_base_records: list[dict[str, Any]] = []

            for trial_idx in range(1, trials_per_scenario + 1):
                print(
                    f"[{scenario_id}] Trial {trial_idx}/{trials_per_scenario}: "
                    "injecting fault and evaluating TRACE vs. Raw-Log Baseline...",
                    flush=True,
                )
                inject_resp = http_client.post(
                    f"{simulator_url.rstrip('/')}/inject/{scenario_id}"
                )
                inject_resp.raise_for_status()
                inject_meta = inject_resp.json()
                alert_title = str(inject_meta.get("alert_title", scenario_id))
                incident_id = inject_meta.get("incident_id")

                trace_res = _run_trace_trial(
                    http_client=http_client,
                    backend_url=backend_url,
                    scenario_id=scenario_id,
                    alert_title=alert_title,
                    incident_id=incident_id,
                    ground_truth=ground_truth,
                )
                base_res = _run_raw_log_baseline_trial(
                    genai_client=genai_client,
                    alert_title=alert_title,
                    ground_truth=ground_truth,
                )

                sc_trace_records.append(trace_res)
                sc_base_records.append(base_res)
                all_trace_records.append(trace_res)
                all_baseline_records.append(base_res)

                trial_details.append(
                    {
                        "scenario_id": scenario_id,
                        "trial": trial_idx,
                        "ground_truth": ground_truth,
                        "incident_id": incident_id,
                        "trace": trace_res,
                        "baseline": base_res,
                    }
                )

                print(
                    f"  -> TRACE: {trace_res['predicted_service']} "
                    f"({'PASS' if trace_res['correct'] else 'MISS'}, "
                    f"{trace_res['duration_ms']}ms, {trace_res['total_tokens']} tok, "
                    f"status={trace_res['status']}) | "
                    f"Baseline: {base_res['predicted_service']} "
                    f"({'PASS' if base_res['correct'] else 'MISS'}, "
                    f"{base_res['duration_ms']}ms, {base_res['total_tokens']} tok)",
                    flush=True,
                )

                if inter_trial_delay_s > 0:
                    time.sleep(inter_trial_delay_s)

            t_correct = sum(1 for r in sc_trace_records if r["correct"])
            b_correct = sum(1 for r in sc_base_records if r["correct"])
            t_pct = round((t_correct / trials_per_scenario) * 100) if trials_per_scenario else 0
            b_pct = round((b_correct / trials_per_scenario) * 100) if trials_per_scenario else 0

            trace_misses = [
                r["predicted_service"] for r in sc_trace_records if not r["correct"]
            ]
            base_misses = [
                r["predicted_service"] for r in sc_base_records if not r["correct"]
            ]
            note_parts = [
                f"TRACE predicted correctly in {t_correct}/{trials_per_scenario} trials"
                + (f" (misses: {', '.join(trace_misses)})" if trace_misses else "")
                + ".",
                f"Raw-log baseline predicted correctly in {b_correct}/{trials_per_scenario} trials"
                + (f" (misses: {', '.join(base_misses)})" if base_misses else "")
                + ".",
            ]

            per_scenario.append(
                {
                    "scenario_id": scenario_id,
                    "label": spec["label"],
                    "ground_truth": ground_truth,
                    "trials": trials_per_scenario,
                    "trace_correct": t_correct,
                    "baseline_correct": b_correct,
                    "trace_accuracy": f"{t_correct}/{trials_per_scenario} ({t_pct}%)",
                    "baseline_accuracy": f"{b_correct}/{trials_per_scenario} ({b_pct}%)",
                    "notes": " ".join(note_parts),
                }
            )

    results: dict[str, Any] = {
        "status": "completed",
        "generated_at": datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z"),
        "model": MODEL_NAME,
        "total_trials": len(all_trace_records),
        "trials_per_scenario": trials_per_scenario,
        "trace": _aggregate_method(
            "TRACE (Tool-Connected Gemini)", all_trace_records
        ),
        "baseline": _aggregate_method(
            "Single Raw-Log Prompt Baseline", all_baseline_records
        ),
        "per_scenario": per_scenario,
        "trials": trial_details,
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)

    _print_comparison_table(results)
    print(f"Saved measured benchmark results to {output_path}")
    return results


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run TRACE 9-trial evaluation benchmark against raw-log baseline."
    )
    parser.add_argument(
        "--trials",
        type=int,
        default=3,
        help="Number of trials per scenario (default: 3 -> 9 trials total).",
    )
    parser.add_argument(
        "--simulator-url",
        default=DEFAULT_SIMULATOR_URL,
        help="Simulator base URL (default: http://localhost:8001).",
    )
    parser.add_argument(
        "--backend-url",
        default=DEFAULT_BACKEND_URL,
        help="TRACE backend base URL (default: http://localhost:8000).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_PATH,
        help="Output JSON path (default: eval/results.json).",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.0,
        help="Delay in seconds between trials to respect API rate limits (default: 1.0).",
    )
    args = parser.parse_args()

    run_benchmark(
        trials_per_scenario=args.trials,
        simulator_url=args.simulator_url,
        backend_url=args.backend_url,
        output_path=args.output,
        inter_trial_delay_s=args.delay,
    )


if __name__ == "__main__":
    main()
