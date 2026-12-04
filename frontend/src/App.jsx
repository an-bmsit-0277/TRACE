import { useEffect, useRef, useState } from 'react'
import {
  Activity,
  AlertTriangle,
  ArrowDown,
  ArrowDownRight,
  ArrowRight,
  BarChart3,
  CheckCircle2,
  ChevronRight,
  Clock,
  Coins,
  Cpu,
  Database,
  Eye,
  FileSearch,
  GitBranch,
  Layers,
  Lock,
  Play,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Wrench,
  X,
  XCircle,
} from 'lucide-react'
import TelemetryBackground from './components/TelemetryBackground.jsx'

const PROD_BACKEND_URL = 'https://trace-backend-three.vercel.app'
const IS_LOCAL_HOST =
  typeof window !== 'undefined' &&
  (window.location.hostname === 'localhost' ||
    window.location.hostname === '127.0.0.1')

const API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL ||
  (IS_LOCAL_HOST ? 'http://localhost:8000' : PROD_BACKEND_URL)
).replace(/\/$/, '')

const SIMULATOR_BASE_URL = (
  import.meta.env.VITE_SIMULATOR_BASE_URL ||
  import.meta.env.VITE_API_BASE_URL ||
  (IS_LOCAL_HOST ? 'http://localhost:8001' : PROD_BACKEND_URL)
).replace(/\/$/, '')

const SECTION_NAV_ITEMS = [
  { id: 'sec-trigger', label: 'Trigger' },
  { id: 'sec-trace', label: 'Tool Trace' },
  { id: 'sec-diagnosis', label: 'Diagnosis' },
  { id: 'sec-gate', label: 'Remediation' },
]

const SCENARIOS = [
  {
    id: 'queue_bottleneck',
    title: 'Hidden Worker-Queue Saturation',
    badge: 'HERO DEMO',
    targetService: 'order-service',
    summary:
      'WORKER_CONCURRENCY=1 starves async order workers while CPU (32%) and RAM (44%) look completely normal.',
    defaultAlert: 'High p99 latency on api-gateway (2100ms vs 120ms baseline)',
    faultSignature: 'worker_queue_wait_ms: 18ms -> 1850ms',
  },
  {
    id: 'payment_latency',
    title: 'Upstream Payment Latency + Secret Redaction',
    badge: 'SECRET GUARD',
    targetService: 'payment-service',
    summary:
      'External PSP injects 2400ms delay triggering HTTP 504 cascades; debug logs leak sk_live_* tokens.',
    defaultAlert: 'HTTP 504 Gateway Timeout spike on api-gateway checkout route',
    faultSignature: 'payment_external_latency_ms: 90ms -> 2450ms',
  },
  {
    id: 'bad_config',
    title: 'Bad Auth TTL Config Rollout',
    badge: 'CONFIG DRIFT',
    targetService: 'auth-service',
    summary:
      'Recent CONFIG_UPDATE sets JWT_TTL_SECONDS=0, expiring tokens instantly and driving 78% 401 failures.',
    defaultAlert: 'Auth 401 error rate surged from 0.1% to 78% on auth-service',
    faultSignature: 'auth_401_rate: 0.1% -> 78.0%',
  },
]

async function fetchWithTimeout(url, options = {}, timeoutMs = 60000) {
  const controller = new AbortController()
  const timeoutId = window.setTimeout(() => controller.abort(), timeoutMs)
  try {
    return await fetch(url, { ...options, signal: controller.signal })
  } catch (err) {
    if (err?.name === 'AbortError') {
      throw new Error(
        `Request timed out after ${Math.round(timeoutMs / 1000)}s (${url}).`,
      )
    }
    throw err
  } finally {
    window.clearTimeout(timeoutId)
  }
}

function normalizeEvalData(raw) {
  if (!raw || typeof raw !== 'object' || raw.status === 'placeholder') {
    return null
  }
  if (raw.trace && raw.baseline) {
    return {
      source: 'live_backend',
      isMeasured: true,
      generated_at: raw.generated_at || null,
      total_trials: raw.total_trials ?? raw.trace.total_trials ?? 9,
      trace: raw.trace,
      baseline: raw.baseline,
      per_scenario: Array.isArray(raw.per_scenario) ? raw.per_scenario : [],
    }
  }
  if (raw.methods && (raw.methods.trace || raw.methods.TRACE)) {
    const t = raw.methods.trace || raw.methods.TRACE
    const b = raw.methods.baseline || raw.methods.raw_log_baseline
    return {
      source: 'live_backend',
      isMeasured: true,
      generated_at: raw.generated_at || null,
      total_trials: raw.total_trials ?? 9,
      trace: {
        method: 'TRACE (Tool-Connected Gemini)',
        top1_accuracy_pct: t.top1_accuracy_pct ?? t.accuracy_pct ?? 0,
        correct_trials: t.correct_trials ?? 0,
        total_trials: t.total_trials ?? 9,
        avg_mttd_ms: t.avg_mttd_ms ?? t.avg_latency_ms ?? 0,
        avg_tokens: t.avg_tokens ?? 0,
        cost_per_incident_usd: t.cost_per_incident_usd ?? t.avg_cost_usd ?? 0,
        misses: t.misses ?? 0,
      },
      baseline: {
        method: 'Single Raw-Log Prompt Baseline',
        top1_accuracy_pct: b?.top1_accuracy_pct ?? b?.accuracy_pct ?? 0,
        correct_trials: b?.correct_trials ?? 0,
        total_trials: b?.total_trials ?? 9,
        avg_mttd_ms: b?.avg_mttd_ms ?? b?.avg_latency_ms ?? 0,
        avg_tokens: b?.avg_tokens ?? 0,
        cost_per_incident_usd: b?.cost_per_incident_usd ?? b?.avg_cost_usd ?? 0,
        misses: b?.misses ?? 0,
      },
      per_scenario: Array.isArray(raw.per_scenario) ? raw.per_scenario : [],
    }
  }
  return null
}

function renderSnippetWithRedaction(snippet) {
  if (!snippet) return null
  const parts = String(snippet).split(/(\[REDACTED_SECRET\])/g)
  return parts.map((part, idx) =>
    part === '[REDACTED_SECRET]' ? (
      <span
        key={idx}
        className="mx-0.5 inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.5 font-mono text-xs font-medium text-emerald-300"
      >
        <Lock className="h-3 w-3" />
        [REDACTED_SECRET]
      </span>
    ) : (
      <span key={idx}>{part}</span>
    ),
  )
}

const TOOL_ICONS = {
  list_available_metrics: Layers,
  query_metric: BarChart3,
  search_logs: FileSearch,
  get_traces_and_changes: GitBranch,
}

function RevealSection({
  id,
  index,
  title,
  subtitle,
  rightSlot,
  immediate = false,
  children,
}) {
  const ref = useRef(null)
  const [visible, setVisible] = useState(immediate)

  useEffect(() => {
    if (immediate || visible) return
    const node = ref.current
    if (!node || typeof IntersectionObserver === 'undefined') return
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setVisible(true)
          observer.disconnect()
        }
      },
      { threshold: 0.08, rootMargin: '0px 0px -40px 0px' },
    )
    observer.observe(node)
    return () => observer.disconnect()
  }, [immediate, visible])

  return (
    <section
      id={id}
      ref={ref}
      className={`scroll-mt-28 py-12 transition-all duration-700 ease-out sm:py-16 ${
        visible ? 'translate-y-0 opacity-100' : 'translate-y-8 opacity-0'
      }`}
    >
      <div className="mb-8 flex flex-wrap items-end justify-between gap-4 border-b border-white/[0.07] pb-6">
        <div className="max-w-2xl">
          <div className="flex items-center gap-3 font-mono text-xs tracking-[0.18em] text-zinc-500 uppercase">
            <span>{index}</span>
            <span className="h-px w-6 bg-zinc-700" />
            <span>TRACE Workflow</span>
          </div>
          <h2 className="mt-2 font-display text-2xl font-semibold tracking-[-0.03em] text-white sm:text-3xl">
            {title}
          </h2>
          {subtitle && (
            <p className="mt-2 text-sm leading-relaxed text-zinc-400 sm:text-[15px]">
              {subtitle}
            </p>
          )}
        </div>
        {rightSlot}
      </div>
      {children}
    </section>
  )
}

function ToggleSwitch({ checked, onChange, label, description, danger = false }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      onClick={() => onChange(!checked)}
      className={`flex w-full items-center justify-between gap-4 rounded-2xl border px-5 py-4 text-left transition ${
        checked
          ? danger
            ? 'border-red-500/45 bg-red-500/[0.06]'
            : 'border-amber-500/45 bg-amber-500/[0.06]'
          : 'border-white/[0.08] bg-white/[0.02] hover:border-white/20'
      }`}
    >
      <div className="min-w-0 flex-1">
        <div className="text-sm font-medium text-zinc-100">{label}</div>
        <div className="mt-1 text-xs leading-relaxed text-zinc-400">
          {description}
        </div>
      </div>
      <span
        className={`inline-flex h-6 w-11 shrink-0 items-center rounded-full p-0.5 transition-colors ${
          checked
            ? danger
              ? 'bg-red-500'
              : 'bg-amber-400'
            : 'bg-zinc-700'
        }`}
      >
        <span
          className={`h-5 w-5 rounded-full bg-zinc-950 shadow-sm transition-transform ${
            checked ? 'translate-x-5' : 'translate-x-0'
          }`}
        />
      </span>
    </button>
  )
}

export default function App() {
  const [activeView, setActiveView] = useState('investigate')
  const [activeSection, setActiveSection] = useState(null)
  const pendingSectionRef = useRef(null)
  const scrollSpyLockUntilRef = useRef(0)
  const [selectedScenario, setSelectedScenario] = useState('queue_bottleneck')
  const [simulate429, setSimulate429] = useState(false)
  const [missingMetric, setMissingMetric] = useState(false)

  const [investigation, setInvestigation] = useState(null)
  const [dataSourceMode, setDataSourceMode] = useState('idle')
  const [statusMessage, setStatusMessage] = useState(
    'Ready. Select a scenario and click "Inject Fault & Run TRACE Investigation" to start.',
  )
  const [isInvestigating, setIsInvestigating] = useState(false)
  const [investigatePhase, setInvestigatePhase] = useState('')

  const [epistemicTab, setEpistemicTab] = useState('all')
  const [activeCitationId, setActiveCitationId] = useState(null)

  const [gateState, setGateState] = useState('pending')
  const [gateError, setGateError] = useState(null)
  const [verification, setVerification] = useState(null)

  const [evalData, setEvalData] = useState(null)
  const [isLoadingEval, setIsLoadingEval] = useState(false)

  const currentScenarioObj =
    SCENARIOS.find((s) => s.id === selectedScenario) || SCENARIOS[0]

  const fetchEvalResults = async () => {
    setIsLoadingEval(true)
    try {
      const res = await fetch(`${API_BASE_URL}/api/eval-results`)
      if (!res.ok) throw new Error(`HTTP ${res.status}`)
      const json = await res.json()
      setEvalData(normalizeEvalData(json))
    } catch {
      setEvalData(null)
    } finally {
      setIsLoadingEval(false)
    }
  }

  const scrollToSectionElement = (sectionId) => {
    const target = document.getElementById(sectionId)
    if (!target) return
    scrollSpyLockUntilRef.current = performance.now() + 750
    setActiveSection(sectionId)
    target.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }

  const jumpToSection = (sectionId) => {
    if (activeView !== 'investigate') {
      pendingSectionRef.current = sectionId
      scrollSpyLockUntilRef.current = performance.now() + 850
      setActiveSection(sectionId)
      setActiveView('investigate')
    } else {
      scrollToSectionElement(sectionId)
    }
  }

  useEffect(() => {
    if (activeView !== 'investigate') return undefined

    const pending = pendingSectionRef.current
    if (pending) {
      pendingSectionRef.current = null
      window.requestAnimationFrame(() => {
        window.requestAnimationFrame(() => {
          const target = document.getElementById(pending)
          if (target) {
            scrollSpyLockUntilRef.current = performance.now() + 750
            target.scrollIntoView({ behavior: 'smooth', block: 'start' })
          }
        })
      })
    }

    let rafId = 0

    const updateActiveFromScroll = () => {
      rafId = 0
      if (performance.now() < scrollSpyLockUntilRef.current) return

      const triggerEl = document.getElementById('sec-trigger')
      if (!triggerEl) return

      const anchorY = Math.min(220, window.innerHeight * 0.34)
      const triggerTop = triggerEl.getBoundingClientRect().top

      if (window.scrollY < 80 || triggerTop > window.innerHeight * 0.55) {
        setActiveSection((prev) => (prev === null ? prev : null))
        return
      }

      const nearBottom =
        window.innerHeight + window.scrollY >=
        document.documentElement.scrollHeight - 40
      if (nearBottom) {
        const lastId = SECTION_NAV_ITEMS[SECTION_NAV_ITEMS.length - 1].id
        setActiveSection((prev) => (prev === lastId ? prev : lastId))
        return
      }

      let currentId = SECTION_NAV_ITEMS[0].id
      for (let i = 0; i < SECTION_NAV_ITEMS.length; i += 1) {
        const id = SECTION_NAV_ITEMS[i].id
        const el = document.getElementById(id)
        if (!el) continue
        if (el.getBoundingClientRect().top <= anchorY) {
          currentId = id
        }
      }

      setActiveSection((prev) => (prev === currentId ? prev : currentId))
    }

    const handleScroll = () => {
      if (!rafId) {
        rafId = window.requestAnimationFrame(updateActiveFromScroll)
      }
    }

    const cancelScrollLock = () => {
      scrollSpyLockUntilRef.current = 0
      handleScroll()
    }

    window.addEventListener('scroll', handleScroll, { passive: true })
    window.addEventListener('wheel', cancelScrollLock, { passive: true })
    window.addEventListener('touchstart', cancelScrollLock, { passive: true })

    return () => {
      if (rafId) window.cancelAnimationFrame(rafId)
      window.removeEventListener('scroll', handleScroll)
      window.removeEventListener('wheel', cancelScrollLock)
      window.removeEventListener('touchstart', cancelScrollLock)
    }
  }, [activeView])

  const handleSelectScenario = (scenarioId) => {
    setSelectedScenario(scenarioId)
    setGateState('pending')
    setGateError(null)
    setVerification(null)
    setEpistemicTab('all')
  }

  const handleInjectAndInvestigate = async () => {
    setIsInvestigating(true)
    setGateState('pending')
    setGateError(null)
    setVerification(null)
    setEpistemicTab('all')

    let alertTitle = currentScenarioObj.defaultAlert

    try {
      setInvestigatePhase(
        `Injecting ${selectedScenario} via ${IS_LOCAL_HOST ? ':8001' : 'cloud simulator'}...`,
      )
      const injectRes = await fetchWithTimeout(
        `${SIMULATOR_BASE_URL}/inject/${selectedScenario}`,
        { method: 'POST' },
        60000,
      )
      if (!injectRes.ok) {
        const errBody = await injectRes.json().catch(() => null)
        throw new Error(
          errBody?.detail ||
            `Fault injector (${SIMULATOR_BASE_URL}) returned HTTP ${injectRes.status}.`,
        )
      }
      const alertMeta = await injectRes.json()
      if (alertMeta?.alert_title) {
        alertTitle = alertMeta.alert_title
      }

      setInvestigatePhase(
        simulate429
          ? `Testing HTTP 429 fallback on ${IS_LOCAL_HOST ? ':8000' : 'backend'}...`
          : `Running Gemini tool loop on ${IS_LOCAL_HOST ? ':8000' : 'backend'}...`,
      )

      const url = `${API_BASE_URL}/api/investigate?simulate_429=${simulate429}&missing_metric=${missingMetric}`
      const invRes = await fetchWithTimeout(
        url,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            scenario_id: selectedScenario,
            alert_title: alertTitle,
            incident_id: alertMeta?.incident_id || null,
            simulate_429: simulate429,
            missing_metric: missingMetric,
          }),
        },
        60000,
      )
      if (!invRes.ok) {
        const errBody = await invRes.json().catch(() => null)
        throw new Error(
          errBody?.detail ||
            `Investigation API (${API_BASE_URL}) returned HTTP ${invRes.status}.`,
        )
      }
      const data = await invRes.json()
      const merged = {
        ...data,
        incident_id: data.incident_id || alertMeta?.incident_id || 'INC-LIVE',
        alert_title: data.alert_title || alertTitle,
        affected_entry_service:
          data.affected_entry_service ||
          alertMeta?.affected_entry_service ||
          'api-gateway',
        time_window:
          data.time_window || alertMeta?.time_window || 'Last 30s vs 15m',
      }
      setInvestigation(merged)
      setActiveCitationId(merged.citations?.[0]?.id || null)
      setDataSourceMode('live')
      setStatusMessage(
        merged.status === 'degraded_fallback'
          ? 'Live backend responded in degraded HTTP 429 fallback mode.'
          : `Live Gemini tool-calling investigation completed (${merged.model || 'gemini-3.5-flash-lite'}).`,
      )
    } catch (err) {
      setInvestigation(null)
      setActiveCitationId(null)
      setDataSourceMode('error')
      const exactMessage = err?.message || ''
      setStatusMessage(
        !exactMessage || exactMessage === 'Failed to fetch'
          ? IS_LOCAL_HOST
            ? 'Backend (:8000) or Simulator (:8001) unreachable — start both servers to run a live investigation.'
            : `Backend unreachable at ${API_BASE_URL} — verify the Vercel backend deployment is live.`
          : exactMessage,
      )
    } finally {
      setIsInvestigating(false)
      setInvestigatePhase('')
      scrollToSectionElement('sec-trace')
    }
  }

  const handleGateAction = async (approved) => {
    setGateState('loading')
    setGateError(null)
    try {
      const res = await fetch(`${API_BASE_URL}/api/approve-action`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          scenario_id: selectedScenario,
          approved,
        }),
      })
      const data = await res.json().catch(() => null)
      if (!res.ok) {
        const detail =
          data?.detail ||
          data?.message ||
          `Approval request rejected (HTTP ${res.status}).`
        throw new Error(detail)
      }
      if (!approved || data?.status === 'blocked') {
        setGateState('blocked')
        setVerification(null)
        setGateError(null)
      } else if (data?.status === 'executed_and_verified' && data?.verification) {
        setGateState('approved')
        setVerification(data.verification)
        setGateError(null)
      } else {
        throw new Error(
          data?.detail ||
            'Backend did not return executed_and_verified confirmation.',
        )
      }
    } catch (err) {
      setGateState('error')
      setVerification(null)
      setGateError(
        err?.message ||
          `Unable to reach backend approval gate at ${API_BASE_URL}/api/approve-action.`,
      )
    }
  }

  const isDegraded = investigation?.status === 'degraded_fallback'
  const confidence = Number(investigation?.confidence_score ?? 0)
  const confidenceColor =
    confidence >= 80
      ? 'text-emerald-400'
      : confidence >= 55
        ? 'text-amber-400'
        : 'text-red-400'

  const epistemic = investigation?.epistemic_breakdown || {}
  const observedItems = epistemic.observed || []
  const inferredItems = epistemic.inferred || []
  const hypothesisItems = epistemic.hypotheses || epistemic.hypothesis || []

  const citations = investigation?.citations || []
  const activeCitation = citations.find((c) => c.id === activeCitationId) || null
  const steps = investigation?.investigation_trace || []
  const totalTokens =
    investigation?.total_tokens ??
    (Number(investigation?.input_tokens || 0) +
      Number(investigation?.output_tokens || 0))

  const beforeP99 = Number(verification?.before_p99_ms ?? 0)
  const afterP99 = Number(verification?.after_p99_ms ?? 0)
  const latencyDropPct =
    beforeP99 > 0 ? Math.round(((beforeP99 - afterP99) / beforeP99) * 100) : 0
  const displayedActiveSection =
    activeView === 'investigate' ? activeSection : null

  return (
    <div className="relative isolate min-h-screen bg-[#050507] text-zinc-100">
      {/* Dark Telemetry Particle & Atmospheric Lighting Backdrop */}
      <TelemetryBackground />

      {/* Floating Centered Pill Navbar (Haven-inspired, zero traffic lights) */}
      <header className="fixed inset-x-0 top-5 z-50 flex flex-col items-center px-4">
        <div className="flex w-full max-w-4xl items-center justify-between gap-2 rounded-full border border-white/10 bg-zinc-950/75 py-1.5 pr-1.5 pl-4 shadow-2xl shadow-black/70 backdrop-blur-xl">
          <button
            type="button"
            onClick={() => {
              setActiveSection(null)
              setActiveView('investigate')
              window.scrollTo({ top: 0, behavior: 'smooth' })
            }}
            className="flex shrink-0 items-center gap-2 text-left"
          >
            <Activity className="h-4 w-4 text-white" />
            <span className="font-display text-sm font-semibold tracking-[-0.03em] text-white">
              TRACE
            </span>
          </button>

          <nav
            aria-label="Investigation workflow sections"
            className="hidden items-center gap-1 rounded-full bg-white/[0.03] p-0.5 md:flex"
          >
            {SECTION_NAV_ITEMS.map((item) => {
              const isActive = displayedActiveSection === item.id
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => jumpToSection(item.id)}
                  aria-current={isActive ? 'location' : undefined}
                  className={`rounded-full px-2.5 py-1.5 text-[11px] font-medium transition lg:px-3 lg:text-xs ${
                    isActive
                      ? 'bg-white text-zinc-950 shadow-sm'
                      : 'text-zinc-400 hover:bg-white/[0.06] hover:text-white'
                  }`}
                >
                  {item.label}
                </button>
              )
            })}
          </nav>

          <div className="flex shrink-0 items-center gap-1 rounded-full bg-white/[0.04] p-0.5">
            <button
              type="button"
              onClick={() => {
                setActiveSection(null)
                setActiveView('investigate')
                window.scrollTo({ top: 0, behavior: 'smooth' })
              }}
              className={`rounded-full px-3 py-1.5 text-[11px] font-medium transition sm:px-3.5 sm:text-xs ${
                activeView === 'investigate'
                  ? 'bg-white text-zinc-950'
                  : 'text-zinc-400 hover:text-white'
              }`}
            >
              Live Investigation
            </button>
            <button
              type="button"
              onClick={() => {
                setActiveSection(null)
                setActiveView('benchmark')
                fetchEvalResults()
                window.scrollTo({ top: 0, behavior: 'smooth' })
              }}
              className={`rounded-full px-3 py-1.5 text-[11px] font-medium transition sm:px-3.5 sm:text-xs ${
                activeView === 'benchmark'
                  ? 'bg-white text-zinc-950'
                  : 'text-zinc-400 hover:text-white'
              }`}
            >
              Baseline Benchmark &amp; Scope
            </button>
          </div>
        </div>

        {/* Compact mobile workflow section pills */}
        <nav
          aria-label="Investigation workflow sections mobile"
          className="mt-2 flex max-w-full items-center gap-1 overflow-x-auto rounded-full border border-white/10 bg-zinc-950/75 p-1 shadow-xl shadow-black/60 backdrop-blur-xl md:hidden"
        >
          {SECTION_NAV_ITEMS.map((item) => {
            const isActive = displayedActiveSection === item.id
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => jumpToSection(item.id)}
                aria-current={isActive ? 'location' : undefined}
                className={`shrink-0 rounded-full px-3 py-1 text-[11px] font-medium transition ${
                  isActive
                    ? 'bg-white text-zinc-950 shadow-sm'
                    : 'text-zinc-400 hover:text-white'
                }`}
              >
                {item.label}
              </button>
            )
          })}
        </nav>
      </header>

      {activeView === 'investigate' ? (
        <>
          {/* HERO SECTION — Intentional SRE telemetry framing, high-contrast hierarchy */}
          <section className="relative z-10 mx-auto flex min-h-screen max-w-4xl flex-col items-center justify-center px-6 pt-32 pb-12 text-center md:pt-28">
            <div className="mt-auto mb-auto flex w-full flex-col items-center">
              <div className="inline-flex items-center gap-2.5 rounded-full border border-slate-300/15 bg-slate-900/45 px-4 py-1.5 text-xs font-medium text-slate-200 shadow-sm shadow-black/40 backdrop-blur-md">
                <span className="h-1.5 w-1.5 rounded-full bg-slate-300" />
                <span>Synthetic Testbed Mode</span>
                <span className="text-slate-600">·</span>
                <span className="font-mono text-[11px] text-slate-400">
                  {dataSourceMode === 'live'
                    ? IS_LOCAL_HOST
                      ? 'Live :8000'
                      : 'Live Vercel Backend'
                    : dataSourceMode === 'error'
                      ? 'Backend Offline'
                      : IS_LOCAL_HOST
                        ? 'Ready · :8000 / :8001'
                        : 'Ready · Vercel Backend'}
                </span>
              </div>

              <h1 className="mt-8 bg-gradient-to-b from-white via-zinc-100 to-slate-400 bg-clip-text font-display text-5xl font-semibold tracking-[-0.04em] text-transparent sm:text-6xl md:text-[76px] md:leading-[1.03]">
                Investigate with clarity.
              </h1>

              <p className="mt-6 max-w-xl text-base leading-relaxed text-zinc-300/90 sm:text-lg">
                Telemetry-driven Root Cause Analysis &amp; Causal Exploration.
                <br className="hidden sm:inline" /> Bounded Gemini tool-calling
                that finds what broke—and proves why.
              </p>

              <div className="mt-10 flex flex-wrap items-center justify-center gap-4">
                <button
                  type="button"
                  onClick={() => jumpToSection('sec-trigger')}
                  className="inline-flex items-center gap-2 rounded-full bg-white px-6 py-3 text-sm font-semibold text-zinc-950 shadow-xl shadow-black/60 transition hover:bg-zinc-200"
                >
                  <span>Start Investigation</span>
                  <ArrowRight className="h-4 w-4" />
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setActiveSection(null)
                    setActiveView('benchmark')
                    fetchEvalResults()
                    window.scrollTo({ top: 0, behavior: 'smooth' })
                  }}
                  className="inline-flex items-center gap-2 rounded-full border border-white/12 bg-white/[0.03] px-5 py-3 text-sm font-medium text-zinc-200 backdrop-blur-md transition hover:border-white/25 hover:bg-white/[0.07] hover:text-white"
                >
                  <span>View Benchmark &amp; Scope</span>
                </button>
              </div>

              {/* Architectural Telemetry Capabilities Strip */}
              <div className="mt-12 grid w-full max-w-2xl grid-cols-1 divide-y divide-white/[0.07] rounded-2xl border border-white/[0.08] bg-zinc-950/60 text-left shadow-2xl shadow-black/40 backdrop-blur-md sm:grid-cols-3 sm:divide-x sm:divide-y-0">
                <div className="px-5 py-3.5">
                  <div className="font-mono text-[10px] tracking-[0.18em] text-zinc-500 uppercase">
                    Fault Scenarios
                  </div>
                  <div className="mt-1 text-xs font-medium text-zinc-200">
                    {SCENARIOS.length} Deterministic Topologies
                  </div>
                </div>
                <div className="px-5 py-3.5">
                  <div className="font-mono text-[10px] tracking-[0.18em] text-zinc-500 uppercase">
                    Epistemic Model
                  </div>
                  <div className="mt-1 text-xs font-medium text-zinc-200">
                    Observed · Inferred · Cited
                  </div>
                </div>
                <div className="px-5 py-3.5">
                  <div className="font-mono text-[10px] tracking-[0.18em] text-zinc-500 uppercase">
                    Execution Guard
                  </div>
                  <div className="mt-1 text-xs font-medium text-zinc-200">
                    Human-Gated Remediation
                  </div>
                </div>
              </div>
            </div>

            <button
              type="button"
              onClick={() => jumpToSection('sec-trigger')}
              className="mt-10 inline-flex items-center gap-2 rounded-full border border-white/10 bg-white/[0.03] px-4 py-1.5 font-mono text-[11px] tracking-[0.22em] text-zinc-400 uppercase backdrop-blur-md transition hover:border-white/25 hover:text-white"
            >
              <span>Scroll</span>
              <ArrowDown className="h-3 w-3" />
            </button>
          </section>

          {/* WORKSPACE SECTIONS — Breathable scroll-by-scroll cadence */}
          <main className="relative z-10 mx-auto max-w-5xl space-y-20 px-6 pb-36">
            {/* SECTION 01: Incident Trigger & Chaos Controls */}
            <RevealSection
              id="sec-trigger"
              index="01"
              title="Incident Trigger & Chaos Controls"
              subtitle="Choose a reproducible synthetic fault scenario and optionally toggle API or telemetry failure modes before launching the agent."
              rightSlot={
                <span
                  className={`font-mono text-xs ${
                    dataSourceMode === 'error'
                      ? 'text-red-400'
                      : dataSourceMode === 'live'
                        ? 'text-emerald-400'
                        : 'text-zinc-500'
                  }`}
                >
                  {dataSourceMode === 'live'
                    ? IS_LOCAL_HOST
                      ? 'Connected · :8000 / :8001'
                      : 'Connected · Vercel Backend'
                    : dataSourceMode === 'error'
                      ? 'Connection Error'
                      : 'Idle · Ready to Run'}
                </span>
              }
            >
              {/* 3 Scenario Cards */}
              <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
                {SCENARIOS.map((sc) => {
                  const active = selectedScenario === sc.id
                  return (
                    <button
                      key={sc.id}
                      type="button"
                      onClick={() => handleSelectScenario(sc.id)}
                      className={`flex flex-col justify-between rounded-2xl border p-6 text-left transition ${
                        active
                          ? 'border-white/50 bg-white/[0.06]'
                          : 'border-white/[0.08] bg-white/[0.02] hover:border-white/20'
                      }`}
                    >
                      <div>
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-mono text-xs text-zinc-400">
                            {sc.id}
                          </span>
                          <span
                            className={`rounded-full border px-2.5 py-0.5 font-mono text-[10px] font-medium tracking-wider uppercase ${
                              active
                                ? 'border-white bg-white text-zinc-950'
                                : 'border-white/15 text-zinc-400'
                            }`}
                          >
                            {sc.badge}
                          </span>
                        </div>
                        <div className="mt-4 font-display text-lg font-semibold tracking-[-0.015em] text-white">
                          {sc.title}
                        </div>
                        <p className="mt-2.5 text-sm leading-relaxed text-zinc-400">
                          {sc.summary}
                        </p>
                      </div>
                      <div className="mt-5 border-t border-white/[0.07] pt-3.5 font-mono text-xs text-zinc-400">
                        {sc.faultSignature}
                      </div>
                    </button>
                  )
                })}
              </div>

              {/* Chaos Toggles */}
              <div className="mt-5 grid grid-cols-1 gap-4 md:grid-cols-2">
                <ToggleSwitch
                  checked={simulate429}
                  onChange={setSimulate429}
                  danger
                  label="Simulate Gemini HTTP 429 (API Failure)"
                  description="Tests exponential backoff and surfaces an explicit non-AI deterministic fallback banner."
                />
                <ToggleSwitch
                  checked={missingMetric}
                  onChange={setMissingMetric}
                  label="Simulate Uninstrumented Metric (Missing Telemetry)"
                  description="Omits worker_queue_wait_ms to verify honest observability-gap reporting."
                />
              </div>

              {/* Connection Error Banner */}
              {dataSourceMode === 'error' && (
                <div
                  role="alert"
                  className="mt-6 flex items-start gap-3 rounded-2xl border border-red-500/45 bg-red-500/[0.10] p-4 text-sm text-red-200"
                >
                  <ShieldAlert className="mt-0.5 h-5 w-5 shrink-0 text-red-400" />
                  <div>
                    <div className="font-mono text-xs font-semibold tracking-wider text-red-300 uppercase">
                      Investigation Request Failed
                    </div>
                    <p className="mt-1 leading-relaxed text-red-100/95">
                      {statusMessage}
                    </p>
                  </div>
                </div>
              )}

              {/* Action Bar */}
              <div className="mt-6 flex flex-wrap items-center justify-between gap-5 rounded-2xl border border-white/[0.08] bg-white/[0.02] p-6">
                <div className="min-w-0 flex-1">
                  <div
                    className={`font-mono text-xs ${
                      dataSourceMode === 'error'
                        ? 'text-red-400'
                        : 'text-zinc-500'
                    }`}
                  >
                    {statusMessage}
                  </div>
                  <div className="mt-1.5 text-base font-medium text-zinc-100">
                    {currentScenarioObj.defaultAlert}
                  </div>
                </div>

                <button
                  type="button"
                  disabled={isInvestigating}
                  onClick={handleInjectAndInvestigate}
                  className="inline-flex shrink-0 items-center gap-2.5 rounded-full bg-white px-6 py-3 text-sm font-semibold text-zinc-950 transition hover:bg-zinc-200 disabled:cursor-not-allowed disabled:opacity-60"
                >
                  {isInvestigating ? (
                    <>
                      <RefreshCw className="h-4 w-4 animate-spin" />
                      <span>{investigatePhase || 'Investigating...'}</span>
                    </>
                  ) : (
                    <>
                      <Play className="h-4 w-4 fill-current" />
                      <span>Inject Fault &amp; Run TRACE Investigation</span>
                    </>
                  )}
                </button>
              </div>
            </RevealSection>

            {/* SECTION 02: Live Gemini Tool-Calling Trace */}
            <RevealSection
              id="sec-trace"
              index="02"
              title="Live Gemini Tool-Calling Trace"
              subtitle="Every bounded telemetry query executed by the investigator—showing exact arguments and summarized findings."
              rightSlot={
                <span
                  className={`rounded-full border px-3 py-1 font-mono text-xs ${
                    isDegraded
                      ? 'border-red-500/40 bg-red-500/10 text-red-300'
                      : 'border-white/15 bg-white/[0.04] text-zinc-300'
                  }`}
                >
                  {!investigation
                    ? 'awaiting_run'
                    : isDegraded
                      ? 'deterministic_fallback'
                      : investigation?.model || 'gemini-3.5-flash-lite'}
                </span>
              }
            >
              {!investigation && !isInvestigating ? (
                <div className="rounded-2xl border border-white/[0.08] bg-white/[0.02] p-8 text-center">
                  <Activity className="mx-auto h-6 w-6 text-zinc-500" />
                  <p className="mx-auto mt-3 max-w-xl text-sm leading-relaxed text-zinc-400">
                    No active investigation yet. Select a scenario above and
                    click &apos;Inject Fault &amp; Run TRACE Investigation&apos;
                    to run the live Gemini agent.
                  </p>
                </div>
              ) : (
                <>
                  {/* Degraded HTTP 429 Banner */}
                  {isDegraded && (
                    <div className="mb-6 flex items-start gap-3.5 rounded-2xl border border-red-500/40 bg-red-500/[0.07] p-5">
                      <ShieldAlert className="mt-0.5 h-5 w-5 shrink-0 text-red-400" />
                      <div>
                        <div className="font-mono text-xs font-semibold tracking-wider text-red-300 uppercase">
                          Degraded Fallback Mode — Not AI-Synthesized
                        </div>
                        <p className="mt-1.5 text-sm leading-relaxed text-zinc-200">
                          {investigation?.banner ||
                            'Gemini API Rate-Limited (HTTP 429) — Showing Deterministic Metric Triage Fallback'}
                        </p>
                      </div>
                    </div>
                  )}

                  {/* Breathable Timeline */}
                  <div className="space-y-4 border-l border-white/10 pl-6">
                    {isInvestigating
                      ? [1, 2, 3].map((n) => (
                          <div
                            key={n}
                            className="animate-pulse rounded-2xl border border-white/[0.08] bg-white/[0.02] p-6"
                          >
                            <div className="h-4 w-44 rounded bg-zinc-800" />
                            <div className="mt-3 h-10 rounded bg-zinc-900" />
                          </div>
                        ))
                      : steps.map((step, idx) => {
                          const toolName = step.tool_name || 'query_metric'
                          const ToolIcon = TOOL_ICONS[toolName] || Wrench
                          const stepNum = step.step_num ?? idx + 1

                          return (
                            <div
                              key={`${toolName}-${stepNum}`}
                              className="relative rounded-2xl border border-white/[0.08] bg-white/[0.02] p-5 transition hover:border-white/20"
                            >
                              <span className="absolute -left-[29px] top-6 h-2.5 w-2.5 rounded-full border border-zinc-500 bg-[#050506]" />
                              <div className="flex flex-wrap items-center justify-between gap-3">
                                <div className="flex items-center gap-3">
                                  <span className="font-mono text-xs text-zinc-500">
                                    0{stepNum}
                                  </span>
                                  <span className="inline-flex items-center gap-2 rounded-full border border-white/10 bg-white/[0.04] px-3 py-1 font-mono text-xs font-medium text-white">
                                    <ToolIcon className="h-3.5 w-3.5 text-zinc-400" />
                                    {toolName}
                                  </span>
                                </div>
                                <code className="max-w-full truncate rounded-lg border border-white/[0.06] bg-black/50 px-3 py-1 font-mono text-xs text-zinc-400">
                                  {typeof step.args === 'string'
                                    ? step.args
                                    : JSON.stringify(step.args || {})}
                                </code>
                              </div>
                              <p className="mt-3.5 text-sm leading-relaxed text-zinc-300">
                                {step.result_summary}
                              </p>
                            </div>
                          )
                        })}
                  </div>

                  {/* Footer Metric Strip */}
                  <div className="mt-6 grid grid-cols-1 divide-y divide-white/[0.07] rounded-2xl border border-white/[0.08] bg-white/[0.02] sm:grid-cols-3 sm:divide-x sm:divide-y-0">
                    <div className="p-5">
                      <div className="flex items-center gap-2 font-mono text-xs text-zinc-500 uppercase">
                        <Clock className="h-3.5 w-3.5" />
                        Investigation Time
                      </div>
                      <div className="mt-1.5 font-mono text-xl font-semibold tabular-nums text-white">
                        {investigation?.duration_ms ?? 0} ms
                      </div>
                    </div>
                    <div className="p-5">
                      <div className="flex items-center gap-2 font-mono text-xs text-zinc-500 uppercase">
                        <Cpu className="h-3.5 w-3.5" />
                        Tokens Used
                      </div>
                      <div className="mt-1.5 font-mono text-xl font-semibold tabular-nums text-white">
                        {Number(totalTokens).toLocaleString()}
                      </div>
                    </div>
                    <div className="p-5">
                      <div className="flex items-center gap-2 font-mono text-xs text-zinc-500 uppercase">
                        <Coins className="h-3.5 w-3.5" />
                        Est. Cost
                      </div>
                      <div className="mt-1.5 font-mono text-xl font-semibold tabular-nums text-emerald-400">
                        ${Number(investigation?.estimated_cost_usd ?? 0).toFixed(4)}
                      </div>
                    </div>
                  </div>
                </>
              )}
            </RevealSection>

            {/* SECTION 03: Checked Diagnosis, Citations & Evidence */}
            <RevealSection
              id="sec-diagnosis"
              index="03"
              title="Checked Diagnosis & Evidence Inspector"
              subtitle="Separates direct telemetry observations from inferences, eliminates healthy services, and links verifiable citations."
              rightSlot={
                investigation?.root_cause_service ? (
                  <span className="rounded-full border border-red-500/35 bg-red-500/10 px-3 py-1 font-mono text-xs text-red-300">
                    root_cause: {investigation.root_cause_service}
                  </span>
                ) : (
                  <span className="rounded-full border border-white/10 bg-white/[0.04] px-3 py-1 font-mono text-xs text-zinc-500">
                    awaiting_diagnosis
                  </span>
                )
              }
            >
              {!investigation && !isInvestigating ? (
                <div className="rounded-2xl border border-white/[0.08] bg-white/[0.02] p-8 text-center">
                  <FileSearch className="mx-auto h-6 w-6 text-zinc-500" />
                  <p className="mx-auto mt-3 max-w-xl text-sm leading-relaxed text-zinc-400">
                    No active investigation yet. Select a scenario above and
                    click &apos;Inject Fault &amp; Run TRACE Investigation&apos;
                    to run the live Gemini agent.
                  </p>
                </div>
              ) : isInvestigating && !investigation ? (
                <div className="animate-pulse rounded-2xl border border-white/[0.08] bg-white/[0.02] p-7">
                  <div className="h-4 w-48 rounded bg-zinc-800" />
                  <div className="mt-3 h-7 w-2/3 rounded bg-zinc-800" />
                  <div className="mt-6 h-20 rounded bg-zinc-900" />
                </div>
              ) : (
                <>
                  {/* Diagnosis Summary Card */}
              <div className="rounded-2xl border border-white/[0.08] bg-white/[0.02] p-6 sm:p-7">
                <div className="flex flex-wrap items-start justify-between gap-6">
                  <div className="min-w-0 flex-1">
                    <div className="font-mono text-xs tracking-wider text-zinc-500 uppercase">
                      Localized Root Cause · {investigation?.incident_id}
                    </div>
                    <h3 className="mt-2 font-display text-2xl font-semibold tracking-[-0.02em] text-white">
                      {investigation?.root_cause_title}
                    </h3>
                  </div>

                  <div className="shrink-0 rounded-xl border border-white/10 bg-black/50 px-5 py-3 text-right">
                    <div className="font-mono text-[11px] tracking-wider text-zinc-500 uppercase">
                      Confidence Score
                    </div>
                    <div
                      className={`mt-0.5 font-mono text-3xl font-bold tabular-nums ${confidenceColor}`}
                    >
                      {confidence}%
                    </div>
                  </div>
                </div>

                {/* Uncertainty & Observability Gaps */}
                <div className="mt-6 border-l-2 border-amber-400/75 bg-black/40 px-5 py-4">
                  <div className="flex items-center gap-2 font-mono text-xs font-semibold tracking-wider text-amber-300 uppercase">
                    <Eye className="h-3.5 w-3.5" />
                    Uncertainty &amp; Observability Gaps
                  </div>
                  <p className="mt-2 text-sm leading-relaxed text-zinc-300">
                    {investigation?.uncertainty_reason}
                  </p>
                  {investigation?.observability_gaps?.length > 0 && (
                    <ul className="mt-3 space-y-1.5 border-t border-white/10 pt-3 text-sm text-amber-200/90">
                      {investigation.observability_gaps.map((gap, i) => (
                        <li key={i} className="flex items-start gap-2">
                          <AlertTriangle className="mt-1 h-4 w-4 shrink-0 text-amber-400" />
                          <span>{gap}</span>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>

                {/* Epistemic Tabs */}
                <div className="mt-7">
                  <div className="flex flex-wrap items-center justify-between gap-3 border-b border-white/[0.08] pb-3.5">
                    <span className="font-mono text-xs tracking-wider text-zinc-400 uppercase">
                      Epistemic Breakdown
                    </span>
                    <div className="flex flex-wrap items-center gap-2">
                      {[
                        { id: 'all', label: 'All', dot: null },
                        {
                          id: 'observed',
                          label: `Observed (${observedItems.length})`,
                          dot: 'bg-emerald-400',
                        },
                        {
                          id: 'inferred',
                          label: `Inferred (${inferredItems.length})`,
                          dot: 'bg-sky-400',
                        },
                        {
                          id: 'hypotheses',
                          label: `Hypothesis (${hypothesisItems.length})`,
                          dot: 'bg-amber-400',
                        },
                      ].map((tab) => (
                        <button
                          key={tab.id}
                          type="button"
                          onClick={() => setEpistemicTab(tab.id)}
                          className={`inline-flex items-center gap-2 rounded-full border px-3.5 py-1.5 text-xs font-medium transition ${
                            epistemicTab === tab.id
                              ? 'border-white bg-white text-zinc-950'
                              : 'border-white/10 bg-white/[0.02] text-zinc-400 hover:border-white/25 hover:text-white'
                          }`}
                        >
                          {tab.dot && (
                            <span className={`h-2 w-2 rounded-full ${tab.dot}`} />
                          )}
                          {tab.label}
                        </button>
                      ))}
                    </div>
                  </div>

                  <div className="mt-4 space-y-2.5">
                    {(epistemicTab === 'all' || epistemicTab === 'observed') &&
                      observedItems.map((item, i) => (
                        <div
                          key={`obs-${i}`}
                          className="flex flex-col gap-1.5 rounded-xl border border-white/[0.07] border-l-2 border-l-emerald-400 bg-black/40 px-4 py-3.5 text-sm sm:flex-row sm:items-start sm:gap-4"
                        >
                          <span className="mt-0.5 shrink-0 font-mono text-xs font-semibold text-emerald-400 uppercase">
                            Observed
                          </span>
                          <span className="leading-relaxed text-zinc-200">
                            {item}
                          </span>
                        </div>
                      ))}
                    {(epistemicTab === 'all' || epistemicTab === 'inferred') &&
                      inferredItems.map((item, i) => (
                        <div
                          key={`inf-${i}`}
                          className="flex flex-col gap-1.5 rounded-xl border border-white/[0.07] border-l-2 border-l-sky-400 bg-black/40 px-4 py-3.5 text-sm sm:flex-row sm:items-start sm:gap-4"
                        >
                          <span className="mt-0.5 shrink-0 font-mono text-xs font-semibold text-sky-400 uppercase">
                            Inferred
                          </span>
                          <span className="leading-relaxed text-zinc-200">
                            {item}
                          </span>
                        </div>
                      ))}
                    {(epistemicTab === 'all' || epistemicTab === 'hypotheses') &&
                      hypothesisItems.map((item, i) => (
                        <div
                          key={`hyp-${i}`}
                          className="flex flex-col gap-1.5 rounded-xl border border-white/[0.07] border-l-2 border-l-amber-400 bg-black/40 px-4 py-3.5 text-sm sm:flex-row sm:items-start sm:gap-4"
                        >
                          <span className="mt-0.5 shrink-0 font-mono text-xs font-semibold text-amber-400 uppercase">
                            Hypothesis
                          </span>
                          <span className="leading-relaxed text-zinc-200">
                            {item}
                          </span>
                        </div>
                      ))}
                  </div>
                </div>
              </div>

              {/* Ruled-Out Causes + Clickable Evidence Citations */}
              <div className="mt-5 grid grid-cols-1 gap-5 lg:grid-cols-2">
                <div className="rounded-2xl border border-white/[0.08] bg-white/[0.02] p-6">
                  <div className="mb-4 flex items-center gap-2 font-mono text-xs font-semibold tracking-wider text-zinc-300 uppercase">
                    <CheckCircle2 className="h-4 w-4 text-emerald-400" />
                    Ruled-Out Causes
                  </div>
                  <div className="space-y-3">
                    {(investigation?.ruled_out_causes || []).map((rc, i) => (
                      <div
                        key={i}
                        className="rounded-xl border border-white/[0.07] bg-black/40 px-4 py-3 text-sm"
                      >
                        <div className="font-mono text-xs font-medium text-emerald-400">
                          {rc.service}
                        </div>
                        <p className="mt-1.5 text-xs leading-relaxed text-zinc-400 sm:text-sm">
                          {rc.reason}
                        </p>
                      </div>
                    ))}
                  </div>
                </div>

                <div className="rounded-2xl border border-white/[0.08] bg-white/[0.02] p-6">
                  <div className="mb-4 flex items-center justify-between">
                    <span className="font-mono text-xs font-semibold tracking-wider text-zinc-300 uppercase">
                      Evidence Citations
                    </span>
                    <span className="font-mono text-xs text-zinc-500">
                      Click badge to inspect
                    </span>
                  </div>

                  <div className="flex flex-wrap gap-2.5">
                    {citations.map((cit) => {
                      const isSelected = activeCitationId === cit.id
                      return (
                        <button
                          key={cit.id}
                          type="button"
                          onClick={() =>
                            setActiveCitationId(isSelected ? null : cit.id)
                          }
                          className={`inline-flex items-center gap-2 rounded-full border px-3.5 py-1.5 font-mono text-xs transition ${
                            isSelected
                              ? 'border-white bg-white text-zinc-950'
                              : 'border-white/15 bg-black/40 text-zinc-300 hover:border-white/35'
                          }`}
                        >
                          <span className="font-semibold">{cit.id}</span>
                          <span className="opacity-75">{cit.reference}</span>
                          <ChevronRight
                            className={`h-3.5 w-3.5 transition-transform ${
                              isSelected ? 'rotate-90' : ''
                            }`}
                          />
                        </button>
                      )
                    })}
                  </div>

                  {activeCitation && (
                    <div className="mt-4 rounded-xl border border-white/15 bg-black/60 p-4">
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-2 font-mono text-xs">
                          <span className="font-semibold text-white">
                            {activeCitation.id}
                          </span>
                          <span className="text-zinc-400">
                            {activeCitation.reference}
                          </span>
                          <span className="rounded border border-white/10 bg-white/[0.05] px-2 py-0.5 text-[11px] text-zinc-300">
                            {activeCitation.service}
                          </span>
                        </div>
                        <button
                          type="button"
                          onClick={() => setActiveCitationId(null)}
                          aria-label="Close evidence drawer"
                          className="rounded p-1 text-zinc-500 hover:bg-white/10 hover:text-white"
                        >
                          <X className="h-4 w-4" />
                        </button>
                      </div>
                      <pre className="mt-3 overflow-x-auto whitespace-pre-wrap break-words rounded-lg border border-white/[0.07] bg-[#050506] p-3.5 font-mono text-xs leading-relaxed text-zinc-200">
                        {renderSnippetWithRedaction(activeCitation.snippet)}
                      </pre>
                    </div>
                  )}
                </div>
              </div>
                </>
              )}
            </RevealSection>

            {/* SECTION 04: Human-in-the-Loop Remediation Gate */}
            <RevealSection
              id="sec-gate"
              index="04"
              title="Human-in-the-Loop Remediation Gate"
              subtitle="TRACE never mutates production autonomously. Inspect the dry-run command and approve or block execution."
              rightSlot={
                <span className="rounded-full border border-white/15 bg-white/[0.04] px-3 py-1 font-mono text-xs text-zinc-300">
                  {investigation?.proposed_remediation?.risk_level || 'PENDING'}
                </span>
              }
            >
              <div className="rounded-2xl border border-white/[0.08] bg-white/[0.02] p-6 sm:p-7">
                {!investigation ? (
                  <p className="text-sm leading-relaxed text-zinc-400">
                    Awaiting completed investigation before remediation review.
                  </p>
                ) : (
                  <>
                    <h3 className="font-display text-xl font-semibold text-white">
                      {investigation?.proposed_remediation?.action_title}
                    </h3>
                    <p className="mt-2 text-sm text-zinc-400">
                      {investigation?.proposed_remediation?.expected_impact}
                    </p>

                    <div className="mt-5 rounded-xl border border-white/[0.08] bg-black/60 p-4">
                      <div className="mb-2 flex items-center justify-between font-mono text-[11px] tracking-wider text-zinc-500 uppercase">
                        <span>Proposed Dry-Run Command</span>
                        <span>POST /api/approve-action</span>
                      </div>
                      <code className="block break-all font-mono text-xs leading-relaxed text-emerald-300 sm:text-sm">
                        $ {investigation?.proposed_remediation?.dry_run_command}
                      </code>
                    </div>
                  </>
                )}

                <div className="mt-6 flex flex-wrap gap-3">
                  <button
                    type="button"
                    disabled={
                      !investigation ||
                      isDegraded ||
                      gateState === 'loading' ||
                      gateState === 'approved'
                    }
                    onClick={() => handleGateAction(true)}
                    className="inline-flex items-center justify-center gap-2 rounded-full bg-emerald-500 px-6 py-3 text-sm font-semibold text-zinc-950 transition hover:bg-emerald-400 disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    <CheckCircle2 className="h-4 w-4" />
                    {gateState === 'loading'
                      ? 'Executing...'
                      : gateState === 'approved'
                        ? 'Fix Executed & Verified'
                        : 'Approve & Execute Fix'}
                  </button>
                  <button
                    type="button"
                    disabled={
                      !investigation ||
                      gateState === 'loading' ||
                      gateState === 'blocked'
                    }
                    onClick={() => handleGateAction(false)}
                    className="inline-flex items-center justify-center gap-2 rounded-full border border-red-500/40 bg-red-500/10 px-6 py-3 text-sm font-semibold text-red-300 transition hover:bg-red-500/20 disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    <XCircle className="h-4 w-4" />
                    {gateState === 'blocked' ? 'Action Blocked' : 'Block Action'}
                  </button>
                </div>

                {isDegraded && (
                  <div className="mt-4 flex items-center gap-2 rounded-xl border border-amber-500/35 bg-amber-500/[0.07] px-4 py-3 text-xs font-medium text-amber-200">
                    <AlertTriangle className="h-4 w-4 shrink-0 text-amber-400" />
                    <span>
                      Remediation approval is disabled in degraded fallback mode.
                    </span>
                  </div>
                )}

                {gateState === 'blocked' && (
                  <div className="mt-5 rounded-xl border border-red-500/35 bg-red-500/[0.07] p-4 text-sm text-red-200">
                    <span className="font-semibold">
                      Action Blocked by On-Call SRE.
                    </span>{' '}
                    No infrastructure changes were applied.
                  </div>
                )}

                {gateState === 'error' && gateError && (
                  <div
                    role="alert"
                    className="mt-5 flex items-start gap-3 rounded-xl border border-red-500/50 bg-red-500/[0.10] p-4 text-sm text-red-200"
                  >
                    <ShieldAlert className="mt-0.5 h-5 w-5 shrink-0 text-red-400" />
                    <div>
                      <div className="font-mono text-xs font-semibold tracking-wider text-red-300 uppercase">
                        Remediation Rejected / Execution Failed
                      </div>
                      <p className="mt-1 leading-relaxed text-red-100/95">
                        {gateError}
                      </p>
                    </div>
                  </div>
                )}

                {gateState === 'approved' && verification && (
                  <div className="mt-6 rounded-2xl border border-emerald-500/35 bg-emerald-500/[0.06] p-5">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="flex items-center gap-2 font-mono text-xs font-semibold text-emerald-300 uppercase">
                        <CheckCircle2 className="h-4 w-4" />
                        Post-Remediation Recovery Verified
                      </span>
                      <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/35 bg-emerald-500/15 px-3 py-1 font-mono text-xs font-semibold text-emerald-300">
                        <ArrowDownRight className="h-3.5 w-3.5" />
                        -{latencyDropPct}% p99 Latency
                      </span>
                    </div>

                    <div className="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-2">
                      <div className="rounded-xl border border-white/[0.08] bg-black/50 p-4">
                        <div className="font-mono text-xs text-zinc-500 uppercase">
                          Before Fix (p99)
                        </div>
                        <div className="mt-1 font-mono text-3xl font-bold tabular-nums text-red-400">
                          {beforeP99} ms
                        </div>
                      </div>
                      <div className="rounded-xl border border-emerald-500/30 bg-black/50 p-4">
                        <div className="font-mono text-xs text-zinc-500 uppercase">
                          After Fix (p99)
                        </div>
                        <div className="mt-1 font-mono text-3xl font-bold tabular-nums text-emerald-400">
                          {afterP99} ms
                        </div>
                      </div>
                    </div>

                    {Array.isArray(verification.scenario_metrics) &&
                      verification.scenario_metrics.length > 0 && (
                        <div className="mt-4">
                          <div className="mb-2 font-mono text-[11px] tracking-wider text-zinc-400 uppercase">
                            Scenario-Specific Recovery Checks
                          </div>
                          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                            {verification.scenario_metrics.map((metric) => {
                              const beforeVal = Number(metric.before_avg ?? 0)
                              const afterVal = Number(metric.after_avg ?? 0)
                              const dropPct =
                                beforeVal > 0
                                  ? Math.round(
                                      ((beforeVal - afterVal) / beforeVal) *
                                        100,
                                    )
                                  : 0
                              const unitSuffix =
                                metric.unit === '%'
                                  ? '%'
                                  : metric.unit
                                    ? ` ${metric.unit}`
                                    : ''
                              return (
                                <div
                                  key={`${metric.service}-${metric.metric_name}`}
                                  className="rounded-xl border border-white/[0.08] bg-black/50 p-3.5"
                                >
                                  <div className="flex items-center justify-between gap-2 font-mono text-[11px]">
                                    <span className="truncate text-zinc-300">
                                      {metric.service}.{metric.metric_name}
                                    </span>
                                    {dropPct > 0 && (
                                      <span className="shrink-0 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-[10px] font-semibold text-emerald-300">
                                        -{dropPct}%
                                      </span>
                                    )}
                                  </div>
                                  <div className="mt-2 flex items-baseline gap-2 font-mono text-sm tabular-nums">
                                    <span className="text-red-400">
                                      {beforeVal}
                                      {unitSuffix}
                                    </span>
                                    <ArrowRight className="h-3.5 w-3.5 text-zinc-500" />
                                    <span className="font-semibold text-emerald-400">
                                      {afterVal}
                                      {unitSuffix}
                                    </span>
                                  </div>
                                </div>
                              )
                            })}
                          </div>
                        </div>
                      )}

                    <div className="mt-3 font-mono text-xs text-zinc-300">
                      Applied: {verification.applied_action}
                    </div>
                  </div>
                )}
              </div>
            </RevealSection>
          </main>
        </>
      ) : (
        /* VIEW 2: Baseline Benchmark & Scope */
        <main className="relative z-10 mx-auto max-w-5xl space-y-20 px-6 pt-32 pb-36">
          <div className="text-center">
            <div className="inline-flex items-center rounded-full border border-white/10 bg-white/[0.04] px-4 py-1.5 text-xs font-medium text-zinc-300">
              Evaluation &amp; Production Scope
            </div>
            <h1 className="mt-6 font-display text-4xl font-semibold tracking-[-0.035em] text-white sm:text-5xl md:text-6xl">
              Measured against raw-log prompts.
            </h1>
            <p className="mx-auto mt-4 max-w-2xl text-base leading-relaxed text-zinc-400">
              Comparing bounded tool-connected Gemini investigation against a
              single raw-log prompt baseline across {evalData?.total_trials ?? 9}{' '}
              reproducible trials.
            </p>
          </div>

          <RevealSection
            id="sec-eval"
            index="01"
            title="Baseline Benchmark Comparison"
            subtitle="Evaluated across queue_bottleneck, payment_latency, and bad_config (3 trials each)."
            immediate
            rightSlot={
              <div className="flex items-center gap-2.5">
                <span
                  className={`rounded-full border px-3 py-1 font-mono text-xs ${
                    evalData
                      ? 'border-emerald-500/35 bg-emerald-500/10 text-emerald-300'
                      : 'border-amber-500/40 bg-amber-500/10 text-amber-300'
                  }`}
                >
                  {evalData
                    ? 'Measured · GET /api/eval-results'
                    : 'Evaluation Not Yet Run'}
                </span>
                <button
                  type="button"
                  onClick={fetchEvalResults}
                  disabled={isLoadingEval}
                  className="inline-flex items-center gap-1.5 rounded-full border border-white/15 bg-white/[0.05] px-3.5 py-1.5 text-xs font-medium text-white transition hover:border-white/30 disabled:opacity-60"
                >
                  <RefreshCw
                    className={`h-3.5 w-3.5 ${isLoadingEval ? 'animate-spin' : ''}`}
                  />
                  Refresh
                </button>
              </div>
            }
          >
            {!evalData ? (
              <div className="flex items-start gap-4 rounded-2xl border border-amber-500/45 bg-amber-500/[0.08] p-6">
                <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-amber-400" />
                <div>
                  <div className="font-mono text-xs font-semibold tracking-wider text-amber-300 uppercase">
                    Evaluation Not Yet Run
                  </div>
                  <p className="mt-2 text-sm leading-relaxed text-zinc-200">
                    No measured benchmark results are available yet from{' '}
                    <code className="font-mono text-xs text-amber-200">
                      GET /api/eval-results
                    </code>
                    . Start both the simulator (<code className="font-mono text-xs text-zinc-300">:8001</code>) and backend (<code className="font-mono text-xs text-zinc-300">:8000</code>), then run{' '}
                    <code className="rounded bg-black/50 px-1.5 py-0.5 font-mono text-xs text-emerald-300">
                      python eval/evaluate.py
                    </code>{' '}
                    to generate <code className="font-mono text-xs text-amber-200">eval/results.json</code> and click{' '}
                    <span className="font-semibold text-white">Refresh</span>.
                  </p>
                </div>
              </div>
            ) : (
              <>
                <div className="overflow-hidden rounded-2xl border border-white/[0.08] bg-white/[0.02]">
                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-sm">
                      <thead className="border-b border-white/[0.08] bg-black/40 font-mono text-xs tracking-wider text-zinc-400 uppercase">
                        <tr>
                          <th className="px-5 py-4">Method</th>
                          <th className="px-5 py-4">Top-1 Accuracy</th>
                          <th className="px-5 py-4">Avg MTTD</th>
                          <th className="px-5 py-4">Avg Tokens</th>
                          <th className="px-5 py-4">Cost / Incident</th>
                          <th className="px-5 py-4">Misses</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-white/[0.07]">
                        <tr className="bg-white/[0.025]">
                          <td className="px-5 py-5">
                            <div className="font-display text-base font-semibold text-white">
                              {evalData.trace.method}
                            </div>
                            <div className="mt-1 text-xs text-zinc-400">
                              4 bounded tools + hypothesis testing + secret redaction
                            </div>
                          </td>
                          <td className="px-5 py-5 font-mono font-semibold text-emerald-400">
                            {evalData.trace.top1_accuracy_pct}% (
                            {evalData.trace.correct_trials}/
                            {evalData.trace.total_trials})
                          </td>
                          <td className="px-5 py-5 font-mono text-zinc-200">
                            {evalData.trace.avg_mttd_ms} ms
                          </td>
                          <td className="px-5 py-5 font-mono text-zinc-200">
                            {Number(evalData.trace.avg_tokens).toLocaleString()}
                          </td>
                          <td className="px-5 py-5 font-mono font-semibold text-emerald-400">
                            ${Number(evalData.trace.cost_per_incident_usd).toFixed(4)}
                          </td>
                          <td className="px-5 py-5 font-mono font-semibold text-emerald-400">
                            {evalData.trace.misses}
                          </td>
                        </tr>
                        <tr>
                          <td className="px-5 py-5">
                            <div className="font-display text-base font-medium text-zinc-300">
                              {evalData.baseline.method}
                            </div>
                            <div className="mt-1 text-xs text-zinc-500">
                              Dumps raw telemetry rows into a single prompt context
                            </div>
                          </td>
                          <td className="px-5 py-5 font-mono font-semibold text-amber-400">
                            {evalData.baseline.top1_accuracy_pct}% (
                            {evalData.baseline.correct_trials}/
                            {evalData.baseline.total_trials})
                          </td>
                          <td className="px-5 py-5 font-mono text-zinc-400">
                            {evalData.baseline.avg_mttd_ms} ms
                          </td>
                          <td className="px-5 py-5 font-mono text-red-400">
                            {Number(evalData.baseline.avg_tokens).toLocaleString()}
                          </td>
                          <td className="px-5 py-5 font-mono text-amber-400">
                            ${Number(evalData.baseline.cost_per_incident_usd).toFixed(4)}
                          </td>
                          <td className="px-5 py-5 font-mono font-semibold text-red-400">
                            {evalData.baseline.misses}
                          </td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                </div>

                <div className="mt-5 grid grid-cols-1 gap-4 md:grid-cols-3">
                  {evalData.per_scenario.map((row) => (
                    <div
                      key={row.scenario_id}
                      className="rounded-2xl border border-white/[0.08] bg-white/[0.02] p-5"
                    >
                      <div className="flex items-center justify-between font-mono text-xs">
                        <span className="text-zinc-400">{row.scenario_id}</span>
                        <span className="rounded border border-white/10 bg-black/50 px-2 py-0.5 text-zinc-300">
                          GT: {row.ground_truth}
                        </span>
                      </div>
                      <div className="mt-2.5 font-display text-base font-semibold text-white">
                        {row.label}
                      </div>
                      <div className="mt-3 flex items-center gap-2 font-mono text-xs">
                        <span className="rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-0.5 text-emerald-300">
                          TRACE {row.trace_accuracy}
                        </span>
                        <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-2.5 py-0.5 text-amber-300">
                          Base {row.baseline_accuracy}
                        </span>
                      </div>
                      <p className="mt-3 text-xs leading-relaxed text-zinc-400">
                        {row.notes}
                      </p>
                    </div>
                  ))}
                </div>
              </>
            )}
          </RevealSection>

          <RevealSection
            id="sec-scope"
            index="02"
            title="Operational Projections & Honest Scope"
            subtitle="Clear engineering boundaries, integration effort, cost scaling, and synthetic testbed disclosures."
            rightSlot={
              <span className="inline-flex items-center gap-2 rounded-full border border-white/10 bg-white/[0.04] px-3 py-1 font-mono text-xs text-zinc-300">
                <ShieldCheck className="h-3.5 w-3.5 text-emerald-400" />
                Full Disclosure
              </span>
            }
          >
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
              <div className="rounded-2xl border border-white/[0.08] bg-white/[0.02] p-6">
                <div className="flex items-center gap-2 font-mono text-xs font-semibold text-zinc-200 uppercase">
                  <Database className="h-4 w-4 text-zinc-400" />
                  Production Integration (~2–4 hrs)
                </div>
                <p className="mt-3 text-sm leading-relaxed text-zinc-400">
                  Swap the 4 SQLite adapters in{' '}
                  <code className="text-zinc-200">backend/tools.py</code> for
                  read-only OpenTelemetry / Prometheus PromQL, Loki, and
                  Jaeger/Tempo endpoints using least-privilege RBAC tokens and
                  edge secret scrubbing.
                </p>
              </div>

              <div className="rounded-2xl border border-white/[0.08] bg-white/[0.02] p-6">
                <div className="flex items-center gap-2 font-mono text-xs font-semibold text-emerald-400 uppercase">
                  <Coins className="h-4 w-4" />
                  Sub-Linear Cost Scaling (~$0.003/incident)
                </div>
                <p className="mt-3 text-sm leading-relaxed text-zinc-400">
                  Because bounded tools return aggregated metric deltas and
                  capped log snippets (&le;8 rows across &le;6 turns), token
                  usage stays near ~2.3k tokens (~$0.002–$0.003/incident) even
                  as cluster log volume grows.
                </p>
              </div>

              <div className="rounded-2xl border border-white/[0.08] bg-white/[0.02] p-6">
                <div className="flex items-center gap-2 font-mono text-xs font-semibold text-zinc-200 uppercase">
                  <Layers className="h-4 w-4 text-zinc-400" />
                  Next-Stage Validation Plan
                </div>
                <p className="mt-3 text-sm leading-relaxed text-zinc-400">
                  Validate on Google&apos;s 11-service{' '}
                  <strong className="text-white">Online Boutique</strong>{' '}
                  cluster with live Chaos Mesh fault injection (pod CPU
                  throttling, network partitions, DB lock contention) and real
                  OTel collectors.
                </p>
              </div>

              <div className="rounded-2xl border border-amber-500/30 bg-amber-500/[0.04] p-6">
                <div className="flex items-center gap-2 font-mono text-xs font-semibold text-amber-300 uppercase">
                  <AlertTriangle className="h-4 w-4" />
                  Disclosed Synthetic-Test Assumptions
                </div>
                <ul className="mt-3 list-disc space-y-1.5 pl-4 text-sm leading-relaxed text-zinc-400">
                  <li>
                    4-service deterministic simulator backed by local SQLite
                    telemetry.
                  </li>
                  <li>
                    Single-fault injection per trial; concurrent multi-root
                    cascades are out of scope.
                  </li>
                  <li>
                    Remediation runs simulated config resets rather than live
                    Kubernetes mutations.
                  </li>
                </ul>
              </div>
            </div>
          </RevealSection>
        </main>
      )}
    </div>
  )
}
