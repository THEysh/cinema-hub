import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import {
  CheckCircle2,
  CheckSquare,
  ChevronLeft,
  ChevronRight,
  Download,
  ExternalLink,
  Eye,
  Film,
  FolderOpen,
  Image as ImageIcon,
  Loader2,
  RefreshCw,
  Search,
  Square,
  Target,
  X,
} from 'lucide-react'
import { toast } from 'sonner'
import { api, splitCategoryPath, type MetaItem, type TorrentFileItem } from '@/lib/api'
import { fileMatchesIntent, type SearchIntent } from '@/lib/episodeIntent'
import { cn, fmtBytes } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import { ModalShell } from '@/components/ui/ModalShell'
import { CategoryPicker } from '@/components/shared/CategoryPicker'

const VIDEO_RE = /\.(mkv|mp4|avi|wmv|mov|ts|m2ts|flv|webm|rmvb|iso)$/i
const SUB_RE = /\.(srt|ass|ssa|vtt|sub|idx|sup)$/i
const IMG_RE = /\.(jpg|jpeg|png|gif|webp|bmp|avif)$/i

const ROW_HEIGHT = 54 // Fixed height for buttery 60fps virtual scrolling on 1000+ files
const VIEWPORT_H = 360
const OVERSCAN = 6

type PreviewItemStatus = {
  state: 'starting' | 'queued' | 'downloading' | 'done' | 'error'
  pct: number
  msg: string
  task: string
  imgUrl: string
}

interface TorrentFilesModalProps {
  target: {
    url: string
    title: string
    cat_key?: string
    cat_path?: string
    meta?: MetaItem
    isExistingQb?: boolean
  } | null
  intent?: SearchIntent | null
  onClose: () => void
  onQueued?: (url: string) => void
}

export function TorrentFilesModal({ target, intent, onClose, onQueued }: TorrentFilesModalProps) {
  const qc = useQueryClient()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [hint, setHint] = useState('')
  const [pending, setPending] = useState(false)
  const [files, setFiles] = useState<TorrentFileItem[]>([])
  const [inQb, setInQb] = useState(false)
  const [selected, setSelected] = useState<Set<number>>(new Set())
  const [intentMatched, setIntentMatched] = useState<Set<number>>(new Set())
  const [onlyIntentView, setOnlyIntentView] = useState(false)
  const [filterQ, setFilterQ] = useState('')
  const [catPath, setCatPath] = useState('__auto__')

  // Virtual list scroll state
  const listRef = useRef<HTMLDivElement>(null)
  const [scrollTop, setScrollTop] = useState(0)

  // Non-blocking per-file preview state map (file.index -> PreviewItemStatus)
  const [previewMap, setPreviewMap] = useState<Record<number, PreviewItemStatus>>({})
  // Currently opened Lightbox image file index (only opened when user clicks "可预览"!)
  const [lightboxIdx, setLightboxIdx] = useState<number | null>(null)
  const pollTimersRef = useRef<Record<number, number>>({})
  const aliveRef = useRef(true)

  const clearAllPolls = useCallback(() => {
    for (const id of Object.values(pollTimersRef.current)) {
      window.clearTimeout(id)
    }
    pollTimersRef.current = {}
  }, [])

  useEffect(() => {
    aliveRef.current = true
    return () => {
      aliveRef.current = false
      clearAllPolls()
    }
  }, [clearAllPolls])

  const hasIntent = !!(intent && (intent.wantSeason != null || intent.wantRng != null))
  const intentLabel = useMemo(() => {
    if (!hasIntent || !intent) return ''
    const parts: string[] = []
    if (intent.wantSeason != null) parts.push(`S${intent.wantSeason}`)
    if (intent.wantRng) {
      parts.push(
        intent.wantRng[0] === intent.wantRng[1]
          ? `第 ${intent.wantRng[0]} 集`
          : `第 ${intent.wantRng[0]}–${intent.wantRng[1]} 集`,
      )
    }
    return parts.join(' · ')
  }, [hasIntent, intent])

  const loadFiles = async (url: string) => {
    setLoading(true)
    setError('')
    setHint('')
    setPending(false)
    setIntentMatched(new Set())
    setOnlyIntentView(false)
    setScrollTop(0)
    try {
      const res = await api.torrentFilesList(url)
      if (!res.ok) {
        setError(res.error || '解析种子文件失败')
        if (res.hint) setHint(res.hint)
        setFiles([])
        return
      }
      const list = res.files || []
      setFiles(list)
      setInQb(!!res.in_qb)
      setPending(!!res.pending)
      if (res.hint) setHint(res.hint)

      const matched = new Set<number>()
      if (hasIntent) {
        for (const f of list) {
          if (fileMatchesIntent(f.name, intent)) matched.add(f.index)
        }
      }
      setIntentMatched(matched)

      const initSel = new Set<number>()
      if (res.in_qb) {
        for (const f of list) {
          if (f.selected || (f.priority != null && f.priority > 0)) initSel.add(f.index)
        }
        if (matched.size > 0) {
          for (const idx of matched) initSel.add(idx)
        }
      } else if (matched.size > 0) {
        for (const idx of matched) initSel.add(idx)
      } else {
        const videos = list.filter((f) => VIDEO_RE.test(f.name) || SUB_RE.test(f.name))
        for (const f of videos.length ? videos : list) initSel.add(f.index)
      }
      setSelected(initSel)
    } catch (e) {
      setError(e instanceof Error ? e.message : '解析失败')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    clearAllPolls()
    setPreviewMap({})
    setLightboxIdx(null)
    if (!target) return
    setFiles([])
    setSelected(new Set())
    setFilterQ('')
    setCatPath(target.cat_path || target.cat_key || '__auto__')
    loadFiles(target.url)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [target])

  // Reset scroll when filter changes
  useEffect(() => {
    if (listRef.current) listRef.current.scrollTop = 0
    setScrollTop(0)
  }, [filterQ, onlyIntentView])

  const pickMut = useMutation({
    mutationFn: () => {
      const indices = Array.from(selected).sort((a, b) => a - b)
      if (target!.isExistingQb || target!.url.startsWith('qbtorrent:')) {
        return api.torrentFilesPick({ url: target!.url, indices })
      }
      const chosen = catPath === '__auto__' ? target!.cat_path || target!.cat_key || 'other' : catPath
      const { cat_key, cat_path } = splitCategoryPath(chosen)
      return api.torrentFilesPick({
        url: target!.url,
        indices,
        cat_key,
        cat_path,
        name: target!.title,
        meta: target!.meta,
      })
    },
    onSuccess: (res) => {
      if (!res.ok) return toast.error(res.error || '提交选集下载失败')
      toast.success(res.message || res.msg || `已提交选中 ${selected.size} 个文件`)
      qc.invalidateQueries({ queryKey: ['jobs'] })
      if (target) onQueued?.(target.url)
      onClose()
    },
    onError: (e: Error) => toast.error(e.message || '提交失败'),
  })

  // Image files list for prev/next navigation in Lightbox
  const imageFiles = useMemo(() => files.filter((f) => IMG_RE.test(f.name)), [files])
  const fileByIndex = useMemo(() => {
    const m = new Map<number, TorrentFileItem>()
    for (const f of files) m.set(f.index, f)
    return m
  }, [files])

  // Non-blocking background image fetch: 预览 -> 20% -> 100% -> 可预览 (clicking 可预览 opens Lightbox)
  const startBackgroundPreview = useCallback(
    async (file: TorrentFileItem) => {
      if (!target) return
      const idx = file.index

      // Clear any previous timer for this file
      if (pollTimersRef.current[idx]) {
        window.clearTimeout(pollTimersRef.current[idx])
        delete pollTimersRef.current[idx]
      }

      setPreviewMap((prev) => ({
        ...prev,
        [idx]: { state: 'starting', pct: 0, msg: '连接中…', task: '', imgUrl: '' },
      }))

      try {
        const res = await api.previewStart(target.url, idx)
        if (!aliveRef.current) return
        if (!res.ok || !res.task) {
          const msg = res.error || '拉取失败'
          toast.error(msg)
          setPreviewMap((prev) => ({
            ...prev,
            [idx]: { state: 'error', pct: 0, msg, task: '', imgUrl: '' },
          }))
          return
        }
        const task = res.task
        setPreviewMap((prev) => ({
          ...prev,
          [idx]: { state: 'downloading', pct: 1, msg: '连源中…', task, imgUrl: '' },
        }))

        const poll = async (attempt: number) => {
          if (!aliveRef.current) return
          if (attempt > 100) {
            setPreviewMap((prev) => ({
              ...prev,
              [idx]: { state: 'error', pct: 0, msg: '超时（无源）', task, imgUrl: '' },
            }))
            return
          }
          try {
            const st = await api.previewStatus(task)
            if (!aliveRef.current) return
            if (!st.ok) {
              setPreviewMap((prev) => ({
                ...prev,
                [idx]: { state: 'error', pct: 0, msg: st.error || '任务过期', task, imgUrl: '' },
              }))
              return
            }
            if (st.state === 'done') {
              const imgUrl = api.previewImgUrl(task)
              setPreviewMap((prev) => ({
                ...prev,
                [idx]: { state: 'done', pct: 100, msg: '可预览', task, imgUrl },
              }))
              return
            }
            if (st.state === 'error') {
              setPreviewMap((prev) => ({
                ...prev,
                [idx]: { state: 'error', pct: 0, msg: st.msg || '拉取失败', task, imgUrl: '' },
              }))
              return
            }
            const rawPct = Number(st.pct || 0)
            const pct = Math.min(99, Math.max(0, Math.round(rawPct <= 1 && rawPct > 0 ? rawPct * 100 : rawPct)))
            setPreviewMap((prev) => ({
              ...prev,
              [idx]: {
                state: (st.state as PreviewItemStatus['state']) || 'downloading',
                pct,
                msg: st.msg || `${pct}%`,
                task,
                imgUrl: '',
              },
            }))
            pollTimersRef.current[idx] = window.setTimeout(() => poll(attempt + 1), 900)
          } catch {
            pollTimersRef.current[idx] = window.setTimeout(() => poll(attempt + 1), 1200)
          }
        }
        pollTimersRef.current[idx] = window.setTimeout(() => poll(0), 600)
      } catch (e) {
        if (!aliveRef.current) return
        const msg = e instanceof Error ? e.message : '拉取失败'
        toast.error(msg)
        setPreviewMap((prev) => ({
          ...prev,
          [idx]: { state: 'error', pct: 0, msg, task: '', imgUrl: '' },
        }))
      }
    },
    [target],
  )

  const handlePreviewBtnClick = (e: React.MouseEvent, file: TorrentFileItem) => {
    e.stopPropagation()
    const st = previewMap[file.index]
    if (st?.state === 'done' && st.imgUrl) {
      // Ready -> open Lightbox instantly!
      setLightboxIdx(file.index)
      return
    }
    if (st?.state === 'starting' || st?.state === 'queued' || st?.state === 'downloading') {
      return // already downloading in background
    }
    startBackgroundPreview(file)
  }

  const filtered = useMemo(() => {
    const kw = filterQ.trim().toLowerCase()
    return files.filter((f) => {
      if (onlyIntentView && intentMatched.size > 0 && !intentMatched.has(f.index)) return false
      if (kw && !f.name.toLowerCase().includes(kw)) return false
      return true
    })
  }, [files, filterQ, onlyIntentView, intentMatched])

  // Virtual windowing slice
  const totalHeight = filtered.length * ROW_HEIGHT
  const startRow = Math.max(0, Math.floor(scrollTop / ROW_HEIGHT) - OVERSCAN)
  const visibleCount = Math.ceil(VIEWPORT_H / ROW_HEIGHT) + OVERSCAN * 2
  const endRow = Math.min(filtered.length, startRow + visibleCount)
  const visibleSlice = filtered.slice(startRow, endRow)

  const selectedBytes = useMemo(() => {
    let sum = 0
    for (const f of files) {
      if (selected.has(f.index)) sum += f.size || 0
    }
    return sum
  }, [files, selected])

  const allFilteredSelected = filtered.length > 0 && filtered.every((f) => selected.has(f.index))
  const toggleAllVisible = () => {
    setSelected((prev) => {
      const next = new Set(prev)
      if (allFilteredSelected) {
        for (const f of filtered) next.delete(f.index)
      } else {
        for (const f of filtered) next.add(f.index)
      }
      return next
    })
  }

  const toggle = (idx: number) => {
    setSelected((prev) => {
      const next = new Set(prev)
      if (next.has(idx)) next.delete(idx)
      else next.add(idx)
      return next
    })
  }

  const selectVideoOnly = () =>
    setSelected(new Set(filtered.filter((f) => VIDEO_RE.test(f.name) || SUB_RE.test(f.name)).map((f) => f.index)))

  const restoreIntentSelection = () => {
    if (intentMatched.size > 0) setSelected(new Set(intentMatched))
  }

  const lbFile = lightboxIdx != null ? fileByIndex.get(lightboxIdx) || null : null
  const lbStatus = lightboxIdx != null ? previewMap[lightboxIdx] : undefined
  const curImgPos = lightboxIdx != null ? imageFiles.findIndex((x) => x.index === lightboxIdx) : -1

  return (
    <ModalShell open={!!target} onOpenChange={(o) => !o && onClose()} maxWidthClass="md:max-w-3xl">
      <div className="flex items-center justify-between gap-3 border-b border-white/[0.08] px-5 py-4">
        <div className="min-w-0">
          <DialogPrimitive.Title className="text-base font-semibold text-white">
            解析种子文件 · 选择性下载
          </DialogPrimitive.Title>
          <DialogPrimitive.Description className="mt-0.5 truncate text-xs text-slate-400">
            {target?.title}
          </DialogPrimitive.Description>
        </div>
        <button
          type="button"
          onClick={onClose}
          className="rounded-lg p-1.5 text-slate-400 hover:bg-white/[0.08] hover:text-white cursor-pointer"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <div className="relative flex flex-1 flex-col gap-3 overflow-hidden p-5">
        {loading ? (
          <div className="flex flex-col items-center justify-center py-14 text-slate-400">
            <Loader2 className="h-7 w-7 animate-spin text-blue-400" />
            <p className="mt-3 text-sm text-slate-300">正在解析种子文件列表…</p>
            <p className="mt-1 text-xs text-slate-500">馒头直取种子秒开，磁力链接可能需要几秒抓取元数据</p>
          </div>
        ) : error ? (
          <div className="rounded-xl border border-red-500/35 bg-red-500/10 p-4 text-xs text-red-200 space-y-2">
            <p className="font-semibold">{error}</p>
            {hint && <p className="text-red-200/80">{hint}</p>}
            <Button size="xs" variant="secondary" onClick={() => target && loadFiles(target.url)}>
              <RefreshCw className="h-3.5 w-3.5" />
              重试解析
            </Button>
          </div>
        ) : pending && files.length === 0 ? (
          <div className="rounded-xl border border-amber-500/35 bg-amber-500/10 p-5 text-center text-xs text-amber-100 space-y-3">
            <p>{hint || '磁力元数据仍在获取中，请稍候点击重试'}</p>
            <Button size="sm" variant="secondary" onClick={() => target && loadFiles(target.url)}>
              <RefreshCw className="h-3.5 w-3.5" />
              重新获取文件列表
            </Button>
          </div>
        ) : (
          <>
            {/* Search Intent Auto-Preselect Banner */}
            {hasIntent && intentMatched.size > 0 && (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-3.5 py-2 text-xs text-emerald-100">
                <span className="inline-flex items-center gap-1.5">
                  <Target className="h-3.5 w-3.5 text-emerald-400 shrink-0" />
                  已按搜索意图 <b>{intentLabel}</b> 自动预选 <b>{intentMatched.size}</b> 个文件
                </span>
                <button
                  type="button"
                  onClick={() => setOnlyIntentView((v) => !v)}
                  className="rounded-md border border-emerald-400/35 bg-emerald-500/15 px-2 py-0.5 text-[11px] text-emerald-200 hover:bg-emerald-500/25 cursor-pointer"
                >
                  {onlyIntentView ? `查看全部 (${files.length})` : `只看命中 (${intentMatched.size})`}
                </button>
              </div>
            )}
            {hasIntent && intentMatched.size === 0 && files.length > 0 && (
              <div className="rounded-xl border border-amber-500/25 bg-amber-500/[0.08] px-3.5 py-2 text-xs text-amber-200/90">
                搜索意图为 <b>{intentLabel}</b>，但此种子文件名未匹配到对应集号，已回落为常规视频选择，可手动勾选或过滤。
              </div>
            )}

            {/* Quick Selection & Search Toolbar */}
            <div className="flex flex-wrap items-center gap-2">
              <Button
                size="xs"
                variant={allFilteredSelected ? 'default' : 'secondary'}
                onClick={toggleAllVisible}
              >
                {allFilteredSelected ? (
                  <CheckSquare className="h-3.5 w-3.5" />
                ) : (
                  <Square className="h-3.5 w-3.5" />
                )}
                {allFilteredSelected ? `全不选 (${filtered.length})` : `全选 (${filtered.length})`}
              </Button>

              <Button size="xs" variant="secondary" onClick={selectVideoOnly}>
                <Film className="h-3 w-3 text-blue-400" />
                仅选视频/字幕
              </Button>

              {intentMatched.size > 0 && (
                <Button size="xs" variant="secondary" className="text-emerald-300" onClick={restoreIntentSelection}>
                  <Target className="h-3 w-3" />
                  只选意图 ({intentMatched.size})
                </Button>
              )}

              {imageFiles.length > 0 && (
                <Badge
                  variant="muted"
                  className="tnum"
                  title="预览图仅缓存到 temp_dl/preview 临时目录，不计入正式下载，闲置 30 分钟自动清理"
                >
                  <ImageIcon className="h-3 w-3" />
                  {imageFiles.length} 张可预览（临时目录）
                </Badge>
              )}
              {inQb && <Badge variant="primary">已在 qB 中</Badge>}

              <div className="relative ml-auto flex-1 sm:flex-none sm:w-48">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
                <Input
                  value={filterQ}
                  onChange={(e) => setFilterQ(e.target.value)}
                  placeholder="过滤文件名/集号…"
                  className="h-8 pl-8 text-xs rounded-lg"
                />
              </div>
            </div>

            {/* Virtualized File List (buttery 60fps even with 2000+ files!) */}
            <div
              ref={listRef}
              onScroll={(e) => setScrollTop(e.currentTarget.scrollTop)}
              style={{ height: Math.min(VIEWPORT_H, Math.max(120, totalHeight)) }}
              className="overflow-y-auto rounded-xl border border-white/[0.08] bg-[#0A0D15]"
            >
              <div style={{ height: totalHeight, position: 'relative' }}>
                {visibleSlice.map((f, idxInSlice) => {
                  const rowIdx = startRow + idxInSlice
                  const on = selected.has(f.index)
                  const isImg = IMG_RE.test(f.name)
                  const isHit = intentMatched.has(f.index)
                  const pSt = previewMap[f.index]
                  const pct = f.progress != null ? Math.round(f.progress <= 1 ? f.progress * 100 : f.progress) : null

                  return (
                    <div
                      key={f.index}
                      onClick={() => toggle(f.index)}
                      style={{
                        position: 'absolute',
                        top: rowIdx * ROW_HEIGHT,
                        left: 0,
                        right: 0,
                        height: ROW_HEIGHT,
                      }}
                      className={cn(
                        'flex items-center gap-3 border-b border-white/[0.05] px-3.5 text-left text-xs transition-colors hover:bg-white/[0.04] cursor-pointer',
                        on && 'bg-blue-500/[0.08]',
                      )}
                    >
                      {on ? (
                        <CheckSquare className="h-4 w-4 text-blue-400 shrink-0" />
                      ) : (
                        <Square className="h-4 w-4 text-slate-600 shrink-0" />
                      )}

                      <div className="min-w-0 flex-1">
                        <p className={cn('truncate leading-tight', on ? 'text-slate-100' : 'text-slate-400')} title={f.name}>
                          {f.name}
                        </p>
                        <div className="tnum mt-1 flex items-center gap-2 text-[11px] text-slate-500">
                          <span>{fmtBytes(f.size)}</span>
                          {isHit && <span className="text-emerald-400 font-medium">🎯 命中意图</span>}
                          {pct != null && pct > 0 && (
                            <span className={pct >= 100 ? 'text-emerald-400' : 'text-blue-300'}>已下 {pct}%</span>
                          )}
                          {f.in_lib && <span className="text-emerald-400">· 已在片库</span>}
                        </div>
                      </div>

                      {/* Non-blocking Per-file Preview Button: 预览 -> 20% -> 100% -> 可预览 */}
                      {isImg && (
                        <button
                          type="button"
                          onClick={(e) => handlePreviewBtnClick(e, f)}
                          title={
                            pSt?.state === 'done'
                              ? '图片已就绪，点击打开大图预览'
                              : pSt?.state === 'error'
                                ? `${pSt.msg}（点击重试）`
                                : '后台单独拉取至临时目录，不阻塞继续选文件'
                          }
                          className={cn(
                            'tnum relative overflow-hidden inline-flex h-7 min-w-[78px] shrink-0 items-center justify-center gap-1 rounded-lg border px-2.5 text-[11px] font-medium transition-all cursor-pointer',
                            pSt?.state === 'done'
                              ? 'border-emerald-400/45 bg-emerald-500/20 text-emerald-200 hover:bg-emerald-500/30'
                              : pSt?.state === 'error'
                                ? 'border-red-400/40 bg-red-500/15 text-red-200 hover:bg-red-500/25'
                                : pSt && (pSt.state === 'starting' || pSt.state === 'queued' || pSt.state === 'downloading')
                                  ? 'border-blue-400/40 bg-blue-500/15 text-blue-200 cursor-wait'
                                  : 'border-white/[0.12] bg-white/[0.05] text-slate-200 hover:border-blue-400/45 hover:text-white',
                          )}
                        >
                          {/* Subtle inline progress fill */}
                          {pSt && (pSt.state === 'downloading' || pSt.state === 'starting' || pSt.state === 'queued') && (
                            <span
                              className="pointer-events-none absolute inset-y-0 left-0 bg-blue-500/25 transition-all duration-300"
                              style={{ width: `${Math.max(10, pSt.pct)}%` }}
                            />
                          )}
                          <span className="relative z-10 inline-flex items-center gap-1">
                            {pSt?.state === 'done' ? (
                              <>
                                <CheckCircle2 className="h-3.5 w-3.5 text-emerald-300" />
                                可预览
                              </>
                            ) : pSt?.state === 'error' ? (
                              <>
                                <RefreshCw className="h-3 w-3" />
                                重试
                              </>
                            ) : pSt && (pSt.state === 'starting' || pSt.state === 'queued' || pSt.state === 'downloading') ? (
                              <>
                                <Loader2 className="h-3 w-3 animate-spin" />
                                {pSt.pct > 0 ? `${pSt.pct}%` : '拉取中'}
                              </>
                            ) : (
                              <>
                                <Eye className="h-3.5 w-3.5 text-blue-300" />
                                预览
                              </>
                            )}
                          </span>
                        </button>
                      )}
                    </div>
                  )
                })}
              </div>
            </div>

            {/* Destination picker (for new torrents) */}
            {!target?.isExistingQb && !target?.url.startsWith('qbtorrent:') && (
              <div className="space-y-1.5 pt-1">
                <label className="flex items-center gap-1.5 text-xs text-slate-400">
                  <FolderOpen className="h-3.5 w-3.5 text-blue-400" />
                  下载保存位置
                </label>
                <CategoryPicker
                  value={catPath}
                  onChange={setCatPath}
                  allowAuto
                  autoLabel={`智能推荐（${target?.cat_path || target?.cat_key || '自动识别'}）`}
                  compact
                />
              </div>
            )}
          </>
        )}

        {/* Instant Lightbox (opened when clicking "可预览") */}
        {lbFile && (
          <div className="absolute inset-0 z-30 flex flex-col bg-[#080A10]/96 backdrop-blur-xl animate-fade-in">
            <div className="flex items-center justify-between gap-2 border-b border-white/[0.08] px-4 py-3">
              <div className="min-w-0 flex-1">
                <p className="truncate text-xs font-medium text-white">{lbFile.name}</p>
                <p className="tnum text-[11px] text-slate-400">
                  {fmtBytes(lbFile.size)} · 临时预览（不进正式下载目录）
                  {imageFiles.length > 1 && curImgPos >= 0 ? ` · 第 ${curImgPos + 1} / ${imageFiles.length} 张` : ''}
                </p>
              </div>
              <div className="flex items-center gap-1.5">
                {lbStatus?.state === 'done' && lbStatus.imgUrl && (
                  <Button asChild size="xs" variant="secondary">
                    <a href={lbStatus.imgUrl} target="_blank" rel="noopener noreferrer">
                      <ExternalLink className="h-3 w-3" />
                      原图
                    </a>
                  </Button>
                )}
                <Button size="xs" variant="ghost" onClick={() => setLightboxIdx(null)}>
                  <X className="h-4 w-4" />
                  关闭
                </Button>
              </div>
            </div>

            <div className="relative flex flex-1 items-center justify-center overflow-auto p-4">
              {lbStatus?.state === 'done' && lbStatus.imgUrl ? (
                <img
                  src={lbStatus.imgUrl}
                  alt={lbFile.name}
                  className="max-h-full max-w-full rounded-xl object-contain shadow-2xl"
                />
              ) : lbStatus?.state === 'error' ? (
                <div className="max-w-sm rounded-2xl border border-red-500/35 bg-red-500/10 p-5 text-center text-xs text-red-200 space-y-3">
                  <p>{lbStatus.msg}</p>
                  <Button size="xs" variant="secondary" onClick={() => startBackgroundPreview(lbFile)}>
                    <RefreshCw className="h-3.5 w-3.5" />
                    重试拉取
                  </Button>
                </div>
              ) : lbStatus ? (
                <div className="w-full max-w-xs space-y-3 text-center">
                  <Loader2 className="mx-auto h-8 w-8 animate-spin text-blue-400" />
                  <p className="text-xs text-slate-200">{lbStatus.msg}</p>
                  <div className="h-1.5 w-full overflow-hidden rounded-full bg-white/10">
                    <div
                      className="h-full rounded-full bg-blue-500 transition-all duration-300"
                      style={{ width: `${Math.max(8, lbStatus.pct)}%` }}
                    />
                  </div>
                  <p className="tnum text-[11px] text-slate-500">{lbStatus.pct}%</p>
                </div>
              ) : (
                <div className="text-center space-y-3">
                  <p className="text-xs text-slate-400">这张图片尚未拉取到临时目录</p>
                  <Button size="sm" onClick={() => startBackgroundPreview(lbFile)}>
                    <Eye className="h-4 w-4" />
                    开始拉取预览
                  </Button>
                </div>
              )}

              {imageFiles.length > 1 && curImgPos > 0 && (
                <button
                  type="button"
                  onClick={() => {
                    const prevF = imageFiles[curImgPos - 1]
                    setLightboxIdx(prevF.index)
                    if (!previewMap[prevF.index]) startBackgroundPreview(prevF)
                  }}
                  className="absolute left-3 top-1/2 -translate-y-1/2 flex h-10 w-10 items-center justify-center rounded-full border border-white/15 bg-black/65 text-white hover:bg-black/85 cursor-pointer"
                  aria-label="上一张"
                >
                  <ChevronLeft className="h-5 w-5" />
                </button>
              )}
              {imageFiles.length > 1 && curImgPos >= 0 && curImgPos < imageFiles.length - 1 && (
                <button
                  type="button"
                  onClick={() => {
                    const nextF = imageFiles[curImgPos + 1]
                    setLightboxIdx(nextF.index)
                    if (!previewMap[nextF.index]) startBackgroundPreview(nextF)
                  }}
                  className="absolute right-3 top-1/2 -translate-y-1/2 flex h-10 w-10 items-center justify-center rounded-full border border-white/15 bg-black/65 text-white hover:bg-black/85 cursor-pointer"
                  aria-label="下一张"
                >
                  <ChevronRight className="h-5 w-5" />
                </button>
              )}
            </div>
          </div>
        )}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-white/[0.08] px-5 py-3.5">
        <span className="tnum text-xs text-slate-400">
          已选 <b className="text-white">{selected.size}</b> / {files.length} 个文件（{fmtBytes(selectedBytes)}）
        </span>
        <div className="flex items-center gap-2">
          <Button variant="ghost" onClick={onClose}>取消</Button>
          <Button
            disabled={pickMut.isPending || selected.size === 0 || loading}
            onClick={() => pickMut.mutate()}
          >
            <Download className="h-4 w-4" />
            {pickMut.isPending ? '提交中…' : target?.isExistingQb ? '更新选中文件' : '下载选中文件'}
          </Button>
        </div>
      </div>
    </ModalShell>
  )
}
