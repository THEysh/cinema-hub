import { useCallback, useEffect, useLayoutEffect, useRef, useState, type CSSProperties } from 'react'
import { Check, ChevronDown, Tv2, X } from 'lucide-react'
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

const MENU_WIDTH = 288
const VIEWPORT_PAD = 12

export function PlayerPicker({
  variant = 'button',
  includeWeb = true,
  align = 'left',
  className,
  onSelect,
}: PlayerPickerProps) {
  const [player, setPlayer] = useExternalPlayer()
  const [open, setOpen] = useState(false)
  const [isMobile, setIsMobile] = useState(false)
  const [popoverStyle, setPopoverStyle] = useState<CSSProperties | null>(null)
  const wrapRef = useRef<HTMLDivElement | null>(null)
  const triggerRef = useRef<HTMLButtonElement | null>(null)
  const menuRef = useRef<HTMLDivElement | null>(null)

  const updatePosition = useCallback(() => {
    if (typeof window === 'undefined') return
    const vw = window.innerWidth
    const vh = window.innerHeight
    if (vw < 640) {
      setIsMobile(true)
      setPopoverStyle(null)
      return
    }
    setIsMobile(false)
    const rect = triggerRef.current?.getBoundingClientRect()
    if (!rect) return
    const width = Math.min(MENU_WIDTH, vw - VIEWPORT_PAD * 2)
    const desiredLeft = align === 'right' ? rect.right - width : rect.left
    const left = Math.max(VIEWPORT_PAD, Math.min(desiredLeft, vw - width - VIEWPORT_PAD))
    const spaceBelow = vh - rect.bottom - VIEWPORT_PAD
    const spaceAbove = rect.top - VIEWPORT_PAD
    const openUp = spaceBelow < 220 && spaceAbove > spaceBelow
    const maxHeight = Math.max(160, Math.min(340, (openUp ? spaceAbove : spaceBelow) - 6))
    setPopoverStyle(
      openUp
        ? { left, bottom: vh - rect.top + 6, width, maxHeight }
        : { left, top: rect.bottom + 6, width, maxHeight },
    )
  }, [align])

  useLayoutEffect(() => {
    if (!open) return
    updatePosition()
  }, [open, updatePosition])

  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent | TouchEvent) => {
      const target = e.target as Node
      if (
        wrapRef.current &&
        !wrapRef.current.contains(target) &&
        (!menuRef.current || !menuRef.current.contains(target))
      ) {
        setOpen(false)
      }
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation()
        setOpen(false)
      }
    }
    const onViewportChange = () => updatePosition()
    document.addEventListener('mousedown', onDown)
    document.addEventListener('touchstart', onDown)
    document.addEventListener('keydown', onKey, true)
    window.addEventListener('resize', onViewportChange)
    window.addEventListener('scroll', onViewportChange, true)
    return () => {
      document.removeEventListener('mousedown', onDown)
      document.removeEventListener('touchstart', onDown)
      document.removeEventListener('keydown', onKey, true)
      window.removeEventListener('resize', onViewportChange)
      window.removeEventListener('scroll', onViewportChange, true)
    }
  }, [open, updatePosition])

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
                'flex w-full items-center gap-2 rounded-lg px-2.5 py-2.5 sm:py-2 text-left text-xs transition-colors cursor-pointer',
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
          ref={triggerRef}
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
          ref={triggerRef}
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
          ref={triggerRef}
          type="button"
          onClick={() => setOpen((v) => !v)}
          className="inline-flex h-10 items-center gap-1.5 rounded-xl border border-white/[0.1] bg-white/[0.05] px-3 text-xs font-medium text-slate-200 transition-colors hover:border-white/[0.2] hover:bg-white/[0.1] hover:text-white cursor-pointer"
        >
          <Tv2 className="h-3.5 w-3.5 text-blue-400" />
          <span>{player === 'web' ? 'Jellyfin' : playerDisplayName(player)}</span>
          <ChevronDown className={cn('h-3.5 w-3.5 opacity-70 transition-transform', open && 'rotate-180')} />
        </button>
      )}

      {open && isMobile && (
        <div
          className="fixed inset-0 z-[70] flex items-end bg-black/65 backdrop-blur-sm animate-fade-in"
          onClick={(e) => {
            e.stopPropagation()
            if (e.target === e.currentTarget) setOpen(false)
          }}
        >
          <div
            ref={menuRef}
            className="flex w-full max-h-[75dvh] flex-col rounded-t-3xl border-t border-white/[0.12] bg-[#121726] shadow-2xl shadow-black/80 animate-slide-bottom"
            style={{ paddingBottom: 'calc(12px + var(--safe-bottom))' }}
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex flex-col items-center pt-2.5 pb-1">
              <span className="h-1 w-10 rounded-full bg-white/20" />
            </div>
            <div className="flex items-center justify-between border-b border-white/[0.07] px-4 pb-2.5 pt-1">
              <div className="flex items-center gap-2 text-sm font-semibold text-white">
                <Tv2 className="h-4 w-4 text-blue-400" />
                <span>选择默认播放器</span>
              </div>
              <button
                type="button"
                onClick={() => setOpen(false)}
                aria-label="关闭"
                className="flex h-7 w-7 items-center justify-center rounded-full bg-white/[0.06] text-slate-400 hover:bg-white/[0.12] hover:text-white cursor-pointer"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="overflow-y-auto px-3 py-2">
              {renderGroup(grouped.primaryLabel, grouped.primary)}
              {grouped.secondary.length > 0 && (
                <div className="mt-1.5 border-t border-white/[0.07] pt-1.5">
                  {renderGroup(grouped.secondaryLabel, grouped.secondary)}
                </div>
              )}
            </div>
          </div>
        </div>
      )}

      {open && !isMobile && popoverStyle && (
        <div
          ref={menuRef}
          style={popoverStyle}
          className="fixed z-[70] overflow-y-auto rounded-2xl border border-white/[0.12] bg-[#121726]/98 p-1.5 shadow-2xl shadow-black/70 backdrop-blur-xl"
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
