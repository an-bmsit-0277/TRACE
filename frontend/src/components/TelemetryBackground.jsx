import { useEffect, useRef } from 'react'

/**
 * Dark telemetry-inspired ambient background for TRACE.
 * Combines a deep #050507 obsidian base, soft blue-grey atmospheric lighting,
 * and a sparse two-layer interconnected particle topology on HTML5 Canvas
 * with gentle organic drift and restrained pointer responsiveness.
 * Disables cursor tracking on touch devices and respects reduced-motion settings.
 */
export default function TelemetryBackground({ className = '' }) {
  const containerRef = useRef(null)
  const canvasRef = useRef(null)

  useEffect(() => {
    const container = containerRef.current
    const canvas = canvasRef.current
    if (!container || !canvas || typeof window === 'undefined') return undefined

    const ctx = canvas.getContext('2d')
    if (!ctx) return undefined

    const coarsePointerQuery = window.matchMedia(
      '(hover: none) and (pointer: coarse)',
    )
    const reducedMotionQuery = window.matchMedia(
      '(prefers-reduced-motion: reduce)',
    )

    let isTouchDevice = coarsePointerQuery.matches
    let prefersReducedMotion = reducedMotionQuery.matches

    let width = container.clientWidth || window.innerWidth
    let height = container.clientHeight || window.innerHeight
    let dpr = Math.min(window.devicePixelRatio || 1, 2)

    const pointer = {
      targetX: -9999,
      targetY: -9999,
      currentX: -9999,
      currentY: -9999,
      targetActive: 0,
      currentActive: 0,
      varsDirty: true,
    }

    const computeTargetCount = (w, h) => {
      const count = Math.round((w * h) / 40000)
      return Math.max(18, Math.min(40, count))
    }

    const createNode = (w, h, index) => {
      const isNear = index % 9 >= 4 // ~55% near layer, ~45% far layer
      const angle = Math.random() * Math.PI * 2
      const baseSpeed = isNear ? 6 + Math.random() * 5 : 3.5 + Math.random() * 3.5
      return {
        x: Math.random() * w,
        y: Math.random() * h,
        ox: 0,
        oy: 0,
        angle,
        speed: baseSpeed,
        phase: Math.random() * Math.PI * 2,
        turnFreq: 0.22 + Math.random() * 0.25,
        isNear,
        isHub: isNear && index % 5 === 0,
        radius: isNear ? 1.3 + Math.random() * 0.6 : 0.85 + Math.random() * 0.4,
        baseAlpha: isNear
          ? 0.22 + Math.random() * 0.12
          : 0.13 + Math.random() * 0.08,
      }
    }

    let nodes = Array.from(
      { length: computeTargetCount(width, height) },
      (_, idx) => createNode(width, height, idx),
    )

    const syncCanvasSize = () => {
      const nextWidth = container.clientWidth || window.innerWidth
      const nextHeight = container.clientHeight || window.innerHeight
      dpr = Math.min(window.devicePixelRatio || 1, 2)

      if (
        width > 0 &&
        height > 0 &&
        (nextWidth !== width || nextHeight !== height)
      ) {
        const scaleX = nextWidth / width
        const scaleY = nextHeight / height
        for (let i = 0; i < nodes.length; i += 1) {
          nodes[i].x *= scaleX
          nodes[i].y *= scaleY
        }
      }

      width = nextWidth
      height = nextHeight
      canvas.width = Math.max(1, Math.floor(width * dpr))
      canvas.height = Math.max(1, Math.floor(height * dpr))
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0)

      const desiredCount = computeTargetCount(width, height)
      if (nodes.length < desiredCount) {
        while (nodes.length < desiredCount) {
          nodes.push(createNode(width, height, nodes.length))
        }
      } else if (nodes.length > desiredCount) {
        nodes = nodes.slice(0, desiredCount)
      }
    }

    const applyPointerVars = () => {
      container.style.setProperty('--ptr-x', `${pointer.currentX.toFixed(1)}px`)
      container.style.setProperty('--ptr-y', `${pointer.currentY.toFixed(1)}px`)
      container.style.setProperty(
        '--ptr-active',
        pointer.currentActive.toFixed(3),
      )
    }

    const drawFrame = (dtSeconds, elapsedSeconds) => {
      ctx.clearRect(0, 0, width, height)

      const pad = 32
      const interactRadius = 215
      const interactRadiusSq = interactRadius * interactRadius
      const hasPointer =
        !isTouchDevice && !prefersReducedMotion && pointer.currentActive > 0.01

      // 1. Slow organic node drift + gentle magnetic cursor displacement
      for (let i = 0; i < nodes.length; i += 1) {
        const n = nodes[i]

        if (dtSeconds > 0 && !prefersReducedMotion) {
          const organicTurn =
            Math.sin(elapsedSeconds * n.turnFreq + n.phase) * 0.24
          const currentAngle = n.angle + organicTurn
          n.x += Math.cos(currentAngle) * n.speed * dtSeconds
          n.y += Math.sin(currentAngle) * n.speed * dtSeconds

          if (n.x < -pad) n.x = width + pad
          else if (n.x > width + pad) n.x = -pad

          if (n.y < -pad) n.y = height + pad
          else if (n.y > height + pad) n.y = -pad
        }

        let targetOx = 0
        let targetOy = 0

        if (hasPointer) {
          const dx = pointer.currentX - n.x
          const dy = pointer.currentY - n.y
          const distSq = dx * dx + dy * dy
          if (distSq < interactRadiusSq && distSq > 1) {
            const dist = Math.sqrt(distSq)
            const pull =
              (1 - dist / interactRadius) *
              pointer.currentActive *
              (n.isNear ? 11 : 5)
            targetOx = (dx / dist) * pull
            targetOy = (dy / dist) * pull
          }
        }

        const ease = prefersReducedMotion ? 1 : 0.08
        n.ox += (targetOx - n.ox) * ease
        n.oy += (targetOy - n.oy) * ease
      }

      // 2. Build sparse, capped connections per layer so topology stays clean
      const linkCounts = new Uint8Array(nodes.length)
      const maxLinksPerNode = 3

      for (let i = 0; i < nodes.length; i += 1) {
        if (linkCounts[i] >= maxLinksPerNode) continue
        const a = nodes[i]
        const ax = a.x + a.ox
        const ay = a.y + a.oy
        const maxDist = a.isNear ? 180 : 138
        const maxDistSq = maxDist * maxDist

        for (let j = i + 1; j < nodes.length; j += 1) {
          if (linkCounts[i] >= maxLinksPerNode) break
          if (linkCounts[j] >= maxLinksPerNode) continue

          const b = nodes[j]
          if (a.isNear !== b.isNear) continue

          const bx = b.x + b.ox
          const by = b.y + b.oy
          const dx = bx - ax
          const dy = by - ay
          const distSq = dx * dx + dy * dy
          if (distSq >= maxDistSq || distSq < 4) continue

          linkCounts[i] += 1
          linkCounts[j] += 1

          const dist = Math.sqrt(distSq)
          const proximity = 1 - dist / maxDist
          let alpha =
            proximity * proximity * (a.isNear ? 0.145 : 0.075)
          let strokeTint = a.isNear ? '164, 188, 216' : '132, 152, 178'

          if (hasPointer) {
            const mx = (ax + bx) * 0.5 - pointer.currentX
            const my = (ay + by) * 0.5 - pointer.currentY
            const mDistSq = mx * mx + my * my
            if (mDistSq < interactRadiusSq) {
              const spot =
                (1 - Math.sqrt(mDistSq) / interactRadius) *
                pointer.currentActive
              alpha += proximity * spot * (a.isNear ? 0.19 : 0.09)
              if (a.isNear && spot > 0.25) {
                strokeTint = '196, 218, 242'
              }
            }
          }

          if (alpha <= 0.005) continue

          // Gentle flowing Bezier curvature along edge normal
          const nx = -dy / dist
          const ny = dx / dist
          const bendSeed = a.phase * 1.3 + b.phase * 0.7
          const bend =
            Math.sin(elapsedSeconds * 0.35 + bendSeed) *
            Math.min(10, dist * 0.06)
          const cx = (ax + bx) * 0.5 + nx * bend
          const cy = (ay + by) * 0.5 + ny * bend

          ctx.lineWidth = a.isNear ? 0.85 : 0.65
          ctx.strokeStyle = `rgba(${strokeTint}, ${alpha.toFixed(3)})`
          ctx.beginPath()
          ctx.moveTo(ax, ay)
          ctx.quadraticCurveTo(cx, cy, bx, by)
          ctx.stroke()
        }
      }

      // 3. Draw telemetry nodes
      for (let i = 0; i < nodes.length; i += 1) {
        const n = nodes[i]
        const px = n.x + n.ox
        const py = n.y + n.oy

        let alpha = n.baseAlpha
        let radius = n.radius
        let spot = 0

        if (hasPointer) {
          const dx = px - pointer.currentX
          const dy = py - pointer.currentY
          const distSq = dx * dx + dy * dy
          if (distSq < interactRadiusSq) {
            spot =
              (1 - Math.sqrt(distSq) / interactRadius) * pointer.currentActive
            alpha += spot * (n.isNear ? 0.34 : 0.18)
            radius += spot * (n.isNear ? 0.4 : 0.2)
          }
        }

        const fillTint = n.isNear ? '206, 220, 238' : '148, 166, 190'
        ctx.fillStyle = `rgba(${fillTint}, ${alpha.toFixed(3)})`
        ctx.beginPath()
        ctx.arc(px, py, radius, 0, Math.PI * 2)
        ctx.fill()

        if (n.isHub) {
          const ringAlpha = 0.11 + spot * 0.24
          ctx.lineWidth = 0.65
          ctx.strokeStyle = `rgba(176, 200, 228, ${ringAlpha.toFixed(3)})`
          ctx.beginPath()
          ctx.arc(px, py, radius + 3.2, 0, Math.PI * 2)
          ctx.stroke()
        }
      }
    }

    let rafId = 0
    const startTime = performance.now()
    let lastTime = startTime

    const tick = (now) => {
      const dtSeconds = Math.min((now - lastTime) / 1000, 0.05)
      const elapsedSeconds = (now - startTime) / 1000
      lastTime = now

      if (!isTouchDevice && !prefersReducedMotion) {
        const posDiffX = pointer.targetX - pointer.currentX
        const posDiffY = pointer.targetY - pointer.currentY
        const activeDiff = pointer.targetActive - pointer.currentActive
        let shouldFlushVars = false

        if (
          Math.abs(posDiffX) > 0.2 ||
          Math.abs(posDiffY) > 0.2 ||
          Math.abs(activeDiff) > 0.004
        ) {
          pointer.currentX += posDiffX * 0.16
          pointer.currentY += posDiffY * 0.16
          pointer.currentActive += activeDiff * 0.12
          pointer.varsDirty = true
          shouldFlushVars = true
        } else if (pointer.varsDirty) {
          pointer.currentX = pointer.targetX
          pointer.currentY = pointer.targetY
          pointer.currentActive = pointer.targetActive
          pointer.varsDirty = false
          shouldFlushVars = true
        }

        if (shouldFlushVars) {
          applyPointerVars()
        }
      }

      drawFrame(dtSeconds, elapsedSeconds)

      if (!prefersReducedMotion) {
        rafId = window.requestAnimationFrame(tick)
      } else {
        rafId = 0
      }
    }

    const startLoop = () => {
      if (prefersReducedMotion) {
        drawFrame(0, 0)
        return
      }
      if (!rafId) {
        lastTime = performance.now()
        rafId = window.requestAnimationFrame(tick)
      }
    }

    const handlePointerMove = (event) => {
      if (isTouchDevice || prefersReducedMotion) return

      if (event.pointerType === 'touch') {
        pointer.targetActive = 0
        pointer.varsDirty = true
        return
      }

      const nextX = event.clientX
      const nextY = event.clientY

      if (pointer.currentActive < 0.02) {
        pointer.currentX = nextX
        pointer.currentY = nextY
      }

      pointer.targetX = nextX
      pointer.targetY = nextY
      pointer.targetActive = 1
      pointer.varsDirty = true
    }

    const handlePointerLeave = () => {
      if (pointer.targetActive === 0 && pointer.currentActive === 0) return
      pointer.targetActive = 0
      pointer.varsDirty = true
    }

    const handleResize = () => {
      syncCanvasSize()
      if (prefersReducedMotion) {
        drawFrame(0, 0)
      }
    }

    const handleMediaChange = () => {
      isTouchDevice = coarsePointerQuery.matches
      prefersReducedMotion = reducedMotionQuery.matches
      if (isTouchDevice || prefersReducedMotion) {
        pointer.targetActive = 0
        pointer.currentActive = 0
        applyPointerVars()
      }
      if (prefersReducedMotion && rafId) {
        window.cancelAnimationFrame(rafId)
        rafId = 0
        drawFrame(0, 0)
      } else if (!prefersReducedMotion && !rafId) {
        startLoop()
      }
    }

    const handleVisibilityChange = () => {
      if (!document.hidden) {
        lastTime = performance.now()
      }
    }

    syncCanvasSize()
    applyPointerVars()
    startLoop()

    window.addEventListener('pointermove', handlePointerMove, { passive: true })
    document.documentElement.addEventListener('mouseleave', handlePointerLeave)
    window.addEventListener('blur', handlePointerLeave)
    window.addEventListener('resize', handleResize, { passive: true })
    document.addEventListener('visibilitychange', handleVisibilityChange)
    coarsePointerQuery.addEventListener('change', handleMediaChange)
    reducedMotionQuery.addEventListener('change', handleMediaChange)

    return () => {
      if (rafId) {
        window.cancelAnimationFrame(rafId)
      }
      window.removeEventListener('pointermove', handlePointerMove)
      document.documentElement.removeEventListener(
        'mouseleave',
        handlePointerLeave,
      )
      window.removeEventListener('blur', handlePointerLeave)
      window.removeEventListener('resize', handleResize)
      document.removeEventListener('visibilitychange', handleVisibilityChange)
      coarsePointerQuery.removeEventListener('change', handleMediaChange)
      reducedMotionQuery.removeEventListener('change', handleMediaChange)
    }
  }, [])

  return (
    <div
      ref={containerRef}
      aria-hidden="true"
      className={`pointer-events-none fixed inset-0 z-0 overflow-hidden bg-[#050507] ${className}`.trim()}
    >
      {/* Subtle ambient blue-grey atmospheric lighting */}
      <div
        className="absolute inset-0"
        style={{
          backgroundImage: [
            'radial-gradient(ellipse 66% 46% at 50% 14%, rgba(108, 134, 168, 0.115) 0%, rgba(54, 72, 96, 0.045) 48%, transparent 78%)',
            'radial-gradient(circle at 84% 50%, rgba(76, 100, 132, 0.075) 0%, rgba(38, 52, 72, 0.025) 45%, transparent 72%)',
            'radial-gradient(circle at 14% 80%, rgba(84, 106, 136, 0.06) 0%, transparent 64%)',
          ].join(', '),
        }}
      />

      {/* Restrained organic telemetry node-and-link network */}
      <canvas ref={canvasRef} className="absolute inset-0 h-full w-full" />

      {/* Subtle ambient pointer illumination */}
      <div
        className="absolute inset-0 will-change-[opacity]"
        style={{
          backgroundImage:
            'radial-gradient(circle 240px at var(--ptr-x, -9999px) var(--ptr-y, -9999px), rgba(148, 178, 214, 0.045) 0%, rgba(108, 136, 172, 0.014) 48%, transparent 78%)',
          opacity: 'var(--ptr-active, 0)',
        }}
      />

      {/* Deep obsidian edge vignette for visual depth and text contrast */}
      <div
        className="absolute inset-0"
        style={{
          backgroundImage:
            'radial-gradient(ellipse 88% 80% at 50% 42%, transparent 44%, rgba(3, 4, 6, 0.72) 100%)',
        }}
      />
    </div>
  )
}
