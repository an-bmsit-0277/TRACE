# TRACE — Telemetry-driven Root Cause Analysis & Causal Exploration

> **Single Source of Truth (`PROJECT_CONTEXT.md`)**  
> **Event:** CODERED '26 — Niveus Solutions Problem Statement PS-02 (*AI Incident Investigation for Cloud-Native Systems*)  
> **Team:** **Sai Samarth** (Team Leader — Fault & Telemetry Simulator), **Anant Mavi** (Investigation Backend & Gemini Agent), **Harsh Vardhan** (SRE Console Frontend), **Yatin Arora** (Evaluation Harness & Documentation)

---

## 1. Problem Statement & Judging Guardrails (Niveus PS-02)

### Target User
**On-call Site Reliability Engineer (SRE)** triaging live microservice SLO breaches and alert storms under high cognitive load.

### Chosen Direction
**Root-Cause Localization:** Pinpointing the exact faulty microservice and underlying causal mechanism across a multi-service call graph (rather than merely summarizing logs or alerting on downstream symptoms).

### Operational Bottleneck
During production incidents, symptoms surface at edge entrypoints (e.g., `api-gateway` p99 latency spikes, HTTP 504 cascades, or HTTP 401 surges), while root causes hide deeper in downstream services, internal saturation queues, external dependencies, or recent config rollouts. On-call SREs lose critical minutes manually pivoting across siloed dashboards (metrics), log streams, distributed traces, and deployment/change feeds—often getting distracted by healthy CPU/memory graphs or unrelated deployments (red herrings).

### Measurable Outcome
- **Reduce Mean Time to Diagnosis (MTTD)** compared to manual telemetry correlation and single-pass raw log prompting.
- **Improve Top-1 and Top-3 Root-Cause Localization Accuracy** over a single raw-log `gemini-3.8-flash` baseline prompt across reproducible multi-service incidents.
- **Maintain 100% Human-in-the-Loop (HITL) Governance:** Zero autonomous unapproved changes—every remediation action requires explicit SRE approval (`approved: true`) and returns post-action telemetry verification (`before_p99_ms` vs. `after_p99_ms`).

### Non-Negotiable Guardrails
1. **No Generic Log-Chat Wrappers:** TRACE is a structured, bounded-tool hypothesis-testing investigator that outputs a strict, machine-validated diagnostic schema—not an open-ended chatbot over pasted logs.
2. **No Autonomous Unapproved Changes:** The backend has read-only database access (`mode=ro`) during investigation and exposes only a dry-run remediation proposal until the SRE explicitly clicks **Approve** or **Block** via `POST /api/approve-action`.
3. **Explicit Epistemic Separation:** Every claim is strictly partitioned into:
   - `observed` — Direct telemetry measurements, log snippets, trace spans, or change diffs returned by tools.
   - `inferred` — Causal deductions grounded in observed signals.
   - `hypotheses` — Unconfirmed mechanisms or open possibilities requiring further validation.
4. **Visible Uncertainty & Observability Gaps:** TRACE never invents missing evidence. When an instrumenting signal is absent (demonstrated via `missing_metric: true` hiding `worker_queue_wait_ms`), TRACE must explicitly report an item in `observability_gaps`, lower `confidence_score`, and document why in `uncertainty_reason`.
5. **Strict Pre-Aggregation Secret Redaction:** Sensitive tokens (`sk_live_...`, `sk_test_...`, `Bearer ...`, `api_key=...`, `password=...`) are masked as `[REDACTED_SECRET]` immediately upon SQLite row fetch—strictly before any aggregation, grouping, summary generation, or LLM prompt construction.
6. **Honest Degraded Fallback & Scope Disclosure:** Rate-limit/API failures (`HTTP 429` or `simulate_429: true`) trigger deterministic metric anomaly triage with an explicit non-AI banner (`is_ai_generated: false`)—never mislabeled as AI analysis. Synthetic testbed results are always distinguished from production cluster claims.

---

## 2. Locked-In Tech Stack & Architecture

### High-Level System Architecture

```text
+-------------------------------------------------------------------------+
|               SRE Console (frontend/ — Port 5173 — Harsh)               |
|  React + Vite + Tailwind CSS (Dark-Mode 3-Column Incident Workbench)    |
|  [Triggers & Chaos Toggles] | [Live Tool Trace] | [Epistemic Diagnosis] |
+--------------------+----------------------------------+-----------------+
                     | HTTP/JSON                        | HTTP/JSON
                     v                                  v
+----------------------------------------+   +----------------------------+
|  Fault & Telemetry Simulator           |   | Investigation Backend      |
|  (services/ — Port 8001 — Sai Samarth) |<--| (backend/ — Port 8000 —    |
|  FastAPI: /inject, /remediate          |   |  Anant Mavi)               |
|  Simulates 4-service call graph:       |   | FastAPI + google-genai     |
|  api-gateway -> auth-service           |   | Model: gemini-3.8-flash    |
|              -> order-service          |   | Max 6 tool-call turns      |
|                 -> payment-service     |   | Backoff (3 retries) + 429  |
|                 -> inventory-service   |   | deterministic fallback     |
+--------------------+-------------------+   +-------------+--------------+
                     | Read/Write (WAL)                    | Read-Only (?mode=ro)
                     v                                     | + Pre-Aggregation Redaction
          +------------------------------------------------+-----------+
          |         Shared Telemetry Store (shared/telemetry.db)       |
          |  SQLite Tables: metrics | logs | traces | changes          |
          +------------------------------------------------------------+
                                       ^
                                       | Automated 9-Trial Evaluation (3x3)
          +------------------------------------------------------------+
          |   Evaluation & Docs (eval/ & README.md — Yatin Arora)      |
          |   eval/evaluate.py -> TRACE vs. Raw-Log Baseline           |
          |   Outputs eval/results.json -> served by GET /api/eval-results
          +------------------------------------------------------------+
```

### Component Ownership & Responsibilities

| Layer | Directory / Port | Owner | Stack & Core Responsibilities |
| :--- | :--- | :--- | :--- |
| **Simulated Microservices** | `services/` (`:8001`) | **Sai Samarth** *(Team Leader)* | Python FastAPI simulating the 4-service core topology (`api-gateway -> auth-service -> order-service -> payment-service`, plus `inventory-service` as a red-herring deploy target). Deterministic seeded telemetry generation, fault injection (`POST /inject/{scenario_id}`), and remediation verification (`POST /remediate/{scenario_id}`). |
| **Shared Telemetry Store** | `shared/telemetry.db` | Shared Contract | SQLite (WAL mode) storing `metrics` (`baseline`, `incident`, `recovered`), `logs`, `traces`, and `changes`. Written solely by `services/simulator.py`; read strictly in `mode=ro` by `backend/tools.py`. |
| **Investigation Backend** | `backend/` (`:8000`) | **Anant Mavi** | Python FastAPI + `google-genai` SDK (`gemini-3.8-flash`, Free-tier API key loaded from `../.env`). Enforces read-only SQLite URI access (`?mode=ro`) and **pre-aggregation secret redaction** inside `_fetch_redacted_rows()`. Exposes 4 bounded tools (`list_available_metrics`, `query_metric`, `search_logs`, `get_traces_and_changes`), runs an iterative max-6-turn hypothesis-testing loop, tracks tokens/latency/cost, wraps Gemini calls in bounded exponential backoff (3 retries), and falls back cleanly to deterministic metric anomaly triage on HTTP 429. |
| **SRE Console** | `frontend/` (`:5173`) | **Harsh Vardhan** | React + Vite + Tailwind CSS dark-mode 3-column dashboard: (1) Incident Trigger & Chaos Toggles (`simulate_429`, `missing_metric`), (2) Live Gemini Tool-Calling Trace & Token/Cost Telemetry, (3) Checked Diagnosis with Epistemic Tabs (`Observed` / `Inferred` / `Hypotheses`), Ruled-Out Causes, Clickable Citations Drawer, Human Approve/Block Remediation Gate with Before/After p99 Latency Verification, plus a Baseline Benchmark & Honest Scope view. |
| **Evaluation & Docs** | `eval/` & `README.md` | **Yatin Arora** | `eval/evaluate.py` executing 9 automated trials (3 scenarios × 3 runs) comparing TRACE against a single raw-log `gemini-3.8-flash` baseline prompt on Top-1 root-cause accuracy, MTTD, token usage, estimated cost per incident, and misses; persists results to `eval/results.json`. |

### Critical Security & Reliability Invariants (`backend/`)
- **Read-Only Telemetry Access:** `sqlite3.connect(f"{DB_PATH.as_uri()}?mode=ro", uri=True)` prevents the investigator from mutating telemetry state.
- **Pre-Aggregation Secret Redaction:** `redact_secrets(text: str) -> str` masks `api_key=[a-zA-Z0-9_-]+`, `password=[^\s]+`, `Bearer [a-zA-Z0-9._-]+`, `sk_live_[a-zA-Z0-9]+`, and `sk_test_[a-zA-Z0-9]+` with `[REDACTED_SECRET]` inside the low-level row fetcher before any Python grouping, metric/span summarization, or Gemini prompt serialization occurs.
- **4 Bounded Investigation Tools:**
  1. `list_available_metrics(missing_metric_mode: bool = False) -> dict` — Discovers distinct `(service, metric_name)` pairs; omits `worker_queue_wait_ms` when `missing_metric_mode=True`.
  2. `query_metric(service: str, metric_name: str) -> dict` — Returns aggregated `baseline_avg`, `incident_avg`, `incident_p99`, and `delta_pct` (never dumps raw rows).
  3. `search_logs(service: str, level: str = "ERROR") -> list[dict]` — Returns at most 8 pre-redacted log entries (`id`, `timestamp`, `service`, `level`, `trace_id`, `message`, `window_type`), prioritizing the active incident window.
  4. `get_traces_and_changes(service: str) -> dict` — Returns aggregated `slow_or_failed_spans` and `healthy_spans` (`parent_service -> child_service`, `avg_duration_ms`, `max_duration_ms`, `span_count`, `status`, `sample_trace_id`, redacted `error_msg`) plus pre-redacted rows from `changes`.
- **Resilience to Free-Tier Rate Limits (HTTP 429):** Bounded exponential backoff (3 retries). If `simulate_429: true` or retries fail, returns `status: "degraded_fallback"` with banner `"Gemini API Rate-Limited (HTTP 429) — Showing Deterministic Metric Triage Fallback"`, `is_ai_generated: false`, and deterministic rule-based `top_metric_anomalies`.

---

## 3. Shared Monorepo Structure & Exact API Contracts

### Monorepo Directory Tree

```text
trace-codered26/
├── .env                          # GEMINI_API_KEY=... (gitignored; backend also checks backend/.env)
├── .gitignore
├── PROJECT_CONTEXT.md            # Single source of truth (this document)
├── README.md                     # Setup, demo script, benchmark summary & honest scope
├── shared/
│   └── telemetry.db              # Shared SQLite WAL database (created & seeded by simulator)
├── services/
│   ├── simulator.py              # FastAPI Fault & Telemetry Simulator (Port 8001)
│   └── scenarios.json            # Deterministic definitions for the 3 incident scenarios
├── backend/
│   ├── tools.py                  # Read-only SQLite URI connector, pre-aggregation redaction, 4 tools
│   ├── agent.py                  # Gemini 3.8 Flash iterative loop, backoff & degraded fallback
│   └── main.py                   # FastAPI Investigation API (Port 8000, CORS enabled)
├── frontend/
│   ├── package.json              # React + Vite + Tailwind CSS SRE Console (Port 5173)
│   ├── vite.config.js
│   └── src/                      # 3-column workbench, trace timeline, citations drawer, HITL gate
└── eval/
    ├── evaluate.py               # 9-trial benchmark harness (TRACE vs. raw-log baseline)
    └── results.json              # Generated evaluation metrics served by /api/eval-results
```

### Shared SQLite Schema (`shared/telemetry.db`)

- `metrics(id INTEGER PK, timestamp TEXT, service TEXT, metric_name TEXT, value REAL, window_type TEXT CHECK IN ('baseline','incident','recovered'))`
- `logs(id INTEGER PK, timestamp TEXT, service TEXT, level TEXT, trace_id TEXT, message TEXT, window_type TEXT CHECK IN ('baseline','incident','recovered'))`
- `traces(id INTEGER PK, trace_id TEXT, parent_service TEXT, child_service TEXT, duration_ms REAL, status TEXT, error_msg TEXT, window_type TEXT CHECK IN ('baseline','incident','recovered'))`
- `changes(id INTEGER PK, timestamp TEXT, service TEXT, change_type TEXT, description TEXT, diff TEXT)`

---

### Exact API Contracts

#### 1. `POST http://localhost:8001/inject/{scenario_id}`
Seeds `shared/telemetry.db` with `baseline` (20 rows) and `incident` (20 rows) telemetry plus scenario `changes` for `scenario_id` (`queue_bottleneck` | `payment_latency` | `bad_config`).

- **Request Body:** None
- **Response (`200 OK`):**
```json
{
  "incident_id": "inc-queue_bottleneck-001",
  "scenario_id": "queue_bottleneck",
  "alert_title": "High p99 Latency on api-gateway (2100ms > 500ms SLO)",
  "affected_entry_service": "api-gateway",
  "time_window": {
    "baseline_start": "2026-12-03T16:45:00Z",
    "baseline_end": "2026-12-03T16:51:20Z",
    "incident_start": "2026-12-03T17:00:00Z",
    "incident_end": "2026-12-03T17:06:20Z"
  }
}
```

#### 2. `POST http://localhost:8001/remediate/{scenario_id}`
Writes `recovered` window telemetry (15 rows) into `shared/telemetry.db` and verifies pre- vs. post-remediation `p99_latency_ms`.

- **Request Body:** None
- **Response (`200 OK`):**
```json
{
  "status": "recovered",
  "before_p99_ms": 2100.0,
  "after_p99_ms": 118.0,
  "applied_action": "Scaled order-service WORKER_CONCURRENCY from 1 to 16"
}
```

#### 3. `POST http://localhost:8000/api/investigate`
Executes the iterative `gemini-3.8-flash` root-cause investigation (max 6 tool-call turns) with optional chaos toggles.

- **Request Body:**
```json
{
  "scenario_id": "queue_bottleneck",
  "alert_title": "High p99 Latency on api-gateway (2100ms > 500ms SLO)",
  "simulate_429": false,
  "missing_metric": false
}
```

- **Response (`200 OK` — Completed AI Investigation):**
```json
{
  "status": "completed",
  "banner": null,
  "is_ai_generated": true,
  "scenario_id": "queue_bottleneck",
  "alert_title": "High p99 Latency on api-gateway (2100ms > 500ms SLO)",
  "model": "gemini-3.8-flash",
  "root_cause_service": "order-service",
  "root_cause_title": "Order Worker Pool Starvation (WORKER_CONCURRENCY=1)",
  "confidence_score": 94,
  "uncertainty_reason": "All core telemetry signals aligned; minor residual variance from synthetic sampling window.",
  "epistemic_breakdown": {
    "observed": [
      "order-service.worker_queue_wait_ms spiked from 18.0ms baseline to 1850.0ms incident avg.",
      "order-service cpu_percent (32.0%) and memory_percent (44.0%) remained flat.",
      "CONFIG_UPDATE on order-service changed WORKER_CONCURRENCY from 16 to 1."
    ],
    "inferred": [
      "Single-worker concurrency caused internal request queuing that propagated 1950ms+ delays to api-gateway."
    ],
    "hypotheses": [
      "Restoring WORKER_CONCURRENCY=16 will drain the backlog and return api-gateway p99 latency near 120ms."
    ]
  },
  "ruled_out_causes": [
    {
      "service": "inventory-service",
      "reason": "Recent v2.4.1 deploy is a red herring; order-service -> inventory-service trace spans remained healthy at 35ms OK."
    },
    {
      "service": "auth-service",
      "reason": "api-gateway -> auth-service trace spans remained healthy at 19ms OK."
    }
  ],
  "citations": [
    {
      "id": "C1",
      "source_type": "metric",
      "service": "order-service",
      "reference": "metrics.order-service.worker_queue_wait_ms",
      "snippet": "baseline_avg=17.92, incident_avg=1851.52, incident_p99=1865.34, delta_pct=+10232.14%"
    },
    {
      "id": "C2",
      "source_type": "change",
      "service": "order-service",
      "reference": "changes.order-service.CONFIG_UPDATE",
      "snippet": "- WORKER_CONCURRENCY=16\n+ WORKER_CONCURRENCY=1"
    }
  ],
  "observability_gaps": [],
  "proposed_remediation": {
    "action_title": "Scale order-service WORKER_CONCURRENCY from 1 to 16",
    "dry_run_command": "kubectl set env deployment/order-service WORKER_CONCURRENCY=16 --dry-run=client",
    "risk_level": "LOW",
    "expected_impact": "Eliminates worker queue starvation and restores api-gateway p99 latency from ~2100ms to ~120ms."
  },
  "investigation_trace": [
    {
      "step_num": 1,
      "tool_name": "list_available_metrics",
      "args": { "missing_metric_mode": false },
      "result_summary": "Found 4 metrics across 2 services: api-gateway.p99_latency_ms, order-service.cpu_percent, order-service.memory_percent, order-service.worker_queue_wait_ms"
    }
  ],
  "retry_attempts": 0,
  "duration_ms": 2450.12,
  "input_tokens": 1840,
  "output_tokens": 420,
  "estimated_cost_usd": 0.000528
}
```

- **Response (`200 OK` — Degraded Fallback when `simulate_429: true` or HTTP 429 retries fail):**
```json
{
  "status": "degraded_fallback",
  "banner": "Gemini API Rate-Limited (HTTP 429) — Showing Deterministic Metric Triage Fallback",
  "is_ai_generated": false,
  "fallback_reason": "Simulated HTTP 429 RESOURCE_EXHAUSTED from Gemini API",
  "scenario_id": "queue_bottleneck",
  "alert_title": "High p99 Latency on api-gateway (2100ms > 500ms SLO)",
  "model": "gemini-3.8-flash",
  "root_cause_service": "order-service",
  "root_cause_title": "[Deterministic Triage Fallback — Non-AI] Top metric anomaly on order-service.worker_queue_wait_ms (...)",
  "confidence_score": 35,
  "uncertainty_reason": "Gemini AI investigation could not complete due to rate limiting / API failure. Output is a deterministic rule-based metric anomaly triage fallback, NOT AI root-cause analysis.",
  "epistemic_breakdown": { "observed": ["..."], "inferred": [], "hypotheses": ["..."] },
  "ruled_out_causes": [],
  "citations": [],
  "observability_gaps": ["AI causal reasoning unavailable: Gemini API returned HTTP 429 / rate limit or error; showing deterministic metric triage only."],
  "proposed_remediation": {
    "action_title": "Manual SRE inspection of order-service (Deterministic Fallback)",
    "dry_run_command": "kubectl get pods -l app=order-service && kubectl logs -l app=order-service --tail=100",
    "risk_level": "LOW",
    "expected_impact": "Read-only diagnostic inspection only; automated remediation is withheld while AI reasoning is in degraded fallback mode."
  },
  "top_metric_anomalies": [
    {
      "service": "order-service",
      "metric_name": "worker_queue_wait_ms",
      "baseline_avg": 17.92,
      "incident_avg": 1851.52,
      "incident_p99": 1865.34,
      "delta_pct": 10232.14,
      "severity": "CRITICAL"
    }
  ],
  "investigation_trace": [],
  "retry_attempts": 3,
  "duration_ms": 148.5,
  "input_tokens": 0,
  "output_tokens": 0,
  "estimated_cost_usd": 0.0
}
```

#### 4. `POST http://localhost:8000/api/approve-action`
Human-in-the-loop gate controlling whether a proposed remediation is blocked or forwarded to the simulator.

- **Request Body:**
```json
{
  "scenario_id": "queue_bottleneck",
  "approved": true
}
```

- **Response (`approved: false` — Logs `"Action blocked by SRE"`):**
```json
{
  "status": "blocked",
  "scenario_id": "queue_bottleneck",
  "message": "Action blocked by SRE"
}
```

- **Response (`approved: true` — Forwards `POST http://localhost:8001/remediate/{scenario_id}`):**
```json
{
  "status": "executed_and_verified",
  "scenario_id": "queue_bottleneck",
  "verification": {
    "status": "recovered",
    "before_p99_ms": 2100.0,
    "after_p99_ms": 118.0,
    "applied_action": "Scaled order-service WORKER_CONCURRENCY from 1 to 16"
  }
}
```

#### 5. `GET http://localhost:8000/api/eval-results`
Reads and returns `../eval/results.json` if present; otherwise returns a structured placeholder response.

- **Response (`200 OK` when `eval/results.json` is not yet generated):**
```json
{
  "status": "placeholder",
  "message": "Evaluation results not yet generated. Run the eval harness to populate ../eval/results.json.",
  "results_path": ".../eval/results.json",
  "summary": {
    "total_scenarios": 0,
    "root_cause_accuracy": null,
    "citation_grounding_rate": null,
    "secret_redaction_pass_rate": null,
    "avg_duration_ms": null,
    "avg_cost_usd": null
  },
  "scenarios": []
}
```

---

## 4. The 3 Reproducible Fault Scenarios & Ground Truth

All 3 scenarios are defined deterministically in `services/scenarios.json` and seeded via `services/simulator.py`.

| Scenario ID | Alert Symptom (Entrypoint) | Ground-Truth Root Cause Service | Key Signals & Hidden Traps | Ground-Truth Remediation & Verification |
| :--- | :--- | :--- | :--- | :--- |
| **`queue_bottleneck`** *(Hero Demo)* | `High p99 Latency on api-gateway (2100ms > 500ms SLO)` | **`order-service`** | `order-service` worker pool starved by `CONFIG_UPDATE` (`WORKER_CONCURRENCY=16 -> 1`). Standard CPU (`32%`) and memory (`44%`) appear completely normal. Hidden domain metric `worker_queue_wait_ms` spikes from **18ms → 1850ms**. Includes red-herring `DEPLOY` on `inventory-service` (`v2.4.0 -> v2.4.1`) whose traces stay healthy at 35ms `OK`. In `missing_metric: true` mode, `worker_queue_wait_ms` is omitted so TRACE must surface an Observability Gap and lower confidence. | Scale `order-service` `WORKER_CONCURRENCY` from `1` back to `16`. Verifies `api-gateway` p99 drops **2100ms → 118ms**. |
| **`payment_latency`** *(Cascade + Redaction Test)* | `HTTP 504 Gateway Timeout Surge on api-gateway (p99=2580ms)` | **`payment-service`** | Upstream external payment gateway (`pay-v2.vendor.internal/v2`) adds a **2400ms+** delay, spiking `payment_external_latency_ms` (**90ms → 2450ms**) and `api-gateway` `http_504_rate` (**0% → 42.5%**) across `api-gateway -> order-service -> payment-service` while `payment-service` CPU stays flat (`28% → 29.5%`). **Security Verification:** `payment-service` `DEBUG` logs intentionally contain `api_key=sk_live_9988776655`, verifying pre-aggregation redaction replaces it with `[REDACTED_SECRET]` before reaching Gemini or the UI. | Fail over `payment-service` to secondary payment gateway with circuit breaker enabled. Verifies p99 drops **2580ms → 124ms**. |
| **`bad_config`** *(Config Regression)* | `Authentication 401 Spike on api-gateway (auth_401_rate=78%)` | **`auth-service`** | Recent `CONFIG_UPDATE` on `auth-service` changed `JWT_TTL_SECONDS` from **`3600` → `0`**, causing every newly issued token to expire immediately upon validation. `auth_401_rate` jumps **0.1% → 78.0%**, `api-gateway` p99 rises **110ms → 340ms**, and `api-gateway -> auth-service` spans fail with `HTTP_401`. | Roll back `auth-service` `JWT_TTL_SECONDS` from `0` to `3600`. Verifies p99 returns **340ms → 112ms** and 401 rate returns to `0.1%`. |

---

## 5. Run Commands, Success Criteria Projections & Honest Scope

### Exact PowerShell Run Commands (Windows)

Run each server in its own PowerShell terminal from the repository root:

**1. Start Fault & Telemetry Simulator (Port 8001):**
```powershell
cd services
..\backend\venv\Scripts\python.exe simulator.py
```

**2. Start TRACE Investigation Backend (Port 8000):**
```powershell
cd backend
.\venv\Scripts\python.exe main.py
```

**3. Start SRE Console Frontend (Port 5173):**
```powershell
cd frontend
npm install
npm run dev
```

**4. Run 9-Trial Evaluation Benchmark (`eval/evaluate.py`):**
*(Ensure both Port 8001 and Port 8000 are running first.)*
```powershell
cd eval
..\backend\venv\Scripts\python.exe evaluate.py
```

*(Quick smoke checks via PowerShell once servers are running:)*
```powershell
Invoke-RestMethod http://localhost:8001/health
Invoke-RestMethod http://localhost:8000/health
```

---

### Production Scaling Projections & Roadmap

- **Time to Production Integration (~2–4 hours):** Because `backend/tools.py` isolates all telemetry access behind 4 read-only query functions (`list_available_metrics`, `query_metric`, `search_logs`, `get_traces_and_changes`), replacing the SQLite adapter with read-only adapters for **Prometheus / PromQL**, **OpenTelemetry / Jaeger / Tempo**, **Loki / Cloud Logging**, and **GitOps / ArgoCD change feeds** requires zero changes to the agent reasoning loop, epistemic schema, or frontend UI.
- **Cost & Token Scaling (~$0.002–$0.008 per incident):** Because TRACE aggregates metrics (`baseline_avg`, `incident_avg`, `incident_p99`, `delta_pct`), groups trace spans by edge (`parent_service -> child_service`), and bounds log queries to 8 rows on the backend *before* sending context to Gemini, token growth scales **sub-linearly** with cluster traffic volume (unlike raw-log prompting, which blows up context limits and token cost linearly with request rate).
- **Next-Stage Validation Target:** Validate TRACE on the **11-service Google Online Boutique** microservices demo with live OpenTelemetry instrumentation, real chaos-mesh fault injection, and multi-hop concurrent failures.

### Honest Scope & Synthetic Testbed Limitations

To uphold judging transparency (Niveus PS-02), the following assumptions and boundaries are explicitly disclosed in both the SRE Console and `README.md`:
1. **Synthetic Telemetry Store:** Current benchmark metrics, logs, traces, and change diffs are deterministically generated by `services/simulator.py` into `shared/telemetry.db` rather than scraped from a live Kubernetes cluster.
2. **Single-Fault Active Window:** Each simulated injection exercises one primary fault mechanism (with intentional red herrings such as `inventory-service` v2.4.1), whereas production incidents can involve simultaneous cascading failures or noisy multi-tenant traffic.
3. **Simulated Remediation Execution:** Clicking **Approve** in the HITL gate calls `POST http://localhost:8001/remediate/{scenario_id}` to inject a `recovered` window rather than mutating real Kubernetes deployments; in production, this endpoint would integrate with an audited change-management workflow (e.g., GitOps PR, PagerDuty/Slack approval, or dry-run `kubectl` executor).
4. **Free-Tier LLM Quota Variance:** `gemini-3.8-flash` Free-tier endpoints are subject to RPM/RPD throttling (HTTP 429). TRACE handles this honestly via 3-retry bounded exponential backoff and a clearly labeled non-AI deterministic metric triage fallback so the SRE never loses visibility and never confuses heuristic triage with AI reasoning.
