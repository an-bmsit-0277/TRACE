"""FastAPI backend server for TRACE (AI Incident Investigation for Cloud-Native Systems)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException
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
EVAL_RESULTS_PATH = (BASE_DIR / "../eval/results.json").resolve()
SIMULATOR_BASE_URL = "http://localhost:8001"


class InvestigateRequest(BaseModel):
    scenario_id: str
    alert_title: str = ""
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
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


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
    try:
        return agent.investigate(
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


@app.post("/api/approve-action")
def approve_action(payload: ApproveActionRequest) -> dict[str, Any]:
    if not payload.approved:
        logger.info("Action blocked by SRE (scenario_id=%s)", payload.scenario_id)
        return {
            "status": "blocked",
            "scenario_id": payload.scenario_id,
            "message": "Action blocked by SRE",
        }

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
    uvicorn.run(app, host="0.0.0.0", port=8000)
