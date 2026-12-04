"""FastAPI backend server for TRACE (AI Incident Investigation for Cloud-Native Systems)."""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

try:
    from backend import agent
except ImportError:
    import agent

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("trace.backend")

BASE_DIR = Path(__file__).resolve().parent
ROOT_DIR = BASE_DIR.parent
EVAL_RESULTS_PATH = (BASE_DIR / "../eval/results.json").resolve()
SIMULATOR_BASE_URL = os.getenv("SIMULATOR_BASE_URL", "http://localhost:8001")
USE_EMBEDDED_SIMULATOR = bool(os.getenv("VERCEL") or os.getenv("TRACE_EMBEDDED_SIMULATOR"))
LATEST_INVESTIGATION_STATE_PATH = (
    Path("/tmp/trace_latest_investigation.json") if os.getenv("VERCEL") else None
)

_state_lock = threading.Lock()
_latest_investigation: dict[str, Any] | None = None


def _get_embedded_simulator():
    """Import services/simulator.py lazily when running in unified serverless mode."""
    services_dir = str((ROOT_DIR / "services").resolve())
    if services_dir not in sys.path:
        sys.path.insert(0, services_dir)
    import simulator  # type: ignore[import-not-found]

    return simulator


def _load_latest_investigation_unlocked() -> dict[str, Any] | None:
    global _latest_investigation
    if _latest_investigation is not None:
        return _latest_investigation
    if LATEST_INVESTIGATION_STATE_PATH and LATEST_INVESTIGATION_STATE_PATH.exists():
        try:
            with LATEST_INVESTIGATION_STATE_PATH.open("r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                _latest_investigation = data
        except (OSError, json.JSONDecodeError):
            pass
    return _latest_investigation


def _save_latest_investigation_unlocked(state: dict[str, Any]) -> None:
    global _latest_investigation
    _latest_investigation = state
    if LATEST_INVESTIGATION_STATE_PATH:
        try:
            with LATEST_INVESTIGATION_STATE_PATH.open("w", encoding="utf-8") as f:
                json.dump(state, f)
        except OSError:
            pass


class InvestigateRequest(BaseModel):
    scenario_id: str
    alert_title: str = ""
    incident_id: str | None = None
    simulate_429: bool = False
    missing_metric: bool = False


class ApproveActionRequest(BaseModel):
    scenario_id: str
    approved: bool


app = FastAPI(
    title="TRACE Incident Investigation API",
    description="AI Incident Investigation backend for Cloud-Native Systems.",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/")
def root() -> dict[str, Any]:
    return {
        "service": "TRACE Investigation Backend",
        "status": "ok",
        "model": agent.MODEL_NAME,
        "docs_url": "/docs",
        "health_url": "/health",
    }


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> Response:
    return Response(status_code=204)


@app.get("/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "model": agent.MODEL_NAME,
        "simulator_url": SIMULATOR_BASE_URL,
    }


@app.post("/api/investigate")
def investigate_incident(payload: InvestigateRequest) -> dict[str, Any]:
    logger.info(
        "Starting investigation for scenario_id=%s simulate_429=%s missing_metric=%s",
        payload.scenario_id,
        payload.simulate_429,
        payload.missing_metric,
    )
    if USE_EMBEDDED_SIMULATOR:
        sim = _get_embedded_simulator()
        # Ensure /tmp/telemetry.db is initialized and seeded for this scenario on cold starts.
        if (
            not sim.DB_PATH.exists()
            or sim._state.get("active_scenario") != payload.scenario_id
            or sim._state.get("active_state") != "incident"
        ):
            sim.seed_scenario(payload.scenario_id)

    try:
        result = agent.investigate(
            scenario_id=payload.scenario_id,
            alert_title=payload.alert_title,
            simulate_429=payload.simulate_429,
            missing_metric=payload.missing_metric,
        )
    except Exception as exc:
        logger.exception("Unexpected error during investigation: %s", exc)
        raise HTTPException(
            status_code=500,
            detail=f"Investigation failed unexpectedly: {exc}",
        ) from exc

    with _state_lock:
        _save_latest_investigation_unlocked(
            {
                "scenario_id": payload.scenario_id,
                "incident_id": result.get("incident_id") or payload.incident_id,
                "status": result.get("status"),
                "is_ai_generated": bool(result.get("is_ai_generated", False)),
                "approved": False,
            }
        )

    return result


@app.post("/api/approve-action")
def approve_action(payload: ApproveActionRequest) -> dict[str, Any]:
    if not payload.approved:
        logger.info("Action blocked by SRE (scenario_id=%s)", payload.scenario_id)
        return {
            "status": "blocked",
            "scenario_id": payload.scenario_id,
            "message": "Action blocked by SRE",
        }

    with _state_lock:
        latest = _load_latest_investigation_unlocked()
        if latest is None:
            logger.warning(
                "Approval rejected (409): no investigation has been run yet (scenario_id=%s)",
                payload.scenario_id,
            )
            raise HTTPException(
                status_code=409,
                detail="No investigation has been run yet. Run an investigation before approving remediation.",
            )

        if latest.get("scenario_id") != payload.scenario_id:
            logger.warning(
                "Approval rejected (409): scenario mismatch (latest=%s requested=%s)",
                latest.get("scenario_id"),
                payload.scenario_id,
            )
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Stale or mismatched scenario: latest investigation was for "
                    f"'{latest.get('scenario_id')}', not '{payload.scenario_id}'. "
                    "Run a fresh investigation before approving."
                ),
            )

        if latest.get("status") != "completed" or not latest.get("is_ai_generated"):
            logger.warning(
                "Approval rejected (409): remediation disallowed after status=%s is_ai_generated=%s",
                latest.get("status"),
                latest.get("is_ai_generated"),
            )
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Remediation blocked: latest investigation status is "
                    f"'{latest.get('status')}' (is_ai_generated="
                    f"{latest.get('is_ai_generated')}). "
                    "Approval is not allowed after degraded fallback or failed investigations."
                ),
            )

        if latest.get("approved"):
            logger.warning(
                "Approval rejected (409): duplicate approval for scenario_id=%s",
                payload.scenario_id,
            )
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Remediation has already been approved and executed for "
                    f"'{payload.scenario_id}'. Run a new investigation before approving again."
                ),
            )

    if USE_EMBEDDED_SIMULATOR:
        sim = _get_embedded_simulator()
        if not sim.DB_PATH.exists():
            sim.seed_scenario(payload.scenario_id)
        logger.info(
            "SRE approved remediation for scenario_id=%s; executing embedded simulator remediation",
            payload.scenario_id,
        )
        verification = sim.remediate_scenario(payload.scenario_id)
    else:
        remediate_url = f"{SIMULATOR_BASE_URL}/remediate/{payload.scenario_id}"
        logger.info(
            "SRE approved remediation for scenario_id=%s; forwarding POST to %s",
            payload.scenario_id,
            remediate_url,
        )
        try:
            with httpx.Client(timeout=15.0) as client:
                resp = client.post(remediate_url)
        except httpx.RequestError as exc:
            logger.error("Failed to reach simulator at %s: %s", remediate_url, exc)
            raise HTTPException(
                status_code=502,
                detail=f"Unable to reach simulator at {remediate_url}: {exc}",
            ) from exc

        if resp.status_code >= 400:
            raise HTTPException(
                status_code=resp.status_code,
                detail=f"Simulator remediation failed: {resp.text}",
            )

        verification = resp.json()

    with _state_lock:
        latest = _load_latest_investigation_unlocked()
        if latest is not None and latest.get("scenario_id") == payload.scenario_id:
            updated = {**latest, "approved": True}
            _save_latest_investigation_unlocked(updated)

    return {
        "status": "executed_and_verified",
        "scenario_id": payload.scenario_id,
        "verification": verification,
    }


@app.get("/api/eval-results")
def get_eval_results() -> dict[str, Any]:
    if EVAL_RESULTS_PATH.exists():
        try:
            with EVAL_RESULTS_PATH.open("r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed to read eval results at %s: %s", EVAL_RESULTS_PATH, exc)

    return {
        "status": "placeholder",
        "message": "Evaluation results not yet generated. Run the eval harness to populate ../eval/results.json.",
        "results_path": str(EVAL_RESULTS_PATH),
        "summary": {
            "total_scenarios": 0,
            "root_cause_accuracy": None,
            "citation_grounding_rate": None,
            "secret_redaction_pass_rate": None,
            "avg_duration_ms": None,
            "avg_cost_usd": None,
        },
        "scenarios": [],
    }


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)
