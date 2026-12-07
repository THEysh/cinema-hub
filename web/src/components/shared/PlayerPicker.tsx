import { useEffect, useRef, useState } from 'react'
import { Check, ChevronDown, Tv2 } from 'lucide-react'
import { toast } from 'sonner'
import {
  getGroupedPlayers,
  playerDisplayName,
  useExternalPlayer,
  type ExternalPlayerId,
  type ExternalPlayerOption,
} from '@/lib/player'
import { cn } from '@/lib/utils'

interface PlayerPickerProps {
  /** 'split' = attached chevron on right of a primary play button; 'button' = standalone selector pill; 'inline' = subtle compact trigger */
  variant?: 'split' | 'button' | 'inline'
  includeWeb?: boolean
  align?: 'left' | 'right'
  className?: string
  onSelect?: (id: ExternalPlayerId) => void
}

export function PlayerPicker({
  variant = 'button',
  includeWeb = true,
  align = 'left',
  className,
  onSelect,
}: PlayerPickerProps) {
  const [player, setPlayer] = useExternalPlayer()
  const [open, setOpen] = useState(false)
  const wrapRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent | TouchEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        setOpen(false)
      }
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false)
    }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('touchstart', onDown)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDown)
      document.removeEventListener('touchstart', onDown)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])

  const grouped = getGroupedPlayers(includeWeb)

  const handleChoose = (opt: ExternalPlayerOption) => {
    setPlayer(opt.id)
    setOpen(false)
    toast.success(`默认播放器已切换为「${opt.name}」`)
    onSelect?.(opt.id)
  }

  const renderGroup = (label: string, items: ExternalPlayerOption[]) => {
    if (items.length === 0) return null
    return (
      <div className="space-y-0.5">
        <div className="px-2.5 pt-2 pb-1 text-[10px] font-semibold uppercase tracking-wider text-slate-500">
          {label}
        </div>
        {items.map((opt) => {
          const active = player === opt.id
          return (
            <button
              key={opt.id}
              type="button"
              onClick={() => handleChoose(opt)}
              className={cn(
                'flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-xs transition-colors cursor-pointer',
                active
                  ? 'bg-blue-500/20 text-white'
                  : 'text-slate-300 hover:bg-white/[0.06] hover:text-white',
              )}
            >
              <span
                className={cn(
                  'flex h-4 w-4 shrink-0 items-center justify-center rounded-full border',
                  active ? 'border-blue-400 bg-blue-500 text-white' : 'border-white/20',
                )}
              >
                {active && <Check className="h-2.5 w-2.5" />}
              </span>
              <span className="min-w-0 flex-1 truncate font-medium">{opt.name}</span>
              <span className="flex shrink-0 items-center gap-1">
                {opt.supportsSub && (
                  <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] text-emerald-300 border border-emerald-500/25">
                    外挂字幕
                  </span>
                )}
                <span className="rounded bg-white/[0.06] px-1.5 py-0.5 text-[10px] text-slate-400">
                  {opt.badge}
                </span>
              </span>
            </button>
          )
        })}
      </div>
    )
  }

  return (
    <div ref={wrapRef} className={cn('relative inline-flex', className)}>
      {variant === 'split' ? (
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          aria-label="切换播放器"
          title={`切换播放器（当前：${playerDisplayName(player)}）`}
          className="inline-flex h-9 items-center justify-center rounded-r-lg border-l border-white/20 bg-blue-600 px-2.5 text-white shadow-sm shadow-blue-950/50 transition-colors hover:bg-blue-500 active:scale-[0.98] cursor-pointer"
        >
          <ChevronDown className={cn('h-4 w-4 transition-transform', open && 'rotate-180')} />
        </button>
      ) : variant === 'inline' ? (
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          className="inline-flex items-center gap-1 rounded-md border border-white/[0.1] bg-white/[0.04] px-2 py-0.5 text-[11px] text-slate-300 transition-colors hover:border-blue-400/40 hover:bg-blue-500/15 hover:text-white cursor-pointer"
        >
          <Tv2 className="h-3 w-3 text-blue-400" />
          <span>{player === 'web' ? 'Jellyfin' : playerDisplayName(player)}</span>
          <ChevronDown className={cn('h-3 w-3 opacity-70 transition-transform', open && 'rotate-180')} />
        </button>
      ) : (
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          className="inline-flex h-10 items-center gap-1.5 rounded-xl border border-white/[0.1] bg-white/[0.05] px-3 text-xs font-medium text-slate-200 transition-colors hover:border-white/[0.2] hover:bg-white/[0.1] hover:text-white cursor-pointer"
        >
          <Tv2 className="h-3.5 w-3.5 text-blue-400" />
          <span>{player === 'web' ? 'Jellyfin' : playerDisplayName(player)}</span>
          <ChevronDown className={cn('h-3.5 w-3.5 opacity-70 transition-transform', open && 'rotate-180')} />
        </button>
      )}

      {open && (
        <div
          className={cn(
            'absolute top-full z-50 mt-1.5 w-72 max-h-80 overflow-y-auto rounded-2xl border border-white/[0.12] bg-[#121726]/98 p-1.5 shadow-2xl shadow-black/70 backdrop-blur-xl',
            align === 'right' ? 'right-0' : 'left-0',
          )}
        >
          {renderGroup(grouped.primaryLabel, grouped.primary)}
          {grouped.secondary.length > 0 && (
            <div className="mt-1 border-t border-white/[0.07] pt-1">
              {renderGroup(grouped.secondaryLabel, grouped.secondary)}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
