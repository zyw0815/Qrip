import { useEffect, useRef } from 'react'

type Point = { x: number; y: number }

function entryAngle(box: DOMRect, point: Point, previous?: Point) {
  let { x, y } = point
  if (previous) {
    // Intersect the last pointer segment with the box so a fast move still
    // lights the edge the pointer crossed, even if it ends deep inside.
    const dx = x - previous.x
    const dy = y - previous.y
    const acrossX = dx ? ((dx > 0 ? box.left : box.right) - previous.x) / dx : -Infinity
    const acrossY = dy ? ((dy > 0 ? box.top : box.bottom) - previous.y) / dy : -Infinity
    const entry = Math.max(acrossX, acrossY)
    if (entry >= 0 && entry <= 1) {
      x = previous.x + entry * dx
      y = previous.y + entry * dy
    }
  }
  const angle = Math.atan2(x - (box.left + box.width / 2), box.top + box.height / 2 - y)
  return angle * 180 / Math.PI
}

export default function GlassBackdrop() {
  const backdrop = useRef<HTMLDivElement>(null)
  const reflection = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const scene = backdrop.current!
    const glow = reflection.current!
    const motion = window.matchMedia('(prefers-reduced-motion: no-preference) and (any-hover: hover)')
    let frame = 0
    let x = 0
    let y = 0
    let inside = false
    let windowVisible = true
    let active: HTMLElement | null = null
    let previousPointer: Point | undefined
    let pointerMoved = false
    const traces = new Map<HTMLElement, HTMLSpanElement>()

    function removeTrace(surface: HTMLElement) {
      traces.get(surface)?.remove()
      traces.delete(surface)
    }

    function traceEdge(surface: HTMLElement, angle: number) {
      removeTrace(surface)
      // Let a trace finish after the pointer leaves, but bound the work
      // when the pointer passes quickly over many rows.
      const oldest = traces.keys().next().value
      if (traces.size >= 4 && oldest) removeTrace(oldest)
      const trace = document.createElement('span')
      trace.className = 'glass-edge-trace'
      trace.setAttribute('aria-hidden', 'true')
      trace.style.setProperty('--trace-start', `${angle}deg`)
      const dispose = () => {
        if (traces.get(surface) === trace) removeTrace(surface)
      }
      trace.addEventListener('animationend', dispose, { once: true })
      trace.addEventListener('animationcancel', dispose, { once: true })
      traces.set(surface, trace)
      surface.append(trace)
    }

    function clear() {
      cancelAnimationFrame(frame)
      frame = 0
      inside = false
      previousPointer = undefined
      pointerMoved = false
      glow.removeAttribute('data-lit')
      active?.removeAttribute('data-lit')
      active = null
      traces.forEach((_, surface) => removeTrace(surface))
    }

    function paint() {
      frame = 0
      const panel = document.elementFromPoint(x, y)?.closest<HTMLElement>('.glass-panel') ?? null
      // Scrolling can move another panel under a stationary pointer.
      const bounds = panel?.getBoundingClientRect()
      if (active !== panel) active?.removeAttribute('data-lit')
      if (panel && bounds) {
        panel.style.setProperty('--glint-x', `${Math.round(x - bounds.left)}px`)
        panel.style.setProperty('--glint-y', `${Math.round(y - bounds.top)}px`)
        panel.toggleAttribute('data-lit', true)
        if (pointerMoved && active !== panel) {
          traceEdge(panel, entryAngle(bounds, { x, y }, previousPointer))
        }
      }
      if (pointerMoved) previousPointer = { x, y }
      pointerMoved = false
      active = panel
      glow.style.transform = `translate3d(${x}px, ${y}px, 0)`
      glow.toggleAttribute('data-lit', true)
    }

    function schedule() {
      if (inside && !frame) frame = requestAnimationFrame(paint)
    }
    function move(event: PointerEvent) {
      if (event.pointerType === 'touch' || !motion.matches || scene.hasAttribute('data-paused')) return
      x = event.clientX
      y = event.clientY
      inside = true
      pointerMoved = true
      schedule()
    }
    function leave(event: PointerEvent) {
      if (!event.relatedTarget) clear()
    }
    function setPaused(paused: boolean) {
      scene.toggleAttribute('data-paused', paused)
      if (paused || !motion.matches) clear()
    }
    function syncWindow() {
      setPaused(!windowVisible || document.hidden || !document.hasFocus())
    }

    syncWindow()
    const listeners = new AbortController()
    const options = { signal: listeners.signal, passive: true }
    document.addEventListener('pointermove', move, options)
    document.addEventListener('pointerout', leave, options)
    document.addEventListener('pointercancel', clear, options)
    document.addEventListener('scroll', schedule, { ...options, capture: true })
    window.addEventListener('resize', schedule, options)
    window.addEventListener('focus', syncWindow, options)
    window.addEventListener('blur', () => setPaused(true), options)
    document.addEventListener('visibilitychange', syncWindow, options)
    motion.addEventListener('change', syncWindow, options)
    const unsubscribe = window.electronAPI?.onWindowVisibility?.((visible) => {
      windowVisible = visible
      syncWindow()
    })
    return () => {
      unsubscribe?.()
      listeners.abort()
      clear()
    }
  }, [])

  return (
    <div ref={backdrop} aria-hidden="true" className="glass-scene">
      <div ref={reflection} className="ambient-reflection" />
    </div>
  )
}
