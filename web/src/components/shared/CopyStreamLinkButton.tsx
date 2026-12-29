import { useEffect, useRef, useState } from 'react'
import { Check, ChevronDown, Link2, Loader2 } from 'lucide-react'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'

export type StreamQualityId = 'original' | '1080p' | '720p' | '480p'

export interface StreamQualityOption {
  id: StreamQualityId
  label: string
  shortLabel: string
  desc: string
  minHeight: number
}

const ALL_QUALITIES: StreamQualityOption[] = [
  { id: 'original', label: '原画（最高清晰度）', shortLabel: '原画', desc: '零转码 · 拖动秒开 · 默认', minHeight: 0 },
  { id: '1080p', label: '1080p 高清', shortLabel: '1080p', desc: '约 8 Mbps · 适合 4K 压制 / 远程 Wi-Fi', minHeight: 1080 },
  { id: '720p', label: '720p 流畅', shortLabel: '720p', desc: '约 4 Mbps · 适合 4G/5G 流量', minHeight: 720 },
  { id: '480p', label: '480p 省流', shortLabel: '480p', desc: '约 1.5 Mbps · 弱网省流兜底', minHeight: 0 },
]

/**
 * Infer source video height from filename/title hints so we never offer upscaled tiers
 * (e.g. a 720p source will hide 1080p and only offer Original / 720p / 480p).
 * Returns 2160 when unknown so all tiers remain available.
 */
export function inferSourceHeight(hints: Array<string | undefined | null>): number {
  let maxDetected = 0
  for (const raw of hints) {
    const s = String(raw || '')
    if (!s) continue
    if (/(?:2160p|\b4k\b|\buhd\b)/i.test(s)) {
      maxDetected = Math.max(maxDetected, 2160)
    } else if (/(?:1080p|1080i|\bfhd\b)/i.test(s)) {
      maxDetected = Math.max(maxDetected, 1080)
    } else if (/(?:720p|\bhd\b)/i.test(s)) {
      maxDetected = Math.max(maxDetected, 720)
    } else if (/(?:480p|576p|360p|\bsd\b)/i.test(s)) {
      maxDetected = Math.max(maxDetected, 480)
    }
  }
  return maxDetected || 2160
}

export function getAvailableQualities(sourceHeight = 2160): StreamQualityOption[] {
  const h = sourceHeight > 0 ? sourceHeight : 2160
  return ALL_QUALITIES.filter((opt) => opt.id === 'original' || opt.minHeight <= h)
}

export function qualityLabelOf(q: StreamQualityId): string {
  return ALL_QUALITIES.find((x) => x.id === q)?.shortLabel || '原画'
}

/**
 * Synchronously rewrite an already-issued play-ticket URL to the requested quality tier.
 * Pure string transform -> 0 network latency, 100% iOS Safari sync clipboard compatible!
 */
export function applyQualityToPlayUrl(baseUrl: string, quality: StreamQualityId): string {
  if (!baseUrl || quality === 'original') return baseUrl
  try {
    const u = new URL(baseUrl, window.location.origin)
    if (u.pathname.startsWith('/api/jf/stream')) {
      u.pathname = u.pathname.replace(/\/video\.[^/]+$/i, '/video.mp4')
      u.searchParams.set('q', quality)
      return u.toString()
    }
    if (u.pathname === '/api/adult/file' || u.pathname.startsWith('/api/adult/file/')) {
      u.pathname = '/api/adult/stream'
      u.searchParams.set('q', quality)
      return u.toString()
    }
    u.searchParams.set('q', quality)
    return u.toString()
  } catch {
    const sep = baseUrl.includes('?') ? '&' : '?'
    return `${baseUrl}${sep}q=${encodeURIComponent(quality)}`
  }
}

export interface CopyStreamLinkButtonProps {
  /** Called synchronously/asynchronously when user clicks main button (original) or a quality tier */
  onCopy: (quality: StreamQualityId) => void
  /** Source resolution hints used to hide upscaled quality options */
  sourceHints?: Array<string | undefined | null>
  disabled?: boolean
  loading?: boolean
  copied?: boolean
  title?: string
  size?: 'default' | 'sm' | 'xs'
}

export function CopyStreamLinkButton({
  onCopy,
  sourceHints = [],
  disabled = false,
  loading = false,
  copied = false,
  title = '点击直接复制原画直链，或点右侧箭头选择不同清晰度',
  size = 'default',
}: CopyStreamLinkButtonProps) {
  const [open, setOpen] = useState(false)
  const wrapRef = useRef<HTMLDivElement>(null)
  const sourceHeight = inferSourceHeight(sourceHints)
  const options = getAvailableQualities(sourceHeight)

  useEffect(() => {
    if (!open) return
    const onDocClick = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        setOpen(false)
      }
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false)
    }
    document.addEventListener('mousedown', onDocClick)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDocClick)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])

  return (
    <div ref={wrapRef} className="relative inline-flex items-stretch">
      <Button
        variant="secondary"
        size={size}
        disabled={disabled || loading}
        onClick={() => onCopy('original')}
        title={title}
        className={cn(
          'rounded-r-none border-r-0',
          copied && 'border-emerald-500/40 text-emerald-300',
        )}
      >
        {loading ? (
          <Loader2 className="h-4 w-4 animate-spin" />
        ) : copied ? (
          <Check className="h-4 w-4 text-emerald-400" />
        ) : (
          <Link2 className="h-4 w-4 text-sky-400" />
        )}
        {copied ? '已复制直链' : '复制直链'}
      </Button>
      <Button
        variant="secondary"
        size={size}
        disabled={disabled || loading}
        onClick={() => setOpen((v) => !v)}
        aria-label="选择清晰度并复制直链"
        title="选择清晰度并复制直链"
        className={cn(
          'rounded-l-none border-l border-white/[0.12] px-2',
          copied && 'border-emerald-500/40 text-emerald-300',
        )}
      >
        <ChevronDown className={cn('h-3.5 w-3.5 transition-transform', open && 'rotate-180')} />
      </Button>

      {open && (
        <div className="absolute left-0 top-full z-50 mt-1.5 w-60 max-w-[calc(100vw-2rem)] rounded-xl border border-white/[0.12] bg-[#121726] p-1.5 shadow-2xl shadow-black/70 backdrop-blur-xl">
          <div className="px-2.5 py-1 text-[10px] font-medium text-slate-400">
            选择清晰度 · 点击立即复制直链
          </div>
          <div className="space-y-0.5">
            {options.map((opt) => (
              <button
                key={opt.id}
                type="button"
                onClick={() => {
                  setOpen(false)
                  onCopy(opt.id)
                }}
                className="flex w-full flex-col rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-white/[0.08] cursor-pointer"
              >
                <div className="flex items-center justify-between gap-2">
                  <span
                    className={cn(
                      'text-xs font-medium',
                      opt.id === 'original' ? 'text-sky-300' : 'text-slate-100',
                    )}
                  >
                    {opt.label}
                  </span>
                  {opt.id === 'original' && (
                    <span className="rounded bg-sky-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-sky-200">
                      默认
                    </span>
                  )}
                </div>
                <span className="text-[10.5px] text-slate-400">{opt.desc}</span>
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
