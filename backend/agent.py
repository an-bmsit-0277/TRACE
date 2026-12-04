"""TRACE AI Incident Investigation Agent powered by Google Gemini (google-genai)."""

from __future__ import annotations

import json
import logging
import os
import random
import re
import time
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel, Field, ValidationError

try:
    from backend import tools
except ImportError:
    import tools

logger = logging.getLogger("trace.agent")

BASE_DIR = Path(__file__).resolve().parent
ROOT_ENV_PATH = (BASE_DIR / "../.env").resolve()
LOCAL_ENV_PATH = (BASE_DIR / ".env").resolve()

# Load GEMINI_API_KEY from ../.env first, with fallback to backend/.env if present.
load_dotenv(ROOT_ENV_PATH)
load_dotenv(LOCAL_ENV_PATH, override=False)

MODEL_NAME = "gemini-3.5-flash-lite"
MODEL_FALLBACK_CHAIN = [
    "gemini-3.5-flash-lite",
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
]
GEMINI_TIMEOUT_MS = 12000
MAX_TOOL_TURNS = 4
MAX_RETRIES = 3
PRIMARY_RETRY_DELAY_SECONDS = 0.5
INITIAL_BACKOFF_SECONDS = 0.5
MAX_BACKOFF_SECONDS = 2.0

# Estimated Flash-class token pricing (USD per 1M tokens).
INPUT_COST_PER_MILLION_USD = 0.15
OUTPUT_COST_PER_MILLION_USD = 0.60

FALLBACK_BANNER = (
    "Gemini API Rate-Limited (HTTP 429) — Showing Deterministic Metric Triage Fallback"
)


class SimulatedRateLimitError(RuntimeError):
    """Raised when simulate_429=True to exercise retry and fallback behavior."""


class EpistemicBreakdown(BaseModel):
    observed: list[str] = Field(default_factory=list)
    inferred: list[str] = Field(default_factory=list)
    hypotheses: list[str] = Field(default_factory=list)


class RuledOutCause(BaseModel):
    service: str
    reason: str


class Citation(BaseModel):
    id: str
    source_type: str
    service: str
    reference: str
    snippet: str


class ProposedRemediation(BaseModel):
    action_title: str
    dry_run_command: str
    risk_level: str
    expected_impact: str


class InvestigationReport(BaseModel):
    root_cause_service: str
    root_cause_title: str
    confidence_score: int = Field(ge=0, le=100)
    uncertainty_reason: str
    epistemic_breakdown: EpistemicBreakdown
    ruled_out_causes: list[RuledOutCause] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)
    observability_gaps: list[str] = Field(default_factory=list)
    proposed_remediation: ProposedRemediation


SYSTEM_PROMPT = """You are TRACE, a senior SRE Root-Cause Investigator for cloud-native microservices.

Your investigation protocol:
1. DISCOVER TELEMETRY FIRST: Always start by calling `list_available_metrics` to discover domain-specific metrics beyond basic CPU and memory (such as queue wait times, external latency, HTTP error rates, or auth 401 rates). Never stop at CPU/memory alone.
2. FORM & TEST COMPETING HYPOTHESES: Generate competing root-cause hypotheses across services and call the 4 available tools (`list_available_metrics`, `query_metric`, `search_logs`, `get_traces_and_changes`) to test, confirm, or rule out each hypothesis. Check both `ERROR` and `WARN`/`DEBUG`/`ALL` logs when helpful, inspect trace call edges (`parent_service -> child_service`), and correlate recent deployments/config changes while ruling out red-herring changes.
   Batch your tool calls in parallel whenever possible (e.g., call query_metric, search_logs, and get_traces_and_changes together in Turn 2 after list_available_metrics in Turn 1) so the investigation finishes in 2–3 turns.
3. STRICT EPISTEMIC HONESTY — NEVER INVENT EVIDENCE:
   - Only cite values, trace IDs, log messages, and change diffs actually returned by tools.
   - If an expected signal is missing or unavailable (for example, worker queue latency is not instrumented / absent from `list_available_metrics`), explicitly record it in `observability_gaps`, lower your `confidence_score` appropriately, and explain the gap in `uncertainty_reason`.
   - Separate direct measurements (`observed`), logical deductions (`inferred`), and remaining unconfirmed mechanisms (`hypotheses`) in `epistemic_breakdown`.
4. FINAL STRICT JSON OUTPUT:
   When you have enough evidence (within at most 4 tool-calling turns), return ONLY a single valid JSON object (no markdown fences, no extra prose) with these exact keys:
   {
     "root_cause_service": "string",
     "root_cause_title": "string",
     "confidence_score": 0,
     "uncertainty_reason": "string",
     "epistemic_breakdown": {
       "observed": ["string"],
       "inferred": ["string"],
       "hypotheses": ["string"]
     },
     "ruled_out_causes": [
       {"service": "string", "reason": "string"}
     ],
     "citations": [
       {
         "id": "C1",
         "source_type": "metric | log | trace | change",
         "service": "string",
         "reference": "string",
         "snippet": "string"
       }
     ],
     "observability_gaps": ["string"],
     "proposed_remediation": {
       "action_title": "string",
       "dry_run_command": "string",
       "risk_level": "LOW | MEDIUM | HIGH",
       "expected_impact": "string"
     }
   }
"""


def _estimate_cost_usd(input_tokens: int, output_tokens: int) -> float:
    input_cost = (input_tokens / 1_000_000.0) * INPUT_COST_PER_MILLION_USD
    output_cost = (output_tokens / 1_000_000.0) * OUTPUT_COST_PER_MILLION_USD
    return round(input_cost + output_cost, 6)


def _summarize_tool_result(tool_name: str, args: dict[str, Any], result: Any) -> str:
    """Produce a concise, human-readable summary of a redacted tool result."""
    if tool_name == "list_available_metrics" and isinstance(result, dict):
        count = result.get("count", 0)
        services = result.get("services", [])
        metric_names = [
            f"{m['service']}.{m['metric_name']}" for m in result.get("metrics", [])
        ]
        suffix = " (missing_metric_mode=True)" if result.get("missing_metric_mode") else ""
        return (
            f"Found {count} metrics across {len(services)} services{suffix}: "
            + ", ".join(metric_names[:8])
        )

    if tool_name == "query_metric" and isinstance(result, dict):
        svc = result.get("service", args.get("service", ""))
        metric = result.get("metric_name", args.get("metric_name", ""))
        if not result.get("found", False):
            return f"{svc}.{metric}: unavailable ({result.get('error', 'not found')})"
        return (
            f"{svc}.{metric}: baseline_avg={result['baseline_avg']}, "
            f"incident_avg={result['incident_avg']}, "
            f"incident_p99={result['incident_p99']}, "
            f"delta={result['delta_pct']:+.2f}%"
        )

    if tool_name == "search_logs" and isinstance(result, list):
        svc = args.get("service", "")
        lvl = args.get("level", "ERROR")
        if not result:
            return f"0 {lvl} logs found for {svc}"
        sample_msg = str(result[0].get("message", ""))[:100]
        return f"Returned {len(result)} {lvl} logs for {svc}; latest: '{sample_msg}'"

    if tool_name == "get_traces_and_changes" and isinstance(result, dict):
        svc = result.get("service", args.get("service", ""))
        slow = result.get("slow_or_failed_spans", [])
        healthy = result.get("healthy_spans", [])
        changes = result.get("changes", [])
        top_edge = (
            f"; worst span {slow[0]['edge']} ({slow[0]['avg_duration_ms']}ms, {slow[0]['status']})"
            if slow
            else ""
        )
        return (
            f"{svc}: {len(slow)} slow/failed span groups, {len(healthy)} healthy span groups, "
            f"{len(changes)} recent changes{top_edge}"
        )

    return f"Completed {tool_name}({args})"


def _build_gemini_tool_declarations() -> list[Any]:
    """Build clean Python callables for Gemini function declarations."""

    def list_available_metrics() -> dict[str, Any]:
        """List all distinct (service, metric_name) pairs available in the telemetry database.

        Call this first to discover domain-specific metrics beyond basic CPU and memory.
        """
        return tools.list_available_metrics(missing_metric_mode=False)

    def query_metric(service: str, metric_name: str) -> dict[str, Any]:
        """Query aggregated baseline_avg, incident_avg, incident_p99, and delta_pct for a service metric.

        Args:
            service: Exact microservice name (e.g., 'order-service', 'api-gateway').
            metric_name: Exact metric name returned by list_available_metrics.
        """
        return tools.query_metric(service=service, metric_name=metric_name)

    def search_logs(service: str, level: str = "ERROR") -> list[dict[str, Any]]:
        """Search up to 8 pre-redacted log rows for a service and severity level.

        Args:
            service: Exact microservice name (e.g., 'order-service', 'payment-service').
            level: Log severity filter such as 'ERROR', 'WARN', 'DEBUG', 'INFO', or 'ALL'.
        """
        return tools.search_logs(service=service, level=level)

    def get_traces_and_changes(service: str) -> dict[str, Any]:
        """Return aggregated slow/failed trace spans and recent redacted change events for a service.

        Args:
            service: Exact microservice name to inspect in traces and changes.
        """
        return tools.get_traces_and_changes(service=service)

    return [
        list_available_metrics,
        query_metric,
        search_logs,
        get_traces_and_changes,
    ]


def _execute_tool(
    tool_name: str,
    raw_args: dict[str, Any],
    missing_metric: bool,
) -> tuple[dict[str, Any], Any, dict[str, Any]]:
    """Execute one bounded telemetry tool and return (clean_args, raw_result, response_payload)."""
    args = dict(raw_args or {})

    if tool_name == "list_available_metrics":
        clean_args = {"missing_metric_mode": missing_metric}
        result = tools.list_available_metrics(missing_metric_mode=missing_metric)
        return clean_args, result, result

    if tool_name == "query_metric":
        service = str(args.get("service", ""))
        metric_name = str(args.get("metric_name", ""))
        clean_args = {"service": service, "metric_name": metric_name}
        if missing_metric and metric_name == tools.MISSING_METRIC_NAME:
            result = {
                "service": service,
                "metric_name": metric_name,
                "found": False,
                "error": (
                    f"Metric '{metric_name}' is not instrumented / unavailable "
                    "in telemetry database (observability gap)."
                ),
            }
            return clean_args, result, result
        result = tools.query_metric(service=service, metric_name=metric_name)
        return clean_args, result, result

    if tool_name == "search_logs":
        service = str(args.get("service", ""))
        level = str(args.get("level", "ERROR"))
        clean_args = {"service": service, "level": level}
        result = tools.search_logs(service=service, level=level)
        return clean_args, result, {"logs": result, "count": len(result)}

    if tool_name == "get_traces_and_changes":
        service = str(args.get("service", ""))
        clean_args = {"service": service}
        result = tools.get_traces_and_changes(service=service)
        return clean_args, result, result

    error_payload = {"error": f"Unknown tool '{tool_name}'."}
    return args, error_payload, error_payload


def _is_model_unavailable_error(exc: Exception) -> bool:
    """Return True if Gemini returned 404 NotFound or 400 InvalidArgument for the model."""
    if isinstance(exc, genai_errors.APIError):
        code = getattr(exc, "code", None)
        if code in {400, 404}:
            return True
    msg = str(exc).lower()
    return any(
        token in msg
        for token in (
            "404",
            "not_found",
            "not found",
            "400",
            "invalid_argument",
            "invalid argument",
        )
    )


def _is_retryable_error(exc: Exception) -> bool:
    """Return True if an exception represents a 503/429/disconnect or transient failure."""
    if isinstance(
        exc,
        (
            SimulatedRateLimitError,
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


def _call_gemini_with_backoff(
    client: genai.Client,
    contents: list[Any],
    config: types.GenerateContentConfig,
    simulate_429: bool = False,
    model_name: str = MODEL_NAME,
) -> tuple[Any, int, str]:
    """Invoke Gemini generate_content with fast primary retry + multi-model failover chain."""
    retries_used = 0
    last_exc: Exception | None = None

    if simulate_429:
        for attempt in range(MAX_RETRIES + 1):
            try:
                raise SimulatedRateLimitError(
                    "Simulated HTTP 429 RESOURCE_EXHAUSTED from Gemini API"
                )
            except SimulatedRateLimitError as exc:
                last_exc = exc
                if attempt >= MAX_RETRIES:
                    break
                retries_used += 1
                delay = 0.02 * (2 ** attempt)
                logger.warning(
                    "Gemini API call failed on attempt %d/%d (model=%s, error=%s). Retrying in %.2fs.",
                    attempt + 1,
                    MAX_RETRIES + 1,
                    model_name,
                    exc,
                    delay,
                )
                time.sleep(delay)
        assert last_exc is not None
        raise last_exc

    if model_name in MODEL_FALLBACK_CHAIN:
        start_idx = MODEL_FALLBACK_CHAIN.index(model_name)
        candidate_models = MODEL_FALLBACK_CHAIN[start_idx:]
    else:
        candidate_models = [model_name] + [
            m for m in MODEL_FALLBACK_CHAIN if m != model_name
        ]

    for idx, candidate in enumerate(candidate_models):
        # Retry primary model at most ONCE (0.5s delay) on 503/429/disconnect;
        # step immediately through remaining fallback models on failure.
        max_attempts_for_model = 2 if (idx == 0 and candidate == MODEL_NAME) else 1

        for attempt in range(max_attempts_for_model):
            try:
                response = client.models.generate_content(
                    model=candidate,
                    contents=contents,
                    config=config,
                )
                if candidate != model_name:
                    print(
                        f"[TRACE Model Failover] Succeeded with model={candidate}",
                        flush=True,
                    )
                return response, retries_used, candidate
            except Exception as exc:
                last_exc = exc
                print(
                    f"[TRACE Gemini Error] model={candidate} attempt={attempt + 1}/{max_attempts_for_model}: {exc}",
                    flush=True,
                )

                # On 404/400 (model unavailable), skip retrying this model and fail over immediately.
                if _is_model_unavailable_error(exc):
                    logger.warning(
                        "Model '%s' unavailable (%s); failing over immediately.",
                        candidate,
                        exc,
                    )
                    break

                # Retry primary model once after 0.5s on 503/429/Server disconnected/timeout.
                if (
                    attempt + 1 < max_attempts_for_model
                    and _is_retryable_error(exc)
                ):
                    retries_used += 1
                    logger.warning(
                        "Primary model '%s' failed (%s); retrying once in %.1fs before model failover.",
                        candidate,
                        exc,
                        PRIMARY_RETRY_DELAY_SECONDS,
                    )
                    print(
                        f"[TRACE Gemini Retry] model={candidate} retrying once in {PRIMARY_RETRY_DELAY_SECONDS:.1f}s...",
                        flush=True,
                    )
                    time.sleep(PRIMARY_RETRY_DELAY_SECONDS)
                    continue

                # If non-retryable and not a model error, stop immediately unless another model exists.
                if not _is_retryable_error(exc):
                    raise

        if idx + 1 < len(candidate_models):
            next_model = candidate_models[idx + 1]
            retries_used += 1
            msg = (
                f"Failing over from '{candidate}' to '{next_model}' after error: {last_exc}"
            )
            logger.warning(msg)
            print(f"[TRACE Model Failover] {msg}", flush=True)

    assert last_exc is not None
    raise last_exc


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    """Extract and parse a JSON object from model output, stripping any markdown fences."""
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Empty response text from Gemini.")

    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, flags=re.DOTALL)
    if fence_match:
        text = fence_match.group(1).strip()

    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    start_idx = text.find("{")
    end_idx = text.rfind("}")
    if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
        parsed = json.loads(text[start_idx : end_idx + 1])
        if isinstance(parsed, dict):
            return parsed

    raise ValueError(f"Could not extract valid JSON object from response: {text[:200]}")


def _sanitize_nested(obj: Any) -> Any:
    """Defense-in-depth redaction pass over final structured output."""
    if isinstance(obj, str):
        return tools.redact_secrets(obj)
    if isinstance(obj, list):
        return [_sanitize_nested(item) for item in obj]
    if isinstance(obj, dict):
        return {k: _sanitize_nested(v) for k, v in obj.items()}
    return obj


def _build_degraded_fallback(
    scenario_id: str,
    alert_title: str,
    missing_metric: bool,
    fallback_reason: str,
    start_time: float,
    existing_trace: list[dict[str, Any]] | None = None,
    retry_attempts: int = 0,
    input_tokens: int = 0,
    output_tokens: int = 0,
) -> dict[str, Any]:
    """
    Build a deterministic, rule-based metric triage fallback when Gemini is unavailable.

    Never mislabels fallback output as AI-generated analysis.
    """
    trace: list[dict[str, Any]] = list(existing_trace or [])
    step_num = len(trace)

    available = tools.list_available_metrics(missing_metric_mode=missing_metric)
    step_num += 1
    trace.append(
        {
            "step_num": step_num,
            "tool_name": "list_available_metrics",
            "args": {"missing_metric_mode": missing_metric},
            "result_summary": _summarize_tool_result(
                "list_available_metrics",
                {"missing_metric_mode": missing_metric},
                available,
            ),
        }
    )

    queried_metrics: list[dict[str, Any]] = []
    for item in available.get("metrics", []):
        svc = item["service"]
        metric_name = item["metric_name"]
        stats = tools.query_metric(service=svc, metric_name=metric_name)
        step_num += 1
        trace.append(
            {
                "step_num": step_num,
                "tool_name": "query_metric",
                "args": {"service": svc, "metric_name": metric_name},
                "result_summary": _summarize_tool_result(
                    "query_metric",
                    {"service": svc, "metric_name": metric_name},
                    stats,
                ),
            }
        )
        if stats.get("found"):
            queried_metrics.append(stats)

    queried_metrics.sort(key=lambda m: abs(float(m.get("delta_pct", 0.0))), reverse=True)

    top_anomalies: list[dict[str, Any]] = []
    for m in queried_metrics[:5]:
        abs_delta = abs(float(m["delta_pct"]))
        severity = "CRITICAL" if abs_delta >= 100.0 else ("WARNING" if abs_delta >= 25.0 else "NORMAL")
        top_anomalies.append(
            {
                "service": m["service"],
                "metric_name": m["metric_name"],
                "baseline_avg": m["baseline_avg"],
                "incident_avg": m["incident_avg"],
                "incident_p99": m["incident_p99"],
                "delta_pct": m["delta_pct"],
                "severity": severity,
            }
        )

    # Prefer the highest anomalous non-gateway service as primary suspect if available.
    anomalous_only = [a for a in top_anomalies if abs(a["delta_pct"]) >= 25.0]
    non_gateway = [a for a in anomalous_only if a["service"] != "api-gateway"]
    primary = non_gateway[0] if non_gateway else (anomalous_only[0] if anomalous_only else (top_anomalies[0] if top_anomalies else None))

    suspect_service = primary["service"] if primary else "unknown"
    if primary:
        root_cause_title = (
            f"[Deterministic Triage Fallback — Non-AI] Top metric anomaly on "
            f"{primary['service']}.{primary['metric_name']} "
            f"({primary['baseline_avg']} -> {primary['incident_avg']}, "
            f"delta {primary['delta_pct']:+.2f}%)"
        )
    else:
        root_cause_title = (
            "[Deterministic Triage Fallback — Non-AI] No metric anomalies detected"
        )

    observed: list[str] = [
        (
            f"[Deterministic Metric Query] {a['service']}.{a['metric_name']}: "
            f"baseline_avg={a['baseline_avg']}, incident_avg={a['incident_avg']}, "
            f"incident_p99={a['incident_p99']} ({a['delta_pct']:+.2f}%)"
        )
        for a in top_anomalies
    ]

    citations: list[dict[str, str]] = [
        {
            "id": f"D{idx + 1}",
            "source_type": "metric",
            "service": a["service"],
            "reference": f"metrics.{a['service']}.{a['metric_name']}",
            "snippet": (
                f"baseline_avg={a['baseline_avg']}, incident_avg={a['incident_avg']}, "
                f"incident_p99={a['incident_p99']}, delta_pct={a['delta_pct']:+.2f}%"
            ),
        }
        for idx, a in enumerate(top_anomalies)
    ]

    ruled_out: list[dict[str, str]] = []
    seen_services: set[str] = set()
    for m in queried_metrics:
        svc = m["service"]
        if svc == suspect_service or svc in seen_services:
            continue
        if abs(float(m["delta_pct"])) < 15.0:
            seen_services.add(svc)
            ruled_out.append(
                {
                    "service": svc,
                    "reason": (
                        f"Deterministic metric triage observed minimal change on "
                        f"{m['metric_name']} ({m['delta_pct']:+.2f}%)."
                    ),
                }
            )

    observability_gaps = [
        "AI causal reasoning unavailable: Gemini API returned HTTP 429 / rate limit or error; showing deterministic metric triage only."
    ]
    if missing_metric:
        observability_gaps.append(
            "Uninstrumented telemetry gap active (missing_metric_mode=True); internal queue wait metrics may be absent."
        )

    duration_ms = round((time.perf_counter() - start_time) * 1000.0, 2)

    return _sanitize_nested(
        {
            "status": "degraded_fallback",
            "banner": FALLBACK_BANNER,
            "is_ai_generated": False,
            "fallback_reason": fallback_reason,
            "scenario_id": scenario_id,
            "alert_title": alert_title,
            "model": MODEL_NAME,
            "root_cause_service": suspect_service,
            "root_cause_title": root_cause_title,
            "confidence_score": 25 if missing_metric else 35,
            "uncertainty_reason": (
                "Gemini AI investigation could not complete due to rate limiting / API failure. "
                "Output is a deterministic rule-based metric anomaly triage fallback, NOT AI root-cause analysis."
            ),
            "epistemic_breakdown": {
                "observed": observed,
                "inferred": [],
                "hypotheses": [
                    f"Deterministic heuristic suggests inspecting '{suspect_service}' first based on largest metric delta; full AI causal analysis is pending Gemini API recovery."
                ],
            },
            "ruled_out_causes": ruled_out,
            "citations": citations,
            "observability_gaps": observability_gaps,
            "proposed_remediation": {
                "action_title": f"Manual SRE inspection of {suspect_service} (Deterministic Fallback)",
                "dry_run_command": f"kubectl get pods -l app={suspect_service} && kubectl logs -l app={suspect_service} --tail=100",
                "risk_level": "LOW",
                "expected_impact": "Read-only diagnostic inspection only; automated remediation is withheld while AI reasoning is in degraded fallback mode.",
            },
            "top_metric_anomalies": top_anomalies,
            "investigation_trace": trace,
            "retry_attempts": retry_attempts,
            "duration_ms": duration_ms,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "estimated_cost_usd": _estimate_cost_usd(input_tokens, output_tokens),
        }
    )


def investigate(
    scenario_id: str,
    alert_title: str = "",
    simulate_429: bool = False,
    missing_metric: bool = False,
) -> dict[str, Any]:
    """Run an iterative SRE incident investigation using Gemini 3.8 Flash and bounded tools."""
    start_time = time.perf_counter()
    investigation_trace: list[dict[str, Any]] = []
    total_input_tokens = 0
    total_output_tokens = 0
    total_retries = 0

    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not simulate_429 and not api_key:
        logger.warning("GEMINI_API_KEY not configured; returning deterministic triage fallback.")
        return _build_degraded_fallback(
            scenario_id=scenario_id,
            alert_title=alert_title,
            missing_metric=missing_metric,
            fallback_reason="GEMINI_API_KEY is not set in environment or .env file.",
            start_time=start_time,
        )

    try:
        client = genai.Client(
            api_key=api_key or "simulated-429-key",
            http_options=types.HttpOptions(timeout=GEMINI_TIMEOUT_MS),
        )
    except Exception as exc:
        logger.exception("Failed to initialize Gemini client: %s", exc)
        return _build_degraded_fallback(
            scenario_id=scenario_id,
            alert_title=alert_title,
            missing_metric=missing_metric,
            fallback_reason=f"Gemini client initialization failed: {exc}",
            start_time=start_time,
        )

    tool_declarations = _build_gemini_tool_declarations()
    tool_config = types.GenerateContentConfig(
        system_instruction=SYSTEM_PROMPT,
        tools=tool_declarations,
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        temperature=0.1,
    )

    user_prompt = (
        f"Investigate the active production incident.\n"
        f"- Scenario ID: {scenario_id}\n"
        f"- Alert Title: {alert_title or 'Active SLO/Error Alert'}\n\n"
        "Begin by calling `list_available_metrics` to discover all instrumented metrics, "
        "then query anomalous metrics, inspect logs, and check traces and recent changes "
        "to determine the true root cause and rule out red herrings. "
        "Return ONLY the final strict JSON object when ready."
    )

    contents: list[Any] = [
        types.Content(role="user", parts=[types.Part.from_text(text=user_prompt)])
    ]

    final_text: str | None = None
    active_model = MODEL_NAME

    try:
        for turn in range(MAX_TOOL_TURNS):
            response, retries, active_model = _call_gemini_with_backoff(
                client=client,
                contents=contents,
                config=tool_config,
                simulate_429=simulate_429,
                model_name=active_model,
            )
            total_retries += retries

            usage = getattr(response, "usage_metadata", None)
            if usage is not None:
                total_input_tokens += int(getattr(usage, "prompt_token_count", 0) or 0)
                cand_tokens = int(getattr(usage, "candidates_token_count", 0) or 0)
                thought_tokens = int(getattr(usage, "thoughts_token_count", 0) or 0)
                total_output_tokens += cand_tokens + thought_tokens

            function_calls = getattr(response, "function_calls", None) or []

            if not function_calls:
                final_text = getattr(response, "text", "") or ""
                break

            candidates = getattr(response, "candidates", None) or []
            if candidates and candidates[0].content is not None:
                contents.append(candidates[0].content)

            response_parts: list[types.Part] = []
            for fc in function_calls:
                tool_name = fc.name
                raw_args = dict(fc.args or {})
                clean_args, raw_result, response_payload = _execute_tool(
                    tool_name=tool_name,
                    raw_args=raw_args,
                    missing_metric=missing_metric,
                )
                step_num = len(investigation_trace) + 1
                investigation_trace.append(
                    {
                        "step_num": step_num,
                        "tool_name": tool_name,
                        "args": clean_args,
                        "result_summary": _summarize_tool_result(
                            tool_name, clean_args, raw_result
                        ),
                    }
                )
                response_parts.append(
                    types.Part.from_function_response(
                        name=tool_name,
                        response=response_payload,
                    )
                )

            contents.append(types.Content(role="user", parts=response_parts))
            logger.info(
                "Completed tool turn %d/%d (%d tool calls).",
                turn + 1,
                MAX_TOOL_TURNS,
                len(function_calls),
            )

        # If max tool turns reached without a final JSON answer, perform one final synthesis call.
        if final_text is None:
            contents.append(
                types.Content(
                    role="user",
                    parts=[
                        types.Part.from_text(
                            text=(
                                "You have reached the maximum tool-call budget. "
                                "Synthesize all evidence gathered so far and return ONLY "
                                "the strict JSON investigation report now."
                            )
                        )
                    ],
                )
            )
            synthesis_config = types.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT,
                response_mime_type="application/json",
                response_schema=InvestigationReport,
                temperature=0.1,
            )
            synthesis_response, retries, active_model = _call_gemini_with_backoff(
                client=client,
                contents=contents,
                config=synthesis_config,
                simulate_429=simulate_429,
                model_name=active_model,
            )
            total_retries += retries
            usage = getattr(synthesis_response, "usage_metadata", None)
            if usage is not None:
                total_input_tokens += int(getattr(usage, "prompt_token_count", 0) or 0)
                cand_tokens = int(getattr(usage, "candidates_token_count", 0) or 0)
                thought_tokens = int(getattr(usage, "thoughts_token_count", 0) or 0)
                total_output_tokens += cand_tokens + thought_tokens
            final_text = getattr(synthesis_response, "text", "") or ""

        # Parse and validate strict JSON schema; if formatting drifted, run 1 structured repair call.
        try:
            raw_report = _extract_json_object(final_text)
            validated = InvestigationReport.model_validate(raw_report)
        except (ValueError, ValidationError) as parse_exc:
            logger.warning("Initial Gemini response failed strict JSON validation: %s", parse_exc)
            repair_contents = list(contents) + [
                types.Content(
                    role="user",
                    parts=[
                        types.Part.from_text(
                            text=(
                                "Reformat your investigation findings into a single strict JSON "
                                "object matching the required schema exactly. Do not add markdown."
                            )
                        )
                    ],
                )
            ]
            repair_config = types.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT,
                response_mime_type="application/json",
                response_schema=InvestigationReport,
                temperature=0.0,
            )
            repair_response, retries, active_model = _call_gemini_with_backoff(
                client=client,
                contents=repair_contents,
                config=repair_config,
                simulate_429=simulate_429,
                model_name=active_model,
            )
            total_retries += retries
            usage = getattr(repair_response, "usage_metadata", None)
            if usage is not None:
                total_input_tokens += int(getattr(usage, "prompt_token_count", 0) or 0)
                cand_tokens = int(getattr(usage, "candidates_token_count", 0) or 0)
                thought_tokens = int(getattr(usage, "thoughts_token_count", 0) or 0)
                total_output_tokens += cand_tokens + thought_tokens
            raw_report = _extract_json_object(getattr(repair_response, "text", "") or "")
            validated = InvestigationReport.model_validate(raw_report)

    except Exception as exc:
        logger.warning(
            "Gemini investigation failed after retries (%s); returning degraded fallback.",
            exc,
        )
        print(
            f"[TRACE Degraded Fallback] Gemini investigation failed (model={active_model}): {exc}",
            flush=True,
        )
        return _build_degraded_fallback(
            scenario_id=scenario_id,
            alert_title=alert_title,
            missing_metric=missing_metric,
            fallback_reason=str(exc),
            start_time=start_time,
            existing_trace=investigation_trace,
            retry_attempts=total_retries or MAX_RETRIES,
            input_tokens=total_input_tokens,
            output_tokens=total_output_tokens,
        )

    duration_ms = round((time.perf_counter() - start_time) * 1000.0, 2)
    report_dict = validated.model_dump()

    return _sanitize_nested(
        {
            "status": "completed",
            "banner": None,
            "is_ai_generated": True,
            "scenario_id": scenario_id,
            "alert_title": alert_title,
            "model": active_model,
            **report_dict,
            "investigation_trace": investigation_trace,
            "retry_attempts": total_retries,
            "duration_ms": duration_ms,
            "input_tokens": total_input_tokens,
            "output_tokens": total_output_tokens,
            "estimated_cost_usd": _estimate_cost_usd(
                total_input_tokens, total_output_tokens
            ),
        }
    )
