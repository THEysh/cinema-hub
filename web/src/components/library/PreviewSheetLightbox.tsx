import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Play, X } from 'lucide-react'
import { apiUrl } from '@/lib/api'

interface PreviewSheetLightboxProps {
  code: string
  imageUrl: string
  cols: number
  rows: number
  cellW: number
  cellH: number
  timestamps: number[]
  fmtTimecode: (sec: number) => string
  onJumpToTime: (sec: number) => void
  onClose: () => void
}

const MIN_SCALE = 1
const MAX_SCALE = 4.5

export function PreviewSheetLightbox({
  code,
  imageUrl,
  cols,
  rows,
  cellW,
  cellH,
  timestamps,
  fmtTimecode,
  onJumpToTime,
  onClose,
}: PreviewSheetLightboxProps) {
  const [scale, setScale] = useState(1)
  const [offset, setOffset] = useState({ x: 0, y: 0 })
  const [pickedIdx, setPickedIdx] = useState<number | null>(null)
  const [dragging, setDragging] = useState(false)

  const viewportRef = useRef<HTMLDivElement | null>(null)
  const imgBoxRef = useRef<HTMLDivElement | null>(null)
  const stateRef = useRef({ scale: 1, x: 0, y: 0 })
  stateRef.current = { scale, x: offset.x, y: offset.y }

  const ratio = (cols * cellW) / Math.max(1, rows * cellH)

  const clampOffset = (nx: number, ny: number, sc: number) => {
    if (sc <= 1.01) return { x: 0, y: 0 }
    const vp = viewportRef.current
    const box = imgBoxRef.current
    if (!vp || !box) return { x: nx, y: ny }
    const bw = box.offsetWidth * sc
    const bh = box.offsetHeight * sc
    const maxX = Math.max(0, (bw - vp.clientWidth) / 2 + 40)
    const maxY = Math.max(0, (bh - vp.clientHeight) / 2 + 40)
    return {
      x: Math.max(-maxX, Math.min(maxX, nx)),
      y: Math.max(-maxY, Math.min(maxY, ny)),
    }
  }

  const pickCellAt = (clientX: number, clientY: number) => {
    const box = imgBoxRef.current
    if (!box) return
    const rect = box.getBoundingClientRect()
    if (
      clientX < rect.left ||
      clientX > rect.right ||
      clientY < rect.top ||
      clientY > rect.bottom
    ) {
      return
    }
    const rx = (clientX - rect.left) / Math.max(1, rect.width)
    const ry = (clientY - rect.top) / Math.max(1, rect.height)
    const c = Math.max(0, Math.min(cols - 1, Math.floor(rx * cols)))
    const r = Math.max(0, Math.min(rows - 1, Math.floor(ry * rows)))
    const idx = r * cols + c
    if (idx >= 0 && idx < timestamps.length) {
      setPickedIdx(idx)
    }
  }

  // ESC key closes lightbox
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation()
        onClose()
      }
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [onClose])

  // Lock body scroll
  useEffect(() => {
    const prev = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      document.body.style.overflow = prev
    }
  }, [])

  // Native non-passive touch listeners for iOS Safari / Android PWA:
  // guarantees smooth 2-finger pinch-zoom + 1-finger pan + double-tap zoom + zero click-through!
  useEffect(() => {
    const el = viewportRef.current
    if (!el) return

    let mode: 'none' | 'pan' | 'pinch' = 'none'
    let startX = 0
    let startY = 0
    let origX = 0
    let origY = 0
    let startDist = 0
    let startScale = 1
    let moved = false
    let lastTapAt = 0

    const onTouchStart = (e: TouchEvent) => {
      e.stopPropagation()
      if (e.touches.length === 1) {
        const t = e.touches[0]
        mode = 'pan'
        startX = t.clientX
        startY = t.clientY
        origX = stateRef.current.x
        origY = stateRef.current.y
        moved = false
        setDragging(true)
      } else if (e.touches.length >= 2) {
        e.preventDefault()
        const t0 = e.touches[0]
        const t1 = e.touches[1]
        mode = 'pinch'
        startDist = Math.max(10, Math.hypot(t1.clientX - t0.clientX, t1.clientY - t0.clientY))
        startScale = stateRef.current.scale
        moved = true
        setDragging(true)
      }
    }

    const onTouchMove = (e: TouchEvent) => {
      e.stopPropagation()
      e.preventDefault() // Critical for PWA / iOS Safari so browser never hijacks 1-finger pan!
      if (mode === 'pinch' && e.touches.length >= 2) {
        const t0 = e.touches[0]
        const t1 = e.touches[1]
        const dist = Math.hypot(t1.clientX - t0.clientX, t1.clientY - t0.clientY)
        const nextScale = Math.max(
          MIN_SCALE,
          Math.min(MAX_SCALE, startScale * (dist / startDist)),
        )
        const nextOff = clampOffset(stateRef.current.x, stateRef.current.y, nextScale)
        stateRef.current = { scale: nextScale, x: nextOff.x, y: nextOff.y }
        setScale(nextScale)
        setOffset(nextOff)
        return
      }
      if (mode === 'pan' && e.touches.length === 1) {
        const t = e.touches[0]
        const dx = t.clientX - startX
        const dy = t.clientY - startY
        if (!moved && Math.hypot(dx, dy) > 8) {
          moved = true
        }
        if (stateRef.current.scale > 1.01) {
          const nextOff = clampOffset(origX + dx, origY + dy, stateRef.current.scale)
          stateRef.current = { ...stateRef.current, x: nextOff.x, y: nextOff.y }
          setOffset(nextOff)
        }
      }
    }

    const onTouchEnd = (e: TouchEvent) => {
      e.stopPropagation()
      e.preventDefault() // Prevents synthetic ghost click from penetrating to underlying modal!
      if (e.touches.length === 0) {
        setDragging(false)
        if (mode === 'pan' && !moved && e.changedTouches.length > 0) {
          const t = e.changedTouches[0]
          const now = Date.now()
          if (now - lastTapAt < 280) {
            lastTapAt = 0
            if (stateRef.current.scale > 1.3) {
              stateRef.current = { scale: 1, x: 0, y: 0 }
              setScale(1)
              setOffset({ x: 0, y: 0 })
            } else {
              const nextScale = 2.5
              stateRef.current = { scale: nextScale, x: 0, y: 0 }
              setScale(nextScale)
              setOffset({ x: 0, y: 0 })
            }
          } else {
            lastTapAt = now
            pickCellAt(t.clientX, t.clientY)
          }
        }
        mode = 'none'
      } else if (e.touches.length === 1) {
        // Pinch -> smoothly continue with 1-finger pan
        const t = e.touches[0]
        mode = 'pan'
        startX = t.clientX
        startY = t.clientY
        origX = stateRef.current.x
        origY = stateRef.current.y
        moved = true
      }
    }

    el.addEventListener('touchstart', onTouchStart, { passive: false })
    el.addEventListener('touchmove', onTouchMove, { passive: false })
    el.addEventListener('touchend', onTouchEnd, { passive: false })
    el.addEventListener('touchcancel', onTouchEnd, { passive: false })
    return () => {
      el.removeEventListener('touchstart', onTouchStart)
      el.removeEventListener('touchmove', onTouchMove)
      el.removeEventListener('touchend', onTouchEnd)
      el.removeEventListener('touchcancel', onTouchEnd)
    }
  }, [cols, rows, timestamps])

  // Desktop mouse pan & wheel zoom
  const mouseRef = useRef({ down: false, startX: 0, startY: 0, origX: 0, origY: 0, moved: false })

  const onMouseDown = (e: React.MouseEvent<HTMLDivElement>) => {
    e.stopPropagation()
    if (e.button !== 0) return
    mouseRef.current = {
      down: true,
      startX: e.clientX,
      startY: e.clientY,
      origX: stateRef.current.x,
      origY: stateRef.current.y,
      moved: false,
    }
    setDragging(true)
  }

  const onMouseMove = (e: React.MouseEvent<HTMLDivElement>) => {
    if (!mouseRef.current.down) return
    e.stopPropagation()
    const dx = e.clientX - mouseRef.current.startX
    const dy = e.clientY - mouseRef.current.startY
    if (!mouseRef.current.moved && Math.hypot(dx, dy) > 6) {
      mouseRef.current.moved = true
    }
    if (stateRef.current.scale > 1.01) {
      const nextOff = clampOffset(mouseRef.current.origX + dx, mouseRef.current.origY + dy, stateRef.current.scale)
      stateRef.current = { ...stateRef.current, x: nextOff.x, y: nextOff.y }
      setOffset(nextOff)
    }
  }

  const onMouseUp = (e: React.MouseEvent<HTMLDivElement>) => {
    if (!mouseRef.current.down) return
    e.stopPropagation()
    const wasMoved = mouseRef.current.moved
    mouseRef.current.down = false
    setDragging(false)
    if (!wasMoved) {
      pickCellAt(e.clientX, e.clientY)
    }
  }

  const onDoubleClick = (e: React.MouseEvent<HTMLDivElement>) => {
    e.stopPropagation()
    if (stateRef.current.scale > 1.3) {
      stateRef.current = { scale: 1, x: 0, y: 0 }
      setScale(1)
      setOffset({ x: 0, y: 0 })
    } else {
      stateRef.current = { scale: 2.5, x: 0, y: 0 }
      setScale(2.5)
      setOffset({ x: 0, y: 0 })
    }
  }

  const onWheel = (e: React.WheelEvent<HTMLDivElement>) => {
    e.stopPropagation()
    const nextScale = Math.max(
      MIN_SCALE,
      Math.min(MAX_SCALE, Math.round((stateRef.current.scale + (e.deltaY < 0 ? 0.35 : -0.35)) * 100) / 100),
    )
    const nextOff = clampOffset(stateRef.current.x, stateRef.current.y, nextScale)
    stateRef.current = { scale: nextScale, x: nextOff.x, y: nextOff.y }
    setScale(nextScale)
    setOffset(nextOff)
  }

  const pickedSec = pickedIdx !== null ? timestamps[pickedIdx] : null
  const pickedCol = pickedIdx !== null ? pickedIdx % cols : 0
  const pickedRow = pickedIdx !== null ? Math.floor(pickedIdx / cols) : 0

  const content = (
    <div
      className="fixed inset-0 z-[9999] flex flex-col bg-black select-none"
      role="dialog"
      aria-modal="true"
      onClick={(e) => e.stopPropagation()}
      onMouseDown={(e) => e.stopPropagation()}
      onPointerDown={(e) => e.stopPropagation()}
    >
      {/* Minimal Top Safe-Area Bar: Code + Optional Jump-to-Play + Prominent Close */}
      <div
        className="z-20 flex shrink-0 items-center justify-between gap-2 border-b border-white/10 bg-black/85 px-3.5 pb-2.5 text-xs text-slate-200 backdrop-blur-md"
        style={{ paddingTop: 'calc(10px + var(--safe-top, env(safe-area-inset-top, 0px)))' }}
      >
        <div className="flex min-w-0 items-center gap-2">
          <span className="font-mono font-semibold text-rose-300">{code}</span>
          <span className="tnum text-[11px] text-slate-400">{Math.round(scale * 100)}%</span>
        </div>

        <div className="flex shrink-0 items-center gap-2">
          {pickedSec != null && (
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation()
                onJumpToTime(pickedSec)
              }}
              className="tnum inline-flex items-center gap-1 rounded-full bg-rose-600 px-3 py-1.5 text-xs font-semibold text-white shadow active:scale-95 hover:bg-rose-500 cursor-pointer"
            >
              <Play className="h-3.5 w-3.5 fill-current" />
              {fmtTimecode(pickedSec)} 播放
            </button>
          )}
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation()
              onClose()
            }}
            className="inline-flex items-center gap-1 rounded-full border border-white/25 bg-white/15 px-3.5 py-1.5 text-xs font-semibold text-white active:scale-95 hover:bg-white/25 cursor-pointer"
          >
            <X className="h-4 w-4" />
            关闭
          </button>
        </div>
      </div>

      {/* Full-Bleed Zoomable & Pannable Viewport (No Bottom Bar!) */}
      <div
        ref={viewportRef}
        onMouseDown={onMouseDown}
        onMouseMove={onMouseMove}
        onMouseUp={onMouseUp}
        onMouseLeave={onMouseUp}
        onDoubleClick={onDoubleClick}
        onWheel={onWheel}
        className="relative flex min-h-0 flex-1 w-full items-center justify-center overflow-hidden touch-none"
      >
        <div
          ref={imgBoxRef}
          className="relative shrink-0 overflow-hidden bg-black"
          style={{
            aspectRatio: `${cols * cellW} / ${rows * cellH}`,
            width: `min(100vw, calc(88vh * ${ratio}))`,
            transform: `translate3d(${offset.x}px, ${offset.y}px, 0) scale(${scale})`,
            transformOrigin: 'center center',
            transition: dragging ? 'none' : 'transform 140ms ease-out',
            willChange: 'transform',
          }}
        >
          <img
            src={apiUrl(imageUrl)}
            alt={`${code} 8×8 全屏拼图`}
            draggable={false}
            className="block h-full w-full pointer-events-none select-none"
          />

          {pickedIdx !== null && (
            <div
              className="pointer-events-none absolute border-2 border-rose-400 bg-rose-500/15 shadow-[0_0_0_1px_rgba(0,0,0,0.85)]"
              style={{
                left: `${(pickedCol / cols) * 100}%`,
                top: `${(pickedRow / rows) * 100}%`,
                width: `${100 / cols}%`,
                height: `${100 / rows}%`,
              }}
            >
              {pickedSec != null && (
                <span className="tnum absolute bottom-0.5 right-0.5 rounded bg-black/85 px-1 text-[9px] font-semibold text-white">
                  {fmtTimecode(pickedSec)}
                </span>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  )

  return typeof document !== 'undefined' ? createPortal(content, document.body) : content
}
