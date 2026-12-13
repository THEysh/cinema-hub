import { useEffect, useRef, useState } from 'react'
import { ExternalLink, Play, RotateCcw, X, ZoomIn, ZoomOut } from 'lucide-react'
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

  // Active pointers for pinch-to-zoom & single-finger/mouse pan
  const pointersRef = useRef<Map<number, { x: number; y: number }>>(new Map())
  const gestureRef = useRef<{
    mode: 'none' | 'pan' | 'pinch'
    startX: number
    startY: number
    origX: number
    origY: number
    moved: boolean
    startDist: number
    startScale: number
    lastTapAt: number
  }>({
    mode: 'none',
    startX: 0,
    startY: 0,
    origX: 0,
    origY: 0,
    moved: false,
    startDist: 0,
    startScale: 1,
    lastTapAt: 0,
  })

  const ratio = (cols * cellW) / Math.max(1, rows * cellH)

  const clampOffset = (nx: number, ny: number, sc: number) => {
    if (sc <= 1.01) return { x: 0, y: 0 }
    const vp = viewportRef.current
    const box = imgBoxRef.current
    if (!vp || !box) return { x: nx, y: ny }
    const bw = box.offsetWidth * sc
    const bh = box.offsetHeight * sc
    const maxX = Math.max(0, (bw - vp.clientWidth) / 2 + 48)
    const maxY = Math.max(0, (bh - vp.clientHeight) / 2 + 48)
    return {
      x: Math.max(-maxX, Math.min(maxX, nx)),
      y: Math.max(-maxY, Math.min(maxY, ny)),
    }
  }

  const applyScale = (next: number) => {
    const clamped = Math.max(MIN_SCALE, Math.min(MAX_SCALE, Math.round(next * 100) / 100))
    setScale(clamped)
    setOffset((prev) => clampOffset(prev.x, prev.y, clamped))
  }

  const resetView = () => {
    setScale(1)
    setOffset({ x: 0, y: 0 })
  }

  // ESC key closes lightbox
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  // Prevent background page scrolling while lightbox is open
  useEffect(() => {
    const prev = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      document.body.style.overflow = prev
    }
  }, [])

  const pickCellFromClientPoint = (clientX: number, clientY: number) => {
    const box = imgBoxRef.current
    if (!box) return
    const rect = box.getBoundingClientRect()
    if (
      clientX < rect.left ||
      clientX > rect.right ||
      clientY < rect.top ||
      clientY > rect.bottom
    ) {
      // Tapped dark backdrop at 1x -> close cleanly
      if (stateRef.current.scale <= 1.02) onClose()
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

  const onPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    // Ignore clicks on buttons inside overlays
    if ((e.target as HTMLElement).closest('button, a')) return
    e.currentTarget.setPointerCapture(e.pointerId)
    pointersRef.current.set(e.pointerId, { x: e.clientX, y: e.clientY })

    const pts = Array.from(pointersRef.current.values())
    if (pts.length === 1) {
      gestureRef.current.mode = 'pan'
      gestureRef.current.startX = pts[0].x
      gestureRef.current.startY = pts[0].y
      gestureRef.current.origX = stateRef.current.x
      gestureRef.current.origY = stateRef.current.y
      gestureRef.current.moved = false
      setDragging(true)
    } else if (pts.length >= 2) {
      const dist = Math.hypot(pts[1].x - pts[0].x, pts[1].y - pts[0].y)
      gestureRef.current.mode = 'pinch'
      gestureRef.current.startDist = Math.max(10, dist)
      gestureRef.current.startScale = stateRef.current.scale
      gestureRef.current.moved = true
      setDragging(true)
    }
  }

  const onPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!pointersRef.current.has(e.pointerId)) return
    pointersRef.current.set(e.pointerId, { x: e.clientX, y: e.clientY })
    const pts = Array.from(pointersRef.current.values())
    const g = gestureRef.current

    if (g.mode === 'pinch' && pts.length >= 2) {
      const dist = Math.hypot(pts[1].x - pts[0].x, pts[1].y - pts[0].y)
      const nextScale = Math.max(
        MIN_SCALE,
        Math.min(MAX_SCALE, g.startScale * (dist / g.startDist)),
      )
      setScale(nextScale)
      setOffset((prev) => clampOffset(prev.x, prev.y, nextScale))
      return
    }

    if (g.mode === 'pan' && pts.length === 1) {
      const dx = pts[0].x - g.startX
      const dy = pts[0].y - g.startY
      if (!g.moved && Math.hypot(dx, dy) > 8) {
        g.moved = true
      }
      if (stateRef.current.scale > 1.01) {
        setOffset(clampOffset(g.origX + dx, g.origY + dy, stateRef.current.scale))
      }
    }
  }

  const onPointerUpOrCancel = (e: React.PointerEvent<HTMLDivElement>) => {
    const wasTracked = pointersRef.current.delete(e.pointerId)
    if (!wasTracked) return
    const g = gestureRef.current

    if (pointersRef.current.size === 0) {
      setDragging(false)
      if (g.mode === 'pan' && !g.moved && e.type === 'pointerup') {
        const now = Date.now()
        if (now - g.lastTapAt < 280) {
          // Double tap: toggle 1x <-> 2.5x zoom
          g.lastTapAt = 0
          if (stateRef.current.scale > 1.3) {
            resetView()
          } else {
            applyScale(2.5)
          }
        } else {
          g.lastTapAt = now
          pickCellFromClientPoint(e.clientX, e.clientY)
        }
      }
      g.mode = 'none'
    } else if (pointersRef.current.size === 1) {
      // Transition smoothly from pinch back to 1-finger pan
      const pt = Array.from(pointersRef.current.values())[0]
      g.mode = 'pan'
      g.startX = pt.x
      g.startY = pt.y
      g.origX = stateRef.current.x
      g.origY = stateRef.current.y
      g.moved = true
    }
  }

  const onWheel = (e: React.WheelEvent<HTMLDivElement>) => {
    e.preventDefault()
    const delta = e.deltaY < 0 ? 0.35 : -0.35
    applyScale(stateRef.current.scale + delta)
  }

  const pickedSec = pickedIdx !== null ? timestamps[pickedIdx] : null
  const pickedCol = pickedIdx !== null ? pickedIdx % cols : 0
  const pickedRow = pickedIdx !== null ? Math.floor(pickedIdx / cols) : 0

  return (
    <div
      className="fixed inset-0 z-[80] flex flex-col bg-black/96 backdrop-blur-md select-none"
      role="dialog"
      aria-modal="true"
    >
      {/* Top Safe-Area Bar: Title + Prominent Close Button */}
      <div
        className="z-20 flex shrink-0 items-center justify-between gap-2 border-b border-white/10 bg-[#0B0E16]/90 px-3.5 pb-2.5 text-xs text-slate-200 backdrop-blur-md"
        style={{ paddingTop: 'calc(10px + var(--safe-top, env(safe-area-inset-top, 0px)))' }}
      >
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <span className="font-mono font-semibold text-rose-300">{code}</span>
            <span className="truncate text-slate-300">8×8 拼图大图</span>
          </div>
          <p className="mt-0.5 truncate text-[10px] text-slate-400">
            双指捏合或双击放大 · 单指拖拽移动视角 · 轻点画面选时间点
          </p>
        </div>

        <button
          type="button"
          onClick={onClose}
          className="inline-flex shrink-0 items-center gap-1.5 rounded-full border border-white/25 bg-white/15 px-3.5 py-1.5 text-xs font-semibold text-white active:scale-95 hover:bg-white/25 cursor-pointer"
        >
          <X className="h-4 w-4" />
          关闭
        </button>
      </div>

      {/* Interactive Zoomable & Pannable Viewport */}
      <div
        ref={viewportRef}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUpOrCancel}
        onPointerCancel={onPointerUpOrCancel}
        onWheel={onWheel}
        className="relative flex min-h-0 flex-1 w-full items-center justify-center overflow-hidden touch-none"
      >
        <div
          ref={imgBoxRef}
          className="relative shrink-0 overflow-hidden rounded-lg border border-white/15 bg-black shadow-2xl"
          style={{
            aspectRatio: `${cols * cellW} / ${rows * cellH}`,
            width: `min(96vw, calc(74vh * ${ratio}))`,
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

          {/* Selected cell highlight box */}
          {pickedIdx !== null && (
            <div
              className="pointer-events-none absolute border-2 border-rose-400 bg-rose-500/15 shadow-[0_0_0_1px_rgba(0,0,0,0.8)]"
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

      {/* Bottom Safe-Area Thumb Control Bar */}
      <div
        className="z-20 flex shrink-0 flex-wrap items-center justify-between gap-2 border-t border-white/10 bg-[#0B0E16]/92 px-3.5 pt-2.5 backdrop-blur-md"
        style={{ paddingBottom: 'calc(10px + var(--safe-bottom, env(safe-area-inset-bottom, 0px)))' }}
      >
        {/* Zoom controls */}
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => applyScale(scale - 0.5)}
            disabled={scale <= MIN_SCALE}
            className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-white/15 bg-white/10 text-white disabled:opacity-35 hover:bg-white/20 cursor-pointer"
            title="缩小"
          >
            <ZoomOut className="h-4 w-4" />
          </button>
          <button
            type="button"
            onClick={() => (scale > 1.05 ? resetView() : applyScale(2.5))}
            className="tnum h-8 min-w-[54px] rounded-lg border border-white/15 bg-white/10 px-2 text-xs font-semibold text-white hover:bg-white/20 cursor-pointer"
            title="切换 1x / 2.5x"
          >
            {Math.round(scale * 100)}%
          </button>
          <button
            type="button"
            onClick={() => applyScale(scale + 0.5)}
            disabled={scale >= MAX_SCALE}
            className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-white/15 bg-white/10 text-white disabled:opacity-35 hover:bg-white/20 cursor-pointer"
            title="放大"
          >
            <ZoomIn className="h-4 w-4" />
          </button>
          {scale > 1.05 && (
            <button
              type="button"
              onClick={resetView}
              className="inline-flex h-8 items-center gap-1 rounded-lg border border-white/15 bg-white/10 px-2 text-[11px] text-slate-200 hover:bg-white/20 cursor-pointer"
            >
              <RotateCcw className="h-3.5 w-3.5" />
              复原
            </button>
          )}
        </div>

        {/* Jump to selected timestamp or open raw image */}
        <div className="flex items-center gap-2">
          {pickedSec != null ? (
            <button
              type="button"
              onClick={() => onJumpToTime(pickedSec)}
              className="tnum inline-flex h-8 items-center gap-1.5 rounded-lg bg-rose-600 px-3 text-xs font-semibold text-white shadow hover:bg-rose-500 active:scale-95 cursor-pointer"
            >
              <Play className="h-3.5 w-3.5 fill-current" />
              从 {fmtTimecode(pickedSec)} 播放
            </button>
          ) : (
            <a
              href={apiUrl(imageUrl)}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex h-8 items-center gap-1 rounded-lg border border-white/15 bg-white/10 px-2.5 text-xs text-slate-200 hover:bg-white/20"
            >
              <ExternalLink className="h-3.5 w-3.5" />
              原图
            </a>
          )}
          <button
            type="button"
            onClick={onClose}
            className="inline-flex h-8 items-center gap-1 rounded-lg border border-white/20 bg-white/12 px-3 text-xs font-semibold text-white hover:bg-white/25 cursor-pointer"
          >
            <X className="h-3.5 w-3.5" />
            关闭
          </button>
        </div>
      </div>
    </div>
  )
}
