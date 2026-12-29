import { useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertCircle,
  ArrowRight,
  Clock,
  Download,
  Film,
  Flame,
  History,
  ListVideo,
  Loader2,
  Lock,
  Play,
  PlayCircle,
  RefreshCw,
  Search,
  ShieldCheck,
  Star,
  X,
  Zap,
} from 'lucide-react'
import { toast } from 'sonner'
import {
  api,
  apiUrl,
  posterUrl,
  streamMetaBatch,
  type MetaItem,
  type StreamItem,
  type StreamPlayableResp,
  type TmdbItem,
} from '@/lib/api'
import { cn, fmtBytes } from '@/lib/utils'
import { useTier } from '@/components/shared/TierProvider'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import { ModalShell } from '@/components/ui/ModalShell'
import { MediaDetailModal } from '@/components/media/MediaDetailModal'
import { JavDetailModal } from '@/components/shared/JavDetailModal'

type GroupTab = 'all' | 'downloading' | 'brush' | 'adult'

function fmtDuration(sec: number): string {
  if (!sec || sec <= 0 || !Number.isFinite(sec)) return ''
  const s = Math.floor(sec)
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const r = s % 60
  if (h > 0) return `${h}:${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}`
  return `${m}:${String(r).padStart(2, '0')}`
}

function fmtSpeed(bps: number): string {
  if (!bps || bps <= 0) return '0 B/s'
  return `${fmtBytes(bps)}/s`
}

function fmtEta(sec: number): string {
  if (!sec || sec <= 0 || sec >= 8640000) return ''
  if (sec < 60) return `${sec}s`
  if (sec < 3600) return `${Math.floor(sec / 60)}m`
  const h = Math.floor(sec / 3600)
  const m = Math.floor((sec % 3600) / 60)
  return `${h}h ${m}m`
}

function resolvePosterSrc(poster: string): string {
  if (!poster) return ''
  if (poster.startsWith('/api/')) return apiUrl(poster)
  return posterUrl(poster)
}

/** 五态可播性视觉规格 */
function probeBadge(p?: StreamPlayableResp) {
  if (!p || !p.status) return null
  const st = p.status.toLowerCase()
  if (st === 'direct') {
    return {
      key: 'direct',
      label: '可直接播放',
      dot: 'bg-emerald-400',
      cls: 'bg-emerald-500/20 text-emerald-200 border-emerald-400/40',
      playable: true,
    }
  }
  if (st === 'transcode') {
    return {
      key: 'transcode',
      label: '边下边转',
      dot: 'bg-sky-400',
      cls: 'bg-sky-500/20 text-sky-200 border-sky-400/40',
      playable: true,
    }
  }
  if (st === 'waiting') {
    return {
      key: 'waiting',
      label: '等待首片',
      dot: 'bg-amber-400',
      cls: 'bg-amber-500/20 text-amber-200 border-amber-400/40',
      playable: true,
    }
  }
  if (st === 'bdmv_ts') {
    return {
      key: 'bdmv_ts',
      label: '原盘·需下完',
      dot: 'bg-orange-400',
      cls: 'bg-orange-500/20 text-orange-200 border-orange-400/40',
      playable: false,
    }
  }
  if (st === 'no_media') {
    return {
      key: 'no_media',
      label: '无可播视频',
      dot: 'bg-rose-400',
      cls: 'bg-rose-500/15 text-rose-200 border-rose-400/35',
      playable: false,
    }
  }
  return null
}

function EpisodePickerModal({
  item,
  onClose,
}: {
  item: StreamItem | null
  onClose: () => void
}) {
  const open = !!item
  const filesQ = useQuery({
    queryKey: ['stream-files', item?.hash],
    queryFn: () => api.streamFiles(item!.hash),
    enabled: open,
    staleTime: 8_000,
  })
  const files = filesQ.data?.files || []

  return (
    <ModalShell open={open} onOpenChange={(v) => !v && onClose()} maxWidthClass="max-w-2xl">
      <div className="flex items-center justify-between gap-3 border-b border-white/[0.08] px-5 py-4">
        <div className="min-w-0">
          <DialogPrimitive.Title className="text-sm font-semibold text-slate-100 truncate">
            选集播放 · {item?.display_title}
          </DialogPrimitive.Title>
          <p className="text-xs text-slate-400 mt-0.5 truncate">
            {files.length > 0
              ? `共 ${files.length} 个可播视频（优先选择「已落盘」分集可秒开）`
              : '正在获取视频文件列表…'}
          </p>
        </div>
        <Button type="button" size="sm" variant="ghost" onClick={onClose} className="h-8 w-8 p-0">
          <X className="h-4 w-4" />
        </Button>
      </div>

      <div className="max-h-[65vh] overflow-y-auto p-4 space-y-2">
        {filesQ.isLoading ? (
          <div className="flex items-center justify-center gap-2 py-12 text-xs text-slate-400">
            <Loader2 className="h-4 w-4 animate-spin text-blue-400" />
            正在读取文件列表…
          </div>
        ) : filesQ.isError ? (
          <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-4 text-xs text-rose-200">
            {(filesQ.error as Error)?.message || '读取文件列表失败'}
          </div>
        ) : files.length === 0 ? (
          <div className="py-12 text-center text-xs text-slate-400">
            该任务中没有浏览器可播放的视频文件（可能为纯压缩包或蓝光索引文件）。
          </div>
        ) : (
          files.map((f) => {
            const pct = Math.round((f.progress || 0) * 100)
            const hasResume = f.resume_t >= 5 && (f.resume_dur <= 0 || f.resume_t / f.resume_dur < 0.96)
            return (
              <div
                key={f.index}
                className="flex items-center justify-between gap-3 rounded-xl border border-white/[0.07] bg-white/[0.02] hover:bg-white/[0.05] px-3.5 py-2.5 transition-colors"
              >
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="flex items-center gap-2">
                    <span className="text-xs font-medium text-slate-100 truncate">{f.name}</span>
                  </div>
                  <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-400">
                    <span className="tabular-nums">{fmtBytes(f.size)}</span>
                    <span
                      className={cn(
                        'rounded px-1.5 py-0.2 font-medium tabular-nums',
                        pct >= 100
                          ? 'bg-emerald-500/15 text-emerald-300'
                          : f.ready
                            ? 'bg-sky-500/15 text-sky-300'
                            : 'bg-amber-500/15 text-amber-300',
                      )}
                    >
                      {pct >= 100 ? '已下完' : f.ready ? `已落盘 ${pct}%` : '等待落盘 0%'}
                    </span>
                    {hasResume && (
                      <span className="text-blue-300 tabular-nums">
                        上次看到 {fmtDuration(f.resume_t)}
                      </span>
                    )}
                  </div>
                </div>
                <a
                  href={apiUrl(f.play_url)}
                  target="_blank"
                  rel="noopener noreferrer"
                  className={cn(
                    'inline-flex items-center gap-1 rounded-lg px-3 py-1.5 text-xs font-medium transition-colors shrink-0',
                    f.ready
                      ? 'bg-blue-600 text-white hover:bg-blue-500'
                      : 'bg-white/[0.08] text-slate-200 hover:bg-white/[0.14]',
                  )}
                >
                  <Play className="h-3 w-3 fill-current" />
                  {hasResume ? '续播' : '播放'}
                </a>
              </div>
            )
          })
        )}
      </div>
    </ModalShell>
  )
}

export function StreamPage() {
  const qc = useQueryClient()
  const { adultAllowed, pinEnabled, openUnlockModal } = useTier()

  const [tab, setTab] = useState<GroupTab>('all')
  const [keyword, setKeyword] = useState('')
  const [showUnplayable, setShowUnplayable] = useState(false)
  const [epItem, setEpItem] = useState<StreamItem | null>(null)
  const [detailTmdb, setDetailTmdb] = useState<TmdbItem | null>(null)
  const [javDetailCode, setJavDetailCode] = useState<string | null>(null)
  const [togglingSeq, setTogglingSeq] = useState<string | null>(null)

  const [metaMap, setMetaMap] = useState<Record<string, MetaItem>>({})
  const [probeMap, setProbeMap] = useState<Record<string, StreamPlayableResp>>({})
  const fetchedTitlesRef = useRef<Set<string>>(new Set())
  const probedHashesRef = useRef<Set<string>>(new Set())

  const overviewQ = useQuery({
    queryKey: ['stream-overview', adultAllowed],
    queryFn: api.streamOverview,
    refetchInterval: (q) => ((q.state.data?.counts?.downloading || 0) > 0 ? 6000 : 15000),
    refetchIntervalInBackground: false,
    staleTime: 3000,
  })

  useEffect(() => {
    if (!adultAllowed && tab === 'adult') {
      setTab('all')
    }
  }, [adultAllowed, tab])

  const rawItems = useMemo(() => overviewQ.data?.items || [], [overviewQ.data])
  const resumes = useMemo(() => overviewQ.data?.resumes || [], [overviewQ.data])
  const counts = overviewQ.data?.counts

  // 异步补全非成人任务的 TMDB 海报与中文片名（显式 jav=false，不被 6s 轮询中断）
  useEffect(() => {
    const missing = rawItems
      .filter((it) => !it.is_adult && !it.poster && !fetchedTitlesRef.current.has(it.name))
      .map((it) => it.name)
      .slice(0, 20)
    if (missing.length === 0) return
    for (const t of missing) fetchedTitlesRef.current.add(t)

    void streamMetaBatch(
      missing,
      (title, meta) => {
        if (meta && (meta.poster || meta.title || meta.tmdb_id)) {
          setMetaMap((prev) => ({ ...prev, [title]: meta }))
        }
      },
      undefined,
      { jav: false },
    ).catch(() => {})
  }, [rawItems])

  // L2 成人任务补全 JAV 封面
  useEffect(() => {
    if (!adultAllowed) return
    const missingAdult = rawItems
      .filter((it) => it.is_adult && !it.poster && !fetchedTitlesRef.current.has(it.name))
      .map((it) => it.name)
      .slice(0, 15)
    if (missingAdult.length === 0) return
    for (const t of missingAdult) fetchedTitlesRef.current.add(t)

    void streamMetaBatch(
      missingAdult,
      (title, meta) => {
        if (meta && (meta.poster || meta.title || meta.jav_code)) {
          setMetaMap((prev) => ({ ...prev, [title]: meta }))
        }
      },
      undefined,
      { jav: true },
    ).catch(() => {})
  }, [rawItems, adultAllowed])

  const probeInFlightRef = useRef<Set<string>>(new Set())
  const unmountedRef = useRef(false)
  useEffect(() => {
    unmountedRef.current = false
    return () => {
      unmountedRef.current = true
    }
  }, [])

  // 五态可播性探测（有限并发 5 路；含对 waiting 状态的定期复测；不被 6 秒轮询打断丢条目）
  useEffect(() => {
    const toProbe = rawItems
      .filter((it) => {
        if (probeInFlightRef.current.has(it.hash)) return false
        const cur = probeMap[it.hash]
        if (!probedHashesRef.current.has(it.hash)) return true
        // 正在等待首片的下载任务允许复测以自动变绿
        if (cur?.status === 'waiting' && it.downloading) return true
        return false
      })
      .slice(0, 20)
    if (toProbe.length === 0) return

    const queue = [...toProbe]
    for (const it of queue) probeInFlightRef.current.add(it.hash)
    const workers = Math.min(5, queue.length)
    for (let i = 0; i < workers; i++) {
      void (async () => {
        while (queue.length > 0 && !unmountedRef.current) {
          const it = queue.shift()
          if (!it) break
          try {
            const r = await api.streamPlayable(it.hash)
            if (!unmountedRef.current && r && r.status) {
              probedHashesRef.current.add(it.hash)
              setProbeMap((prev) => ({ ...prev, [it.hash]: r }))
            }
          } catch {
            // 单条失败不写入 probedHashesRef，下次轮询可自动重试
          } finally {
            probeInFlightRef.current.delete(it.hash)
          }
        }
      })()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rawItems])

  const handleToggleSequential = async (it: StreamItem, enable: boolean) => {
    if (togglingSeq) return
    setTogglingSeq(it.hash)
    try {
      const res = await api.streamSequential(it.hash, enable)
      if (!res.ok) {
        toast.error(res.error || '切换顺序下载失败')
        return
      }
      toast.success(res.msg || (enable ? '已开启顺序下载与首尾优先' : '已恢复随机分片下载'))
      await qc.invalidateQueries({ queryKey: ['stream-overview'] })
      // 若开启了顺序下载，3 秒后主动复测一次该条可播状态
      if (enable) {
        window.setTimeout(async () => {
          try {
            const r = await api.streamPlayable(it.hash)
            if (r && r.status) {
              setProbeMap((prev) => ({ ...prev, [it.hash]: r }))
            }
          } catch {
            // ignore
          }
        }, 3000)
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '切换顺序下载失败')
    } finally {
      setTogglingSeq(null)
    }
  }

  // 合并 TMDB 元数据，并对相同 TMDB ID 的多个下载中任务自动聚合去重（保留进度最高者为主卡）
  const enrichedItems = useMemo(() => {
    const mapped = rawItems.map((it) => {
      const m = metaMap[it.name]
      if (!m) return it
      return {
        ...it,
        display_title: it.poster ? it.display_title : m.title || it.display_title,
        poster: it.poster || m.poster || '',
        year: it.year || m.year || '',
        rating: it.rating ?? m.vote ?? null,
        overview: it.overview || m.overview || '',
        tmdb_id: it.tmdb_id || (m.tmdb_id ? String(m.tmdb_id) : ''),
        media_kind: it.media_kind || m.kind || '',
        jav_code: it.jav_code || m.jav_code || '',
      }
    })
    const seenTmdb = new Map<string, StreamItem & { bundleCount?: number }>()
    const out: Array<StreamItem & { bundleCount?: number }> = []
    for (const it of mapped) {
      if (it.tmdb_id && it.media_kind === 'tv') {
        const k = `tv:${it.tmdb_id}:${it.group}`
        const prev = seenTmdb.get(k)
        if (prev) {
          prev.bundleCount = (prev.bundleCount || 1) + 1
          continue
        }
        const wrapped = { ...it, bundleCount: 1 }
        seenTmdb.set(k, wrapped)
        out.push(wrapped)
      } else {
        out.push(it)
      }
    }
    return out
  }, [rawItems, metaMap])

  const filteredItems = useMemo(() => {
    const kw = keyword.trim().toLowerCase()
    return enrichedItems.filter((it) => {
      if (tab === 'downloading' && !it.downloading) return false
      if (tab === 'brush' && it.group !== 'brush') return false
      if (tab === 'adult' && !it.is_adult) return false
      if (!showUnplayable) {
        const pb = probeBadge(probeMap[it.hash])
        if (pb && pb.key === 'no_media') return false
      }
      if (kw) {
        const hay = `${it.display_title} ${it.name} ${it.source_label} ${it.jav_code}`.toLowerCase()
        if (!hay.includes(kw)) return false
      }
      return true
    })
  }, [enrichedItems, tab, keyword, showUnplayable, probeMap])

  const unplayableHiddenCount = useMemo(() => {
    if (showUnplayable) return 0
    return enrichedItems.filter((it) => probeBadge(probeMap[it.hash])?.key === 'no_media').length
  }, [enrichedItems, probeMap, showUnplayable])

  return (
    <div className="space-y-6">
      {/* Header Card */}
      <section className="rounded-2xl border border-white/[0.08] bg-[#111520]/90 p-4 sm:p-5 shadow-xl shadow-black/25 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-start gap-3 min-w-0">
            <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-gradient-to-br from-sky-500 to-blue-600 text-white shadow-lg shadow-blue-600/30">
              <PlayCircle className="h-5 w-5" />
            </div>
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h1 className="text-base sm:text-lg font-bold text-slate-100">边下边播</h1>
                <Badge variant="primary" className="text-[11px]">
                  未入库实时资源 · 顺序下载预热
                </Badge>
                {pinEnabled && (
                  <button
                    type="button"
                    onClick={() => !adultAllowed && openUnlockModal()}
                    className={cn(
                      'inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[11px] font-medium border transition-colors',
                      adultAllowed
                        ? 'border-amber-500/35 bg-amber-500/10 text-amber-300'
                        : 'border-emerald-500/35 bg-emerald-500/10 text-emerald-300 hover:bg-emerald-500/20 cursor-pointer',
                    )}
                    title={adultAllowed ? 'L2 完整模式已解锁' : '当前处于 L1 纯净模式，点击输入 PIN 解锁'}
                  >
                    {adultAllowed ? (
                      <>
                        <Lock className="h-3 w-3" />
                        L2 完整模式
                      </>
                    ) : (
                      <>
                        <ShieldCheck className="h-3 w-3" />
                        L1 纯净模式
                      </>
                    )}
                  </button>
                )}
              </div>
              <p className="text-xs text-slate-400 mt-0.5">
                专注正在下载与刷流临时资源，支持一键开启顺序下载与封面五态可播提示；已入库影片请前往片库享受剧集聚合与外置播放器。
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <Link
              to="/library"
              className="inline-flex items-center gap-1.5 rounded-xl border border-blue-500/30 bg-blue-500/10 hover:bg-blue-500/20 px-3 py-1.5 text-xs font-medium text-blue-200 transition-colors"
            >
              <Film className="h-3.5 w-3.5 text-blue-400" />
              <span>
                前往片库观影
                {counts?.library_total ? `（已入库 ${counts.library_total} 部）` : ''}
              </span>
              <ArrowRight className="h-3.5 w-3.5" />
            </Link>
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={() => void overviewQ.refetch()}
              disabled={overviewQ.isFetching}
              className="gap-1.5"
            >
              <RefreshCw className={cn('h-3.5 w-3.5', overviewQ.isFetching && 'animate-spin')} />
              刷新
            </Button>
          </div>
        </div>

        {/* Focused Group Tabs + Search */}
        <div className="flex flex-wrap items-center justify-between gap-3 pt-2 border-t border-white/[0.06]">
          <div className="flex flex-wrap items-center gap-1.5">
            {(
              [
                { id: 'all', label: '全部未入库', count: counts?.all, icon: Film },
                { id: 'downloading', label: '正在下载', count: counts?.downloading, icon: Download },
                { id: 'brush', label: '刷流临时', count: counts?.brush, icon: Flame },
                ...(adultAllowed && (counts?.adult || 0) > 0
                  ? [{ id: 'adult' as const, label: '成人下载中', count: counts?.adult, icon: Lock }]
                  : []),
              ] as const
            ).map((t) => {
              const Icon = t.icon
              const active = tab === t.id
              return (
                <button
                  key={t.id}
                  type="button"
                  onClick={() => setTab(t.id)}
                  className={cn(
                    'inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition-all cursor-pointer border',
                    active
                      ? t.id === 'adult'
                        ? 'bg-rose-600 text-white border-rose-500 shadow-sm shadow-rose-600/30'
                        : 'bg-blue-600 text-white border-blue-500 shadow-sm shadow-blue-600/30'
                      : 'bg-white/[0.03] text-slate-300 border-white/[0.06] hover:bg-white/[0.07] hover:text-white',
                  )}
                >
                  <Icon className="h-3.5 w-3.5" />
                  <span>{t.label}</span>
                  {typeof t.count === 'number' && t.count > 0 && (
                    <span
                      className={cn(
                        'rounded px-1.5 text-[10px] tabular-nums',
                        active ? 'bg-white/20 text-white' : 'bg-white/[0.06] text-slate-400',
                      )}
                    >
                      {t.count}
                    </span>
                  )}
                </button>
              )
            })}
          </div>

          <div className="flex w-full sm:w-auto sm:ml-auto flex-wrap items-center gap-2">
            {unplayableHiddenCount > 0 && (
              <button
                type="button"
                onClick={() => setShowUnplayable((v) => !v)}
                className="text-[11px] text-slate-400 hover:text-slate-200 underline underline-offset-2 cursor-pointer"
              >
                {showUnplayable ? '隐藏无视频任务' : `已隐藏 ${unplayableHiddenCount} 个无视频任务`}
              </button>
            )}
            <div className="relative w-full sm:w-64">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
              <Input
                value={keyword}
                onChange={(e) => setKeyword(e.target.value)}
                placeholder="筛选片名或番号…"
                className="h-8 pl-8 pr-7 text-xs bg-[#0A0D14]"
              />
              {keyword && (
                <button
                  type="button"
                  onClick={() => setKeyword('')}
                  className="absolute right-2 top-1/2 -translate-y-1/2 text-slate-500 hover:text-slate-200 cursor-pointer"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              )}
            </div>
          </div>
        </div>
      </section>

      {/* Continue Watching Strip */}
      {resumes.length > 0 && (
        <section className="space-y-2.5">
          <div className="flex items-center gap-2 text-xs font-semibold text-slate-200">
            <History className="h-4 w-4 text-sky-400" />
            <span>继续观看</span>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-3">
            {resumes.map((r) => {
              const pSrc = resolvePosterSrc(r.poster)
              return (
                <a
                  key={`${r.hash}:${r.index}`}
                  href={apiUrl(r.play_url)}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="group flex items-center gap-3 rounded-xl border border-white/[0.08] bg-[#111520]/85 hover:border-sky-500/40 hover:bg-[#151B2A] p-2.5 transition-all"
                >
                  <div className="relative h-14 w-10 shrink-0 overflow-hidden rounded-lg bg-slate-800/80">
                    {pSrc ? (
                      <img src={pSrc} alt={r.display_title} className="h-full w-full object-cover" loading="lazy" />
                    ) : (
                      <div className="flex h-full w-full items-center justify-center bg-gradient-to-br from-sky-900/60 to-slate-900">
                        <Play className="h-4 w-4 text-sky-400" />
                      </div>
                    )}
                  </div>
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="text-xs font-medium text-slate-100 truncate group-hover:text-sky-300">
                      {r.display_title}
                    </div>
                    <div className="flex items-center gap-2 text-[11px] text-slate-400 tabular-nums">
                      <span>已看 {fmtDuration(r.t)}</span>
                      {r.dur > 0 && <span>/ {fmtDuration(r.dur)}</span>}
                    </div>
                    <div className="h-1 w-full overflow-hidden rounded-full bg-white/[0.08]">
                      <div
                        className="h-full rounded-full bg-sky-500"
                        style={{ width: `${Math.min(100, Math.max(4, r.pct))}%` }}
                      />
                    </div>
                  </div>
                </a>
              )
            })}
          </div>
        </section>
      )}

      {/* Main Content */}
      {overviewQ.isLoading ? (
        <div className="flex items-center justify-center gap-2 py-20 text-sm text-slate-400">
          <Loader2 className="h-4 w-4 animate-spin text-blue-400" />
          正在加载实时任务列表…
        </div>
      ) : overviewQ.isError || overviewQ.data?.ok === false ? (
        <div className="flex items-center gap-3 rounded-2xl border border-rose-500/30 bg-rose-500/10 p-5 text-sm text-rose-200">
          <AlertCircle className="h-5 w-5 shrink-0 text-rose-400" />
          <div>
            <div className="font-medium">无法连接到边下边播服务</div>
            <div className="text-xs text-rose-300/80 mt-0.5">
              {overviewQ.data?.error || (overviewQ.error as Error)?.message || '请检查 streamer 容器是否正常运行'}
            </div>
          </div>
        </div>
      ) : filteredItems.length === 0 ? (
        <div className="rounded-2xl border border-dashed border-white/[0.08] bg-[#111520]/50 py-16 text-center space-y-3">
          <Film className="mx-auto h-8 w-8 text-slate-600" />
          <p className="text-sm text-slate-300">当前没有正在下载或刷流临时的任务</p>
          <p className="text-xs text-slate-500">已下载并入库的电影与剧集，请前往「片库」直接观看</p>
          <div className="pt-1">
            <Link
              to="/library"
              className="inline-flex items-center gap-1.5 rounded-xl bg-blue-600 hover:bg-blue-500 px-4 py-2 text-xs font-medium text-white transition-colors"
            >
              前往片库观影
              <ArrowRight className="h-3.5 w-3.5" />
            </Link>
          </div>
        </div>
      ) : (
        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 gap-4">
          {filteredItems.map((it) => {
            const pSrc = resolvePosterSrc(it.poster)
            const pr = probeMap[it.hash]
            const pb = probeBadge(pr)
            const isWaiting = pb?.key === 'waiting'
            const isBdmv = pb?.key === 'bdmv_ts'
            const isNoMedia = pb?.key === 'no_media'
            const pct = Math.min(100, Math.max(0, Math.round(it.progress * 1000) / 10))
            const headMin = pr?.head_sec && pr.head_sec >= 60 ? Math.floor(pr.head_sec / 60) : 0
            const seqBusy = togglingSeq === it.hash

            return (
              <div
                key={it.hash}
                className="group flex flex-col overflow-hidden rounded-2xl border border-white/[0.08] bg-[#111520]/90 hover:border-white/[0.18] hover:shadow-xl hover:shadow-black/40 transition-all"
              >
                {/* Poster / Unified Cinema Cover */}
                <div
                  onClick={() => {
                    if (it.jav_code) {
                      setJavDetailCode(it.jav_code)
                    } else if (it.tmdb_id) {
                      setDetailTmdb({
                        id: it.tmdb_id,
                        kind: it.media_kind === 'tv' ? 'tv' : 'movie',
                        title: it.display_title,
                        year: it.year,
                        poster: it.poster,
                        vote: it.rating ?? undefined,
                        overview: it.overview,
                        in_lib: false,
                      })
                    }
                  }}
                  title={it.tmdb_id || it.jav_code ? '点击查看影片详情与简介' : undefined}
                  className={cn(
                    'relative aspect-[2/3] w-full overflow-hidden bg-[#0B0E17]',
                    (it.tmdb_id || it.jav_code) && 'cursor-pointer',
                  )}
                >
                  {pSrc ? (
                    <img
                      src={pSrc}
                      alt={it.display_title}
                      loading="lazy"
                      className={cn(
                        'h-full w-full object-cover transition-transform duration-300 group-hover:scale-[1.03]',
                        (isBdmv || isNoMedia) && 'opacity-65 grayscale-[30%]',
                      )}
                    />
                  ) : (
                    <div
                      className={cn(
                        'flex h-full w-full flex-col items-center justify-center p-4 text-center',
                        it.group === 'brush'
                          ? 'bg-gradient-to-br from-amber-950/60 via-[#121726] to-[#0B0E17]'
                          : it.is_adult
                            ? 'bg-gradient-to-br from-rose-950/60 via-[#151220] to-[#0B0E17]'
                            : 'bg-gradient-to-br from-blue-950/60 via-[#121726] to-[#0B0E17]',
                      )}
                    >
                      <Film className="h-8 w-8 text-white/15 mb-3" />
                      <div className="text-xs font-semibold text-slate-200 line-clamp-3 leading-relaxed break-all">
                        {it.display_title}
                      </div>
                      <div className="mt-2 text-[10px] text-slate-500">{fmtBytes(it.size)}</div>
                    </div>
                  )}

                  {/* Top & Bottom Scrims */}
                  <div className="pointer-events-none absolute inset-x-0 top-0 h-16 bg-gradient-to-b from-black/75 to-transparent" />
                  <div className="pointer-events-none absolute inset-x-0 bottom-0 h-28 bg-gradient-to-t from-black/90 via-black/50 to-transparent" />

                  {/* Top-left quality badges */}
                  <div className="absolute left-2 top-2 flex items-center gap-1">
                    {it.res && (
                      <span className="rounded-md bg-blue-600/90 px-1.5 py-0.5 text-[10px] font-bold text-white shadow">
                        {it.res}
                      </span>
                    )}
                    {it.hdr && (
                      <span className="rounded-md bg-amber-500/90 px-1.5 py-0.5 text-[10px] font-bold text-slate-950 shadow">
                        HDR
                      </span>
                    )}
                    {it.bundleCount && it.bundleCount > 1 && (
                      <span className="rounded-md bg-black/70 px-1.5 py-0.5 text-[10px] font-medium text-sky-200 backdrop-blur-md">
                        {it.bundleCount} 个任务
                      </span>
                    )}
                  </div>

                  {/* Top-right 5-state playable status badge */}
                  {pb && (
                    <span
                      className={cn(
                        'absolute right-2 top-2 inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 text-[10px] font-semibold backdrop-blur-md shadow',
                        pb.cls,
                      )}
                    >
                      <span className={cn('h-1.5 w-1.5 rounded-full', pb.dot)} />
                      {pb.label}
                    </span>
                  )}

                  {/* Bottom overlay: Source + Rating + Downloading Progress & Sequential Pill */}
                  <div
                    className="absolute inset-x-2.5 bottom-2 space-y-1.5"
                    onClick={(e) => e.stopPropagation()}
                  >
                    <div className="flex items-center justify-between gap-1 text-[10px]">
                      <span
                        className={cn(
                          'rounded px-1.5 py-0.5 font-medium backdrop-blur-md',
                          it.group === 'brush'
                            ? 'bg-amber-500/25 text-amber-200'
                            : it.is_adult
                              ? 'bg-rose-500/25 text-rose-200'
                              : 'bg-sky-500/25 text-sky-200',
                        )}
                      >
                        {it.source_label}
                      </span>
                      {it.rating != null && it.rating > 0 && (
                        <span className="inline-flex items-center gap-0.5 rounded bg-black/60 px-1.5 py-0.5 font-semibold text-amber-300 backdrop-blur-md">
                          <Star className="h-2.5 w-2.5 fill-amber-400" />
                          {Number(it.rating).toFixed(1)}
                        </span>
                      )}
                    </div>

                    {it.downloading && (
                      <div className="space-y-1.5 rounded-lg bg-black/70 p-2 backdrop-blur-md">
                        <div className="flex items-center justify-between text-[10px] text-sky-300 tabular-nums">
                          <span>{pct.toFixed(1)}% · {fmtSpeed(it.dlspeed)}</span>
                          {fmtEta(it.eta) && (
                            <span className="inline-flex items-center gap-0.5 text-slate-400">
                              <Clock className="h-2.5 w-2.5" />
                              {fmtEta(it.eta)}
                            </span>
                          )}
                        </div>
                        <div className="h-1 w-full overflow-hidden rounded-full bg-white/15">
                          <div
                            className="h-full rounded-full bg-sky-400 transition-all duration-500"
                            style={{ width: `${Math.max(2, pct)}%` }}
                          />
                        </div>
                        <div className="flex items-center justify-between gap-1 pt-0.5">
                          <button
                            type="button"
                            disabled={seqBusy}
                            onClick={() => void handleToggleSequential(it, !it.seq_dl)}
                            title={
                              it.seq_dl
                                ? '已开启顺序下载 + 首尾优先，点击恢复随机分片'
                                : '当前为随机分片下载，点击开启顺序下载 + 首尾片优先（加速边下边播）'
                            }
                            className={cn(
                              'inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-medium transition-colors cursor-pointer',
                              it.seq_dl
                                ? 'bg-emerald-500/20 text-emerald-300 hover:bg-emerald-500/30'
                                : 'bg-white/10 text-slate-300 hover:bg-sky-500/25 hover:text-sky-200',
                            )}
                          >
                            {seqBusy ? (
                              <Loader2 className="h-2.5 w-2.5 animate-spin" />
                            ) : (
                              <Zap className={cn('h-2.5 w-2.5', it.seq_dl && 'fill-emerald-400')} />
                            )}
                            {it.seq_dl ? '顺序下载中' : '随机 · 切顺序'}
                          </button>
                          {headMin > 0 && (
                            <span className="text-[10px] text-emerald-300/90 tabular-nums">
                              可看 ~{headMin}m
                            </span>
                          )}
                        </div>
                      </div>
                    )}
                  </div>
                </div>

                {/* Card Body */}
                <div className="flex flex-1 flex-col justify-between p-3 space-y-2.5">
                  <div className="space-y-1">
                    <h3
                      title={it.display_title}
                      className="text-xs sm:text-sm font-semibold text-slate-100 line-clamp-1"
                    >
                      {it.display_title}
                    </h3>
                    <div className="flex items-center gap-1.5 text-[11px] text-slate-400 tabular-nums">
                      {it.year && <span>{it.year}</span>}
                      {it.year && <span>·</span>}
                      <span>{fmtBytes(it.size)}</span>
                    </div>
                    {it.overview && (
                      <p className="text-[11px] text-slate-400/90 line-clamp-2 leading-snug">
                        {it.overview}
                      </p>
                    )}
                  </div>

                  {/* Primary Action synced with 5-state playable status */}
                  <div className="flex items-center gap-1.5 pt-1">
                    {isNoMedia || isBdmv ? (
                      <button
                        type="button"
                        disabled
                        className="flex-1 inline-flex items-center justify-center gap-1 rounded-lg bg-white/[0.05] px-2.5 py-1.5 text-xs font-medium text-slate-500 cursor-not-allowed"
                      >
                        {isBdmv ? '下完可播' : '无可播视频'}
                      </button>
                    ) : isWaiting && it.downloading && !it.seq_dl ? (
                      <button
                        type="button"
                        disabled={seqBusy}
                        onClick={() => void handleToggleSequential(it, true)}
                        className="flex-1 inline-flex items-center justify-center gap-1 rounded-lg bg-amber-500/20 hover:bg-amber-500/30 border border-amber-500/35 px-2.5 py-1.5 text-xs font-medium text-amber-200 transition-colors cursor-pointer"
                      >
                        {seqBusy ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <Zap className="h-3.5 w-3.5 fill-amber-400 text-amber-300" />
                        )}
                        开启顺序下载
                      </button>
                    ) : (
                      <a
                        href={apiUrl(it.play_url)}
                        target="_blank"
                        rel="noopener noreferrer"
                        className={cn(
                          'flex-1 inline-flex items-center justify-center gap-1 rounded-lg px-2.5 py-1.5 text-xs font-medium transition-colors',
                          isWaiting
                            ? 'bg-amber-500/15 hover:bg-amber-500/25 text-amber-200 border border-amber-500/30'
                            : 'bg-blue-600 hover:bg-blue-500 text-white',
                        )}
                      >
                        <Play className="h-3.5 w-3.5 fill-current" />
                        {isWaiting ? '缓冲首片…' : '立即播放'}
                      </a>
                    )}
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      title="查看分集 / 选择视频文件播放"
                      onClick={() => setEpItem(it)}
                      className="h-8 px-2 text-xs gap-1 shrink-0"
                    >
                      <ListVideo className="h-3.5 w-3.5" />
                      选集
                    </Button>
                  </div>
                </div>
              </div>
            )
          })}
        </div>
      )}

      {/* Episode Picker & Detail Modals */}
      <EpisodePickerModal item={epItem} onClose={() => setEpItem(null)} />
      <MediaDetailModal item={detailTmdb} onClose={() => setDetailTmdb(null)} />
      <JavDetailModal code={javDetailCode} onClose={() => setJavDetailCode(null)} />
    </div>
  )
}
