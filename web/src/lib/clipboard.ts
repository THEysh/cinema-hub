/**
 * Unified cross-platform clipboard utilities.
 * Works on HTTPS, non-HTTPS LAN HTTP origins, inside Radix UI Dialog focus traps,
 * and on iOS Safari / PWA (contentEditable-free textarea mounted inside active dialog).
 */

export function copyTextSync(text: string): boolean {
  if (!text) return false
  try {
    const active = document.activeElement as HTMLElement | null
    const container = (active?.closest?.('[role="dialog"]') as HTMLElement | null) || document.body

    const ta = document.createElement('textarea')
    ta.value = text
    ta.setAttribute('aria-hidden', 'true')
    ta.style.position = 'fixed'
    ta.style.top = '0'
    ta.style.left = '0'
    ta.style.width = '1px'
    ta.style.height = '1px'
    ta.style.padding = '0'
    ta.style.border = 'none'
    ta.style.outline = 'none'
    ta.style.boxShadow = 'none'
    ta.style.background = 'transparent'
    ta.style.fontSize = '16px'
    ta.style.opacity = '0.01'
    container.appendChild(ta)

    ta.focus({ preventScroll: true })
    ta.select()
    try {
      ta.setSelectionRange(0, text.length)
    } catch {
      // ignore
    }
    const ok = document.execCommand('copy')
    container.removeChild(ta)
    active?.focus?.({ preventScroll: true })
    return ok
  } catch {
    return false
  }
}

export async function copyTextSafe(text: string): Promise<boolean> {
  if (!text) return false
  try {
    if (window.isSecureContext && navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch {
    // fallback for non-HTTPS LAN origins or iOS Safari
  }
  return copyTextSync(text)
}
