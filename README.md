# TRACE — Telemetry-driven Root Cause Analysis & Causal Exploration

> **CODERED '26 — Niveus Solutions PS-02: AI Incident Investigation for Cloud-Native Systems**  
> Built by **Sai Samarth** (Team Leader), **Anant Mavi**, **Harsh Vardhan**, and **Yatin Arora**

TRACE is an AI-assisted root-cause localization workbench for on-call Site Reliability Engineers (SREs). Instead of dumping raw logs into a generic chat box or letting an LLM mutate production autonomously, TRACE runs a bounded, hypothesis-driven tool-calling loop over read-only telemetry (`metrics`, `logs`, `traces`, and `changes`), redacts secrets before aggregation, separates **Observed / Inferred / Hypothesis** claims with clickable citations, and gates every remediation behind explicit human approval and post-action verification.

---

## Architecture Overview

| Component | Path | Port | Role |
| :--- | :--- | :--- | :--- |
| **Fault & Telemetry Simulator** | `services/simulator.py` | `8001` | Simulates 4 core microservices (`api-gateway -> auth-service -> order-service -> payment-service`, plus `inventory-service` red-herring deploy), injects reproducible faults into `shared/telemetry.db`, and executes recovery verification with scenario-specific before/after metrics. |
| **Investigation Backend & Agent** | `backend/main.py`, `backend/agent.py`, `backend/tools.py` | `8000` | Connects read-only (`?mode=ro`) to `shared/telemetry.db`, enforces pre-aggregation secret redaction, exposes 4 bounded tools to **`gemini-3.8-flash`** (`google-genai` SDK, max 6 tool-call turns, 3-retry exponential backoff + deterministic HTTP 429 fallback), and enforces server-side remediation approval guards (`HTTP 409` on missing/stale/fallback/duplicate approvals). |
| **SRE Console Frontend** | `frontend/` | `5173` | React + Vite + Tailwind CSS dark-mode console with scenario triggers, chaos toggles (`simulate_429`, `missing_metric`), live tool-call timeline, epistemic breakdown tabs, clickable citation inspector, human approve/block gate, and Baseline Benchmark & Scope view. |
| **Evaluation Harness** | `eval/evaluate.py` | CLI | Runs 9 automated trials (3 scenarios × 3 trials) comparing TRACE against a single raw-log `gemini-3.8-flash` baseline and writes measured results to `eval/results.json`. |

---

## Security & Reliability Guardrails

- **Read-Only Telemetry Access:** `backend/tools.py` opens `shared/telemetry.db` strictly in SQLite URI read-only mode (`?mode=ro`), making telemetry mutation impossible during investigation.
- **Pre-Aggregation Secret Redaction:** Every string column (`message`, `error_msg`, `description`, `diff`) is passed through `redact_secrets()` immediately on SQLite row fetch—before any grouping, aggregation, summary generation, or Gemini prompt construction. Patterns masked as `[REDACTED_SECRET]`: `sk_live_*`, `sk_test_*`, `Bearer *`, `api_key=*`, and `password=*`.
- **Server-Side Human Approval Gate (`POST /api/approve-action`):** Remediation is never executed autonomously. Approving an action requires an explicit SRE `approved: true` call matching the latest completed, AI-generated investigation for the active scenario; attempts after `degraded_fallback`, stale scenarios, no prior investigation, or duplicate approvals are rejected with **HTTP 409 Conflict**.
- **Bounded Cost & Rate-Limit Resilience:** `gemini-3.8-flash` runs with a maximum of 6 tool-call turns, bounded aggregated tool outputs (max 8 logs, aggregated metrics/spans), and 3-retry bounded exponential backoff. On persistent HTTP 429 (or `simulate_429: true`), TRACE surfaces an explicit non-AI deterministic metric triage banner (`is_ai_generated: false`) and blocks automated remediation.

---

## Prerequisites & Setup (Windows PowerShell)

### 1. Python Environment & Dependencies
From the repository root:

```powershell
python -m venv backend\venv
.\backend\venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. Configure `GEMINI_API_KEY` (Free Tier)
Obtain a Free-tier API key from [Google AI Studio](https://aistudio.google.com/apikey) and create a `.env` file in the repository root (already gitignored—**never commit `.env` or real API keys**):

```powershell
Set-Content -Path .env -Value "GEMINI_API_KEY=your_gemini_api_key_here"
```

*(Note: `backend/agent.py` and `eval/evaluate.py` load `../.env` at the repository root first and also fall back to `backend/.env` if present.)*

### 3. Install Frontend Dependencies

```powershell
cd frontend
npm install
cd ..
```

---

## Running All 3 Services (Windows PowerShell)

Start each service in its own PowerShell terminal from the repository root:

**Terminal 1 — Fault & Telemetry Simulator (Port `8001`):**
```powershell
cd services
..\backend\venv\Scripts\python.exe simulator.py
```

**Terminal 2 — Investigation Backend API (Port `8000`):**
```powershell
cd backend
.\venv\Scripts\python.exe main.py
```

**Terminal 3 — SRE Console Frontend (Port `5173`):**
```powershell
cd frontend
npm run dev
```

Open **http://localhost:5173** in your browser.

Quick health checks:
```powershell
Invoke-RestMethod http://localhost:8001/health
Invoke-RestMethod http://localhost:8000/health
```

---

## Running the 9-Trial Evaluation Benchmark

With both the Simulator (`:8001`) and Investigation Backend (`:8000`) running, run the automated 9-trial benchmark (3 scenarios × 3 runs) from the repository root:

```powershell
.\backend\venv\Scripts\python.exe eval\evaluate.py
```

This compares **Method A (TRACE tool-connected `gemini-3.8-flash`)** against **Method B (Single raw-log `gemini-3.8-flash` prompt baseline)**, prints a summary table to stdout, and writes genuine measured results (including any misses or fallbacks) to `eval/results.json`. Click **Refresh** in the **Baseline Benchmark & Scope** tab on the frontend to load the measured results from `GET /api/eval-results`.

---

## Reproducible Fault Scenarios

| Scenario ID | Ground-Truth Root Cause | Key Telemetry Signal & Verification |
| :--- | :--- | :--- |
| `queue_bottleneck` *(Hero Demo)* | `order-service` | `WORKER_CONCURRENCY=1` starves workers while CPU (`32%`) and memory (`44%`) stay normal. `worker_queue_wait_ms` spikes `18ms -> 1850ms`; `inventory-service` v2.4.1 deploy is a red herring. Recovery verifies `order-service.worker_queue_wait_ms` and `api-gateway.p99_latency_ms`. |
| `payment_latency` | `payment-service` | Upstream PSP adds `2400ms+` delay (`payment_external_latency_ms: 90ms -> 2450ms`), cascading into HTTP 504s (`http_504_rate: 0% -> 42.5%`). Debug logs include `api_key=sk_live_9988776655` to verify pre-aggregation redaction. Recovery verifies `payment_external_latency_ms` and `http_504_rate`. |
| `bad_config` | `auth-service` | `CONFIG_UPDATE` sets `JWT_TTL_SECONDS` from `3600` to `0`, causing immediate token expiry (`auth_401_rate: 0.1% -> 78.0%`). Recovery verifies `auth-service.auth_401_rate` and `api-gateway.p99_latency_ms`. |

---

## Gemini Model Usage

- **Model:** `gemini-3.8-flash` via the official `google-genai` Python SDK (`from google import genai`).
- **Investigation Pattern:** Manual iterative function-calling loop (`automatic_function_calling` disabled, max 6 turns) over 4 bounded tools (`list_available_metrics`, `query_metric`, `search_logs`, `get_traces_and_changes`), concluding with a Pydantic-validated strict JSON report.
- **Telemetry Accounting:** Every investigation records exact `duration_ms`, `input_tokens`, `output_tokens`, `estimated_cost_usd`, `retry_attempts`, and step-by-step `investigation_trace`.

---

## Disclosed Synthetic-Testbed Limitations & Honest Scope

1. **Synthetic Telemetry Store:** Metrics, logs, traces, and change diffs are deterministically generated into local SQLite (`shared/telemetry.db`) by `services/simulator.py` rather than collected from a live Kubernetes cluster.
2. **Single-Fault Isolation:** Each scenario injects one primary root cause (with red-herring noise such as `inventory-service` v2.4.1); simultaneous multi-root production cascades are outside current testbed scope.
3. **Simulated Remediation:** Approving an action calls `POST http://localhost:8001/remediate/{scenario_id}` to emit a `recovered` telemetry window rather than mutating live cluster resources. In production, the 4 tool adapters in `backend/tools.py` swap to read-only Prometheus/Loki/Tempo/ArgoCD APIs (~2–4 hours integration) and the approval endpoint routes to an audited GitOps/kubectl workflow.
4. **Unmeasured Preview Transparency:** Until `eval/evaluate.py` is executed to generate `eval/results.json`, the frontend explicitly flags benchmark panels as **Evaluation Not Yet Run — Illustrative Preview Only (Unmeasured)**.
