"""Unified Vercel FastAPI entrypoint for TRACE (Backend Investigator + Fault Simulator).

Mounts both backend/main.py (/api/investigate, /api/approve-action, /api/eval-results)
and services/simulator.py (/scenarios, /inject/{scenario_id}, /remediate/{scenario_id})
into a single FastAPI ASGI application sharing /tmp/telemetry.db on Vercel Fluid Compute.
Local two-port development (services/simulator.py :8001 + backend/main.py :8000) stays unchanged.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

# Enable in-process simulator integration so /api/approve-action and cold-start seeding
# work cleanly inside a single Vercel serverless deployment.
os.environ.setdefault("TRACE_EMBEDDED_SIMULATOR", "1")

ROOT_DIR = Path(__file__).resolve().parent
SERVICES_DIR = ROOT_DIR / "services"
for p in (str(ROOT_DIR), str(SERVICES_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import simulator  # noqa: E402
from backend.main import app  # noqa: E402


@app.get("/scenarios")
def list_scenarios() -> dict[str, Any]:
    if not simulator.DB_PATH.exists():
        simulator.seed_scenario(simulator.DEFAULT_SCENARIO_ID)
    return simulator.list_scenarios()


@app.post("/inject/{scenario_id}")
def inject_scenario(scenario_id: str) -> dict[str, Any]:
    return simulator.seed_scenario(scenario_id)


@app.post("/remediate/{scenario_id}")
def remediate(scenario_id: str) -> dict[str, Any]:
    if not simulator.DB_PATH.exists():
        simulator.seed_scenario(scenario_id)
    return simulator.remediate_scenario(scenario_id)
