/**
 * Reliable SPA scroll position memory & async-height-aware restoration.
 * Prevents "jump back to top" when navigating back/forward across pages or
 * multi-level library views whose content renders asynchronously.
 */

const SESSION_PREFIX = 'finder.scrollY.v1:'
const memMap = new Map<string, number>()

let activeCancel: (() => void) | null = null

export function saveRouteScroll(key: string, y?: number): void {
  if (!key) return
  const val = Math.max(0, Math.round(y ?? window.scrollY ?? 0))
  memMap.set(key, val)
  try {
    sessionStorage.setItem(SESSION_PREFIX + key, String(val))
  } catch {
    // ignore quota / private mode
  }
}

export function loadRouteScroll(key: string): number | null {
  if (!key) return null
  const m = memMap.get(key)
  if (m !== undefined) return m
  try {
    const raw = sessionStorage.getItem(SESSION_PREFIX + key)
    if (raw != null) {
      const n = Number(raw)
      if (Number.isFinite(n) && n >= 0) {
        memMap.set(key, n)
        return n
      }
    }
  } catch {
    // ignore
  }
  return null
}

export function cancelPendingScrollRestore(): void {
  if (activeCancel) {
    activeCancel()
    activeCancel = null
  }
}

/**
 * Restore scrollY to `targetY`, retrying briefly across animation frames until
 * asynchronously rendered lists/images have expanded document height enough to
 * reach `targetY`. Immediately aborts if the user manually scrolls or touches.
 */
export function restoreScrollWhenReady(targetY: number, maxWaitMs = 700): () => void {
  cancelPendingScrollRestore()
  const y = Math.max(0, Math.round(targetY))

  if (y === 0) {
    requestAnimationFrame(() => {
      window.scrollTo({ top: 0, behavior: 'instant' as ScrollBehavior })
    })
    return () => {}
  }

  let stopped = false
  let rafId = 0
  const startedAt = performance.now()

  const stop = () => {
    if (stopped) return
    stopped = true
    if (rafId) cancelAnimationFrame(rafId)
    window.removeEventListener('wheel', stop)
    window.removeEventListener('touchstart', stop)
    window.removeEventListener('pointerdown', stop)
    if (activeCancel === stop) activeCancel = null
  }

  window.addEventListener('wheel', stop, { passive: true })
  window.addEventListener('touchstart', stop, { passive: true })
  window.addEventListener('pointerdown', stop, { passive: true })
  activeCancel = stop

  const step = () => {
    if (stopped) return
    const maxScrollable = Math.max(0, document.documentElement.scrollHeight - window.innerHeight)
    window.scrollTo({ top: y, behavior: 'instant' as ScrollBehavior })

    const reached = Math.abs(window.scrollY - y) <= 4 && maxScrollable >= y - 4
    const timedOut = performance.now() - startedAt >= maxWaitMs
    if (reached || timedOut) {
      stop()
      return
    }
    rafId = requestAnimationFrame(step)
  }

  rafId = requestAnimationFrame(step)
  return stop
}
